"""Chat 写入路径接入 ledger 的安全钩子（H2 切片）的真实 PG 用例。

覆盖 ``app/services/chat/ledger_hook.py`` 的 ``record_turn_safely``：

1. 正常一轮 → True，2 条事件 + ``chat`` 投影 ``last_seq==2``；
2. 同会话续写 → 4 条事件、``last_seq==4``；
3. 事件写入整体抛异常 → 返回 False、不向上抛，且调用方事务仍健康；
4. ``event_id`` 被历史事件占用 → 返回 False、不重复写、不报错；
5. **跨会话持久化（本缺陷回归）**：``record_turn_safely(commit=True)`` 返回 True
   后关闭写入会话，新会话仍能读到 2 条事件与 ``last_seq==2`` 的投影；
6. **提交失败被吞掉**：monkeypatch ``AsyncSession.commit`` 抛 ``RuntimeError`` →
   返回 False、不抛异常，且调用方 session 之后仍能 ``execute``（无
   ``PendingRollbackError``）；
7. 接线存在性静态检查：``answer.py`` / ``stream.py`` 仍调用 ``record_turn_safely``。

每个用例使用唯一 ``conv-<uuid4>`` 作为 ledger ``stream_id``，结束时按
``stream_id``（以及 ``event_id`` 前缀）删除 ``ledger_events`` /
``projection_snapshots`` 中属于本用例的行并 commit。依赖 ``db_session`` 夹具
（真实 Postgres）；DB 不可用时由 ``database_ready`` 触发 skip（本环境 DB 可用）。
"""

from __future__ import annotations

import inspect
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import delete, or_, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import metrics
from app.core.db import SessionLocal
from app.harness.chat_ledger import (
    ChatLedgerService,
    chat_projection_target,
    chat_turn_events,
)
from app.harness.ledger_store import LedgerStore
from app.models.ledger import LedgerEventRecord, ProjectionSnapshotRecord
from app.services.chat import answer as chat_answer
from app.services.chat import stream as chat_stream
from app.services.chat.ledger_hook import record_turn_safely

pytestmark = pytest.mark.asyncio(loop_scope="session")

WORKSPACE_ID = uuid.uuid4()
SNAPSHOT_ID = "snapshot-chat-hook"


@pytest_asyncio.fixture(loop_scope="session")
async def conversation_id(db_session):
    """每个用例唯一的会话 id（即 ledger ``stream_id``），用完清理两张表。"""
    value = uuid.uuid4()
    stream_id = str(value)
    try:
        yield value
    finally:
        await db_session.execute(
            delete(LedgerEventRecord).where(
                or_(
                    LedgerEventRecord.stream_id == stream_id,
                    LedgerEventRecord.event_id.like(f"{stream_id}:%"),
                )
            )
        )
        await db_session.execute(
            delete(ProjectionSnapshotRecord).where(
                ProjectionSnapshotRecord.stream_id == stream_id
            )
        )
        await db_session.commit()


async def test_record_turn_safely_writes_events_and_projection(
    db_session, conversation_id
) -> None:
    ok = await record_turn_safely(
        db_session,
        conversation_id=conversation_id,
        workspace_id=WORKSPACE_ID,
        question="问题",
        answer="回答",
        answer_message_id=uuid.uuid4(),
        snapshot_id=SNAPSHOT_ID,
    )
    await db_session.commit()

    assert ok is True
    store = LedgerStore(db_session)
    stream_id = str(conversation_id)
    window = await store.window(stream_id)

    assert [event.seq for event in window] == [1, 2]
    assert [event.type for event in window] == ["user/message", "assistant/message"]
    assert [event.payload for event in window] == [{"text": "问题"}, {"text": "回答"}]
    assert all(event.workspace_id == str(WORKSPACE_ID) for event in window)
    assert all(event.snapshot_id == SNAPSHOT_ID for event in window)

    projection = await store.get_projection(stream_id, chat_projection_target())
    assert projection is not None
    assert projection["last_seq"] == 2
    messages = projection["snapshot"]["messages"]
    assert [message["type"] for message in messages] == [
        "user/message",
        "assistant/message",
    ]
    assert [message["payload"]["text"] for message in messages] == ["问题", "回答"]


