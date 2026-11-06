"""Harness v2 H4 生产接线 · run_recorder 真实 PG 用例。

覆盖 ``app/harness/run_recorder.py`` 的 ``record_finished_run``（以及 orchestrator
接线存在性）：

1. 成功记录 → ``run_specs`` 1 行 + ``run_nodes`` N 行 + RUN ledger 事件序列正确
   （``run/started`` → N×``node/completed`` → ``run/settled``）且全部可通过
   ``LedgerEvent.model_validate``；``trajectory`` 投影 status / last_seq 正确；
2. 未知 ``agent_mode`` → 返回 ``False``、不写任何行、不抛；
3. **失败静默**：monkeypatch 让内部 ``upsert_nodes`` 抛异常 → 返回 ``False``、不抛、
   已写内容随 SAVEPOINT 回滚、session 仍可用；
4. 幂等：同 run 再调 → 不重复写事件 / 不多行，仍返回 ``True``；
5. **跨会话可见**：写入会话 commit 后，新会话能读回三张表；
6. orchestrator 接线存在性静态检查（防误删）。

每个用例使用唯一 ``run-<uuid4>``（``spec_id`` 由 recorder 推导为 ``spec-<run_id>``），
结束时删除本 run 的 ``run_specs`` / ``run_nodes`` / ``ledger_events`` /
``projection_snapshots`` 行并 commit，不污染开发库。依赖 ``db_session`` 夹具
（真实 Postgres）；DB 不可用时由 ``database_ready`` 触发 skip。
"""

from __future__ import annotations

import inspect
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select, text

from app.agents import orchestrator
from app.core import metrics
from app.core.db import SessionLocal
from app.harness.contracts import LedgerEvent, NodeStatus
from app.harness.ledger_store import LedgerStore
from app.harness.projections import TRAJECTORY_TARGET
from app.harness.run_recorder import (
    FAILURE_METRIC,
    record_agent_run_safely,
    record_finished_run,
)
from app.harness.run_store import RunStore
from app.models.agent import AgentRun
from app.models.enums import RunStatus
from app.models.ledger import LedgerEventRecord, ProjectionSnapshotRecord
from app.models.runs import RunNodeRecord, RunSpecRecord

pytestmark = pytest.mark.asyncio(loop_scope="session")

WORKSPACE_ID = str(uuid.uuid4())
SESSION_ID = str(uuid.uuid4())
POLICY_ID = "policy-chat"

#: 三个节点摘要：状态缺省 → 由 run 终态推导。
NODE_SUMMARIES: list[dict] = [
    {"node_id": "planner", "instance_id": "planner@1", "output": {}, "usage": {}},
    {"node_id": "coder", "instance_id": "coder@1", "output": {}, "usage": {"tokens": 7}},
    {"node_id": "reviewer", "instance_id": "reviewer@1", "output": {}, "usage": {}},
]


async def _count(db_session, model, **filters) -> int:
    return int(
        await db_session.scalar(
            select(func.count()).select_from(model).filter_by(**filters)
        )
        or 0
    )


@pytest_asyncio.fixture(loop_scope="session")
async def run_ids(db_session):
    """每个用例唯一的 run_id；结束时删除该 run 的全部相关行。"""
    token = uuid.uuid4().hex
    keys = {
        "run_id": f"run-{token}",
        "spec_id": f"spec-run-{token}",
    }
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


async def _record(db_session, run_id, *, agent_mode="multi", status="completed"):
    return await record_finished_run(
        db_session,
        run_id=run_id,
        workspace_id=WORKSPACE_ID,
        session_id=SESSION_ID,
        agent_mode=agent_mode,
        goal="run recorder 生产接线验证",
        node_summaries=list(NODE_SUMMARIES),
        status=status,
        failure_kind=None,
        policy_id=POLICY_ID,
    )


# ---------------------------------------------------------------------------
# 1. 成功记录：spec / nodes / events / projection
# ---------------------------------------------------------------------------


