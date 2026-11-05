"""消息游标分页（CR-18）的测试。

文件名排序在 test_chat_runs.py 之后（db_session 的 session-loop 约束）。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.core.errors import NotFoundError
from app.models.chat import Conversation, Message
from app.models.enums import MessageRole
from app.services.chat import persist

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _seed(db_session, workspace, count: int = 5):
    conversation = Conversation(workspace_id=workspace.id, title="paging")
    db_session.add(conversation)
    await db_session.flush()
    base = datetime(2026, 1, 1, 12, 0, 0, tzinfo=timezone.utc)
    messages = []
    for index in range(count):
        message = Message(
            conversation_id=conversation.id,
            role=MessageRole.USER.value if index % 2 == 0 else MessageRole.ASSISTANT.value,
            content=f"msg-{index}",
            created_at=base + timedelta(seconds=index),
        )
        db_session.add(message)
        messages.append(message)
    await db_session.commit()
    return conversation, messages


async def test_list_messages_returns_newest_page_ascending(db_session, workspace) -> None:
    conversation, messages = await _seed(db_session, workspace, count=5)

    rows = await persist.list_messages(
        db_session, workspace.id, conversation.id, limit=2
    )

    # 最新 2 条，但仍按时间升序返回
    assert [row.content for row in rows] == ["msg-3", "msg-4"]
    assert [row.id for row in rows] == [messages[3].id, messages[4].id]


async def test_list_messages_before_cursor_pages_backwards(db_session, workspace) -> None:
    conversation, messages = await _seed(db_session, workspace, count=5)

    # before=msg4：取 msg4 之前最新的 2 条（msg-2、msg-3），仍升序返回
    page = await persist.list_messages(
        db_session, workspace.id, conversation.id, limit=2, before=messages[4].id
    )
    assert [row.content for row in page] == ["msg-2", "msg-3"]

    # before=msg2：只剩 msg-0、msg-1
    older = await persist.list_messages(
        db_session, workspace.id, conversation.id, limit=2, before=messages[2].id
    )
    assert [row.content for row in older] == ["msg-0", "msg-1"]

    # before=msg0（最老一条）：没有更早的消息
    empty = await persist.list_messages(
        db_session, workspace.id, conversation.id, limit=2, before=messages[0].id
    )
    assert empty == []


async def test_list_messages_same_timestamp_uses_id_tiebreak(
    db_session, workspace
) -> None:
    """同一时间戳的多条消息：游标按 (created_at, id) 比较，不跳漏不重复。"""
    conversation = Conversation(workspace_id=workspace.id, title="tie")
    db_session.add(conversation)
    await db_session.flush()
    stamp = datetime(2026, 2, 1, 9, 0, 0, tzinfo=timezone.utc)
    ids = [uuid.uuid4(), uuid.uuid4(), uuid.uuid4()]
    for index, message_id in enumerate(ids):
        db_session.add(
            Message(
                id=message_id,
                conversation_id=conversation.id,
                role=MessageRole.USER.value,
                content=f"same-{index}",
                created_at=stamp,
            )
        )
    await db_session.commit()

    # 以"最大 id"为游标：应拿到其余两条，且不重复。
    pivot = max(ids)
    page = await persist.list_messages(
        db_session, workspace.id, conversation.id, limit=10, before=pivot
    )
    page_ids = [row.id for row in page]
    assert pivot not in page_ids
    assert set(page_ids) == set(ids) - {pivot}
    assert len(page_ids) == 2


async def test_list_messages_rejects_foreign_conversation(db_session, workspace) -> None:
    with pytest.raises(NotFoundError):
        await persist.list_messages(db_session, workspace.id, uuid.uuid4())
