"""Harness v2 H5 第一刀 · Trajectory / SessionList 投影与查询端点测试。

分两部分：

1. **纯函数组**（无 DB）：用 ``RunEngineCore`` + ``to_ledger_events`` 真实产出
   ``run/*`` 事件流，验证 ``trajectory_fold`` 对 completed / failed / cancelled /
   superseded / needs_human 各终态的重放结果；``session_list_fold`` 对 chat 与
   run 混合流的计数；**乱序重放一致性**（按 seq / 逆序 / 固定种子乱序三种重放
   得到同一快照）；``register_default_projections`` 的幂等与不覆盖语义。
2. **API 组**（真实 Postgres + ``httpx.ASGITransport``，参照 sse_compat 刀）：
   ``GET /api/harness/streams/{sid}/projection/{target}`` 的落库读取 / 现场计算 /
   未知 target 404 / 未知流空快照，以及 ``/trajectory`` 别名。

每个 DB 用例使用唯一 stream_id，``finally`` 删除该 stream 的
``ledger_events`` / ``projection_snapshots`` 行并 commit，不污染开发库。
"""

from __future__ import annotations

import random
import uuid
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select

from app.harness.contracts import (
    LedgerEvent,
    NodeResult,
    NodeStatus,
    RunSpec,
    StreamKind,
)
from app.harness.graph_compiler import compile_spec
from app.harness.ledger import ProjectionRegistry, chat_snapshot_fold
from app.harness.ledger_store import LedgerStore
from app.harness.projections import (
    register_default_projections,
    session_list_fold,
    trajectory_fold,
)
from app.harness.run_engine import RunEngineCore
from app.main import app
from app.models.ledger import LedgerEventRecord, ProjectionSnapshotRecord

NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
STREAM_PREFIX = "h5-proj"
WORKSPACE = "workspace-h5"

KNOWN_SCHEMAS = {"Goal", "Result", "ApprovalDecision", "AppliedChanges"}
KNOWN_TOOLS = {"read_file", "apply_patch"}


# ----------------------------------------------------------------- run 构图助手


def node_payload(
    node_id: str,
    role: str = "retriever",
    depends_on: list[str] | None = None,
    *,
    human_gate: bool = False,
) -> dict[str, Any]:
    return {
        "node_id": node_id,
        "role": role,
        "depends_on": list(depends_on or []),
        "input_schema": "Goal",
        "output_schema": "Result",
        "allowed_tools": [],
        "evidence_policy": "optional",
        "execution_policy": "policy-read-only",
        "budget": {},
        "retry": {},
        "join": "all",
        "human_gate": human_gate,
    }


def compile_graph(nodes: list[dict[str, Any]], *, spec_id: str = "spec-h5") -> Any:
    spec = RunSpec.model_validate(
        {
            "spec_id": spec_id,
            "workspace_id": WORKSPACE,
            "session_id": "session-h5",
            "snapshot_id": "snapshot-h5",
            "goal": "修复登录缺陷",
            "preset": "fixed",
            "nodes": nodes,
            "edges": [
                {"from": dep, "to": node["node_id"]}
                for node in nodes
                for dep in node["depends_on"]
            ],
            "global_budget": {"max_tokens": 40000, "max_nodes": 32, "max_depth": 6},
            "permission_mode": "guarded",
            "approval_gates": [
                node["node_id"] for node in nodes if node.get("human_gate")
            ],
            "knowledge_policy": {"freshness": "strict"},
        }
    )
    return compile_spec(
        spec, known_schemas=KNOWN_SCHEMAS, known_tools=KNOWN_TOOLS
    )


def completed_result(node_id: str, *, run_id: str) -> NodeResult:
    return NodeResult(
        node_id=node_id,
        instance_id=f"{node_id}@1",
        run_id=run_id,
        status=NodeStatus.COMPLETED,
        output={"node": node_id},
        usage={"tokens": 1},
        started_at=NOW,
        finished_at=NOW,
        policy_id="policy-read-only",
    )


