"""Evidence Ledger 持久化适配层（H2 repository 切片）的真实 PG 用例。

每个用例使用唯一 ``stream_id``，结束时删除该 stream 的事件与投影行并
commit，避免污染开发库。依赖 ``db_session`` 夹具；DB 不可用时由
``database_ready`` 触发 skip（本环境 DB 可用，见 docs/33 §4）。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select

from app.harness.contracts import LedgerEvent
from app.harness.ledger import (
    LedgerSequenceError,
    ProjectionRegistry,
    chat_snapshot_fold,
)
from app.harness.ledger_store import LedgerStore
from app.models.ledger import LedgerEventRecord, ProjectionSnapshotRecord

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
TARGET = "chat"


def make_event(
    stream_id: str,
    seq: int,
    *,
    event_id: str | None = None,
    event_type: str = "user/message",
    model_visible: bool = True,
    payload: dict | None = None,
    created_at: datetime = NOW,
) -> LedgerEvent:
    """构造一条最小但字段完整的 H0 事件（event_id 默认派生自 stream + seq）。"""
    return LedgerEvent.model_validate(
        {
            "event_id": event_id or f"{stream_id}-evt-{seq}",
            "stream_id": stream_id,
            "stream_kind": "session",
            "seq": seq,
            "type": event_type,
            "actor": "user" if event_type == "user/message" else "agent",
            "workspace_id": "workspace-h2-store",
            "snapshot_id": "snapshot-h2-store",
            "policy_id": "policy-read-only",
            "model_visible": model_visible,
            "payload": payload if payload is not None else {"text": f"message {seq}"},
            "causation_id": f"cmd-{seq}",
            "correlation_id": f"corr-{seq}",
            "created_at": created_at,
        }
    )


async def _count_events(db_session, stream_id: str) -> int:
    return int(
        await db_session.scalar(
            select(func.count())
            .select_from(LedgerEventRecord)
            .where(LedgerEventRecord.stream_id == stream_id)
        )
        or 0
    )


async def _count_projections(db_session, stream_id: str, target: str) -> int:
    return int(
        await db_session.scalar(
            select(func.count())
            .select_from(ProjectionSnapshotRecord)
            .where(
                ProjectionSnapshotRecord.stream_id == stream_id,
                ProjectionSnapshotRecord.target == target,
            )
        )
        or 0
    )


@pytest_asyncio.fixture(loop_scope="session")
async def stream_id(db_session):
    """每个用例唯一的 stream_id，并在用例结束时清理该 stream 的所有行。"""
    value = f"stream-{uuid.uuid4().hex}"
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
        await db_session.commit()


async def test_append_writes_contiguous_seq_and_pages(db_session, stream_id) -> None:
    store = LedgerStore(db_session)
    assert await store.latest_seq(stream_id) == 0

    for seq in (1, 2, 3):
        appended = await store.append(make_event(stream_id, seq))
        assert appended.seq == seq
        assert appended.stream_id == stream_id
    await db_session.commit()

    assert await store.latest_seq(stream_id) == 3
    assert [event.seq for event in await store.page(stream_id, after_seq=1)] == [2, 3]
    assert [event.seq for event in await store.page(stream_id, after_seq=0, limit=2)] == [
        1,
        2,
    ]
    assert await store.page(stream_id, after_seq=3) == []
    assert await _count_events(db_session, stream_id) == 3


async def test_append_rejects_seq_gap_and_duplicate_event_id(db_session, stream_id) -> None:
    store = LedgerStore(db_session)

    with pytest.raises(LedgerSequenceError, match="seq gap"):
        await store.append(make_event(stream_id, 3))
    assert await store.latest_seq(stream_id) == 0

    first = make_event(stream_id, 1, event_id=f"{stream_id}-dup")
    await store.append(first)
    await db_session.commit()

    with pytest.raises(LedgerSequenceError, match="duplicate event_id"):
        await store.append(make_event(stream_id, 2, event_id=f"{stream_id}-dup"))
    assert await store.latest_seq(stream_id) == 1
    assert await _count_events(db_session, stream_id) == 1

    # 事务未被前一次失败污染：后续合法写入仍能成功。
    await store.append(make_event(stream_id, 2))
    await db_session.commit()
    assert await store.latest_seq(stream_id) == 2


async def test_window_roundtrips_all_h0_fields(db_session, stream_id) -> None:
    store = LedgerStore(db_session)
    written = [
        make_event(
            stream_id,
            1,
            payload={
                "text": "你好",
                "meta": {"tags": ["a", "b"], "n": 3, "ok": True, "none": None},
                "items": [1, 2, {"k": "v"}],
            },
        ),
        make_event(stream_id, 2, event_type="assistant/message"),
        make_event(
            stream_id,
            3,
            event_type="tool/result",
            model_visible=False,
            payload={"tool": "kb.search", "hits": 0},
        ),
    ]
    for event in written:
        await store.append(event)
    await db_session.commit()

    rebuilt = await store.window(stream_id)
    assert [event.seq for event in rebuilt] == [1, 2, 3]

    comparable_fields = [
        name for name in LedgerEvent.model_fields if name != "created_at"
    ]
    for original, restored in zip(written, rebuilt, strict=True):
        original_json = original.model_dump(mode="json")
        restored_json = restored.model_dump(mode="json")
        for field in comparable_fields:
            assert restored_json[field] == original_json[field], field
        assert restored.created_at.astimezone(UTC) == original.created_at.astimezone(UTC)


async def test_put_projection_roundtrip_and_upsert(db_session, stream_id) -> None:
    store = LedgerStore(db_session)
    assert await store.get_projection(stream_id, TARGET) is None

    first_snapshot = {"messages": [], "nested": {"flags": [True, False, None], "score": 0.5}}
    await store.put_projection(stream_id, TARGET, last_seq=2, snapshot=first_snapshot)
    await db_session.commit()

    assert await store.get_projection(stream_id, TARGET) == {
        "last_seq": 2,
        "schema_version": 1,
        "snapshot": first_snapshot,
    }

    second_snapshot = {"messages": [{"event_id": f"{stream_id}-evt-3"}]}
    await store.put_projection(
        stream_id, TARGET, last_seq=3, snapshot=second_snapshot, schema_version=2
    )
    await db_session.commit()

    stored = await store.get_projection(stream_id, TARGET)
    assert stored is not None
    assert stored["last_seq"] == 3
    assert stored["schema_version"] == 2
    assert stored["snapshot"] == second_snapshot
    assert await _count_projections(db_session, stream_id, TARGET) == 1


async def test_rebuild_projection_matches_full_replay(db_session, stream_id) -> None:
    store = LedgerStore(db_session)
    registry = ProjectionRegistry()
    registry.register(TARGET, chat_snapshot_fold)

    for seq in (1, 2, 3):
        event_type = "assistant/message" if seq == 2 else "user/message"
        await store.append(make_event(stream_id, seq, event_type=event_type))
    await db_session.commit()

    # 故意写一份错误快照：last_seq 落后、messages 与事件不符。
    await store.put_projection(
        stream_id,
        TARGET,
        last_seq=1,
        snapshot={"messages": [{"event_id": "stale"}], "last_seq": 1},
    )
    await db_session.commit()
    assert (
        await store.verify_projection_consistency(stream_id, TARGET, registry) is False
    )

    rebuilt = await store.rebuild_projection(stream_id, TARGET, registry)

    window = await store.window(stream_id)
    expected = registry.replay(TARGET, window)
    assert rebuilt == expected
    assert rebuilt["last_seq"] == 3
    assert [item["type"] for item in rebuilt["messages"]] == [
        "user/message",
        "assistant/message",
        "user/message",
    ]

    stored = await store.get_projection(stream_id, TARGET)
    assert stored is not None
    assert stored["last_seq"] == 3
    assert stored["snapshot"] == expected
    assert await _count_projections(db_session, stream_id, TARGET) == 1
    assert (
        await store.verify_projection_consistency(stream_id, TARGET, registry) is True
    )


async def test_delete_projection_removes_row(db_session, stream_id) -> None:
    store = LedgerStore(db_session)
    await store.put_projection(stream_id, TARGET, last_seq=1, snapshot={"messages": []})
    await db_session.commit()
    assert await store.get_projection(stream_id, TARGET) is not None

    await store.delete_projection(stream_id, TARGET)
    await db_session.commit()

    assert await store.get_projection(stream_id, TARGET) is None
    assert await _count_projections(db_session, stream_id, TARGET) == 0

    # 删除不存在的 projection 是空操作。
    await store.delete_projection(stream_id, TARGET)
    await db_session.commit()


async def test_rebuild_unknown_target_keeps_old_snapshot(db_session, stream_id) -> None:
    """重建先重放后删除：未知 target 抛 KeyError，旧快照不被破坏。"""
    store = LedgerStore(db_session)
    registry = ProjectionRegistry()
    registry.register(TARGET, chat_snapshot_fold)
    await store.append(make_event(stream_id, 1))
    await db_session.commit()

    kept = {"messages": [{"event_id": "keep-me"}], "last_seq": 1}
    await store.put_projection(stream_id, TARGET, last_seq=1, snapshot=kept)
    await db_session.commit()

    with pytest.raises(KeyError, match="unknown projection target"):
        await store.rebuild_projection(stream_id, "missing-target", registry)
    await db_session.commit()

    stored = await store.get_projection(stream_id, TARGET)
    assert stored is not None
    assert stored["last_seq"] == 1
    assert stored["snapshot"] == kept
    assert await _count_projections(db_session, stream_id, TARGET) == 1

