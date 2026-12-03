"""CR-14：AI 配置多 worker 同步（ensure_current 行版本比对）的测试。

文件名刻意排在 test_chat_runs.py 之后（session-loop 的 db_session 约束）。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import update

from app.core.db import SessionLocal
from app.models.ai_settings import AISettings, SINGLETON_ID
from app.services import ai_settings_service

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_ensure_current_reloads_when_row_updated(db_session) -> None:
    """另一个 worker 保存配置后，本进程 ensure_current 按行版本重载。"""
    # 快照真实单例行（hermetic：测试后原样恢复）。
    async with SessionLocal() as session:
        row = await session.get(AISettings, SINGLETON_ID)
    snapshot = {c.name: getattr(row, c.name) for c in row.__table__.columns} if row else None
    original_row_updated = ai_settings_service._runtime_row_updated_at
    original_refreshed = ai_settings_service._runtime_refreshed_at

    try:
        # 建立基线：加载当前配置并记账行版本。
        await ai_settings_service.load_into_runtime(db_session)
        fresh = ai_settings_service.current()

        # TTL 内：直接返回缓存的同一配置对象，不查库。
        cached = await ai_settings_service.ensure_current(db_session, max_age_seconds=3600)
        assert cached is fresh

        # 模拟另一个 worker 保存：把行 updated_at 推到未来。
        await db_session.execute(
            update(AISettings)
            .where(AISettings.id == SINGLETON_ID)
            .values(updated_at=datetime.now(timezone.utc) + timedelta(seconds=5))
        )
        await db_session.commit()

        # TTL 归零后：行版本更新 → 整份重载。
        reloaded = await ai_settings_service.ensure_current(db_session, max_age_seconds=0)
        async with SessionLocal() as session:
            current_row = await session.get(AISettings, SINGLETON_ID)
        assert reloaded.llm_model == current_row.llm_model
        assert reloaded.llm_provider == current_row.llm_provider
    finally:
        # 恢复真实配置行与进程内记账。
        async with SessionLocal() as session:
            row = await session.get(AISettings, SINGLETON_ID)
            if snapshot is not None:
                for key, value in snapshot.items():
                    setattr(row, key, value)
                await session.commit()
    ai_settings_service._runtime_row_updated_at = original_row_updated
    ai_settings_service._runtime_refreshed_at = original_refreshed
    async with SessionLocal() as session:
        await ai_settings_service.load_into_runtime(session)


async def test_load_into_runtime_resets_cache_managers(db_session, monkeypatch) -> None:
    """多 worker 重载配置后必须清理本进程旧预热，避免旧模型/凭据继续计费。"""
    calls: list[int] = []
    monkeypatch.setattr(ai_settings_service, "reset_cache_managers_safely", lambda: calls.append(1))

    await ai_settings_service.load_into_runtime(db_session)

    assert calls == [1]
