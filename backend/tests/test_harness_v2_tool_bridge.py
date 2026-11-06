"""H3 第二刀：search_code 接入 ToolPipeline 的桥接测试（chat_tool_bridge）。

分两层：

- 纯函数层：effect / policy 构造合理，``evaluate_effect`` 对只读直行放行；
- 真实 PG 层：pipeline 路径执行真实 ``search_code``（真实索引 + 真实 hits），
  输出与直接调用检索核心等价；fail-closed 对照组用计数 core 证明被 policy
  否决时真实检索调用次数为 0。

真实 PG 的用例必须与 ``db_session``（session 级 loop）同 loop，逐个标注
``@pytest.mark.asyncio(loop_scope="session")``；纯函数用例不加 asyncio mark。
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest

from app.agents import chat_tools
from app.agents.chat_tools import _search_code_core, run_builtin
from app.harness.chat_tool_bridge import (
    run_search_code_via_pipeline,
    search_code_execution_policy,
    search_code_tool_effect,
)
from app.harness.contracts import (
    Enforcement,
    ExecutionPolicy,
    NetworkPolicy,
    SideEffectScope,
    ToolEffect,
)
from app.harness.tool_pipeline import evaluate_effect
from app.models.workspace import Workspace
from app.services import index_service

# db_session 是 session 级 loop 的 fixture；真实 PG 的用例必须跑在同一 loop。
_PG_MARK = pytest.mark.asyncio(loop_scope="session")

SERVICE = '''\
class AuthService:
    """Handles login."""

    def login(self, name):
        return self._issue(name)
'''


# ---------------------------------------------------------------------------
# 纯函数层：effect / policy 构造与 guard 放行
# ---------------------------------------------------------------------------


def test_search_code_effect_declares_read_only_without_approval() -> None:
    effect = search_code_tool_effect()
    assert effect.read_only is True
    assert effect.side_effect_scope is SideEffectScope.NONE
    assert effect.needs_approval is False
    # vector 检索会外呼 embedding 端点（配置 rerank 时还有重排端点），
    # 按最坏配置声明 allowlist 而不是 none。
    assert effect.network is NetworkPolicy.ALLOWLIST
    assert effect.executable is False
    assert effect.enforcement is Enforcement.NOT_APPLICABLE


def test_search_code_policy_is_read_only_with_never_approval() -> None:
    policy = search_code_execution_policy()
    assert policy.profile == "read_only"
    assert policy.approval.value == "never"
    assert policy.write_roots == ()
    assert policy.exec_allowlist == ()
    # R7：effect 声明 network=allowlist 时策略必须显式允许。
    assert policy.network is NetworkPolicy.ALLOWLIST


def test_read_only_effect_is_allowed_directly_without_approval() -> None:
    """只读 + NOT needs_approval 时 evaluate_effect 直接 allowed（docs/25 §7.2）。"""
    decision = evaluate_effect(
        search_code_execution_policy(),
        search_code_tool_effect(),
        approval=None,
        sandbox_available=True,
    )
    assert decision.allowed is True
    assert decision.needs_approval is False
    assert decision.failure_kind is None
    assert "no approval required" in decision.reason


def test_guard_also_allows_when_sandbox_probe_is_missing() -> None:
    """search_code 不 executable，sandbox_available=False 也不影响只读放行。"""
    decision = evaluate_effect(
        search_code_execution_policy(),
        search_code_tool_effect(),
        sandbox_available=False,
    )
    assert decision.allowed is True


# ---------------------------------------------------------------------------
# fail-closed 对照组：被 policy 否决时真实检索调用次数为 0
# ---------------------------------------------------------------------------


class CountingCore:
    """真实检索的替身：记录调用次数与入参。"""

    def __init__(self) -> None:
        self.calls: list[tuple[str, int]] = []

    async def __call__(
        self,
        db: Any,
        index_job_id: Any,
        root: Any,
        query: str,
        top_k: int,
    ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        self.calls.append((query, top_k))
        return {"ok": True, "hits": [{"path": "x.py", "preview": "p"}]}, [
            {"path": "x.py", "start_line": 1, "end_line": 1, "score": 1.0}
        ]


def _tampered_write_effect() -> ToolEffect:
    """对照组：把 effect 篡改为写操作。"""
    return ToolEffect(
        read_only=False,
        side_effect_scope=SideEffectScope.WORKSPACE,
        needs_approval=True,
        network=NetworkPolicy.NONE,
        executable=False,
        enforcement=Enforcement.FULL,
    )


@_PG_MARK
async def test_write_effect_under_never_policy_is_denied_without_executor_call() -> None:
    """写 effect + approval=never 策略 → R2 policy_too_weak → denied；检索 0 次。"""
    core = CountingCore()
    output, citations, frozen = await run_search_code_via_pipeline(
        {"query": "login", "top_k": 3},
        db=None,
        index_job_id=uuid.uuid4(),
        root=Path("."),
        core=core,
        effect=_tampered_write_effect(),
    )

    assert frozen.status == "denied"
    assert frozen.error.startswith("policy_too_weak")
    assert frozen.side_effects_applied is False
    assert frozen.stages[-1] == "settled"
    assert "execute" not in frozen.stages
    assert core.calls == []  # I6：guard 拒绝 → 真实检索 0 次调用
    assert output["ok"] is False
    assert "tool pipeline denied" in output["error"]
    assert citations == []


@_PG_MARK
async def test_write_effect_without_decision_yields_needs_approval() -> None:
    """写 effect + approval=ask 且无决定 → needs_approval（同样零检索）。"""
    core = CountingCore()
    policy = ExecutionPolicy.model_validate(
        {
            "policy_id": "policy-chat-write",
            "profile": "workspace_write",
            "fs_roots": ["${workspace_root}"],
            "write_roots": ["${workspace_root}"],
            "network": "none",
            "exec_allowlist": [],
            "env_allowlist": [],
            "approval": "ask",
            "resources": {
                "cpu": 1,
                "memory_mb": 512,
                "timeout_seconds": 60,
                "max_output_bytes": 65536,
                "max_processes": 1,
            },
            "enforcement": "full",
        }
    )
    output, citations, frozen = await run_search_code_via_pipeline(
        {"query": "login"},
        db=None,
        index_job_id=uuid.uuid4(),
        root=Path("."),
        core=core,
        effect=_tampered_write_effect(),
        policy=policy,
    )

    assert frozen.status == "needs_approval"
    assert frozen.error.startswith("approval_unavailable")
    assert frozen.side_effects_applied is False
    assert core.calls == []
    assert output["ok"] is False
    assert citations == []


# ---------------------------------------------------------------------------
# 真实 PG 层：真实索引 + 真实 hits 的等价性与分发回归
# ---------------------------------------------------------------------------


async def _build_index(
    monkeypatch: pytest.MonkeyPatch, db_session: Any, workspace: Workspace
) -> Any:
    """复用 test_explore_integration 的建索引手法；embedder 固定为 hash。"""
    from app.kb.embeddings import HashEmbedder

    monkeypatch.setattr(index_service, "get_embedder", lambda *a, **kw: HashEmbedder())
    root = Path(workspace.root_path)
    (root / "app").mkdir(parents=True, exist_ok=True)
    (root / "app" / "service.py").write_bytes(SERVICE.encode("utf-8"))
    job = await index_service.start_index(db_session, workspace, force=True)
    await index_service._index_workspace(db_session, job, workspace)
    await db_session.commit()
    await db_session.refresh(workspace)
    await db_session.refresh(job)
    assert job.status == "completed"
    assert workspace.active_index_job_id == job.id
    return job


@_PG_MARK
async def test_pipeline_path_matches_direct_core_call(
    monkeypatch: pytest.MonkeyPatch, db_session, workspace
) -> None:
    """pipeline 路径与直接调用 _search_code_core 的输出形状完全等价。"""
    from app.kb import retrieval
    from app.kb.embeddings import HashEmbedder

    job = await _build_index(monkeypatch, db_session, workspace)
    root = Path(workspace.root_path)
    monkeypatch.setattr(retrieval, "get_embedder", lambda *a, **kw: HashEmbedder())
    # 测试环境不确定 dev 库是否配置了 rerank；固定关闭保证离线可复现。
    monkeypatch.setattr(chat_tools, "rerank_preferred", lambda: False)

    direct_output, direct_citations = await _search_code_core(
        db_session, job.id, root, "login", 5
    )
    pipeline_output, pipeline_citations, frozen = await run_search_code_via_pipeline(
        {"query": "login", "top_k": 5},
        db=db_session,
        index_job_id=job.id,
        root=root,
        core=_search_code_core,
    )

    assert frozen.status == "completed"
    assert frozen.side_effects_applied is True
    assert frozen.tool == "search_code"
    assert frozen.stages == ("pre", "guard", "execute", "post", "settled")
    assert frozen.approved is False  # 只读直行，不经审批

    # 真实 DB 检索命中（hash embedder 下 "login" token 与索引内容匹配）。
    assert direct_output["ok"] is True
    assert len(direct_output["hits"]) > 0
    # 关键断言：两个路径的输出与引用完全一致。
    assert pipeline_output == direct_output
    assert pipeline_citations == direct_citations
    for citation in pipeline_citations:
        assert set(citation) == {
            "path",
            "start_line",
            "end_line",
            "score",
            "symbol_name",
        }
    for hit in pipeline_output["hits"]:
        assert set(hit) == {"path", "start_line", "end_line", "symbol_name", "preview"}


@_PG_MARK
async def test_run_builtin_search_code_routes_through_pipeline(
    monkeypatch: pytest.MonkeyPatch, db_session, workspace
) -> None:
    """run_builtin 分发路径回归：返回形状不变（hits / citations / 字段）。"""
    from app.kb import retrieval
    from app.kb.embeddings import HashEmbedder

    job = await _build_index(monkeypatch, db_session, workspace)
    root = Path(workspace.root_path)
    monkeypatch.setattr(retrieval, "get_embedder", lambda *a, **kw: HashEmbedder())
    monkeypatch.setattr(chat_tools, "rerank_preferred", lambda: False)

    output, citations = await run_builtin(
        "search_code",
        {"query": "login"},
        db=db_session,
        index_job_id=job.id,
        root=root,
    )

    assert output["ok"] is True
    assert len(output["hits"]) > 0
    assert set(output["hits"][0]) == {
        "path",
        "start_line",
        "end_line",
        "symbol_name",
        "preview",
    }
    assert set(citations[0]) == {
        "path",
        "start_line",
        "end_line",
        "score",
        "symbol_name",
    }
    assert len(citations) == len(output["hits"])


@_PG_MARK
async def test_run_builtin_search_code_without_index_keeps_original_error(
    db_session,
) -> None:
    """无活动索引时的早退分支保持原文案（该分支在 pipeline 之前）。"""
    output, citations = await run_builtin(
        "search_code",
        {"query": "login"},
        db=db_session,
        index_job_id=None,
        root=Path("."),
    )
    assert output == {"ok": False, "error": "workspace has no active index"}
    assert citations == []


@_PG_MARK
async def test_run_builtin_search_code_requires_query(db_session) -> None:
    output, citations = await run_builtin(
        "search_code",
        {"query": "   "},
        db=db_session,
        index_job_id=uuid.uuid4(),
        root=Path("."),
    )
    assert output == {"ok": False, "error": "query is required"}
    assert citations == []