async def test_record_finished_run_persists_spec_nodes_and_ledger(
    db_session, run_ids
) -> None:
    run_id, spec_id = run_ids["run_id"], run_ids["spec_id"]

    assert await _record(db_session, run_id) is True
    await db_session.commit()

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
        "coder": NodeStatus.COMPLETED.value,
        "planner": NodeStatus.COMPLETED.value,
        "reviewer": NodeStatus.COMPLETED.value,
    }
    assert all(row.spec_id == spec_id for row in node_rows)

    ledger = LedgerStore(db_session)
    window = await ledger.window(run_id)
    expected_types = [
        "run/started",
        "node/completed",
        "node/completed",
        "node/completed",
        "run/settled",
    ]
    assert [event.seq for event in window] == [1, 2, 3, 4, 5]
    assert [event.type for event in window] == expected_types
    for event in window:
        rebuilt = LedgerEvent.model_validate(event.model_dump(mode="json"))
        assert rebuilt.stream_id == run_id
        assert rebuilt.stream_kind.value == "run"
        assert rebuilt.model_visible is False
    assert {event.payload.get("node_id") for event in window[1:-1]} == {
        "planner",
        "coder",
        "reviewer",
    }
    assert window[-1].payload["status"] == "completed"

    projection = await ledger.get_projection(run_id, TRAJECTORY_TARGET)
    assert projection is not None
    assert projection["last_seq"] == 5
    assert projection["snapshot"]["run_id"] == run_id
    assert projection["snapshot"]["status"] == "completed"
    assert {
        node_id: node["status"]
        for node_id, node in projection["snapshot"]["nodes"].items()
    } == {node_id: "completed" for node_id in ("planner", "coder", "reviewer")}


# ---------------------------------------------------------------------------
# 2. 未知 agent_mode：False、无行、不抛
# ---------------------------------------------------------------------------


async def test_unknown_agent_mode_returns_false_without_rows(
    db_session, run_ids
) -> None:
    run_id, spec_id = run_ids["run_id"], run_ids["spec_id"]

    # 不包 pytest.raises：未知 mode 必须静默返回 False。
    ok = await _record(db_session, run_id, agent_mode="banana")
    await db_session.commit()

    assert ok is False
    assert await _count(db_session, RunSpecRecord, spec_id=spec_id) == 0
    assert await _count(db_session, RunNodeRecord, run_id=run_id) == 0
    assert await LedgerStore(db_session).latest_seq(run_id) == 0


# ---------------------------------------------------------------------------
# 3. 失败静默：内部抛异常 → False、不抛、session 可用
# ---------------------------------------------------------------------------


async def test_failure_is_swallowed_and_session_stays_usable(
    db_session, run_ids, monkeypatch
) -> None:
    run_id, spec_id = run_ids["run_id"], run_ids["spec_id"]

    async def boom(*args, **kwargs):
        raise RuntimeError("run_store exploded")

    monkeypatch.setattr(RunStore, "upsert_nodes", boom)
    before = metrics.snapshot().get(FAILURE_METRIC, {}).get("count", 0)

    # 不包 pytest.raises：内部异常必须被吞掉。
    ok = await _record(db_session, run_id)

    assert ok is False
    after = metrics.snapshot().get(FAILURE_METRIC, {}).get("count", 0)
    assert after == before + 1

    # SAVEPOINT 已回滚：不留 freeze 半截行，也不留事件。
    assert await _count(db_session, RunSpecRecord, spec_id=spec_id) == 0
    assert await LedgerStore(db_session).latest_seq(run_id) == 0
    # session 仍可正常查询 / 提交（不抛 PendingRollbackError）。
    assert (await db_session.execute(text("SELECT 1"))).scalar() == 1
    await db_session.commit()


# ---------------------------------------------------------------------------
# 4. 幂等：同 run 再调不重复写
# ---------------------------------------------------------------------------


async def test_record_finished_run_is_idempotent(db_session, run_ids) -> None:
    run_id, spec_id = run_ids["run_id"], run_ids["spec_id"]

    assert await _record(db_session, run_id) is True
    await db_session.commit()
    assert await _record(db_session, run_id) is True
    await db_session.commit()

    assert await _count(db_session, RunSpecRecord, spec_id=spec_id) == 1
    assert await _count(db_session, RunNodeRecord, run_id=run_id) == 3
    window = await LedgerStore(db_session).window(run_id)
    assert len(window) == 5
    assert [event.seq for event in window] == [1, 2, 3, 4, 5]


