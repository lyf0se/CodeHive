"""H2 收口 · 增量投影（避免 O(N) 全量重放）与全量重放一致性的真实 PG 用例。

覆盖 docs/25 §9.3 硬门槛「``projection_snapshots`` 可重建；重建结果与实时增量
必须一致」：

1. 冷启动：无快照 → ``append_projection`` 走 full、快照正确；
2. 增量：先 full 建 3 条，再追加第 4/5 条 → 走 incremental（``applied==2``），
   且与全量重放一致；
3. 幂等：无新事件时 ``applied==0``、快照不变；
4. 一致性硬门槛：随机 50 条事件分多批增量维护 vs 一次性全量重放逐字段相等
   （``trajectory`` 与 ``session-list`` 两个 target 各测一遍）；
5. 删除投影后再 ``append_projection`` → 重新走 full 并恢复一致。

每个用例使用唯一 ``stream_id``，``finally`` 删除该 stream 的
``ledger_events`` / ``projection_snapshots`` 行并 commit，不污染开发库。
"""

from __future__ import annotations

import json
import random
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import delete

from app.harness.contracts import LedgerEvent
from app.harness.ledger import ProjectionRegistry
from app.harness.ledger_store import LedgerStore
from app.harness.projections import (
    SESSION_LIST_TARGET,
    TRAJECTORY_TARGET,
    register_default_projections,
)
from app.models.ledger import LedgerEventRecord, ProjectionSnapshotRecord

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
STREAM_PREFIX = "h2-incr"

#: trajectory fold 关心的节点 id 池。
_NODE_IDS = ("n1", "n2", "n3", "n4")
#: run 终态白名单（与 RunEngineCore 产出对齐）。
_RUN_TERMINAL = ("completed", "failed", "cancelled", "superseded", "needs_human")

#: 随机事件生成用的 (type, stream_kind) 池；payload 见 :func:`_payload_for`。
_EVENT_POOL: tuple[tuple[str, str], ...] = (
    ("run/started", "run"),
    ("run/started", "run"),
    ("node/started", "run"),
    ("node/started", "run"),
    ("node/completed", "run"),
    ("node/failed", "run"),
    ("node/cancelled", "run"),
    ("node/blocked", "run"),
    ("node/superseded", "run"),
    ("node/retry", "run"),
    ("tool/call", "run"),
    ("tool/result", "run"),
    ("approval/asked", "run"),
    ("approval/decided", "run"),
    ("escalation/raised", "run"),
    ("escalation/resolved", "run"),
    ("run/settled", "run"),
    ("run/amended", "run"),
    ("user/message", "session"),
    ("assistant/message", "session"),
    ("message", "session"),
)


def make_event(
    stream_id: str,
    seq: int,
    event_type: str,
    *,
    stream_kind: str = "session",
    actor: str | None = None,
    payload: dict[str, Any] | None = None,
    model_visible: bool = True,
    created_at: datetime | None = None,
) -> LedgerEvent:
    """构造一条字段完整的 H0 事件（``event_id`` 派生自 stream + seq）。"""
    if actor is None:
        actor = "user" if event_type == "user/message" else "system"
    return LedgerEvent.model_validate(
        {
            "event_id": f"{stream_id}-evt-{seq}",
            "stream_id": stream_id,
            "stream_kind": stream_kind,
            "seq": seq,
            "type": event_type,
            "actor": actor,
            "workspace_id": "workspace-h2-incr",
            "snapshot_id": "snapshot-h2-incr",
            "policy_id": "policy-read-only",
            "model_visible": model_visible,
            "payload": payload if payload is not None else {"text": f"m{seq}"},
            "causation_id": f"cmd-{seq}",
            "correlation_id": f"corr-{seq}",
            "created_at": created_at or (NOW + timedelta(seconds=seq)),
        }
    )


