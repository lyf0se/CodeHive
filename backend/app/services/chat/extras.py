"""会话附加能力：上下文压缩、导出、长期目标、反馈。

对应输入框「+」菜单里的 压缩 / 下载日志 / 目标 / 反馈 四项。
压缩复用已有的 conversation.summary / summary_count 字段（不改表）；
导出把整段对话渲染成 Markdown 或 JSON；目标存在 conversation.goal；
反馈追加到工作区的 .codehive/feedback.jsonl。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.chat import Conversation, Message
from app.models.workspace import Workspace

COMPACT_SYSTEM = (
    "把用户提供的对话历史压缩成要点摘要，供后续对话作为上下文使用。"
    "保留：已确认的结论、改动过的文件与位置、未完成的待办、用户偏好。"
    "丢弃：寒暄、重复的中间过程、被推翻的旧结论。"
    "输出纯文本要点（每条一行，以 - 开头），不要复述原文。"
)


async def _conversation(
    db: AsyncSession, workspace_id: uuid.UUID, conversation_id: uuid.UUID
) -> Conversation:
    conversation = await db.get(Conversation, conversation_id)
    if conversation is None or conversation.workspace_id != workspace_id:
        raise AppError(404, "conversation_not_found", "Conversation not found")
    return conversation


async def _messages(db: AsyncSession, conversation_id: uuid.UUID) -> list[Message]:
    rows = await db.execute(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at, Message.id)
    )
    return list(rows.scalars().all())


async def compact_conversation(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    *,
    keep_recent: int = 4,
    custom_instructions: str = "",
) -> dict[str, Any]:
    """把除最近若干条之外的对话压缩成摘要，写回 summary / summary_count。

    ``custom_instructions`` 对应 ``/compact <instructions>``：作为额外关注点追加到
    压缩提示词，长度超限时截断。
    """
    from app.ai.gateway import LLMGateway

    conversation = await _conversation(db, workspace_id, conversation_id)
    messages = await _messages(db, conversation_id)
    if len(messages) <= keep_recent:
        return {
            "compacted": 0,
            "summary_count": conversation.summary_count,
            "summary": conversation.summary,
            "reason": "too_short",
        }

    head = messages[: len(messages) - keep_recent]
    transcript = "\n".join(f"{item.role}: {item.content}" for item in head)
    prompt = transcript[:12000]
    focus = (custom_instructions or "").strip()[:2000]
    if focus:
        prompt = f"{prompt}\n\n额外关注点（必须纳入摘要）：\n{focus}"
    result = await LLMGateway().complete(
        [
            {"role": "system", "content": COMPACT_SYSTEM},
            {"role": "user", "content": prompt},
        ],
        temperature=0,
    )
    summary = (result.content or "").strip()
    if not summary:
        raise AppError(502, "compact_failed", "The model returned an empty summary")

    conversation.summary = summary
    conversation.summary_count = len(head)
    await db.commit()
    return {
        "compacted": len(head),
        "summary_count": conversation.summary_count,
        "summary": summary,
        "reason": "",
    }


async def export_conversation(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    *,
    fmt: str = "md",
) -> tuple[str, str]:
    """导出整段对话，返回 (内容, 媒体类型)。"""
    conversation = await _conversation(db, workspace_id, conversation_id)
    messages = await _messages(db, conversation_id)

    if fmt == "json":
        payload = {
            "id": str(conversation.id),
            "title": conversation.title,
            "goal": conversation.goal,
            "summary": conversation.summary,
            "summary_count": conversation.summary_count,
            "created_at": conversation.created_at.isoformat(),
            "messages": [
                {
                    "role": item.role,
                    "content": item.content,
                    "created_at": item.created_at.isoformat(),
                    "citations": item.citations,
                }
                for item in messages
            ],
        }
        return json.dumps(payload, ensure_ascii=False, indent=2), "application/json"

    lines = [f"# {conversation.title}", ""]
    if conversation.goal:
        lines += [f"> 目标：{conversation.goal}", ""]
    for item in messages:
        who = {"user": "你", "assistant": "CodeHive", "system": "系统"}.get(item.role, item.role)
        lines += [f"## {who}", "", item.content, ""]
    return "\n".join(lines), "text/markdown"


async def set_conversation_goal(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    goal: str,
) -> Conversation:
    conversation = await _conversation(db, workspace_id, conversation_id)
    conversation.goal = goal.strip()[:2000]
    await db.commit()
    await db.refresh(conversation)
    return conversation


async def record_feedback(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID | None,
    *,
    message: str,
    rating: str = "",
) -> Path:
    """把反馈追加到工作区的 .codehive/feedback.jsonl（无需建表）。"""
    workspace = await db.get(Workspace, workspace_id)
    if workspace is None:
        raise AppError(404, "workspace_not_found", "Workspace not found")

    directory = Path(workspace.root_path) / ".codehive"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "feedback.jsonl"
    record = {
        "at": datetime.now(timezone.utc).isoformat(),
        "conversation_id": str(conversation_id) if conversation_id else None,
        "rating": rating,
        "message": message.strip()[:4000],
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return path