def failed_result(node_id: str, *, run_id: str) -> NodeResult:
    return NodeResult(
        node_id=node_id,
        instance_id=f"{node_id}@1",
        run_id=run_id,
        status=NodeStatus.FAILED,
        output={},
        usage={},
        started_at=NOW,
        finished_at=NOW,
        policy_id="policy-read-only",
        error={"kind": "test_failed", "message": "boom"},
    )


def needs_human_result(node_id: str, *, run_id: str) -> NodeResult:
    return NodeResult(
        node_id=node_id,
        instance_id=f"{node_id}@1",
        run_id=run_id,
        status=NodeStatus.NEEDS_HUMAN,
        output={"question": "allow?"},
        usage={},
        started_at=NOW,
        finished_at=NOW,
        policy_id="policy-read-only",
        error={"kind": "escalation", "message": "needs human answer"},
    )


def completed_runner(run_id: str) -> Any:
    async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        return completed_result(node.node_id, run_id=run_id)

    return runner


async def drive(engine: RunEngineCore, run_id: str) -> Any:
    return await engine.run(
        run_id=run_id,
        workspace_id=WORKSPACE,
        snapshot_id="snapshot-h5",
        policy_id="policy-read-only",
    )


def replay_all(events: list[LedgerEvent], fold: Any) -> dict[str, Any]:
    """按给定顺序重放整批事件（fold 与 registry.replay 同签名约定）。"""
    state: dict[str, Any] = {}
    for event in events:
        state = fold(state, event)
    return state


def assert_order_independent(
    events: list[LedgerEvent], fold: Any, expected: dict[str, Any]
) -> None:
    """按 seq / 逆序 / 固定种子乱序三种重放都必须得到 expected（确定性证明）。"""
    assert replay_all(sorted(events, key=lambda item: item.seq), fold) == expected

    reversed_state = replay_all(
        sorted(events, key=lambda item: item.seq, reverse=True), fold
    )
    assert reversed_state == expected, "逆序重放结果不一致"

    shuffled = list(events)
    random.Random(20261105).shuffle(shuffled)
    assert replay_all(shuffled, fold) == expected, "乱序重放结果不一致"


# ============================================================ 纯函数：trajectory


@pytest.mark.asyncio
async def test_trajectory_fold_completed_run() -> None:
    engine = RunEngineCore(
        compile_graph([node_payload("a"), node_payload("b", "coder", ["a"])]),
        node_runner=completed_runner("run-ok"),
    )
    settlement = await drive(engine, "run-ok")
    events = engine.to_ledger_events(settlement, workspace_id=WORKSPACE)

    final = replay_all(events, trajectory_fold)

    assert final["run_id"] == "run-ok"
    assert final["status"] == "completed"
    assert set(final["nodes"]) == {"a", "b"}
    assert all(node["status"] == "completed" for node in final["nodes"].values())
    assert all(node["attempts"] == 1 for node in final["nodes"].values())
    assert final["settlement"]["status"] == "completed"
    assert final["settlement"]["failure_kind"] is None
    assert final["last_seq"] == events[-1].seq
    assert_order_independent(events, trajectory_fold, final)


@pytest.mark.asyncio
async def test_trajectory_fold_failed_run_records_node_error() -> None:
    async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        if node.node_id == "b":
            return failed_result(node.node_id, run_id="run-fail")
        return completed_result(node.node_id, run_id="run-fail")

    engine = RunEngineCore(
        compile_graph(
            [node_payload("a"), node_payload("b", "coder", ["a"])]
        ),
        node_runner=runner,
    )
    settlement = await drive(engine, "run-fail")
    events = engine.to_ledger_events(settlement, workspace_id=WORKSPACE)

    final = replay_all(events, trajectory_fold)

    assert final["status"] == "failed"
    assert final["nodes"]["a"]["status"] == "completed"
    assert final["nodes"]["b"]["status"] == "failed"
    assert final["nodes"]["b"]["error"] == "boom"
    assert final["settlement"]["failure_kind"] == "node_failed"
    assert_order_independent(events, trajectory_fold, final)


