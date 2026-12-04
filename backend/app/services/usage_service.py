"""Token 用量聚合（Phase 4 仪表盘）。

两条采集链路分别聚合后合并：
- 对话：``messages.tokens_in/tokens_out``（CR-09 采集、随回答落库）；
- 多智能体：``agent_steps.tokens_in/tokens_out``（change 流水线本来就记）。

时间按 UTC 天分桶，前端画每日柱状图；``workspace_id`` 省略时统计全局。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent import AgentRun, AgentStep
from app.models.chat import Conversation, Message


def _day_bucket(column):
    return func.date_trunc("day", column)


def _as_float(value: Any) -> float:
    """Numeric 聚合结果可能是 Decimal，统一转 float 并保留 6 位。"""
    try:
        return round(float(value or 0.0), 6)
    except (TypeError, ValueError):
        return 0.0


def _empty_bucket(key: str | datetime) -> dict[str, Any]:
    return {
        "date": key.date().isoformat() if isinstance(key, datetime) else str(key)[:10],
        "chat_in": 0,
        "chat_out": 0,
        "chat_cache_read": 0,
        "chat_cache_write": 0,
        "chat_cost_usd": 0.0,
        "agent_in": 0,
        "agent_out": 0,
        "agent_cost_usd": 0.0,
    }


async def usage_summary(
    db: AsyncSession,
    workspace_id: uuid.UUID | None = None,
    *,
    days: int = 30,
) -> dict[str, Any]:
    """返回 {days, totals, chat, agent, series[]}，按 UTC 天分桶。"""
    window = max(1, min(days, 365))
    since = datetime.now(timezone.utc) - timedelta(days=window)

    chat_day = _day_bucket(Message.created_at)
    chat_statement = (
        select(
            chat_day.label("day"),
            func.coalesce(func.sum(Message.tokens_in), 0),
            func.coalesce(func.sum(Message.tokens_out), 0),
            func.coalesce(func.sum(Message.cache_read_tokens), 0),
            func.coalesce(func.sum(Message.cache_write_tokens), 0),
            func.coalesce(func.sum(Message.cost_usd), 0),
        )
        .join(Conversation, Conversation.id == Message.conversation_id)
        .where(Message.created_at >= since)
        .group_by(chat_day)
        .order_by(chat_day)
    )
    if workspace_id is not None:
        chat_statement = chat_statement.where(Conversation.workspace_id == workspace_id)
    chat_rows = (await db.execute(chat_statement)).all()

    agent_day = _day_bucket(AgentStep.created_at)
    agent_statement = (
        select(
            agent_day.label("day"),
            func.coalesce(func.sum(AgentStep.tokens_in), 0),
            func.coalesce(func.sum(AgentStep.tokens_out), 0),
            func.coalesce(func.sum(AgentStep.cost_usd), 0),
        )
        .join(AgentRun, AgentRun.id == AgentStep.run_id)
        .where(AgentStep.created_at >= since)
        .group_by(agent_day)
        .order_by(agent_day)
    )
    if workspace_id is not None:
        agent_statement = agent_statement.where(AgentRun.workspace_id == workspace_id)
    agent_rows = (await db.execute(agent_statement)).all()

    buckets: dict[str, dict[str, Any]] = {}
    for day, tokens_in, tokens_out, cache_read, cache_write, cost_usd in chat_rows:
        bucket = buckets.setdefault(day, _empty_bucket(day))
        bucket["chat_in"] = int(tokens_in or 0)
        bucket["chat_out"] = int(tokens_out or 0)
        bucket["chat_cache_read"] = int(cache_read or 0)
        bucket["chat_cache_write"] = int(cache_write or 0)
        bucket["chat_cost_usd"] = _as_float(cost_usd)
    for day, tokens_in, tokens_out, cost_usd in agent_rows:
        bucket = buckets.setdefault(day, _empty_bucket(day))
        bucket["agent_in"] = int(tokens_in or 0)
        bucket["agent_out"] = int(tokens_out or 0)
        bucket["agent_cost_usd"] = _as_float(cost_usd)

    series = [buckets[key] for key in sorted(buckets)]
    totals = {
        "tokens_in": sum(item["chat_in"] + item["agent_in"] for item in series),
        "tokens_out": sum(item["chat_out"] + item["agent_out"] for item in series),
        "cache_read_tokens": sum(item["chat_cache_read"] for item in series),
        "cache_write_tokens": sum(item["chat_cache_write"] for item in series),
        "cost_usd": round(
            sum(item["chat_cost_usd"] + item["agent_cost_usd"] for item in series), 6
        ),
    }
    totals["total"] = totals["tokens_in"] + totals["tokens_out"]
    return {
        "days": window,
        "totals": totals,
        "chat": {
            "tokens_in": sum(item["chat_in"] for item in series),
            "tokens_out": sum(item["chat_out"] for item in series),
            "cache_read_tokens": totals["cache_read_tokens"],
            "cache_write_tokens": totals["cache_write_tokens"],
            "cost_usd": round(sum(item["chat_cost_usd"] for item in series), 6),
        },
        "agent": {
            "tokens_in": sum(item["agent_in"] for item in series),
            "tokens_out": sum(item["agent_out"] for item in series),
            "cost_usd": round(sum(item["agent_cost_usd"] for item in series), 6),
        },
        "series": series,
    }