def _payload_for(seq: int, event_type: str, rng: random.Random) -> dict[str, Any]:
    """按事件类型造 payload（节点类事件统一带 ``node_id``）。"""
    node_id = rng.choice(_NODE_IDS)
    if event_type == "run/started":
        return {"run_id": "run-incr"}
    if event_type == "run/settled":
        return {"status": rng.choice(_RUN_TERMINAL)}
    if event_type in {"run/amended"}:
        return {}
    if event_type in {"user/message", "assistant/message", "message"}:
        return {"text": f"text-{seq}"}
    if event_type.startswith("tool/"):
        return {"node_id": node_id, "tool": "read_file"}
    if event_type == "approval/asked":
        return {"node_id": node_id, "human_gate": rng.random() < 0.5}
    if event_type == "escalation/raised":
        return {"node_id": node_id, "error": {"message": "need human"}}
    if event_type in {"node/failed", "node/blocked"}:
        return {"node_id": node_id, "error": {"message": rng.choice(["boom", "timeout"])}}
    return {"node_id": node_id}


def random_events(stream_id: str, count: int, seed: int) -> list[LedgerEvent]:
    """生成 ``count`` 条 seq=1..count 的随机混合事件（固定种子可复现）。"""
    rng = random.Random(seed)
    events: list[LedgerEvent] = []
    for seq in range(1, count + 1):
        event_type, stream_kind = rng.choice(_EVENT_POOL)
        events.append(
            make_event(
                stream_id,
                seq,
                event_type,
                stream_kind=stream_kind,
                payload=_payload_for(seq, event_type, rng),
                model_visible=stream_kind == "session" or event_type.startswith("tool/"),
            )
        )
    return events


@pytest_asyncio.fixture(loop_scope="session")
async def stream_id(db_session):
    """每个用例唯一的 stream_id，结束后清理该 stream 的事件与投影行。"""
    value = f"{STREAM_PREFIX}-{uuid.uuid4().hex}"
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


@pytest_asyncio.fixture(loop_scope="session")
async def registry() -> ProjectionRegistry:
    """注册 chat / trajectory / session-list / model-messages 默认投影。"""
    return register_default_projections(ProjectionRegistry())


async def _append_all(db_session, store: LedgerStore, events: list[LedgerEvent]) -> None:
    for event in events:
        await store.append(event)
    await db_session.commit()


# ============================================================ 1. 冷启动（full）


async def test_cold_start_uses_full_replay(db_session, stream_id, registry) -> None:
    store = LedgerStore(db_session)
    events = [
        make_event(stream_id, 1, "user/message"),
        make_event(stream_id, 2, "assistant/message"),
        make_event(stream_id, 3, "user/message"),
    ]
    await _append_all(db_session, store, events)
    assert await store.get_projection(stream_id, SESSION_LIST_TARGET) is None

    result = await store.append_projection(stream_id, SESSION_LIST_TARGET, registry)

    assert result["mode"] == "full"
    assert result["applied"] == 3
    assert result["last_seq"] == 3

    stored = await store.get_projection(stream_id, SESSION_LIST_TARGET)
    assert stored is not None
    expected = registry.replay(SESSION_LIST_TARGET, await store.window(stream_id))
    assert stored["snapshot"] == expected
    assert stored["last_seq"] == 3
    assert await store.assert_incremental_equals_full(
        stream_id, SESSION_LIST_TARGET, registry
    )


# ============================================================ 2. 增量（incremental）


async def test_incremental_applies_only_new_events(db_session, stream_id, registry) -> None:
    store = LedgerStore(db_session)
    first_three = [
        make_event(stream_id, 1, "user/message"),
        make_event(stream_id, 2, "assistant/message"),
        make_event(stream_id, 3, "user/message"),
    ]
    await _append_all(db_session, store, first_three)
    cold = await store.append_projection(stream_id, SESSION_LIST_TARGET, registry)
    assert cold["mode"] == "full"
    await db_session.commit()

    await _append_all(
        db_session,
        store,
        [
            make_event(stream_id, 4, "assistant/message"),
            make_event(stream_id, 5, "user/message"),
        ],
    )

    result = await store.append_projection(stream_id, SESSION_LIST_TARGET, registry)

    assert result["mode"] == "incremental"
    assert result["applied"] == 2
    assert result["last_seq"] == 5
    assert await store.assert_incremental_equals_full(
        stream_id, SESSION_LIST_TARGET, registry
    )

    stored = await store.get_projection(stream_id, SESSION_LIST_TARGET)
    assert stored is not None
    assert stored["snapshot"]["sessions"][stream_id]["message_count"] == 5
    assert stored["last_seq"] == 5