async def test_record_turn_safely_appends_across_turns(
    db_session, conversation_id
) -> None:
    first = await record_turn_safely(
        db_session,
        conversation_id=conversation_id,
        workspace_id=WORKSPACE_ID,
        question="问1",
        answer="答1",
        answer_message_id=uuid.uuid4(),
    )
    await db_session.commit()
    second = await record_turn_safely(
        db_session,
        conversation_id=conversation_id,
        workspace_id=WORKSPACE_ID,
        question="问2",
        answer="答2",
        answer_message_id=uuid.uuid4(),
    )
    await db_session.commit()

    assert (first, second) == (True, True)
    store = LedgerStore(db_session)
    stream_id = str(conversation_id)
    window = await store.window(stream_id)
    assert [event.seq for event in window] == [1, 2, 3, 4]
    assert [event.payload["text"] for event in window] == ["问1", "答1", "问2", "答2"]

    projection = await store.get_projection(stream_id, chat_projection_target())
    assert projection is not None
    assert projection["last_seq"] == 4
    assert len(projection["snapshot"]["messages"]) == 4


async def test_failure_is_swallowed_and_session_stays_usable(
    db_session, conversation_id, monkeypatch
) -> None:
    """用例 3：内部抛异常时不向上抛，且调用方事务没有被半截写入污染。"""

    async def boom(*args, **kwargs):
        raise RuntimeError("ledger backend exploded")

    monkeypatch.setattr(ChatLedgerService, "record_turn", boom)
    before = (
        metrics.snapshot().get("chat.ledger_record_failed", {}).get("count", 0)
    )

    # 不包 pytest.raises：如果 hook 向上抛，这里直接 FAIL。
    ok = await record_turn_safely(
        db_session,
        conversation_id=conversation_id,
        workspace_id=WORKSPACE_ID,
        question="问题",
        answer="回答",
        answer_message_id=uuid.uuid4(),
    )

    assert ok is False
    after = metrics.snapshot().get("chat.ledger_record_failed", {}).get("count", 0)
    assert after == before + 1

    store = LedgerStore(db_session)
    stream_id = str(conversation_id)
    assert await store.window(stream_id) == []
    assert await store.get_projection(stream_id, chat_projection_target()) is None
    # 保存点已回滚：同一 session 仍能正常查询并提交（不抛 PendingRollbackError）。
    assert await store.latest_seq(stream_id) == 0
    await db_session.commit()


async def test_duplicate_event_id_is_treated_as_already_recorded(
    db_session, conversation_id
) -> None:
    stream_id = str(conversation_id)
    store = LedgerStore(db_session)
    # 手工写入一条历史事件：属于同一 stream（seq=1），但占用了本轮 user 事件将要
    # 使用的 event_id ``<conv>:2``（模拟历史/并发写入已生成过同名事件）。
    historical = chat_turn_events(
        session_id=stream_id,
        workspace_id=str(WORKSPACE_ID),
        question="历史问题",
        answer="历史回答",
        user_event_id=f"{stream_id}:2",
    )[0]
    await store.append(historical)
    await db_session.commit()

    ok = await record_turn_safely(
        db_session,
        conversation_id=conversation_id,
        workspace_id=WORKSPACE_ID,
        question="问题",
        answer="回答",
        answer_message_id=uuid.uuid4(),
    )

    assert ok is False
    # 不重复写、不报错：仍只有那条历史事件，投影未被创建。
    window = await store.window(stream_id)
    assert [event.event_id for event in window] == [f"{stream_id}:2"]
    assert await store.latest_seq(stream_id) == 1
    assert await store.get_projection(stream_id, chat_projection_target()) is None


