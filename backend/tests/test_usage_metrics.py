"""Token 用量聚合（/metrics/usage）的测试。

文件名排序在 test_chat_runs.py 之后（db_session 的 session-loop 约束）。
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import inspect

from app.core.db import engine
from app.core.migrations import alembic_config
from app.models.agent import AgentRun, AgentStep
from app.models.chat import Conversation, Message
from app.models.enums import MessageRole, RunStatus
from app.services import usage_service
from app.services.chat import persist

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _seed(db_session, workspace):
    now = datetime.now(timezone.utc)
    conversation = Conversation(workspace_id=workspace.id, title="usage")
    db_session.add(conversation)
    await db_session.flush()
    # 两天前两条、今天一条（覆盖多天分桶 + 排序）
    for (
        days_ago,
        tokens_in,
        tokens_out,
        cache_read,
        cache_write,
        cost_usd,
    ) in (
        (2, 100, 50, 10, 5, 0.001),
        (2, 200, 100, 0, 0, 0.0),
        (0, 300, 150, 30, 7, 0.003),
    ):
        db_session.add(
            Message(
                conversation_id=conversation.id,
                role=MessageRole.ASSISTANT.value,
                content="answer",
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cache_read_tokens=cache_read,
                cache_write_tokens=cache_write,
                cost_usd=cost_usd,
                created_at=now - timedelta(days=days_ago),
            )
        )
    # 多智能体链路：一个 run + 两条 step（昨天）
    run = AgentRun(
        workspace_id=workspace.id,
        status=RunStatus.COMPLETED.value,
        goal="demo",
    )
    db_session.add(run)
    await db_session.flush()
    for tokens_in, tokens_out, cost_usd in ((500, 250, 0.002), (100, 50, 0.004)):
        db_session.add(
            AgentStep(
                run_id=run.id,
                agent="coder",
                step_index=0,
                status="completed",
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                cost_usd=cost_usd,
                created_at=now - timedelta(days=1),
            )
        )
    await db_session.commit()
    return conversation, run


async def test_usage_summary_aggregates_chat_and_agent(db_session, workspace) -> None:
    await _seed(db_session, workspace)

    result = await usage_service.usage_summary(db_session, workspace.id, days=30)

    assert result["days"] == 30
    assert result["chat"] == {
        "tokens_in": 600,
        "tokens_out": 300,
        "cache_read_tokens": 40,
        "cache_write_tokens": 12,
        "cost_usd": pytest.approx(0.004),
    }
    assert result["agent"] == {
        "tokens_in": 600,
        "tokens_out": 300,
        "cost_usd": pytest.approx(0.006),
    }
    assert result["totals"] == {
        "tokens_in": 1200,
        "tokens_out": 600,
        "total": 1800,
        "cache_read_tokens": 40,
        "cache_write_tokens": 12,
        "cost_usd": pytest.approx(0.01),
    }
    # 三天有数据（今天/昨天/前天），按日期升序
    dates = [item["date"] for item in result["series"]]
    assert dates == sorted(dates)
    assert len(dates) == 3
    # 前天只有 chat，昨天只有 agent
    assert result["series"][0]["chat_in"] == 300
    assert result["series"][0]["agent_in"] == 0
    assert result["series"][1]["agent_in"] == 600
    assert result["series"][1]["chat_in"] == 0


async def test_usage_summary_respects_window(db_session, workspace) -> None:
    await _seed(db_session, workspace)

    # 只统计 1 天：前两天的数据被排除
    result = await usage_service.usage_summary(db_session, workspace.id, days=1)
    assert result["chat"] == {
        "tokens_in": 300,
        "tokens_out": 150,
        "cache_read_tokens": 30,
        "cache_write_tokens": 7,
        "cost_usd": pytest.approx(0.003),
    }
    assert result["agent"] == {"tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0}


async def test_usage_summary_scoped_by_workspace(db_session, workspace) -> None:
    await _seed(db_session, workspace)

    other = await usage_service.usage_summary(db_session, uuid.uuid4(), days=30)
    assert other["totals"]["total"] == 0
    assert other["series"] == []

    # 不传 workspace：全局统计包含刚才的数据
    overall = await usage_service.usage_summary(db_session, None, days=30)
    assert overall["totals"]["total"] >= 1800


async def test_save_assistant_persists_message_cache_and_cost(db_session, workspace) -> None:
    """消息级写入本轮缓存/费用，同时保留会话级累计口径。"""
    conversation = Conversation(workspace_id=workspace.id, title="cost")
    db_session.add(conversation)
    await db_session.flush()

    stats = {
        # 会话累计（旧字段 + 本轮之前的累计）
        "tokens_in": 500,
        "tokens_out": 200,
        "cache_read_tokens": 300,
        "cache_write_tokens": 100,
        "cost_usd": 0.42,
        # 本轮消息级明细
        "turn_tokens_in": 120,
        "turn_tokens_out": 30,
        "turn_cache_read_tokens": 70,
        "turn_cache_write_tokens": 15,
        "turn_cost_usd": 0.21,
    }

    message = await persist._save_assistant(db_session, conversation.id, "answer", [], stats)

    assert message.tokens_in == 120
    assert message.tokens_out == 30
    assert message.cache_read_tokens == 70
    assert message.cache_write_tokens == 15
    assert float(message.cost_usd) == pytest.approx(0.21)

    await db_session.refresh(conversation)
    assert conversation.context_stats["cache_read_tokens"] == 300
    assert conversation.context_stats["cache_write_tokens"] == 100
    assert conversation.context_stats["cost_usd"] == pytest.approx(0.42)
    # 本轮临时字段不写进会话累计，避免重复累加。
    assert "turn_cache_read_tokens" not in conversation.context_stats
    assert "turn_cost_usd" not in conversation.context_stats


async def test_save_assistant_no_turn_usage_does_not_copy_session_totals(
    db_session, workspace
) -> None:
    """会话已有累计、但本条消息本轮无用量：缓存/费用必须写 0，不能复制历史累计。"""
    conversation = Conversation(workspace_id=workspace.id, title="no-usage")
    db_session.add(conversation)
    await db_session.flush()

    stats = {
        # 会话累计（历史值）
        "tokens_in": 500,
        "tokens_out": 200,
        "cache_read_tokens": 300,
        "cache_write_tokens": 100,
        "cost_usd": 0.42,
        # 本轮无用量：_persist_turn_assistant 会写入 turn_usage=False
        "turn_usage": False,
        "turn_tokens_in": 0,
        "turn_tokens_out": 0,
    }

    message = await persist._save_assistant(db_session, conversation.id, "answer", [], stats)

    assert message.tokens_in == 0
    assert message.tokens_out == 0
    assert message.cache_read_tokens == 0
    assert message.cache_write_tokens == 0
    assert float(message.cost_usd) == 0.0

    await db_session.refresh(conversation)
    # 会话累计保持不变，且 turn_usage 标记不会写入 context_stats。
    assert conversation.context_stats["cache_read_tokens"] == 300
    assert conversation.context_stats["cost_usd"] == pytest.approx(0.42)
    assert "turn_usage" not in conversation.context_stats


async def test_persist_turn_assistant_marks_no_usage_for_empty_turn(monkeypatch) -> None:
    """_persist_turn_assistant 在本轮无用量时显式置 turn_usage=False 且不写 turn_cache。"""
    from app.agent.bridge import chat_adapter
    from app.services.chat.types import PreparedChat

    captured: dict[str, object] = {}

    class _FakeMessage:
        id = uuid.uuid4()

    async def _fake_save(_session, _conversation_id, _content, _citations, stats, **_kwargs):
        captured.update(stats)
        return _FakeMessage()

    monkeypatch.setattr(chat_adapter, "_save_assistant_db", _fake_save)
    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=None,
        citations=[],
        hits=[],
        messages=[],
        injection_warnings=[],
        context_stats={
            "tokens_in": 500,
            "tokens_out": 200,
            "cache_read_tokens": 300,
            "cache_write_tokens": 100,
            "cost_usd": 0.42,
        },
    )

    await chat_adapter._persist_turn_assistant(
        prepared,
        None,
        "answer",
        [],
        [],
        [],
        "",
        turn_tokens_in=0,
        turn_tokens_out=0,
    )

    assert captured["turn_usage"] is False
    assert "turn_cache_read_tokens" not in captured
    assert "turn_cache_write_tokens" not in captured
    assert "turn_cost_usd" not in captured


async def test_save_assistant_without_new_fields_defaults_to_zero(db_session, workspace) -> None:
    """旧调用方不传缓存/费用字段时，消息列保持 0（向后兼容）。"""
    conversation = Conversation(workspace_id=workspace.id, title="legacy")
    db_session.add(conversation)
    await db_session.flush()

    message = await persist._save_assistant(
        db_session,
        conversation.id,
        "answer",
        [],
        {"tokens_in": 10, "tokens_out": 5},
    )

    assert message.tokens_in == 10
    assert message.tokens_out == 5
    assert message.cache_read_tokens == 0
    assert message.cache_write_tokens == 0
    assert float(message.cost_usd) == 0.0


async def test_message_cache_cost_migration_upgrade_and_downgrade(database_ready) -> None:
    """迁移可正向新增列，也可完整回滚。"""
    config = alembic_config()
    added_columns = {"cache_read_tokens", "cache_write_tokens", "cost_usd"}

    async def message_columns() -> set[str]:
        async with engine.connect() as connection:
            columns = await connection.run_sync(
                lambda sync: [item["name"] for item in inspect(sync).get_columns("messages")]
            )
        return set(columns)

    assert added_columns <= await message_columns()
    # 缓存/成本列由 2d8e36e0f41d 引入；显式回滚到它的父版本，
    # 避免后续迁移叠加到 head 后 "-1" 只降级了别的迁移。
    adding_revision = ScriptDirectory.from_config(config).get_revision("2d8e36e0f41d")
    assert adding_revision is not None
    try:
        await asyncio.to_thread(command.downgrade, config, adding_revision.down_revision)
        assert not (added_columns & await message_columns())
    finally:
        await asyncio.to_thread(command.upgrade, config, "head")
    assert added_columns <= await message_columns()