@pytest.mark.asyncio
async def test_trajectory_fold_cancelled_run() -> None:
    """run 前请求取消：零执行，所有 pending 节点补记 node/cancelled。"""
    graph = compile_graph(
        [
            node_payload("a"),
            node_payload("b", "coder", ["a"]),
            node_payload("c", "reviewer", ["b"]),
        ]
    )
    calls: dict[str, int] = {}

    async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls[node.node_id] = calls.get(node.node_id, 0) + 1
        return completed_result(node.node_id, run_id="run-cancel")

    engine = RunEngineCore(graph, node_runner=runner)
    engine.cancel("user_cancelled")
    settlement = await drive(engine, "run-cancel")
    assert settlement.status == "cancelled"
    assert calls == {}

    events = engine.to_ledger_events(settlement, workspace_id=WORKSPACE)
    final = replay_all(events, trajectory_fold)

    assert final["status"] == "cancelled"
    assert final["settlement"]["status"] == "cancelled"
    assert final["settlement"]["cancel_reason"] == "user_cancelled"
    assert set(final["nodes"]) == {"a", "b", "c"}
    assert all(
        node["status"] == "cancelled" for node in final["nodes"].values()
    )
    assert_order_independent(events, trajectory_fold, final)


@pytest.mark.asyncio
async def test_trajectory_fold_superseded_run() -> None:
    """interrupt 停机后 supersede：pending 节点 node/superseded + run/superseded。"""
    graph = compile_graph(
        [
            node_payload("a"),
            node_payload("b", "coder", ["a"]),
            node_payload("c", "reviewer", ["b"]),
        ]
    )
    calls: dict[str, int] = {}

    async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls[node.node_id] = calls.get(node.node_id, 0) + 1
        if node.node_id == "b":
            engine.interrupt("simulated-crash")
        return completed_result(node.node_id, run_id="run-supersede")

    engine = RunEngineCore(graph, node_runner=runner)
    first = await drive(engine, "run-supersede")
    assert first.status == "failed"
    settlement = await engine.supersede("replaced by new plan")
    assert settlement.status == "superseded"

    events = engine.to_ledger_events(settlement, workspace_id=WORKSPACE)
    final = replay_all(events, trajectory_fold)

    assert final["status"] == "superseded"
    types = {event.type for event in events}
    assert "run/superseded" in types
    superseded_nodes = [
        node_id
        for node_id, node in final["nodes"].items()
        if node["status"] == "superseded"
    ]
    assert superseded_nodes == ["c"]
    assert_order_independent(events, trajectory_fold, final)


@pytest.mark.asyncio
async def test_trajectory_fold_amended_run_marks_removed_nodes_superseded() -> None:
    """amend：已完成节点保留 completed，被删的未完成节点 node/superseded。"""
    calls: dict[str, int] = {}

    async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls[node.node_id] = calls.get(node.node_id, 0) + 1
        if node.node_id == "a":
            engine.interrupt("simulated-crash")
        return completed_result(node.node_id, run_id="run-amend")

    graph = compile_graph(
        [node_payload("a"), node_payload("b", "coder", ["a"])],
        spec_id="spec-h5-amend-old",
    )
    engine = RunEngineCore(graph, node_runner=runner)
    interrupted = await drive(engine, "run-amend")
    assert interrupted.status == "failed"
    assert calls == {"a": 1}

    new_graph = compile_graph(
        [node_payload("a"), node_payload("c", "reviewer", ["a"])],
        spec_id="spec-h5-amend-new",
    )
    settlement = await engine.amend(new_graph)
    assert settlement.status == "completed"

    events = engine.to_ledger_events(settlement, workspace_id=WORKSPACE)
    final = replay_all(events, trajectory_fold)

    types = {event.type for event in events}
    assert "run/amended" in types
    # b 被新图删除且非完成 → node/superseded；a 已完成 → 保留 completed。
    assert final["nodes"]["b"]["status"] == "superseded"
    assert final["nodes"]["a"]["status"] == "completed"
    assert final["nodes"]["c"]["status"] == "completed"
    assert final["status"] == "completed"
    assert_order_independent(events, trajectory_fold, final)


