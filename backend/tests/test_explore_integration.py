from __future__ import annotations

import json
from pathlib import Path

import pytest
from sqlalchemy import select

from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.builtin import KBToolsExtension
from app.agent.extensions.runner import ExtensionRunner
from app.agent.tools.base import ToolRegistry
from app.kb.explore import explore
from app.models.index import FileImport, Relation, RepoFile, Symbol
from app.services import affected_service, index_service

pytestmark = pytest.mark.asyncio(loop_scope="session")


SERVICE = '''\
class AuthService:
    """Handles login."""

    def login(self, name):
        return self._issue(name)

    def _issue(self, name):
        return name
'''

OTHER = """\
class OtherService:
    def login(self, name):
        return name
"""

API = """\
from fastapi import APIRouter

from app.service import AuthService as Auth

router = APIRouter()


@router.post("/login")
def login_route(name):
    return Auth.login(None, name)
"""

SUB_MODELS = """\
class User:
    pass
"""

SUB_LOADER = """\
from . import models


def load():
    return models.User()
"""

TEST_API = """\
from app.api import login_route


def test_login_route():
    assert login_route is not None
"""


async def _build_index(db_session, workspace):
    root = Path(workspace.root_path)
    (root / "app").mkdir(parents=True)
    (root / "app" / "service.py").write_bytes(SERVICE.encode("utf-8"))
    (root / "app" / "other.py").write_bytes(OTHER.encode("utf-8"))
    (root / "app" / "api.py").write_bytes(API.encode("utf-8"))
    (root / "app" / "sub").mkdir()
    (root / "app" / "sub" / "__init__.py").write_bytes(b"")
    (root / "app" / "sub" / "models.py").write_bytes(SUB_MODELS.encode("utf-8"))
    (root / "app" / "sub" / "loader.py").write_bytes(SUB_LOADER.encode("utf-8"))
    (root / "tests").mkdir()
    (root / "tests" / "test_api.py").write_bytes(TEST_API.encode("utf-8"))

    job = await index_service.start_index(db_session, workspace, force=True)
    # 直接在同一 session/loop 里跑索引，避免 SessionLocal 在测试的
    # function-scoped loop 与 db_session 的 session-scoped loop 之间串连接。
    await index_service._index_workspace(db_session, job, workspace)
    await db_session.commit()
    await db_session.refresh(workspace)
    await db_session.refresh(job)
    assert job.status == "completed"
    assert workspace.active_index_job_id == job.id
    return job


async def test_index_resolves_imports_and_keeps_call_sites(db_session, workspace) -> None:
    job = await _build_index(db_session, workspace)

    import_rows = list(
        (
            await db_session.execute(
                select(FileImport, RepoFile.path)
                .join(RepoFile, RepoFile.id == FileImport.file_id)
                .where(FileImport.index_job_id == job.id)
            )
        ).all()
    )
    auth_import = next((row for row in import_rows if "AuthService" in row[0].imported_name), None)
    assert auth_import is not None
    assert auth_import[0].target_file_id is not None
    assert auth_import[0].resolution_status == "resolved"

    source_symbol = Symbol.__table__.alias("source_symbol")
    target_symbol = Symbol.__table__.alias("target_symbol")
    relation = (
        await db_session.execute(
            select(Relation, target_symbol.c.qualified_name)
            .select_from(Relation)
            .join(source_symbol, source_symbol.c.id == Relation.source_symbol_id)
            .join(target_symbol, target_symbol.c.id == Relation.target_symbol_id)
            .where(
                Relation.index_job_id == job.id,
                source_symbol.c.name == "login_route",
                Relation.target_name == "login",
            )
        )
    ).first()
    assert relation is not None
    edge, target_qualified = relation
    assert edge.resolution_status == "resolved"
    assert target_qualified == "app.service.AuthService.login"
    assert edge.meta["origin"] == "extracted"
    assert edge.meta["line"] > 0
    assert edge.meta["sites"]

    relative_import = next(
        (
            row
            for row in import_rows
            if row[0].imported_name == ".models" and row[1] == "app/sub/loader.py"
        ),
        None,
    )
    assert relative_import is not None
    target_path = (
        await db_session.execute(
            select(RepoFile.path).where(RepoFile.id == relative_import[0].target_file_id)
        )
    ).scalar_one()
    assert target_path == "app/sub/models.py"

    stats = (job.stats or {}).get("imports") or {}
    assert stats.get("resolved", 0) >= 2


async def test_explore_returns_source_paths_impact_and_freshness(db_session, workspace) -> None:
    job = await _build_index(db_session, workspace)
    root = Path(workspace.root_path)

    result = await explore(
        db_session,
        job.id,
        root,
        query="登录逻辑在哪里实现",
        symbols=["AuthService.login"],
        depth=1,
    )

    assert result.found is True
    assert "app/service.py" in result.context
    assert "def login" in result.context
    assert any(citation["path"] == "app/service.py" for citation in result.citations)
    assert "影响面" in result.context
    assert "login_route" in result.context

    reg = ToolRegistry()
    ExtensionRunner(reg, [KBToolsExtension()])
    ctx = ExtensionContext(
        workspace_root=root,
        db=db_session,
        index_job_id=job.id,
        conversation_id="conv-explore-int",
    )
    tool_res = await reg.get("explore_code").execute(  # type: ignore[union-attr]
        {"symbols": ["AuthService.login"], "depth": 0}, ctx
    )
    tool_output = json.loads(tool_res.content)
    tool_citations = tool_res.details.get("citations") or []
    assert tool_output["ok"] is True
    assert tool_output["found"] is True
    assert "app/service.py" in tool_output["context"]
    assert any(item["path"] == "app/service.py" for item in tool_citations)

    # 索引后修改文件，下一次 explore 应给出过期提示而不是继续假装新鲜。
    service = root / "app" / "service.py"
    service.write_bytes(service.read_bytes() + b"\n# changed after index\n")
    stale = await explore(
        db_session,
        job.id,
        root,
        query="登录逻辑",
        symbols=["AuthService.login"],
        depth=0,
    )
    assert "结果可能过期" in stale.context
    assert "app/service.py" in stale.context


async def test_graph_insights_and_affected_tests(db_session, workspace) -> None:
    job = await _build_index(db_session, workspace)
    root = Path(workspace.root_path)
    insights = (job.stats or {}).get("insights") or {}

    assert insights.get("god_nodes")
    assert any(item.get("route") == "/login" for item in insights.get("entry_points") or [])
    assert insights.get("communities")

    affected = await affected_service.analyse(
        db_session,
        job.id,
        root,
        ["app/service.py"],
        depth=3,
    )
    paths = {item["path"] for item in affected["tests"]}
    assert "tests/test_api.py" in paths
    assert affected_service.runner_target(affected["tests"], "python") is not None