# ---------------------------------------------------------------------------
# 5. 跨会话可见
# ---------------------------------------------------------------------------


async def test_recorded_rows_visible_across_sessions(db_session, run_ids) -> None:
    run_id, spec_id = run_ids["run_id"], run_ids["spec_id"]

    async with SessionLocal() as writer:
        assert await _record(writer, run_id) is True
        # 本函数不 commit；写入侧显式提交，模拟生产 side-channel 提交。
        await writer.commit()

    async with SessionLocal() as reader:
        spec_row = (
            await reader.scalars(
                select(RunSpecRecord).where(RunSpecRecord.spec_id == spec_id)
            )
        ).one()
        assert spec_row.run_id == run_id

        node_rows = (
            await reader.scalars(
                select(RunNodeRecord).where(RunNodeRecord.run_id == run_id)
            )
        ).all()
        assert len(node_rows) == 3

        events = (
            await reader.scalars(
                select(LedgerEventRecord)
                .where(LedgerEventRecord.stream_id == run_id)
                .order_by(LedgerEventRecord.seq)
            )
        ).all()
        assert [row.type for row in events] == [
            "run/started",
            "node/completed",
            "node/completed",
            "node/completed",
            "run/settled",
        ]
        projection = await LedgerStore(reader).get_projection(
            run_id, TRAJECTORY_TARGET
        )
        assert projection is not None
        assert projection["last_seq"] == 5


# ---------------------------------------------------------------------------
# 6. orchestrator 便捷入口：从真实 AgentRun 写入（独立 session）
# ---------------------------------------------------------------------------


async def test_record_agent_run_safely_writes_from_real_agent_run(
    db_session, workspace
) -> None:
    run = AgentRun(
        workspace_id=workspace.id,
        agent_mode="direct",
        status=RunStatus.COMPLETED.value,
        goal="从真实 AgentRun 记录 harness",
        plan=[{"agent": "planner"}, {"agent": "coder"}],
        result={},
    )
    db_session.add(run)
    await db_session.commit()
    await db_session.refresh(run)
    run_id = str(run.id)
    spec_id = f"spec-{run_id}"

    try:
        assert await record_agent_run_safely(run.id) is True

        assert await _count(db_session, RunSpecRecord, spec_id=spec_id) == 1
        assert await _count(db_session, RunNodeRecord, run_id=run_id) == 2
        events = (
            await db_session.scalars(
                select(LedgerEventRecord)
                .where(LedgerEventRecord.stream_id == run_id)
                .order_by(LedgerEventRecord.seq)
            )
        ).all()
        assert [row.type for row in events] == [
            "run/started",
            "node/completed",
            "node/completed",
            "run/settled",
        ]
        # 非 UUID 形状的 run id（Fake run）直接跳过，不误查真库。
        assert await record_agent_run_safely("run-id") is False
    finally:
        await db_session.execute(
            delete(LedgerEventRecord).where(LedgerEventRecord.stream_id == run_id)
        )
        await db_session.execute(
            delete(ProjectionSnapshotRecord).where(
                ProjectionSnapshotRecord.stream_id == run_id
            )
        )
        await db_session.execute(
            delete(RunNodeRecord).where(RunNodeRecord.run_id == run_id)
        )
        await db_session.execute(
            delete(RunSpecRecord).where(RunSpecRecord.spec_id == spec_id)
        )
        await db_session.execute(
            delete(RunSpecRecord).where(RunSpecRecord.run_id == run_id)
        )
        await db_session.execute(delete(AgentRun).where(AgentRun.id == run.id))
        await db_session.commit()


# ---------------------------------------------------------------------------
# 7. orchestrator 接线存在性（静态）
# ---------------------------------------------------------------------------


async def test_orchestrator_still_calls_run_recorder() -> None:
    source = inspect.getsource(orchestrator._remember_episode)
    assert "record_agent_run_safely" in source
