"""Harness v2 H4 第二刀 · 治理能力纯内存测试（无 DB / 无网络 / 无 skip）。

覆盖：

1. human_gate 无决定 → 零执行、``needs_human`` / ``approval_unavailable``；
2. human_gate + allowed-once → gate 执行 1 次、Run completed；
3. human_gate + rejected → 零执行、Run failed / ``approval_rejected``；
4. ``approve_and_resume`` 只跑 pending，已完成节点计数不变（I11）；
5. escalation（runner 返回 ``NEEDS_HUMAN``）→ 下游零执行、批准后继续、拒绝则 failed；
6. ``amend`` → 已完成节点不重跑、新节点执行、被删节点 SUPERSEDED、journal ``run/amended``；
7. ``supersede`` → 未执行节点零调用、结算 ``superseded``；
8. ``ConcurrencyGovernor`` → 并发上限、预算超限 → ``budget_exceeded`` 且下游 blocked；
9. 治理 journal 可逐条翻译为 H0 ``LedgerEvent``。
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from typing import Any

import pytest

from app.harness.contracts import (
    Actor,
    ApprovalDecision,
    ApprovalOutcome,
    LedgerEvent,
    NodeResult,
    NodeStatus,
    RunSpec,
)
from app.harness.graph_compiler import CompiledGraph, compile_spec
from app.harness.run_engine import (
    BudgetExceededError,
    ConcurrencyGovernor,
    RunEngineCore,
)

NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
KNOWN_SCHEMAS = {
    "Goal",
    "EvidencePackRef",
    "PatchDraft",
    "TestReport",
    "ReviewVerdict",
    "ApprovalDecision",
    "AppliedChanges",
    "Result",
}
KNOWN_TOOLS = {
    "kb.query",
    "read_file",
    "write_patch",
    "run_tests",
    "apply_patch",
}


def node_payload(
    node_id: str,
    role: str = "retriever",
    depends_on: list[str] | None = None,
    *,
    input_schema: str = "Goal",
    output_schema: str = "Result",
    allowed_tools: list[str] | None = None,
    evidence_policy: str = "optional",
    budget: dict[str, int] | None = None,
    join: str = "all",
    human_gate: bool = False,
    can_escalate: bool = False,
) -> dict[str, Any]:
    return {
        "node_id": node_id,
        "role": role,
        "depends_on": list(depends_on or []),
        "input_schema": input_schema,
        "output_schema": output_schema,
        "allowed_tools": list(allowed_tools or []),
        "evidence_policy": evidence_policy,
        "execution_policy": "policy-read-only",
        "budget": dict(budget or {}),
        "retry": {},
        "join": join,
        "human_gate": human_gate,
        "can_escalate": can_escalate,
    }


def edges_for(nodes: list[dict[str, Any]]) -> list[dict[str, str]]:
    return [
        {"from": dependency, "to": node["node_id"]}
        for node in nodes
        for dependency in node["depends_on"]
    ]


def make_spec(
    nodes: list[dict[str, Any]],
    *,
    preset: str = "fixed",
    spec_id: str = "spec-1",
) -> RunSpec:
    gates = [
        node["node_id"]
        for node in nodes
        if node["role"] == "human_gate" or node["human_gate"]
    ]
    return RunSpec.model_validate(
        {
            "spec_id": spec_id,
            "workspace_id": "workspace-1",
            "session_id": "session-1",
            "snapshot_id": "snapshot-1",
            "goal": "修复登录缺陷",
            "preset": preset,
            "nodes": nodes,
            "edges": edges_for(nodes),
            "global_budget": {"max_tokens": 40000, "max_nodes": 32, "max_depth": 6},
            "permission_mode": "guarded",
            "approval_gates": gates,
            "knowledge_policy": {"freshness": "strict"},
        }
    )


def compile_graph(
    nodes: list[dict[str, Any]],
    *,
    preset: str = "fixed",
    spec_id: str = "spec-1",
) -> CompiledGraph:
    return compile_spec(
        make_spec(nodes, preset=preset, spec_id=spec_id),
        known_schemas=KNOWN_SCHEMAS,
        known_tools=KNOWN_TOOLS,
    )


def completed_result(
    node_id: str,
    *,
    run_id: str = "run-1",
    attempt: int = 1,
    usage: dict[str, int] | None = None,
) -> NodeResult:
    return NodeResult(
        node_id=node_id,
        instance_id=f"{node_id}@{attempt}",
        run_id=run_id,
        status=NodeStatus.COMPLETED,
        output={"node": node_id},
        evidence_pack_ids=[],
        usage={"tokens": 1} if usage is None else usage,
        started_at=NOW,
        finished_at=NOW,
        policy_id="policy-read-only",
    )


def failed_result(
    node_id: str,
    *,
    run_id: str = "run-1",
    attempt: int = 1,
) -> NodeResult:
    return NodeResult(
        node_id=node_id,
        instance_id=f"{node_id}@{attempt}",
        run_id=run_id,
        status=NodeStatus.FAILED,
        output={},
        usage={},
        started_at=NOW,
        finished_at=NOW,
        policy_id="policy-read-only",
        error={"kind": "test_failed", "message": "boom"},
    )


def needs_human_result(
    node_id: str,
    *,
    run_id: str = "run-1",
    attempt: int = 1,
) -> NodeResult:
    return NodeResult(
        node_id=node_id,
        instance_id=f"{node_id}@{attempt}",
        run_id=run_id,
        status=NodeStatus.NEEDS_HUMAN,
        output={"question": "allow patch?"},
        usage={},
        started_at=NOW,
        finished_at=NOW,
        policy_id="policy-read-only",
        error={"kind": "escalation", "message": "needs human answer"},
    )


def approval(
    request_id: str,
    *,
    outcome: ApprovalOutcome = ApprovalOutcome.ALLOWED_ONCE,
    reason: str = "",
) -> ApprovalDecision:
    return ApprovalDecision(
        request_id=request_id,
        outcome=outcome,
        decided_seq=1,
        actor=Actor.HUMAN,
        reason=reason,
        decided_at=NOW,
    )


def gate_and_applier() -> list[dict[str, Any]]:
    return [
        node_payload(
            "gate",
            "human_gate",
            output_schema="ApprovalDecision",
            human_gate=True,
        ),
        node_payload(
            "apply",
            "applier",
            ["gate"],
            input_schema="ApprovalDecision",
            output_schema="AppliedChanges",
            allowed_tools=["apply_patch"],
            evidence_policy="none",
        ),
    ]


async def run_engine(
    graph: CompiledGraph,
    runner: Any,
    **kwargs: Any,
) -> tuple[RunEngineCore, Any]:
    engine = RunEngineCore(graph, node_runner=runner, **kwargs)
    settlement = await engine.run(
        run_id="run-1",
        workspace_id="workspace-1",
        snapshot_id="snapshot-1",
        policy_id="policy-read-only",
        inputs={"goal": "修复登录缺陷"},
    )
    return engine, settlement


# ---------------------------------------------------------------------------
# 1. human_gate 无决定：零副作用 + needs_human
# ---------------------------------------------------------------------------


async def test_human_gate_without_decision_has_zero_side_effects() -> None:
    graph = compile_graph(gate_and_applier())
    calls: dict[str, int] = {}

    async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls[node.node_id] = calls.get(node.node_id, 0) + 1
        return completed_result(node.node_id, attempt=calls[node.node_id])

    engine, settlement = await run_engine(graph, runner)

    assert calls == {}
    assert settlement.status == "needs_human"
    assert settlement.failure_kind == "approval_unavailable"
    assert engine.awaiting_human == frozenset({"gate"})
    assert [entry.type for entry in settlement.journal].count("approval/asked") == 1
    assert [result.node_id for result in settlement.node_results] == ["gate"]
    assert settlement.node_results[0].status is NodeStatus.NEEDS_HUMAN
    assert settlement.node_results[0].error is not None
    assert settlement.node_results[0].error["kind"] == "approval_unavailable"

    events = engine.to_ledger_events(settlement, workspace_id="workspace-1")
    for event in events:
        assert LedgerEvent.model_validate(event.model_dump(mode="json")) == event
    gate_events = [event for event in events if event.payload.get("node_id") == "gate"]
    assert gate_events
    assert all(event.actor is Actor.HUMAN for event in gate_events)


# ---------------------------------------------------------------------------
# 2. human_gate + allowed-once：执行一次并完成
# ---------------------------------------------------------------------------


async def test_human_gate_allowed_once_executes_gate_and_completes() -> None:
    graph = compile_graph(gate_and_applier())
    calls: dict[str, int] = {}
    inputs: dict[str, dict[str, Any]] = {}

    async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls[node.node_id] = calls.get(node.node_id, 0) + 1
        inputs[node.node_id] = node_input
        return completed_result(node.node_id, attempt=calls[node.node_id])

    def resolver(node_id: str) -> ApprovalDecision | None:
        if node_id == "gate":
            return approval("req-gate")
        return None

    engine, settlement = await run_engine(
        graph, runner, approval_resolver=resolver
    )

    assert calls == {"gate": 1, "apply": 1}
    assert settlement.status == "completed"
    assert settlement.failure_kind is None
    assert inputs["gate"]["approval"]["outcome"] == "allowed-once"
    assert [entry.type for entry in settlement.journal].count("approval/decided") == 1
    assert [result.status for result in settlement.node_results] == [
        NodeStatus.COMPLETED,
        NodeStatus.COMPLETED,
    ]


# ---------------------------------------------------------------------------
# 3. human_gate + rejected：零执行 + failed
# ---------------------------------------------------------------------------


async def test_human_gate_rejected_has_zero_side_effects_and_fails() -> None:
    graph = compile_graph(gate_and_applier())
    calls: dict[str, int] = {}

    async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls[node.node_id] = calls.get(node.node_id, 0) + 1
        return completed_result(node.node_id)

    def resolver(node_id: str) -> ApprovalDecision | None:
        return approval("req-gate", outcome=ApprovalOutcome.REJECTED, reason="no")

    engine, settlement = await run_engine(
        graph, runner, approval_resolver=resolver
    )

    assert calls == {}
    assert settlement.status == "failed"
    assert settlement.failure_kind == "approval_rejected"
    assert engine.awaiting_human == frozenset()
    blocked = [entry for entry in settlement.journal if entry.type == "node/blocked"]
    assert [entry.node_id for entry in blocked] == ["apply"]
    assert [result.node_id for result in settlement.node_results] == ["gate"]
    assert settlement.node_results[0].status is NodeStatus.FAILED
    assert settlement.node_results[0].error is not None
    assert settlement.node_results[0].error["kind"] == "approval_rejected"


# ---------------------------------------------------------------------------
# 3b. human_gate + unavailable：可被后续 allowed-once 覆盖并恢复
# ---------------------------------------------------------------------------


async def test_human_gate_unavailable_decision_can_be_recovered() -> None:
    graph = compile_graph(gate_and_applier())
    calls: dict[str, int] = {}

    async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls[node.node_id] = calls.get(node.node_id, 0) + 1
        return completed_result(node.node_id, attempt=calls[node.node_id])

    def resolver(node_id: str) -> ApprovalDecision | None:
        return approval(
            "req-gate",
            outcome=ApprovalOutcome.UNAVAILABLE,
            reason="no operator online",
        )

    engine, first = await run_engine(
        graph, runner, approval_resolver=resolver
    )

    assert calls == {}
    assert first.status == "needs_human"
    assert first.failure_kind == "approval_unavailable"
    assert [
        entry.payload["outcome"]
        for entry in first.journal
        if entry.type == "approval/decided"
    ] == ["unavailable"]

    resumed = await engine.approve_and_resume("gate", approval("req-gate-2"))

    assert resumed.status == "completed"
    assert calls == {"gate": 1, "apply": 1}
    assert [
        entry.payload["outcome"]
        for entry in resumed.journal
        if entry.type == "approval/decided"
    ] == ["unavailable", "allowed-once"]


# ---------------------------------------------------------------------------
# 4. approve_and_resume 只跑 pending；已完成节点计数不变（I11）
# ---------------------------------------------------------------------------


async def test_approve_and_resume_only_runs_pending_nodes() -> None:
    nodes = [
        node_payload("retrieve", "retriever"),
        node_payload(
            "gate",
            "human_gate",
            ["retrieve"],
            output_schema="ApprovalDecision",
            human_gate=True,
        ),
        node_payload("finish", "summarizer", ["gate"]),
    ]
    graph = compile_graph(nodes)
    calls: dict[str, int] = {}

    async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls[node.node_id] = calls.get(node.node_id, 0) + 1
        return completed_result(node.node_id, attempt=calls[node.node_id])

    engine, first = await run_engine(graph, runner)

    assert first.status == "needs_human"
    assert calls == {"retrieve": 1}
    assert engine.awaiting_human == frozenset({"gate"})

    resumed = await engine.approve_and_resume("gate", approval("req-gate"))

    assert resumed.status == "completed"
    assert resumed.failure_kind is None
    assert calls == {"retrieve": 1, "gate": 1, "finish": 1}
    assert [result.node_id for result in resumed.node_results] == [
        "retrieve",
        "gate",
        "finish",
    ]
    types = [entry.type for entry in resumed.journal]
    assert "approval/decided" in types
    assert "run/resumed" in types

    # 已完成节点再次 approve：纯 no-op，不重复执行。
    calls_before = dict(calls)
    journal_before = len(engine.journal)
    again = await engine.approve_and_resume("gate", approval("req-gate-2"))

    assert again.status == "completed"
    assert calls == calls_before
    assert len(engine.journal) == journal_before + 1
    assert engine.journal[-1].type == "approval/ignored"


# ---------------------------------------------------------------------------
# 5. escalation：NEEDS_HUMAN → 下游零执行；批准继续；拒绝失败
# ---------------------------------------------------------------------------


def escalation_nodes() -> list[dict[str, Any]]:
    return [
        node_payload("a", "retriever"),
        node_payload("b", "coder", ["a"], can_escalate=True),
        node_payload("c", "reviewer", ["b"]),
    ]


async def test_escalation_needs_human_then_approval_resumes() -> None:
    graph = compile_graph(escalation_nodes())
    calls: dict[str, int] = {}

    async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls[node.node_id] = calls.get(node.node_id, 0) + 1
        if node.node_id == "b" and calls["b"] == 1:
            return needs_human_result(node.node_id, attempt=1)
        return completed_result(node.node_id, attempt=calls[node.node_id])

    engine, first = await run_engine(graph, runner)

    assert calls == {"a": 1, "b": 1}
    assert first.status == "needs_human"
    assert first.failure_kind == "approval_unavailable"
    assert engine.awaiting_human == frozenset({"b"})
    assert [entry.node_id for entry in first.journal if entry.type == "escalation/raised"] == [
        "b"
    ]
    b_result = next(result for result in first.node_results if result.node_id == "b")
    assert b_result.status is NodeStatus.NEEDS_HUMAN

    resumed = await engine.approve_and_resume("b", approval("req-b"))

    assert resumed.status == "completed"
    assert resumed.failure_kind is None
    assert calls == {"a": 1, "b": 2, "c": 1}
    assert "escalation/resolved" in [entry.type for entry in resumed.journal]

    # 拒绝路径：同一节点不重跑，下游零调用。
    rejected_calls: dict[str, int] = {}

    async def rejecting_runner(
        node: Any, node_input: dict[str, Any]
    ) -> NodeResult:
        rejected_calls[node.node_id] = rejected_calls.get(node.node_id, 0) + 1
        if node.node_id == "b":
            return needs_human_result(node.node_id)
        return completed_result(node.node_id)

    rejected_engine, rejected_first = await run_engine(graph, rejecting_runner)
    assert rejected_first.status == "needs_human"
    assert rejected_calls == {"a": 1, "b": 1}

    rejected = await rejected_engine.approve_and_resume(
        "b", approval("req-b-rejected", outcome=ApprovalOutcome.REJECTED)
    )

    assert rejected.status == "failed"
    assert rejected.failure_kind == "approval_rejected"
    assert rejected_calls == {"a": 1, "b": 1}
    assert [entry.node_id for entry in rejected.journal if entry.type == "node/blocked"] == [
        "c"
    ]


# ---------------------------------------------------------------------------
# 6. amend：已完成节点不重跑、新节点执行、被删节点 SUPERSEDED
# ---------------------------------------------------------------------------


async def test_amend_replaces_unfinished_graph_without_replaying_completed() -> None:
    initial = compile_graph(
        [
            node_payload("a", "retriever"),
            node_payload("b", "coder", ["a"]),
        ]
    )
    calls: dict[str, int] = {}

    async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls[node.node_id] = calls.get(node.node_id, 0) + 1
        if node.node_id == "b":
            return failed_result(node.node_id)
        return completed_result(node.node_id)

    engine, first = await run_engine(initial, runner)

    assert first.status == "failed"
    assert first.failure_kind == "node_failed"
    assert calls == {"a": 1, "b": 1}

    amended_graph = compile_graph(
        [
            node_payload("a", "retriever"),
            node_payload("c", "summarizer", ["a"]),
        ],
        spec_id="spec-2",
    )
    amended = await engine.amend(amended_graph)

    assert calls == {"a": 1, "b": 1, "c": 1}
    assert engine.graph is amended_graph
    assert amended.status == "completed"
    assert amended.failure_kind is None
    types = [entry.type for entry in amended.journal]
    assert "run/amended" in types
    assert types.count("node/superseded") == 1
    assert [entry.node_id for entry in amended.journal if entry.type == "node/superseded"] == [
        "b"
    ]
    assert [result.node_id for result in amended.node_results] == ["a", "c", "b"]
    b_result = next(result for result in amended.node_results if result.node_id == "b")
    assert b_result.status is NodeStatus.SUPERSEDED
    snapshot = next(
        entry.payload for entry in amended.journal if entry.type == "run/amended"
    )
    assert snapshot["added_nodes"] == ["c"]
    assert snapshot["removed_nodes"] == ["b"]
    assert snapshot["retained_nodes"] == ["a"]
    assert snapshot["old_spec_hash"] != snapshot["new_spec_hash"]


# ---------------------------------------------------------------------------
# 6b. amend：被删除的 pending 节点必须标 SUPERSEDED 且零调用
# ---------------------------------------------------------------------------


async def test_amend_marks_removed_pending_nodes_superseded() -> None:
    initial = compile_graph(
        [
            node_payload("a", "retriever"),
            node_payload("b", "coder", ["a"]),
            node_payload("c", "reviewer", ["b"]),
        ]
    )
    calls: dict[str, int] = {}
    engine: RunEngineCore

    async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls[node.node_id] = calls.get(node.node_id, 0) + 1
        if node.node_id == "a":
            engine.interrupt("pause-before-b")
        return completed_result(node.node_id, attempt=calls[node.node_id])

    engine = RunEngineCore(initial, node_runner=runner)
    interrupted = await engine.run(
        run_id="run-1",
        workspace_id="workspace-1",
        snapshot_id="snapshot-1",
        policy_id="policy-read-only",
    )

    assert interrupted.status == "failed"
    assert calls == {"a": 1}

    amended = await engine.amend(
        compile_graph(
            [
                node_payload("a", "retriever"),
                node_payload("d", "summarizer", ["a"]),
            ],
            spec_id="spec-2",
        )
    )

    assert amended.status == "completed"
    assert calls == {"a": 1, "d": 1}
    assert "b" not in calls and "c" not in calls
    superseded_ids = [
        entry.node_id for entry in amended.journal if entry.type == "node/superseded"
    ]
    assert superseded_ids == ["b", "c"]
    statuses = {
        result.node_id: result.status for result in amended.node_results
    }
    assert statuses == {
        "a": NodeStatus.COMPLETED,
        "d": NodeStatus.COMPLETED,
        "b": NodeStatus.SUPERSEDED,
        "c": NodeStatus.SUPERSEDED,
    }


# ---------------------------------------------------------------------------
# 7. supersede：未执行节点零调用、结算 superseded
# ---------------------------------------------------------------------------


async def test_supersede_marks_pending_nodes_without_execution() -> None:
    graph = compile_graph(
        [
            node_payload("a", "retriever"),
            node_payload("b", "coder", ["a"]),
            node_payload("c", "reviewer", ["b"]),
        ]
    )
    calls: dict[str, int] = {}
    engine: RunEngineCore

    async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls[node.node_id] = calls.get(node.node_id, 0) + 1
        if node.node_id == "b":
            engine.interrupt("simulated-crash")
        return completed_result(node.node_id, attempt=calls[node.node_id])

    engine = RunEngineCore(graph, node_runner=runner)
    interrupted = await engine.run(
        run_id="run-1",
        workspace_id="workspace-1",
        snapshot_id="snapshot-1",
        policy_id="policy-read-only",
    )

    assert interrupted.status == "failed"
    assert calls == {"a": 1, "b": 1}

    superseded = await engine.supersede("replaced by new plan")

    assert superseded.status == "superseded"
    assert superseded.failure_kind == "run_superseded"
    assert calls == {"a": 1, "b": 1}
    assert "c" not in calls
    assert "run/superseded" in [entry.type for entry in superseded.journal]
    c_result = next(result for result in superseded.node_results if result.node_id == "c")
    assert c_result.status is NodeStatus.SUPERSEDED
    superseded_entry = next(
        entry for entry in superseded.journal if entry.type == "run/superseded"
    )
    assert superseded_entry.payload["superseded_nodes"] == ["c"]

    with pytest.raises(RuntimeError, match="superseded"):
        await engine.resume()
    with pytest.raises(RuntimeError, match="superseded"):
        await engine.approve_and_resume("c", approval("req-c"))


# ---------------------------------------------------------------------------
# 8. Governor：并发上限 + 预算超限
# ---------------------------------------------------------------------------


async def test_governor_enforces_parallel_limit_and_budget() -> None:
    governor = ConcurrencyGovernor(max_parallel=1)
    assert governor.acquire("a") is True
    assert governor.acquire("b") is False
    assert governor.snapshot()["inflight"] == 1
    assert governor.snapshot()["active_nodes"] == ["a"]
    governor.release("a")
    assert governor.acquire("b") is True
    governor.release("b")
    assert governor.snapshot()["inflight"] == 0

    budget_governor = ConcurrencyGovernor(
        max_parallel=2, global_budget={"max_tokens": 5}
    )
    budget_governor.charge("a", {"tokens": 3})
    with pytest.raises(BudgetExceededError) as exc_info:
        budget_governor.charge("a", {"tokens": 3})
    assert exc_info.value.node_id == "a"
    assert (exc_info.value.resource, exc_info.value.used, exc_info.value.limit) == (
        "tokens",
        6,
        5,
    )
    assert budget_governor.snapshot()["usage"] == {"tokens": 6}

    # 引擎注入：顺序调度下同一时刻最多一个节点在跑（计数钩子）。
    graph = compile_graph(
        [
            node_payload("a", "retriever"),
            node_payload("b", "retriever"),
            node_payload("c", "summarizer", ["a", "b"]),
        ]
    )
    observed: list[int] = []
    governor = ConcurrencyGovernor(max_parallel=1)

    async def concurrency_runner(
        node: Any, node_input: dict[str, Any]
    ) -> NodeResult:
        observed.append(governor.snapshot()["inflight"])
        await asyncio.sleep(0)
        return completed_result(node.node_id)

    engine, settlement = await run_engine(
        graph, concurrency_runner, governor=governor
    )

    assert settlement.status == "completed"
    assert observed == [1, 1, 1]
    assert governor.snapshot()["inflight"] == 0
    assert governor.snapshot()["released_total"] == 3

    # 预算超限：节点 failed + budget_exceeded，下游 blocked。
    budget_graph = compile_graph(
        [
            node_payload("a", "retriever"),
            node_payload("b", "coder", ["a"]),
        ]
    )
    budget_calls: dict[str, int] = {}

    async def budget_runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        budget_calls[node.node_id] = budget_calls.get(node.node_id, 0) + 1
        return completed_result(node.node_id, usage={"tokens": 10})

    engine, settlement = await run_engine(
        budget_graph,
        budget_runner,
        governor=ConcurrencyGovernor(
            max_parallel=1, global_budget={"max_tokens": 5}
        ),
    )

    assert settlement.status == "failed"
    assert settlement.failure_kind == "budget_exceeded"
    assert budget_calls == {"a": 1}
    assert [entry.node_id for entry in settlement.journal if entry.type == "node/blocked"] == [
        "b"
    ]
    a_result = next(result for result in settlement.node_results if result.node_id == "a")
    assert a_result.status is NodeStatus.FAILED
    assert a_result.error is not None
    assert a_result.error["kind"] == "budget_exceeded"
