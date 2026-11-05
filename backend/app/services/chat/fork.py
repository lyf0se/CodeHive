"""会话分叉：把一段对话复制成新会话，便于从某个节点探索另一条路。

对应快捷键 Ctrl+Alt+F。只复制到指定消息（含）为止，默认复制整段对话；
新会话不继承归档状态与上下文压缩摘要，避免把旧的裁剪结果带过去。
"""

from __future__ import annotations

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.chat import Conversation, Message


async def fork_conversation(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    *,
    message_id: uuid.UUID | None = None,
) -> Conversation:
    """复制会话（可截断到某条消息）并返回新会话。"""
    original = await db.get(Conversation, conversation_id)
    if original is None or original.workspace_id != workspace_id:
        raise AppError(404, "conversation_not_found", "Conversation not found")

    statement = select(Message).where(Message.conversation_id == conversation_id)
    statement = statement.order_by(Message.created_at, Message.id)
    messages = list((await db.execute(statement)).scalars().all())

    if message_id is not None:
        cutoff = next((item for item in messages if item.id == message_id), None)
        if cutoff is None:
            raise AppError(404, "message_not_found", "Message not found in this conversation")
        messages = messages[: messages.index(cutoff) + 1]

    title = original.title if original.title.startswith("分叉 ·") else f"分叉 · {original.title}"
    forked = Conversation(
        workspace_id=workspace_id,
        title=title[:200],
        summary="",
        summary_count=0,
    )
    db.add(forked)
    await db.flush()

    for message in messages:
        db.add(
            Message(
                conversation_id=forked.id,
                role=message.role,
                content=message.content,
                citations=list(message.citations or []),
                steps=list(message.steps or []),
                todos=list(message.todos or []),
                changed_files=list(message.changed_files or []),
                agent_run_id=None,
                tokens_in=message.tokens_in,
                tokens_out=message.tokens_out,
                # 保留原始时间戳，分叉后的对话顺序与原会话一致。
                created_at=message.created_at,
                updated_at=message.updated_at,
            )
        )
    await db.commit()
    await db.refresh(forked)
    return forked

