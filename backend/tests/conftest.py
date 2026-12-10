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


@pytest.fixture(scope="session", autouse=True)
def _protect_real_ai_settings():
    """保护开发库里的真实 AI 配置行（CR-16）。

    测试与开发共用同一个库，历史上出现过测试把 ai_settings 单例行里的
    LLM key 覆盖成假值、导致设置页 key 丢失的事故。这里在整轮测试开始前
    快照该行、结束后按需整行还原。

    实现细节：用独立的临时 async 引擎 + asyncio.run（不与测试的
    session-loop 共享连接，避免把死连接带进/带出测试循环）；数据库不可用
    时静默跳过。
    """
    import asyncio

    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine

    async def _snapshot() -> dict | None:
        engine = create_async_engine(settings.database_url)
        try:
            async with engine.connect() as connection:
                result = await connection.execute(text("SELECT * FROM ai_settings WHERE id = 1"))
                row = result.mappings().first()
                return dict(row) if row else None
        finally:
            await engine.dispose()

    async def _restore(snapshot: dict) -> None:
        columns = [column for column in snapshot if column != "id"]
        assignments = ", ".join(f'"{column}" = :{column}' for column in columns)
        engine = create_async_engine(settings.database_url)
        try:
            async with engine.begin() as connection:
                await connection.execute(
                    text(f"UPDATE ai_settings SET {assignments} WHERE id = 1"),
                    snapshot,
                )
        finally:
            await engine.dispose()

    try:
        snapshot = asyncio.run(_snapshot())
    except Exception:  # noqa: BLE001 - 没有数据库就不做保护
        yield
        return
    yield
    if not snapshot:
        return
    try:
        asyncio.run(_restore(snapshot))
    except Exception:  # noqa: BLE001 - 还原失败不掩盖测试结论
        pass


@pytest.fixture(scope="session", autouse=True)
def _cleanup_test_created_workspaces():
    """测试结束后自动回收本次运行期间遗留的临时测试工作区，防止污染开发库。"""
    import asyncio

    from sqlalchemy import text
    from sqlalchemy.ext.asyncio import create_async_engine
    from sqlalchemy.pool import NullPool

    def _is_temp_workspace_path(raw_path: str | None) -> bool:
        p = str(raw_path or "")
        return (
            "pytest-of-" in p
            or "\\Temp\\" in p
            or p.startswith("/tmp/")
            or p.startswith("/var/folders/")
        )

    async def _snapshot_ids() -> set[str] | None:
        tmp_engine = create_async_engine(settings.database_url, poolclass=NullPool)
        try:
            async with tmp_engine.connect() as conn:
                rows = (await conn.execute(text("SELECT id FROM workspaces"))).fetchall()
                return {str(r[0]) for r in rows}
        finally:
            await tmp_engine.dispose()

    async def _sweep(existing_ids: set[str]) -> None:
        tmp_engine = create_async_engine(settings.database_url, poolclass=NullPool)
        try:
            async with tmp_engine.begin() as conn:
                rows = (await conn.execute(text("SELECT id, root_path FROM workspaces"))).fetchall()
                target_ids = [
                    r[0]
                    for r in rows
                    if str(r[0]) not in existing_ids and _is_temp_workspace_path(r[1])
                ]
                for wid in target_ids:
                    await conn.execute(text("DELETE FROM workspaces WHERE id = :wid"), {"wid": wid})
        finally:
            await tmp_engine.dispose()

    try:
        existing_ids = asyncio.run(_snapshot_ids())
    except Exception:  # noqa: BLE001 - 数据库不可用时跳过
        yield
        return

    yield
    if existing_ids is None:
        return
    try:
        asyncio.run(_sweep(existing_ids))
    except Exception:  # noqa: BLE001 - 清理失败不掩盖测试结论
        pass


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
        await db_session.execute(delete(Workspace).where(Workspace.id == workspace.id))
        await db_session.commit()