@pytest.mark.asyncio
async def test_trajectory_fold_needs_human_run() -> None:
    """human_gate 无决定：approval/asked + needs_human 终态；下游保持 pending。"""
    gate_nodes = [node_payload("gate", "human_gate", human_gate=True)]
    applier = node_payload("apply", "applier", ["gate"])
    applier["input_schema"] = "ApprovalDecision"
    applier["output_schema"] = "AppliedChanges"
    applier["allowed_tools"] = ["apply_patch"]
    applier["evidence_policy"] = "none"
    gate_nodes.append(applier)

    engine = RunEngineCore(
        compile_graph(gate_nodes, spec_id="spec-h5-gate"),
        node_runner=completed_runner("run-gate"),
    )
    settlement = await drive(engine, "run-gate")
    assert settlement.status == "needs_human"

    events = engine.to_ledger_events(settlement, workspace_id=WORKSPACE)
    final = replay_all(events, trajectory_fold)

    assert final["status"] == "needs_human"
    assert final["nodes"]["gate"]["status"] == "needs_human"
    # 下游零执行：apply 从未被调度，没有任何事件，因此不出现在 nodes 里。
    assert "apply" not in final["nodes"]
    assert "approval/asked" in {event.type for event in events}
    assert_order_independent(events, trajectory_fold, final)


def test_trajectory_fold_ignores_unknown_and_non_run_events() -> None:
    """未知类型与 session 消息只推进 last_seq，不进 nodes / 不改 status。"""

    def make(seq: int, event_type: str, kind: StreamKind) -> LedgerEvent:
        return LedgerEvent.model_validate(
            {
                "event_id": f"run-x-evt-{seq}",
                "stream_id": "run-x",
                "stream_kind": kind,
                "seq": seq,
                "type": event_type,
                "actor": "system",
                "workspace_id": WORKSPACE,
                "model_visible": False,
                "payload": {"node_id": "ghost"},
                "created_at": NOW,
            }
        )

    events = [
        make(1, "run/started", StreamKind.RUN),
        make(2, "user/message", StreamKind.SESSION),
        make(3, "totally/unknown", StreamKind.RUN),
        make(4, "knowledge/pack-attached", StreamKind.RUN),
    ]
    final = replay_all(events, trajectory_fold)

    assert final["status"] == "running"
    assert final["run_id"] == "run-x"
    assert final["nodes"] == {}
    assert final["settlement"] is None
    assert final["last_seq"] == 4
    assert_order_independent(events, trajectory_fold, final)


# ============================================================ 纯函数：session-list


def _session_event(
    stream_id: str,
    seq: int,
    event_type: str,
    *,
    payload: dict[str, Any] | None = None,
) -> LedgerEvent:
    return LedgerEvent.model_validate(
        {
            "event_id": f"{stream_id}-evt-{seq}",
            "stream_id": stream_id,
            "stream_kind": "session",
            "seq": seq,
            "type": event_type,
            "actor": "user" if event_type == "user/message" else "agent",
            "workspace_id": WORKSPACE,
            "model_visible": True,
            "payload": payload if payload is not None else {"text": f"m{seq}"},
            "created_at": NOW,
        }
    )


def _run_event(
    stream_id: str, seq: int, event_type: str, payload: dict[str, Any]
) -> LedgerEvent:
    return LedgerEvent.model_validate(
        {
            "event_id": f"{stream_id}-evt-{seq}",
            "stream_id": stream_id,
            "stream_kind": "run",
            "seq": seq,
            "type": event_type,
            "actor": "system",
            "workspace_id": WORKSPACE,
            "model_visible": False,
            "payload": payload,
            "created_at": NOW,
        }
    )


