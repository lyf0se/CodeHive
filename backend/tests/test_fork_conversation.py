"""会话分叉：复制整段对话、按消息截断、错误边界。"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.core.errors import AppError
from app.models.chat import Conversation, Message
from app.services.chat.fork import fork_conversation

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _seed(db_session, workspace_id: uuid.UUID):
    conversation = Conversation(workspace_id=workspace_id, title="原始会话")
    db_session.add(conversation)
    await db_session.flush()
    # 同一条 INSERT 会拿到相同的 created_at，分叉按时间排序需要可区分的时间戳。
    base = datetime.now(timezone.utc)
    messages = [
        Message(
            conversation_id=conversation.id,
            role="user",
            content="第一条",
            created_at=base,
        ),
        Message(
            conversation_id=conversation.id,
            role="assistant",
            content="第一条回答",
            created_at=base + timedelta(seconds=1),
        ),
        Message(
            conversation_id=conversation.id,
            role="user",
            content="第二条",
            created_at=base + timedelta(seconds=2),
        ),
    ]
    db_session.add_all(messages)
    await db_session.commit()
    return conversation, messages


async def _messages_of(db_session, conversation_id: uuid.UUID) -> list[Message]:
    rows = await db_session.execute(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at, Message.id)
    )
    return list(rows.scalars().all())


async def test_fork_copies_all_messages(db_session, workspace) -> None:
    conversation, messages = await _seed(db_session, workspace.id)

    forked = await fork_conversation(db_session, workspace.id, conversation.id)

    assert forked.id != conversation.id
    assert forked.title == "分叉 · 原始会话"
    copied = await _messages_of(db_session, forked.id)
    assert [item.content for item in copied] == [item.content for item in messages]


async def test_fork_truncates_at_message(db_session, workspace) -> None:
    conversation, messages = await _seed(db_session, workspace.id)

    forked = await fork_conversation(
        db_session, workspace.id, conversation.id, message_id=messages[1].id
    )

    copied = await _messages_of(db_session, forked.id)
    assert [item.content for item in copied] == ["第一条", "第一条回答"]


async def test_fork_rejects_unknown_conversation(db_session, workspace) -> None:
    with pytest.raises(AppError) as error:
        await fork_conversation(db_session, workspace.id, uuid.uuid4())
    assert error.value.status_code == 404


async def test_fork_rejects_message_from_another_conversation(db_session, workspace) -> None:
    conversation, _ = await _seed(db_session, workspace.id)
    _, others = await _seed(db_session, workspace.id)

    with pytest.raises(AppError) as error:
        await fork_conversation(
            db_session, workspace.id, conversation.id, message_id=others[0].id
        )
    assert error.value.status_code == 404
