"""Token 用量聚合（/metrics/usage）的测试。

文件名排序在 test_chat_runs.py 之后（db_session 的 session-loop 约束）。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.models.agent import AgentRun, AgentStep
from app.models.chat import Conversation, Message
from app.models.enums import MessageRole, RunStatus
from app.services import usage_service

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _seed(db_session, workspace):
    now = datetime.now(timezone.utc)
    conversation = Conversation(workspace_id=workspace.id, title="usage")
    db_session.add(conversation)
    await db_session.flush()
    # 两天前两条、今天一条（覆盖多天分桶 + 排序）
    for days_ago, tokens_in, tokens_out in ((2, 100, 50), (2, 200, 100), (0, 300, 150)):
        db_session.add(
            Message(
                conversation_id=conversation.id,
                role=MessageRole.ASSISTANT.value,
                content="answer",
                tokens_in=tokens_in,
                tokens_out=tokens_out,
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
    for tokens_in, tokens_out in ((500, 250), (100, 50)):
        db_session.add(
            AgentStep(
                run_id=run.id,
                agent="coder",
                step_index=0,
                status="completed",
                tokens_in=tokens_in,
                tokens_out=tokens_out,
                created_at=now - timedelta(days=1),
            )
        )
    await db_session.commit()
    return conversation, run


async def test_usage_summary_aggregates_chat_and_agent(db_session, workspace) -> None:
    await _seed(db_session, workspace)

    result = await usage_service.usage_summary(db_session, workspace.id, days=30)

    assert result["days"] == 30
    assert result["chat"] == {"tokens_in": 600, "tokens_out": 300}
    assert result["agent"] == {"tokens_in": 600, "tokens_out": 300}
    assert result["totals"] == {"tokens_in": 1200, "tokens_out": 600, "total": 1800}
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
    assert result["chat"] == {"tokens_in": 300, "tokens_out": 150}
    assert result["agent"] == {"tokens_in": 0, "tokens_out": 0}


async def test_usage_summary_scoped_by_workspace(db_session, workspace) -> None:
    await _seed(db_session, workspace)

    other = await usage_service.usage_summary(db_session, uuid.uuid4(), days=30)
    assert other["totals"]["total"] == 0
    assert other["series"] == []

    # 不传 workspace：全局统计包含刚才的数据
    overall = await usage_service.usage_summary(db_session, None, days=30)
    assert overall["totals"]["total"] >= 1800
