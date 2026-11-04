from __future__ import annotations

import os
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import delete

from app.core.config import settings
from app.core.db import SessionLocal, engine, init_db
from app.models.workspace import Workspace


@pytest.fixture(autouse=True)
def _fresh_http_client(monkeypatch: pytest.MonkeyPatch):
    """共享 HTTP 单例不跨测试复用，避免某个测试的 Fake 泄漏到下一个。"""
    from app.ai import http as ai_http

    monkeypatch.setattr(ai_http, "_client", None)


@pytest.fixture(autouse=True)
def _tests_allow_workspace_exec_config(monkeypatch: pytest.MonkeyPatch):
    """生产默认 deny（仓库自带 hooks/mcp/skills 不生效），但存量测试大量
    依赖工作区级配置——测试套件整体恢复 allow；deny 行为由
    test_workspace_trust_gate.py 单独覆盖。
    """
    monkeypatch.setattr(settings, "workspace_exec_config", "allow")


@pytest_asyncio.fixture(scope="session", loop_scope="session")
async def database_ready():
    try:
        # 前面的测试可能已经在别的 event loop 里用过全局 engine；
        # 先释放旧连接，避免把死连接带进当前的 session loop。
        try:
            await engine.dispose()
        except Exception:
            pass
        await init_db()
    except Exception as exc:  # pragma: no cover - depends on local services
        # 本地开发没起 Postgres 时跳过（保留 local-first 体验）；
        # CI 设 CODEHIVE_REQUIRE_DB=1，DB 不可用直接 fail（CR-16）。
        if os.environ.get("CODEHIVE_REQUIRE_DB") == "1":
            raise RuntimeError(f"database unavailable and CODEHIVE_REQUIRE_DB=1: {exc}") from exc
        pytest.skip(f"Postgres unavailable: {exc}")


@pytest_asyncio.fixture(loop_scope="session")
async def db_session(database_ready):
    async with SessionLocal() as session:
        yield session
        await session.rollback()


@pytest_asyncio.fixture(loop_scope="session")
async def workspace(db_session, tmp_path):
    workspace = Workspace(
        name=f"memory-test-{uuid.uuid4().hex[:8]}",
        root_path=str(tmp_path),
    )
    db_session.add(workspace)
    await db_session.commit()
    await db_session.refresh(workspace)
    try:
        yield workspace
    finally:
        await db_session.execute(
            delete(Workspace).where(Workspace.id == workspace.id)
        )
        await db_session.commit()
