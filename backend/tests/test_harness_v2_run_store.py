"""Harness v2 H4 第四刀 · RunStore（engine 结算落库 + 持久恢复持久半边）真实 PG 用例。

覆盖：
1. ``freeze_spec`` 幂等（同 ``spec_id`` 两次冻结返回既有行）且 ``get_spec``
   读回 ``frozen_spec`` 与原 ``RunSpec`` JSON 往返相等；
2. ``freeze_spec`` 冲突：同 ``spec_id`` 不同 spec 内容 → ``ValueError``；
3. ``upsert_nodes`` 幂等/多实例语义：同实例两次写仍是 1 行且 status 以最后
   一次为准，不同 instance 各自成行；
4. ``persist_settlement`` 全链：真实 ``RunEngineCore`` 跑完 3 节点 linear 图 →
   ``run_specs`` 1 行 + ``run_nodes`` 3 行（completed）+ ``ledger_events``
   与 journal 一一对应 + ``trajectory`` 投影更新；
5. 失败 run：失败节点行 ``status="failed"`` 且 ``error`` 非空，下游不虚构；
6. **跨会话持久化（硬门槛）**：session A 落库并 commit 后，新开的 session B
   能读回 run_specs / run_nodes / ledger_events；
7. 乱序防呆：run stream 已有事件时 ``record_run_ledger`` 直接抛
   ``LedgerSequenceError``。

每个用例使用唯一 ``run-<uuid4>`` / ``spec-<uuid4>``，结束时删除该 run 的
``run_specs`` / ``run_nodes`` / ``ledger_events`` / ``projection_snapshots``
行并 commit，不污染开发库。DB 不可用时由 ``database_ready`` 触发 skip
（本环境本地 Postgres 可用）。
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select

from app.core.db import SessionLocal
from app.harness.contracts import AgentNode, LedgerEvent, NodeResult, NodeStatus, RunSpec
from app.harness.graph_compiler import compile_spec, spec_hash
from app.harness.ledger import LedgerSequenceError
from app.harness.ledger_store import LedgerStore
from app.harness.projections import TRAJECTORY_TARGET
from app.harness.run_engine import RunEngineCore
from app.harness.run_store import RunStore, persist_settlement
from app.models.ledger import LedgerEventRecord, ProjectionSnapshotRecord
from app.models.runs import RunNodeRecord, RunSpecRecord

pytestmark = pytest.mark.asyncio(loop_scope="session")

WORKSPACE_ID = "workspace-runstore"
SESSION_ID = "session-runstore"
POLICY_ID = "policy-read-only"

#: 3 节点 linear 图：(node_id, role)，按序 linear 依赖；schema 名与图对齐。
LINEAR_NODES: tuple[tuple[str, str], ...] = (
    ("retrieve", "retriever"),
    ("code", "coder"),
    ("review", "reviewer"),
)
LINEAR_SCHEMAS: tuple[str, ...] = ("Goal", "PatchDraft", "AppliedChanges", "ReviewVerdict")


def make_linear_spec(
    spec_id: str,
    *,
    goal: str = "runstore 冻结图验证",
    workspace_id: str = WORKSPACE_ID,
) -> RunSpec:
    """构造一个可被 ``compile_spec`` 编译的 3 节点 linear RunSpec。"""
    nodes: list[dict[str, Any]] = []
    for index, (node_id, role) in enumerate(LINEAR_NODES):
        nodes.append(
            {
                "node_id": node_id,
                "role": role,
                "depends_on": [LINEAR_NODES[index - 1][0]] if index else [],
                "input_schema": LINEAR_SCHEMAS[index],
                "output_schema": LINEAR_SCHEMAS[index + 1],
                "allowed_tools": [],
                "evidence_policy": "optional",
                "execution_policy": POLICY_ID,
                "budget": {"max_attempts": 1},
                "retry": {},
                "join": "all",
                "human_gate": False,
            }
        )
    edges = [
        {"from": LINEAR_NODES[index][0], "to": LINEAR_NODES[index + 1][0]}
        for index in range(len(LINEAR_NODES) - 1)
    ]
    return RunSpec.model_validate(
        {
            "spec_id": spec_id,
            "workspace_id": workspace_id,
            "session_id": SESSION_ID,
            "snapshot_id": f"snapshot-{spec_id}",
            "goal": goal,
            "preset": "fixed",
            "nodes": nodes,
            "edges": edges,
            "global_budget": {"max_tokens": 40000, "max_nodes": 32, "max_depth": 6},
            "permission_mode": "guarded",
            "approval_gates": [],
            "knowledge_policy": {"freshness": "best_effort"},
        }
    )


def completed_node_result(node_id: str, *, run_id: str, attempt: int = 1) -> NodeResult:
    """engine ``node_runner`` 的成功产物（与 engine 校验字段对齐）。"""
    now = datetime.now(UTC)
    return NodeResult(
        node_id=node_id,
        instance_id=f"{node_id}@{attempt}",
        run_id=run_id,
        status=NodeStatus.COMPLETED,
        output={"echo": node_id},
        citations=[],
        evidence_pack_ids=[],
        artifacts=[],
        usage={"tokens": 11},
        started_at=now,
        finished_at=now,
        policy_id=POLICY_ID,
        error=None,
    )


def failed_node_result(
    node_id: str,
    *,
    run_id: str,
    reason: str,
    attempt: int = 1,
) -> NodeResult:
    """engine ``node_runner`` 的失败产物（终态必须带 error 证据，见合同）。"""
    now = datetime.now(UTC)
    return NodeResult(
        node_id=node_id,
        instance_id=f"{node_id}@{attempt}",
        run_id=run_id,
        status=NodeStatus.FAILED,
        output={},
        citations=[],
        evidence_pack_ids=[],
        artifacts=[],
        usage={},
        started_at=now,
        finished_at=now,
        policy_id=POLICY_ID,
        error={"kind": "test_failed", "message": reason},
    )


def make_engine(
    spec: RunSpec,
    run_id: str,
    *,
    failing_node: str | None = None,
) -> tuple[RunEngineCore, dict[str, int]]:
    """构造真实 RunEngineCore；返回 (engine, 逐节点调用次数计数)。"""
    calls: dict[str, int] = {}

    async def runner(node: AgentNode, payload: dict[str, Any]) -> NodeResult:
        calls[node.node_id] = calls.get(node.node_id, 0) + 1
        await asyncio.sleep(0)
        if node.node_id == failing_node:
            return failed_node_result(
                node.node_id,
                run_id=run_id,
                reason=f"node {node.node_id} deliberately failed",
            )
        return completed_node_result(node.node_id, run_id=run_id)

    engine = RunEngineCore(compile_spec(spec), node_runner=runner)
    return engine, calls


def make_foreign_event(stream_id: str) -> LedgerEvent:
    """构造一条抢占 run stream 的 seq=1 外来事件（乱序防呆用）。"""
    return LedgerEvent.model_validate(
        {
            "event_id": f"{stream_id}-foreign-1",
            "stream_id": stream_id,
            "stream_kind": "run",
            "seq": 1,
            "type": "run/foreign",
            "actor": "system",
            "workspace_id": WORKSPACE_ID,
            "model_visible": False,
            "payload": {"reason": "record_run_ledger guard test"},
            "created_at": datetime.now(UTC),
        }
    )


async def _count(db_session, model: Any, **filters: Any) -> int:
    return int(
        await db_session.scalar(
            select(func.count())
            .select_from(model)
            .filter_by(**filters)
        )
        or 0
    )


@pytest_asyncio.fixture(loop_scope="session")
async def run_ids(db_session):
    """每个用例唯一的 run_id/spec_id；结束时删除本 run 的四张表相关行。"""
    token = uuid.uuid4().hex
    keys = {"run_id": f"run-{token}", "spec_id": f"spec-{token}"}
    try:
        yield keys
    finally:
        try:
            await db_session.execute(
                delete(LedgerEventRecord).where(
                    LedgerEventRecord.stream_id == keys["run_id"]
                )
            )
            await db_session.execute(
                delete(ProjectionSnapshotRecord).where(
                    ProjectionSnapshotRecord.stream_id == keys["run_id"]
                )
            )
            await db_session.execute(
                delete(RunNodeRecord).where(RunNodeRecord.run_id == keys["run_id"])
            )
            await db_session.execute(
                delete(RunSpecRecord).where(RunSpecRecord.spec_id == keys["spec_id"])
            )
            await db_session.execute(
                delete(RunSpecRecord).where(RunSpecRecord.run_id == keys["run_id"])
            )
            await db_session.commit()
        except Exception:  # noqa: BLE001 - 清理失败不掩盖测试结论
            await db_session.rollback()


# ---------------------------------------------------------------------------
# 1. freeze_spec 幂等 + get_spec 往返
# ---------------------------------------------------------------------------


async def test_freeze_spec_is_idempotent_and_roundtrips(db_session, run_ids) -> None:
    store = RunStore(db_session)
    spec = make_linear_spec(run_ids["spec_id"])

    first = await store.freeze_spec(
        spec, run_id=run_ids["run_id"], spec_id=run_ids["spec_id"]
    )
    await db_session.commit()

    second = await store.freeze_spec(
        spec, run_id=run_ids["run_id"], spec_id=run_ids["spec_id"]
    )
    assert second == first, "同 spec_id 重复冻结必须返回既有行"
    assert await _count(db_session, RunSpecRecord, spec_id=run_ids["spec_id"]) == 1

    assert first["spec_id"] == run_ids["spec_id"]
    assert first["run_id"] == run_ids["run_id"]
    assert first["preset"] == spec.preset.value
    assert first["content_hash"] == spec_hash(spec)
    assert first["snapshot_id"] == spec.snapshot_id
    assert first["frozen_at"] is not None

    restored = await store.get_spec(run_ids["spec_id"])
    assert restored is not None
    expected_frozen = spec.model_dump(mode="json")
    assert restored["frozen_spec"] == expected_frozen
    # nova 往返：frozen → RunSpec.model_validate → dump 与原 spec JSON 完全相等。
    revalidated = RunSpec.model_validate(restored["frozen_spec"])
    assert revalidated.model_dump(mode="json") == expected_frozen
    assert await store.get_spec(f"missing-{run_ids['spec_id']}") is None


# ---------------------------------------------------------------------------
# 2. freeze_spec 冲突
# ---------------------------------------------------------------------------


async def test_freeze_spec_conflicts_on_different_content(db_session, run_ids) -> None:
    store = RunStore(db_session)
    spec_a = make_linear_spec(run_ids["spec_id"], goal="第一版冻结构图")
    spec_b = make_linear_spec(run_ids["spec_id"], goal="运行中途换图的第二版")
    assert spec_hash(spec_a) != spec_hash(spec_b)

    frozen = await store.freeze_spec(
        spec_a, run_id=run_ids["run_id"], spec_id=run_ids["spec_id"]
    )
    await db_session.commit()

    with pytest.raises(ValueError, match="spec frozen conflict"):
        await store.freeze_spec(
            spec_b, run_id=run_ids["run_id"], spec_id=run_ids["spec_id"]
        )
    assert await _count(db_session, RunSpecRecord, spec_id=run_ids["spec_id"]) == 1
    assert (
        await store.get_spec(run_ids["spec_id"])
    )["frozen_spec"] == spec_a.model_dump(mode="json")

    # 显式 content_hash 同样参与幂等裁决：同 hash 不抛冲突。
    assert (
        await store.freeze_spec(
            spec_a,
            run_id=run_ids["run_id"],
            spec_id=run_ids["spec_id"],
            content_hash=frozen["content_hash"],
        )
    ) == frozen


# ---------------------------------------------------------------------------
# 3. upsert_nodes 幂等 / 多实例 / node_states
# ---------------------------------------------------------------------------


async def test_upsert_nodes_idempotent_and_per_instance(db_session, run_ids) -> None:
    store = RunStore(db_session)
    run_id, spec_id = run_ids["run_id"], run_ids["spec_id"]
    first = completed_node_result("code", run_id=run_id, attempt=1)
    again = completed_node_result("code", run_id=run_id, attempt=1)
    second_instance = completed_node_result("code", run_id=run_id, attempt=2)

    await store.upsert_nodes(run_id, spec_id, [first, second_instance])
    await db_session.commit()
    assert await _count(db_session, RunNodeRecord, run_id=run_id) == 2

    # 同 instance 重复写（含批内重复 + 跨批重写）：仍是 1 行，以最后一次为准。
    overwritten = failed_node_result(
        "code", run_id=run_id, reason="overwritten", attempt=1
    )
    await store.upsert_nodes(run_id, spec_id, [again, overwritten])
    await db_session.commit()

    rows = (
        await db_session.scalars(
            select(RunNodeRecord)
            .where(RunNodeRecord.run_id == run_id)
            .order_by(RunNodeRecord.instance_id)
        )
    ).all()
    assert len(rows) == 2, "不同 instance 各一行、同 instance 幂等成一行"
    assert [row.instance_id for row in rows] == ["code@1", "code@2"]
    assert rows[0].status == NodeStatus.FAILED.value, "同实例以最后一次写入为准"
    assert rows[0].error == "overwritten"
    assert rows[1].status == NodeStatus.COMPLETED.value
    assert rows[1].error is None
    assert rows[1].usage == {"tokens": 11}
    assert rows[1].result_artifact_id is None
    assert rows[1].spec_id == spec_id
    assert rows[1].policy_id == POLICY_ID

    states = await store.node_states(run_id)
    assert set(states) == {"code"}
    state = states["code"]
    assert state["status"] == NodeStatus.COMPLETED.value
    assert state["instance_id"] == "code@2"
    assert state["attempts"] == 2, "attempts 由 instance_id 编号推出并取最大"


# ---------------------------------------------------------------------------
# 4. persist_settlement 全链（成功 run）
# ---------------------------------------------------------------------------


async def test_persist_settlement_persists_spec_nodes_and_ledger(
    db_session, run_ids
) -> None:
    run_id, spec_id = run_ids["run_id"], run_ids["spec_id"]
    spec = make_linear_spec(spec_id)
    engine, calls = make_engine(spec, run_id)
    ledger = LedgerStore(db_session)
    run_store = RunStore(db_session)

    settlement = await engine.run(
        run_id=run_id,
        workspace_id=WORKSPACE_ID,
        snapshot_id=spec.snapshot_id,
        policy_id=POLICY_ID,
        inputs={"topic": "runstore"},
    )
    assert settlement.status == "completed"
    assert calls == {"retrieve": 1, "code": 1, "review": 1}

    summary = await persist_settlement(
        ledger,
        run_store,
        db_session,
        run_id=run_id,
        spec=spec,
        settlement=settlement,
        engine=engine,
    )
    await db_session.commit()

    assert summary["spec_id"] == spec_id
    assert summary["events_written"] == len(settlement.journal)
    assert await _count(db_session, RunSpecRecord, spec_id=spec_id) == 1
    assert await _count(db_session, RunNodeRecord, run_id=run_id) == 3

    node_rows = (
        await db_session.scalars(
            select(RunNodeRecord)
            .where(RunNodeRecord.run_id == run_id)
            .order_by(RunNodeRecord.node_id)
        )
    ).all()
    assert {row.node_id: row.status for row in node_rows} == {
        node_id: NodeStatus.COMPLETED.value
        for node_id, _ in LINEAR_NODES
    }

    window = await ledger.window(run_id)
    assert len(window) == len(settlement.journal)
    assert [event.seq for event in window] == list(
        range(1, len(settlement.journal) + 1)
    )
    assert [event.type for event in window] == [
        entry.type for entry in settlement.journal
    ]
    for event in window:
        rebuilt = LedgerEvent.model_validate(event.model_dump(mode="json"))
        assert rebuilt.stream_id == run_id
        assert rebuilt.stream_kind.value == "run"
        assert rebuilt.model_visible is False

    states = await run_store.node_states(run_id)
    assert {node_id: state["status"] for node_id, state in states.items()} == {
        node_id: NodeStatus.COMPLETED.value for node_id, _ in LINEAR_NODES
    }
    assert all(state["attempts"] == 1 for state in states.values())
    assert summary["node_states"] == states

    projection = await ledger.get_projection(run_id, TRAJECTORY_TARGET)
    assert projection is not None
    assert projection["last_seq"] == len(settlement.journal)
    assert projection["snapshot"]["run_id"] == run_id
    assert projection["snapshot"]["status"] == "completed"
    assert {
        node_id: node["status"]
        for node_id, node in projection["snapshot"]["nodes"].items()
    } == {node_id: "completed" for node_id, _ in LINEAR_NODES}


# ---------------------------------------------------------------------------
# 5. 失败 run：失败行 + error 非空
# ---------------------------------------------------------------------------


async def test_persist_settlement_records_failed_node(db_session, run_ids) -> None:
    run_id, spec_id = run_ids["run_id"], run_ids["spec_id"]
    spec = make_linear_spec(spec_id)
    engine, _ = make_engine(spec, run_id, failing_node="code")
    ledger = LedgerStore(db_session)
    run_store = RunStore(db_session)

    settlement = await engine.run(
        run_id=run_id,
        workspace_id=WORKSPACE_ID,
        snapshot_id=spec.snapshot_id,
        policy_id=POLICY_ID,
    )
    assert settlement.status == "failed"
    assert settlement.failure_kind == "node_failed"

    await persist_settlement(
        ledger,
        run_store,
        db_session,
        run_id=run_id,
        spec=spec,
        settlement=settlement,
        engine=engine,
    )
    await db_session.commit()

    node_rows = (
        await db_session.scalars(
            select(RunNodeRecord)
            .where(RunNodeRecord.run_id == run_id)
            .order_by(RunNodeRecord.node_id)
        )
    ).all()
    # code 失败后 review 依赖不满足 → engine 只给 blocked（journal），不产 NodeResult。
    assert {row.node_id for row in node_rows} == {"retrieve", "code"}
    by_node = {row.node_id: row for row in node_rows}
    assert by_node["retrieve"].status == NodeStatus.COMPLETED.value
    assert by_node["code"].status == NodeStatus.FAILED.value
    assert by_node["code"].error == "node code deliberately failed"
    assert by_node["code"].error != ""

    states = await run_store.node_states(run_id)
    assert states["code"]["status"] == NodeStatus.FAILED.value
    assert states["code"]["error"]

    window = await ledger.window(run_id)
    assert [event.type for event in window] == [
        entry.type for entry in settlement.journal
    ]
    assert window[-1].payload["status"] == "failed"


# ---------------------------------------------------------------------------
# 6. 跨会话持久化（硬门槛）
# ---------------------------------------------------------------------------


async def test_persisted_state_is_visible_across_sessions(db_session, run_ids) -> None:
    run_id, spec_id = run_ids["run_id"], run_ids["spec_id"]
    spec = make_linear_spec(spec_id)
    engine, _ = make_engine(spec, run_id)
    ledger = LedgerStore(db_session)
    run_store = RunStore(db_session)

    settlement = await engine.run(
        run_id=run_id,
        workspace_id=WORKSPACE_ID,
        snapshot_id=spec.snapshot_id,
        policy_id=POLICY_ID,
    )
    await persist_settlement(
        ledger,
        run_store,
        db_session,
        run_id=run_id,
        spec=spec,
        settlement=settlement,
        engine=engine,
    )
    await db_session.commit()  # 会话 A 结束（调用方侧 commit）。

    # 新开独立 session B：三张表都必须从库里读回（identity map 之外）。
    async with SessionLocal() as reader:
        spec_row = (
            await reader.scalars(
                select(RunSpecRecord).where(RunSpecRecord.spec_id == spec_id)
            )
        ).one()
        assert spec_row.run_id == run_id
        assert spec_row.frozen_spec == spec.model_dump(mode="json")

        node_rows = (
            await reader.scalars(
                select(RunNodeRecord)
                .where(RunNodeRecord.run_id == run_id)
                .order_by(RunNodeRecord.node_id)
            )
        ).all()
        assert len(node_rows) == 3
        assert all(row.status == NodeStatus.COMPLETED.value for row in node_rows)

        events = (
            await reader.scalars(
                select(LedgerEventRecord)
                .where(LedgerEventRecord.stream_id == run_id)
                .order_by(LedgerEventRecord.seq)
            )
        ).all()
        assert [row.seq for row in events] == list(
            range(1, len(settlement.journal) + 1)
        )
        assert events[-1].payload["status"] == "completed"

        store_b = RunStore(reader)
        restored_states = await store_b.node_states(run_id)
        assert {node_id: s["status"] for node_id, s in restored_states.items()} == {
            node_id: NodeStatus.COMPLETED.value for node_id, _ in LINEAR_NODES
        }
        restored_spec = await store_b.get_spec(spec_id)
        assert restored_spec is not None
        assert restored_spec["frozen_spec"] == spec.model_dump(mode="json")


# ---------------------------------------------------------------------------
# 7. 乱序防呆：run stream 已有事件时 fail-fast
# ---------------------------------------------------------------------------


async def test_record_run_ledger_rejects_prepopulated_stream(
    db_session, run_ids
) -> None:
    run_id, spec_id = run_ids["run_id"], run_ids["spec_id"]
    spec = make_linear_spec(spec_id)
    engine, _ = make_engine(spec, run_id)
    ledger = LedgerStore(db_session)
    run_store = RunStore(db_session)

    # 先手工向该 run stream 塞入一条外来事件（破坏「独立 stream」假设）。
    await ledger.append(make_foreign_event(run_id))
    await db_session.commit()

    settlement = await engine.run(
        run_id=run_id,
        workspace_id=WORKSPACE_ID,
        snapshot_id=spec.snapshot_id,
        policy_id=POLICY_ID,
    )
    with pytest.raises(LedgerSequenceError, match="already has"):
        await run_store.record_run_ledger(
            settlement,
            run_id=run_id,
            workspace_id=WORKSPACE_ID,
            store=ledger,
            engine=engine,
        )

    window = await ledger.window(run_id)
    assert [event.type for event in window] == ["run/foreign"], (
        "防呆必须在写任何 engine 事件前 fail-fast"
    )