def test_session_list_fold_counts_messages_and_tracks_run_status() -> None:
    events = [
        _session_event("sess-1", 1, "user/message"),
        _session_event("sess-1", 2, "assistant/message"),
        _run_event("run-1", 1, "run/started", {"run_id": "run-1"}),
        _session_event("sess-1", 3, "tool/call", payload={"tool": "read_file"}),
        _run_event("run-1", 2, "run/settled", {"status": "failed"}),
        _session_event("sess-1", 4, "user/message"),
    ]

    final = replay_all(events, session_list_fold)

    assert final["last_seq"] == 4
    sess = final["sessions"]["sess-1"]
    assert sess["message_count"] == 3
    assert sess["last_seq"] == 4
    assert sess["last_activity_type"] == "user/message"
    assert sess["last_activity_at"] == NOW.isoformat()
    assert "run_status" not in sess

    run = final["sessions"]["run-1"]
    assert run["run_status"] == "failed"
    assert run["message_count"] == 0
    assert run["last_activity_type"] == "run/settled"
    assert_order_independent(events, session_list_fold, final)


def test_session_list_fold_shuffled_mixed_streams_is_deterministic() -> None:
    events = [
        _session_event("sess-2", 1, "user/message"),
        _session_event("sess-2", 2, "assistant/message"),
        _session_event("sess-2", 3, "message"),
        _run_event("run-2", 1, "run/started", {"run_id": "run-2"}),
        _run_event("run-2", 2, "node/started", {"node_id": "a", "attempt": 1}),
        _run_event("run-2", 3, "run/settled", {"status": "completed"}),
    ]
    expected = replay_all(events, session_list_fold)

    assert expected["sessions"]["sess-2"]["message_count"] == 3
    assert expected["sessions"]["run-2"]["run_status"] == "completed"
    assert_order_independent(events, session_list_fold, expected)


# ============================================================ 纯函数：注册辅助


def test_register_default_projections_is_idempotent_and_non_overriding() -> None:
    registry = ProjectionRegistry()

    def custom_chat(state: dict[str, Any], event: LedgerEvent) -> dict[str, Any]:
        return state

    registry.register("chat", custom_chat)

    first = register_default_projections(registry)
    assert first is registry
    # chat 已注册 → 不覆盖（replay 走的是自定义 fold，行为等价这里验证注册表内部状态）。
    assert registry._folds["chat"] is custom_chat  # noqa: SLF001 - 白名单测试用途
    assert registry._folds["trajectory"] is trajectory_fold
    assert registry._folds["session-list"] is session_list_fold

    # 再次调用：幂等，不抛 ValueError。
    second = register_default_projections(registry)
    assert second is registry
    assert registry._folds["chat"] is custom_chat

    # 从零注册：三个默认名齐全。
    fresh = register_default_projections(ProjectionRegistry())
    assert fresh._folds["chat"] is chat_snapshot_fold
    assert fresh._folds["trajectory"] is trajectory_fold
    assert fresh._folds["session-list"] is session_list_fold


# ==================================================================== API 组


@pytest_asyncio.fixture(loop_scope="session")
async def stream_id(db_session):
    """每个用例唯一的 stream_id，结束时清掉该 stream 的事件与投影行。"""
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
async def api_client():
    """指向真实 ``app`` 的 ASGI 客户端（同 session-loop，与 DB 夹具对齐）。"""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as client:
        yield client


async def write_chat_turn(db_session, stream_id: str) -> LedgerStore:
    store = LedgerStore(db_session)
    await store.append(
        _session_event(stream_id, 1, "user/message", payload={"text": "定位登录逻辑"})
    )
    await store.append(
        _session_event(
            stream_id, 2, "assistant/message", payload={"text": "在 auth.py:12"}
        )
    )
    await db_session.commit()
    return store


async def write_run_trajectory(db_session, run_stream: str) -> None:
    """向 run stream 写一段完整 run 轨迹事件（engine 真实产出）。"""
    store = LedgerStore(db_session)
    engine = RunEngineCore(
        compile_graph([node_payload("a")], spec_id="spec-h5-api"),
        node_runner=completed_runner(run_stream),
    )
    settlement = await drive(engine, run_stream)
    for event in engine.to_ledger_events(settlement, workspace_id=WORKSPACE):
        await store.append(event)
    await db_session.commit()


async def count_projection_rows(db_session, stream_id: str, target: str) -> int:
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