# ============================================================ 3. 幂等（无新事件）


async def test_idempotent_when_no_new_events(db_session, stream_id, registry) -> None:
    store = LedgerStore(db_session)
    await _append_all(
        db_session,
        store,
        [make_event(stream_id, 1, "user/message"), make_event(stream_id, 2, "message")],
    )
    await store.append_projection(stream_id, SESSION_LIST_TARGET, registry)
    await db_session.commit()

    before = await store.get_projection(stream_id, SESSION_LIST_TARGET)
    assert before is not None

    result = await store.append_projection(stream_id, SESSION_LIST_TARGET, registry)

    assert result["mode"] == "incremental"
    assert result["applied"] == 0
    assert result["last_seq"] == 2

    after = await store.get_projection(stream_id, SESSION_LIST_TARGET)
    assert after == before  # 快照（含 last_seq / schema_version / snapshot）逐字段不变


# ============================================================ 4. 一致性硬门槛


@pytest.mark.parametrize("target", [TRAJECTORY_TARGET, SESSION_LIST_TARGET])
async def test_incremental_equals_full_over_random_50(
    db_session, stream_id, registry, target
) -> None:
    """随机 50 条事件分多批增量维护 vs 一次性全量重放，逐字段相等。"""
    store = LedgerStore(db_session)
    events = random_events(stream_id, 50, seed=20261106)

    # 分批入库并维护投影：首批 cold full，其余 incremental。
    batches = [events[0:6], events[6:21], events[21:50]]
    modes: list[str] = []
    for batch in batches:
        await _append_all(db_session, store, batch)
        result = await store.append_projection(stream_id, target, registry)
        modes.append(result["mode"])
        await db_session.commit()

    assert modes[0] == "full"
    assert all(mode == "incremental" for mode in modes[1:])

    # 与「一次性全量重放」逐字段比对（JSON 规范化后的深比较）。
    window = await store.window(stream_id)
    full_replay = registry.replay(target, window)
    stored = await store.get_projection(stream_id, target)
    assert stored is not None
    assert stored["last_seq"] == window[-1].seq == 50
    assert stored["snapshot"] == json.loads(json.dumps(full_replay))
    assert await store.assert_incremental_equals_full(stream_id, target, registry)


# ============================================================ 5. 删除后重建（full）


async def test_delete_then_append_projection_rebuilds_full(
    db_session, stream_id, registry
) -> None:
    store = LedgerStore(db_session)
    events = random_events(stream_id, 8, seed=7)
    await _append_all(db_session, store, events)

    first = await store.append_projection(stream_id, TRAJECTORY_TARGET, registry)
    assert first["mode"] == "full"
    await db_session.commit()

    await store.delete_projection(stream_id, TRAJECTORY_TARGET)
    await db_session.commit()
    assert await store.get_projection(stream_id, TRAJECTORY_TARGET) is None

    rebuilt = await store.append_projection(stream_id, TRAJECTORY_TARGET, registry)

    assert rebuilt["mode"] == "full"
    assert rebuilt["applied"] == 8
    assert rebuilt["last_seq"] == 8
    assert await store.assert_incremental_equals_full(
        stream_id, TRAJECTORY_TARGET, registry
    )
    stored = await store.get_projection(stream_id, TRAJECTORY_TARGET)
    assert stored is not None
    assert stored["snapshot"] == registry.replay(TRAJECTORY_TARGET, await store.window(stream_id))