async def test_recorded_turn_survives_session_close(conversation_id) -> None:
    """本缺陷回归：钩子自己提交，关闭写入会话后新会话仍能读到事件与投影。"""
    stream_id = str(conversation_id)
    try:
        # 会话 A：只调用钩子（commit=True 默认），不额外 commit。
        async with SessionLocal() as session_a:
            ok = await record_turn_safely(
                session_a,
                conversation_id=conversation_id,
                workspace_id=WORKSPACE_ID,
                question="跨会话问题",
                answer="跨会话回答",
                answer_message_id=uuid.uuid4(),
                snapshot_id=SNAPSHOT_ID,
            )
            assert ok is True

        # 会话 A 已关闭：若钩子没有提交，下面的新会话读到的会是 0 条 / None。
        async with SessionLocal() as session_b:
            store = LedgerStore(session_b)
            window = await store.window(stream_id)
            assert [event.seq for event in window] == [1, 2]
            assert [event.type for event in window] == [
                "user/message",
                "assistant/message",
            ]
            assert [event.payload["text"] for event in window] == [
                "跨会话问题",
                "跨会话回答",
            ]

            projection = await store.get_projection(
                stream_id, chat_projection_target()
            )
            assert projection is not None
            assert projection["last_seq"] == 2
            assert [
                message["payload"]["text"]
                for message in projection["snapshot"]["messages"]
            ] == ["跨会话问题", "跨会话回答"]
    finally:
        # 用独立会话清理本用例写入的两张表行并提交。
        async with SessionLocal() as cleanup:
            await cleanup.execute(
                delete(LedgerEventRecord).where(
                    or_(
                        LedgerEventRecord.stream_id == stream_id,
                        LedgerEventRecord.event_id.like(f"{stream_id}:%"),
                    )
                )
            )
            await cleanup.execute(
                delete(ProjectionSnapshotRecord).where(
                    ProjectionSnapshotRecord.stream_id == stream_id
                )
            )
            await cleanup.commit()


async def test_commit_failure_is_swallowed(
    db_session, conversation_id, monkeypatch
) -> None:
    """提交失败只返回 False、不抛异常，且 session 不会停在 PendingRollbackError。"""

    async def broken_commit(*args, **kwargs):
        raise RuntimeError("commit exploded")

    before = (
        metrics.snapshot().get("chat.ledger_record_failed", {}).get("count", 0)
    )
    # 用 context 限定 patch 生命周期：退出后 fixture 清理仍能正常 commit。
    with monkeypatch.context() as patch:
        patch.setattr(AsyncSession, "commit", broken_commit)

        # 不包 pytest.raises：如果 commit 异常向上抛，这里直接 FAIL。
        ok = await record_turn_safely(
            db_session,
            conversation_id=conversation_id,
            workspace_id=WORKSPACE_ID,
            question="提交会失败的问题",
            answer="提交会失败的回答",
            answer_message_id=uuid.uuid4(),
        )

        assert ok is False
        # 钩子内部已 rollback：同一 session 仍能执行查询 / 提交。
        assert (await db_session.execute(text("SELECT 1"))).scalar() == 1

    after = metrics.snapshot().get("chat.ledger_record_failed", {}).get("count", 0)
    assert after == before + 1

    store = LedgerStore(db_session)
    stream_id = str(conversation_id)
    # 提交失败后整事务回滚：不留下事件，也不留下投影。
    assert await store.window(stream_id) == []
    assert await store.get_projection(stream_id, chat_projection_target()) is None
    await db_session.commit()


async def test_chat_paths_still_call_ledger_hook() -> None:
    """接线存在性检查（静态）：防后续误删，不证明运行时行为。"""
    for module in (chat_answer, chat_stream):
        source = inspect.getsource(module)
        assert "record_turn_safely" in source