@pytest.mark.asyncio(loop_scope="session")
async def test_projection_chat_from_stored_snapshot(
    db_session, stream_id, api_client
) -> None:
    """chat 投影行存在 → 直接返回落库快照（messages 数量正确）。"""
    store = await write_chat_turn(db_session, stream_id)
    window = await store.window(stream_id)
    snapshot = replay_all(window, chat_snapshot_fold)
    await store.put_projection(
        stream_id, "chat", last_seq=window[-1].seq, snapshot=snapshot
    )
    await db_session.commit()

    response = await api_client.get(
        f"/api/harness/streams/{stream_id}/projection/chat"
    )
    assert response.status_code == 200
    body = response.json()
    assert body["stream_id"] == stream_id
    assert body["target"] == "chat"
    assert body["last_seq"] == window[-1].seq
    assert body["schema_version"] == 1
    assert len(body["state"]["messages"]) == 2


@pytest.mark.asyncio(loop_scope="session")
async def test_projection_trajectory_computed_on_the_fly(
    db_session, stream_id, api_client
) -> None:
    """trajectory 投影行未落 → 现场重放返回，不落库；别名端点共享实现。"""
    await write_chat_turn(db_session, stream_id)
    run_stream = f"{stream_id}-run"
    await write_run_trajectory(db_session, run_stream)

    response = await api_client.get(
        f"/api/harness/streams/{run_stream}/projection/trajectory"
    )
    assert response.status_code == 200
    body = response.json()
    assert body["stream_id"] == run_stream
    assert body["target"] == "trajectory"
    assert body["state"]["run_id"] == run_stream
    assert body["state"]["status"] == "completed"
    assert body["state"]["nodes"]["a"]["status"] == "completed"

    # 别名端点返回同一份 state（两路由共享 read_projection 实现）。
    alias = await api_client.get(f"/api/harness/streams/{run_stream}/trajectory")
    assert alias.status_code == 200
    assert alias.json()["state"] == body["state"]
    assert alias.json()["last_seq"] == body["last_seq"]

    # session-list：chat 流 message_count 正确、run 流 run_status 正确。
    chat_list = await api_client.get(
        f"/api/harness/streams/{stream_id}/projection/session-list"
    )
    assert chat_list.status_code == 200
    chat_sessions = chat_list.json()["state"]["sessions"]
    assert chat_sessions[stream_id]["message_count"] == 2

    run_list = await api_client.get(
        f"/api/harness/streams/{run_stream}/projection/session-list"
    )
    assert run_list.status_code == 200
    assert (
        run_list.json()["state"]["sessions"][run_stream]["run_status"] == "completed"
    )

    # 现场计算不落库：该 stream 的 trajectory / session-list 投影行数均为 0。
    assert await count_projection_rows(db_session, run_stream, "trajectory") == 0
    assert await count_projection_rows(db_session, run_stream, "session-list") == 0


@pytest.mark.asyncio(loop_scope="session")
async def test_projection_unknown_target_returns_404(api_client) -> None:
    missing = f"{STREAM_PREFIX}-missing-{uuid.uuid4().hex}"
    response = await api_client.get(
        f"/api/harness/streams/{missing}/projection/no-such-target"
    )
    assert response.status_code == 404


@pytest.mark.asyncio(loop_scope="session")
async def test_projection_missing_stream_returns_empty_state(api_client) -> None:
    """stream 不存在 → 200 + 空 state（对齐 follow/page 的「合法空帧」约定）。"""
    missing = f"{STREAM_PREFIX}-missing-{uuid.uuid4().hex}"
    response = await api_client.get(
        f"/api/harness/streams/{missing}/projection/trajectory"
    )
    assert response.status_code == 200
    body = response.json()
    assert body["stream_id"] == missing
    assert body["target"] == "trajectory"
    assert body["last_seq"] == 0
    assert body["state"] == {}

    alias = await api_client.get(f"/api/harness/streams/{missing}/trajectory")
    assert alias.status_code == 200
    assert alias.json()["state"] == {}
