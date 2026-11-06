"""CommandInbox 幂等 + Chat 事件投影（H2 切片）的真实 PG 用例。

每个用例使用唯一 ``session_id`` / ``command_id``，结束时按 ``session_id`` 删除
``ledger_events`` / ``projection_snapshots`` / ``command_inbox`` 中属于本用例的
行并 commit；``command_inbox`` 行都以该 session_id 登记，因此同一把清理即可
覆盖三张表。依赖 ``db_session`` 夹具（真实 Postgres）；DB 不可用时由
``database_ready`` 触发 skip（本环境 DB 可用）。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select

from app.harness.chat_ledger import (
    ChatLedgerService,
    chat_projection_target,
    chat_turn_events,
)
from app.harness.command_inbox import CommandInboxStore
from app.harness.contracts import Actor, LedgerEvent, StreamKind
from app.harness.ledger import LedgerSequenceError, ProjectionRegistry
from app.harness.ledger_store import LedgerStore
from app.models.knowledge import CommandInboxRecord
from app.models.ledger import LedgerEventRecord, ProjectionSnapshotRecord

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
WORKSPACE = "workspace-h2-chat"
TARGET = "chat"


@pytest_asyncio.fixture(loop_scope="session")
async def session_id(db_session):
    """每个用例唯一的 session_id，并在用例结束时清理三张表中属于它的行。"""
    value = f"session-{uuid.uuid4().hex}"
    try:
        yield value
    finally:
        await db_session.execute(
            delete(LedgerEventRecord).where(LedgerEventRecord.stream_id == value)
        )
        await db_session.execute(
            delete(ProjectionSnapshotRecord).where(
                ProjectionSnapshotRecord.stream_id == value
            )
        )
        await db_session.execute(
            delete(CommandInboxRecord).where(CommandInboxRecord.session_id == value)
        )
        await db_session.commit()


def new_command_id() -> str:
    return f"cmd-{uuid.uuid4().hex}"


async def _count_commands(db_session, command_id: str) -> int:
    return int(
        await db_session.scalar(
            select(func.count())
            .select_from(CommandInboxRecord)
            .where(CommandInboxRecord.command_id == command_id)
        )
        or 0
    )


# --------------------------------------------------------------- CommandInbox


async def test_submit_is_idempotent_and_get_reads_back(db_session, session_id) -> None:
    store = CommandInboxStore(db_session)
    command_id = new_command_id()

    assert (
        await store.submit(
            command_id, session_id, kind="chat", payload={"question": "你好"}
        )
        == "pending"
    )
    # 重投递：返回既有 status，不新建第二行（payload 也不覆盖）。
    assert (
        await store.submit(
            command_id, session_id, kind="chat", payload={"question": "被忽略"}
        )
        == "pending"
    )
    await db_session.commit()
    assert await _count_commands(db_session, command_id) == 1

    assert await store.get(command_id) == {
        "command_id": command_id,
        "session_id": session_id,
        "kind": "chat",
        "status": "pending",
        "result": {"payload": {"question": "你好"}},
    }
    assert await store.get(new_command_id()) is None

    # 完成后再重投递，返回的是既有 status（幂等不重置为 pending）。
    await store.mark(command_id, "completed", result={"answer": "好"})
    await db_session.commit()
    assert await store.submit(command_id, session_id) == "completed"
    stored = await store.get(command_id)
    assert stored is not None
    assert stored["status"] == "completed"
    assert stored["result"] == {"answer": "好"}
    assert await _count_commands(db_session, command_id) == 1


async def test_submit_recovers_from_integrity_error_race(
    db_session, session_id, monkeypatch
) -> None:
    """模拟「预检查未命中、插入撞唯一约束」的并发竞态，验证保存点回滚读回既有行。"""
    store = CommandInboxStore(db_session)
    command_id = new_command_id()
    assert await store.submit(command_id, session_id) == "pending"
    await db_session.commit()

    original_get_record = store._get_record
    calls = {"count": 0}

    async def miss_once(target_id: str):
        calls["count"] += 1
        if calls["count"] == 1:
            return None
        return await original_get_record(target_id)

    monkeypatch.setattr(store, "_get_record", miss_once)

    assert await store.submit(command_id, session_id) == "pending"
    await db_session.commit()

    assert calls["count"] >= 2
    assert await _count_commands(db_session, command_id) == 1
    stored = await store.get(command_id)
    assert stored is not None
    assert stored["session_id"] == session_id


async def test_mark_and_list_pending(db_session, session_id) -> None:
    store = CommandInboxStore(db_session)
    first, second, third = (new_command_id() for _ in range(3))

    # 逐条提交并 commit：每次 INSERT 落在不同事务，created_at 单调。
    for command_id in (first, second, third):
        assert await store.submit(command_id, session_id) == "pending"
        await db_session.commit()

    await store.mark(second, "completed", result={"ok": True})
    await db_session.commit()

    marked = await store.get(second)
    assert marked is not None
    assert marked["status"] == "completed"
    assert marked["result"] == {"ok": True}

    pending = await store.list_pending(session_id)
    assert [row["command_id"] for row in pending] == [first, third]
    assert all(row["status"] == "pending" for row in pending)

    limited = await store.list_pending(session_id, limit=1)
    assert [row["command_id"] for row in limited] == [first]
    with pytest.raises(ValueError, match="limit must be positive"):
        await store.list_pending(session_id, limit=0)

    with pytest.raises(KeyError, match="unknown command_id"):
        await store.mark(new_command_id(), "completed")


# ------------------------------------------------------------------ chat ledger


async def test_chat_turn_events_shape(session_id) -> None:
    events = chat_turn_events(
        session_id=session_id,
        workspace_id=WORKSPACE,
        question="问题",
        answer="回答",
        seq_start=3,
        snapshot_id="snapshot-1",
        policy_id="policy-read-only",
        created_at=NOW,
    )
    assert len(events) == 2
    user, assistant = events

    for event in events:
        # 回到合同层再校验一次：字段完整、没有 extra 字段。
        assert LedgerEvent.model_validate(event.model_dump()) == event
        assert event.stream_id == session_id
        assert event.stream_kind is StreamKind.SESSION
        assert event.workspace_id == WORKSPACE
        assert event.snapshot_id == "snapshot-1"
        assert event.policy_id == "policy-read-only"
        assert event.model_visible is True
        assert event.created_at == NOW

    assert [event.seq for event in events] == [3, 4]
    assert [event.event_id for event in events] == [
        f"{session_id}:3",
        f"{session_id}:4",
    ]
    assert user.type == "user/message"
    assert user.actor is Actor.USER
    assert user.payload == {"text": "问题"}
    assert assistant.type == "assistant/message"
    assert assistant.actor is Actor.AGENT
    assert assistant.payload == {"text": "回答"}
    assert chat_projection_target() == TARGET

    overridden = chat_turn_events(
        session_id=session_id,
        workspace_id=WORKSPACE,
        question="q",
        answer="a",
        user_event_id="event-user-1",
        assistant_event_id="event-assistant-1",
    )
    assert [event.event_id for event in overridden] == [
        "event-user-1",
        "event-assistant-1",
    ]
    assert [event.seq for event in overridden] == [1, 2]

    with pytest.raises(ValueError, match="seq_start must be positive"):
        chat_turn_events(
            session_id=session_id, workspace_id=WORKSPACE, question="q", answer="a", seq_start=0
        )


async def test_record_turn_writes_events_and_chat_projection(
    db_session, session_id
) -> None:
    store = LedgerStore(db_session)
    # 空 registry：服务构造时应自动补注册 chat_snapshot_fold。
    service = ChatLedgerService(store, ProjectionRegistry())

    result = await service.record_turn(
        session_id, WORKSPACE, question="你好", answer="你好呀", created_at=NOW
    )
    await db_session.commit()

    assert result == {
        "last_seq": 2,
        "event_ids": [f"{session_id}:1", f"{session_id}:2"],
    }
    window = await store.window(session_id)
    assert [event.seq for event in window] == [1, 2]

    projection = await store.get_projection(session_id, TARGET)
    assert projection is not None
    assert projection["last_seq"] == 2
    messages = projection["snapshot"]["messages"]
    assert len(messages) == 2
    assert [message["type"] for message in messages] == [
        "user/message",
        "assistant/message",
    ]
    assert [message["payload"]["text"] for message in messages] == ["你好", "你好呀"]


async def test_record_turn_continues_seq_across_turns(db_session, session_id) -> None:
    store = LedgerStore(db_session)
    registry = ProjectionRegistry()
    service = ChatLedgerService(store, registry)

    first = await service.record_turn(session_id, WORKSPACE, question="q1", answer="a1")
    await db_session.commit()
    second = await service.record_turn(session_id, WORKSPACE, question="q2", answer="a2")
    await db_session.commit()

    assert first["last_seq"] == 2
    assert second == {
        "last_seq": 4,
        "event_ids": [f"{session_id}:3", f"{session_id}:4"],
    }
    assert [event.seq for event in await store.window(session_id)] == [1, 2, 3, 4]

    projection = await store.get_projection(session_id, TARGET)
    assert projection is not None
    assert projection["last_seq"] == 4
    assert len(projection["snapshot"]["messages"]) == 4
    assert await store.verify_projection_consistency(session_id, TARGET, registry) is True


async def test_rebuild_matches_projection_after_delete(db_session, session_id) -> None:
    store = LedgerStore(db_session)
    registry = ProjectionRegistry()
    service = ChatLedgerService(store, registry)

    await service.record_turn(session_id, WORKSPACE, question="q1", answer="a1")
    await service.record_turn(session_id, WORKSPACE, question="q2", answer="a2")
    await db_session.commit()

    before = await store.get_projection(session_id, TARGET)
    assert before is not None
    assert before["last_seq"] == 4

    # 删掉投影行，证明快照确实能从事件全量重放重建。
    await store.delete_projection(session_id, TARGET)
    await db_session.commit()
    assert await store.get_projection(session_id, TARGET) is None

    rebuilt = await service.rebuild(session_id)
    await db_session.commit()

    after = await store.get_projection(session_id, TARGET)
    assert after is not None
    assert after["last_seq"] == before["last_seq"] == 4
    assert after["snapshot"] == before["snapshot"]
    assert rebuilt == after["snapshot"]
    assert await store.verify_projection_consistency(session_id, TARGET, registry) is True


async def test_ledger_store_rejects_seq_gap_and_duplicate_event_id(
    db_session, session_id
) -> None:
    store = LedgerStore(db_session)

    with pytest.raises(LedgerSequenceError, match="seq gap"):
        await store.append(
            chat_turn_events(
                session_id=session_id,
                workspace_id=WORKSPACE,
                question="q",
                answer="a",
                seq_start=3,
            )[0]
        )
    assert await store.latest_seq(session_id) == 0

    first = await store.append(
        chat_turn_events(
            session_id=session_id, workspace_id=WORKSPACE, question="q", answer="a"
        )[0]
    )
    await db_session.commit()
    assert first.seq == 1

    with pytest.raises(LedgerSequenceError, match="duplicate event_id"):
        await store.append(
            chat_turn_events(
                session_id=session_id,
                workspace_id=WORKSPACE,
                question="q",
                answer="a",
                seq_start=2,
                user_event_id=first.event_id,
            )[0]
        )
    assert await store.latest_seq(session_id) == 1
