"""Harness v2 H4 第一刀 · GraphCompiler + RunEngineCore 纯内存测试。

覆盖：编译确定性 / 环 / schema / tool / 预算 / 深度 / applier gate / 正常执行 /
失败阻断 / cancel cascade / 有界重试 / interrupt+resume 不重复（I11）/ quorum join。
无 DB、无网络、无 skip。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from app.harness.contracts import (
    Actor,
    LedgerEvent,
    NodeResult,
    NodeStatus,
    RunSpec,
    StreamKind,
)
from app.harness.graph_compiler import (
    CompiledGraph,
    GraphCompilationError,
    compile_spec,
    spec_hash,
)
from app.harness.run_engine import RunEngineCore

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
    edges: list[dict[str, str]] | None = None,
    approval_gates: list[str] | None = None,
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
            "edges": edges_for(nodes) if edges is None else edges,
            "global_budget": {"max_tokens": 40000, "max_nodes": 32, "max_depth": 6},
            "permission_mode": "guarded",
            "approval_gates": gates if approval_gates is None else approval_gates,
            "knowledge_policy": {"freshness": "strict"},
        }
    )


def compile_graph(
    nodes: list[dict[str, Any]],
    *,
    preset: str = "fixed",
    **kwargs: Any,
) -> CompiledGraph:
    return compile_spec(
        make_spec(nodes, preset=preset),
        known_schemas=KNOWN_SCHEMAS,
        known_tools=KNOWN_TOOLS,
        **kwargs,
    )


def completed_result(
    node_id: str,
    *,
    run_id: str = "run-1",
    attempt: int = 1,
    output: dict[str, Any] | None = None,
) -> NodeResult:
    return NodeResult(
        node_id=node_id,
        instance_id=f"{node_id}@{attempt}",
        run_id=run_id,
        status=NodeStatus.COMPLETED,
        output={"node": node_id} if output is None else output,
        evidence_pack_ids=[],
        usage={"tokens": 1},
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


def linear_nodes() -> list[dict[str, Any]]:
    return [
        node_payload("retrieve", "retriever"),
        node_payload(
            "code",
            "coder",
            ["retrieve"],
            output_schema="PatchDraft",
            allowed_tools=["write_patch"],
        ),
        node_payload(
            "review",
            "reviewer",
            ["code"],
            input_schema="PatchDraft",
            output_schema="ReviewVerdict",
        ),
    ]


# ---------------------------------------------------------------------------
# 1. 编译确定性 / 拓扑序 / hash
# ---------------------------------------------------------------------------


def test_compile_linear_graph_is_deterministic_and_topological() -> None:
    spec = make_spec(linear_nodes())
    first = compile_spec(spec, known_schemas=KNOWN_SCHEMAS, known_tools=KNOWN_TOOLS)
    second = compile_spec(spec, known_schemas=KNOWN_SCHEMAS, known_tools=KNOWN_TOOLS)

    assert [node.node_id for node in first.nodes] == ["retrieve", "code", "review"]
    assert [node.depth for node in first.nodes] == [1, 2, 3]
    assert first.max_depth == 3
    assert first.edges == (("code", "review"), ("retrieve", "code"))
    assert first.hash == second.hash == spec_hash(spec)
    assert len(first.hash) == 64
    assert first.spec_id == spec.spec_id
    assert first.nodes[0].agent_node.node_id == "retrieve"
    assert first.nodes[1].depends_on == ("retrieve",)
    assert first.nodes[1].allowed_tools == ("write_patch",)

    branching = make_spec(
        [
            node_payload("b", "retriever"),
            node_payload("a", "retriever"),
            node_payload("c", "summarizer", ["b", "a"]),
        ]
    )
    compiled = compile_spec(
        branching, known_schemas=KNOWN_SCHEMAS, known_tools=KNOWN_TOOLS
    )
    assert [node.node_id for node in compiled.nodes] == ["a", "b", "c"]
    assert [node.depth for node in compiled.nodes] == [1, 1, 2]


# ---------------------------------------------------------------------------
# 2. 环 / 自环
# ---------------------------------------------------------------------------


def test_cycle_and_self_loop_are_rejected_as_graph_invalid() -> None:
    cycle = make_spec(
        [
            node_payload("a", "retriever", ["b"]),
            node_payload("b", "retriever", ["a"]),
        ]
    )
    with pytest.raises(GraphCompilationError) as cycle_error:
        compile_spec(cycle)
    assert cycle_error.value.reason == "graph_invalid"
    assert "cycle" in str(cycle_error.value)

    self_loop = make_spec([node_payload("a", "retriever", ["a"])])
    with pytest.raises(GraphCompilationError) as self_error:
        compile_spec(self_loop)
    assert self_error.value.reason == "graph_invalid"

    # 绕过 RunSpec 校验的防御路径：unknown depends_on 仍必须被编译器拒绝。
    bypass = make_spec([node_payload("a", "retriever")])
    broken_node = bypass.nodes[0].model_copy(update={"depends_on": ["ghost"]})
    broken_spec = bypass.model_copy(update={"nodes": [broken_node]})
    with pytest.raises(GraphCompilationError) as dependency_error:
        compile_spec(broken_spec)
    assert dependency_error.value.reason == "graph_invalid"
    assert "ghost" in str(dependency_error.value)


# ---------------------------------------------------------------------------
# 3. 未知 schema / 未知 tool
# ---------------------------------------------------------------------------


def test_unknown_schema_and_tool_are_rejected_as_schema_invalid() -> None:
    unknown_schema = make_spec(
        [node_payload("retrieve", "retriever", output_schema="MysteryResult")]
    )
    with pytest.raises(GraphCompilationError) as schema_error:
        compile_spec(unknown_schema, known_schemas=KNOWN_SCHEMAS)
    assert schema_error.value.reason == "schema_invalid"
    assert "MysteryResult" in str(schema_error.value)

    unknown_tool = make_spec(
        [
            node_payload(
                "retrieve",
                "retriever",
                allowed_tools=["kb.query", "kb.delete"],
            )
        ]
    )
    with pytest.raises(GraphCompilationError) as tool_error:
        compile_spec(unknown_tool, known_tools=KNOWN_TOOLS)
    assert tool_error.value.reason == "schema_invalid"
    assert "kb.delete" in str(tool_error.value)

    # 注册表未提供时跳过注册校验（纯策略级默认），同一 spec 可编译。
    assert compile_spec(unknown_tool).nodes[0].node_id == "retrieve"


# ---------------------------------------------------------------------------
# 4. 节点数 / 深度 / 负预算
# ---------------------------------------------------------------------------


def test_budget_and_depth_limits_are_rejected() -> None:
    three_roots = make_spec(
        [
            node_payload("a", "retriever"),
            node_payload("b", "retriever"),
            node_payload("c", "retriever"),
        ]
    )
    with pytest.raises(GraphCompilationError) as count_error:
        compile_spec(three_roots, max_nodes=2)
    assert count_error.value.reason == "budget_exceeded"

    chain = make_spec(
        [
            node_payload("a", "retriever"),
            node_payload("b", "retriever", ["a"]),
            node_payload("c", "retriever", ["b"]),
            node_payload("d", "retriever", ["c"]),
        ]
    )
    with pytest.raises(GraphCompilationError) as depth_error:
        compile_spec(chain, max_depth=2)
    assert depth_error.value.reason == "budget_exceeded"
    assert "depth" in str(depth_error.value)

    negative_budget = make_spec(
        [node_payload("a", "retriever", budget={"max_tokens": -1})]
    )
    with pytest.raises(GraphCompilationError) as budget_error:
        compile_spec(negative_budget)
    assert budget_error.value.reason == "budget_exceeded"

    with pytest.raises(GraphCompilationError) as preset_error:
        compile_graph(
            [node_payload("a", "retriever"), node_payload("b", "retriever")],
            preset="single",
        )
    assert preset_error.value.reason == "graph_invalid"
    assert "preset=single" in str(preset_error.value)


# ---------------------------------------------------------------------------
# 5. applier 必须有 human_gate 祖先
# ---------------------------------------------------------------------------


def test_applier_requires_a_human_gate_ancestor() -> None:
    gate_root = node_payload("gate", "human_gate", human_gate=True)
    ungated_apply = node_payload(
        "apply",
        "applier",
        allowed_tools=["apply_patch"],
        evidence_policy="none",
    )
    ungated = make_spec(
        [gate_root, ungated_apply],
        approval_gates=["gate"],
    )
    with pytest.raises(GraphCompilationError) as gate_error:
        compile_spec(
            make_spec([gate_root, ungated_apply], approval_gates=["gate"]),
            known_schemas=KNOWN_SCHEMAS,
            known_tools=KNOWN_TOOLS,
        )
    assert gate_error.value.reason == "policy_too_weak"
    assert "human_gate" in str(gate_error.value)
    assert ungated.approval_gates == ["gate"]

    gated_apply = node_payload(
        "apply",
        "applier",
        ["gate"],
        input_schema="ApprovalDecision",
        output_schema="AppliedChanges",
        allowed_tools=["apply_patch"],
        evidence_policy="none",
    )
    compiled = compile_spec(
        make_spec([gate_root, gated_apply], approval_gates=["gate"]),
        known_schemas=KNOWN_SCHEMAS,
        known_tools=KNOWN_TOOLS,
    )
    assert [node.node_id for node in compiled.nodes] == ["gate", "apply"]
    assert compiled.nodes[1].depth == 2


# ---------------------------------------------------------------------------
# 6. 正常执行 + journal + LedgerEvent
# ---------------------------------------------------------------------------


async def test_run_completes_three_nodes_and_translates_journal_to_ledger() -> None:
    graph = compile_graph(linear_nodes())
    calls: dict[str, int] = {}
    seen_inputs: list[dict[str, Any]] = []

    async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls[node.node_id] = calls.get(node.node_id, 0) + 1
        seen_inputs.append(node_input)
        return completed_result(node.node_id, attempt=calls[node.node_id])

    engine = RunEngineCore(graph, node_runner=runner)
    settlement = await engine.run(
        run_id="run-1",
        workspace_id="workspace-1",
        snapshot_id="snapshot-1",
        policy_id="policy-read-only",
        inputs={"goal": "修复登录缺陷"},
    )

    assert settlement.status == "completed"
    assert settlement.ok is True
    assert settlement.failure_kind is None
    assert [result.node_id for result in settlement.node_results] == [
        "retrieve",
        "code",
        "review",
    ]
    assert calls == {"retrieve": 1, "code": 1, "review": 1}
    assert seen_inputs[0]["run_inputs"] == {"goal": "修复登录缺陷"}
    assert seen_inputs[1]["upstream"]["retrieve"]["status"] == "completed"
    assert [entry.seq for entry in settlement.journal] == list(
        range(1, len(settlement.journal) + 1)
    )
    types = [entry.type for entry in settlement.journal]
    assert types[0] == "run/started"
    assert types[-1] == "run/settled"
    assert types.count("node/started") == 3
    assert types.count("node/completed") == 3

    events = engine.to_ledger_events(settlement, workspace_id="workspace-1")
    assert len(events) == len(settlement.journal)
    for journal_entry, event in zip(settlement.journal, events, strict=True):
        validated = LedgerEvent.model_validate(event.model_dump(mode="json"))
        assert validated == event
        assert event.stream_kind is StreamKind.RUN
        assert event.stream_id == "run-1"
        assert event.seq == journal_entry.seq
        assert event.type == journal_entry.type
        assert event.workspace_id == "workspace-1"
        assert event.snapshot_id == "snapshot-1"
        assert event.policy_id == "policy-read-only"
        assert event.model_visible is False
        if journal_entry.node_id is None:
            assert event.actor is Actor.SYSTEM
        else:
            assert event.actor is Actor.AGENT
            assert event.payload["node_id"] == journal_entry.node_id


# ---------------------------------------------------------------------------
# 7. 节点失败 → 下游不执行
# ---------------------------------------------------------------------------


async def test_failed_node_blocks_downstream_and_run_fails() -> None:
    nodes = [
        node_payload("a", "retriever"),
        node_payload("b", "coder", ["a"]),
        node_payload("c", "reviewer", ["b"]),
    ]
    graph = compile_graph(nodes)
    calls: dict[str, int] = {}

    async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls[node.node_id] = calls.get(node.node_id, 0) + 1
        if node.node_id == "b":
            return failed_result(node.node_id)
        return completed_result(node.node_id)

    engine = RunEngineCore(graph, node_runner=runner)
    settlement = await engine.run(
        run_id="run-1",
        workspace_id="workspace-1",
        snapshot_id="snapshot-1",
        policy_id="policy-read-only",
    )

    assert settlement.status == "failed"
    assert settlement.failure_kind == "node_failed"
    assert calls == {"a": 1, "b": 1}
    assert calls.get("c", 0) == 0
    assert [result.node_id for result in settlement.node_results] == ["a", "b"]
    assert settlement.node_results[1].status is NodeStatus.FAILED
    blocked = [
        entry for entry in settlement.journal if entry.type == "node/blocked"
    ]
    assert [entry.node_id for entry in blocked] == ["c"]


# ---------------------------------------------------------------------------
# 8. cancel cascade
# ---------------------------------------------------------------------------


async def test_cancel_stops_remaining_nodes_and_settles_cancelled() -> None:
    nodes = [
        node_payload("a", "retriever"),
        node_payload("b", "coder", ["a"]),
        node_payload("c", "reviewer", ["b"]),
    ]
    graph = compile_graph(nodes)
    calls: dict[str, int] = {}
    engine: RunEngineCore

    async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls[node.node_id] = calls.get(node.node_id, 0) + 1
        if node.node_id == "b":
            engine.cancel("user_cancelled")
        return completed_result(node.node_id)

    engine = RunEngineCore(graph, node_runner=runner)
    settlement = await engine.run(
        run_id="run-1",
        workspace_id="workspace-1",
        snapshot_id="snapshot-1",
        policy_id="policy-read-only",
    )

    assert settlement.status == "cancelled"
    assert settlement.failure_kind == "user_cancelled"
    assert calls == {"a": 1, "b": 1}
    assert [result.node_id for result in settlement.node_results] == ["a", "b"]
    cancelled = [
        entry for entry in settlement.journal if entry.type == "node/cancelled"
    ]
    assert [entry.node_id for entry in cancelled] == ["c"]
    with pytest.raises(RuntimeError, match="cancelled"):
        await engine.resume()

    # cancel 在 run() 之前：0 次 node_runner 调用。
    calls_before = dict(calls)

    async def never_runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls_before[node.node_id] = calls_before.get(node.node_id, 0) + 1
        return completed_result(node.node_id)

    pre_cancelled = RunEngineCore(graph, node_runner=never_runner)
    pre_cancelled.cancel("user_cancelled")
    settlement = await pre_cancelled.run(
        run_id="run-1",
        workspace_id="workspace-1",
        snapshot_id="snapshot-1",
        policy_id="policy-read-only",
    )
    assert settlement.status == "cancelled"
    assert calls_before == {"a": 1, "b": 1}
    assert len(
        [entry for entry in settlement.journal if entry.type == "node/cancelled"]
    ) == 3


# ---------------------------------------------------------------------------
# 9. 有界重试
# ---------------------------------------------------------------------------


async def test_retry_is_bounded_and_budget_exceeded_on_exhaustion() -> None:
    graph = compile_graph(
        [node_payload("only", "coder", budget={"max_attempts": 2})],
        preset="single",
    )
    calls = {"count": 0}

    async def always_fails(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls["count"] += 1
        raise RuntimeError("provider exploded")

    engine = RunEngineCore(graph, node_runner=always_fails)
    settlement = await engine.run(
        run_id="run-1",
        workspace_id="workspace-1",
        snapshot_id="snapshot-1",
        policy_id="policy-read-only",
    )

    assert calls["count"] == 2
    assert settlement.status == "failed"
    assert settlement.failure_kind == "budget_exceeded"
    assert len(settlement.node_results) == 1
    assert settlement.node_results[0].status is NodeStatus.FAILED
    assert settlement.node_results[0].error == {
        "kind": "retry_exhausted",
        "message": "RuntimeError: provider exploded",
    }
    types = [entry.type for entry in settlement.journal]
    assert types.count("node/started") == 2
    assert types.count("node/retry") == 1
    assert types.count("node/failed") == 1

    successful_calls = {"count": 0}

    async def fails_once(node: Any, node_input: dict[str, Any]) -> NodeResult:
        successful_calls["count"] += 1
        if successful_calls["count"] == 1:
            raise RuntimeError("transient")
        return completed_result(node.node_id, attempt=successful_calls["count"])

    retry_engine = RunEngineCore(graph, node_runner=fails_once)
    retried = await retry_engine.run(
        run_id="run-1",
        workspace_id="workspace-1",
        snapshot_id="snapshot-1",
        policy_id="policy-read-only",
    )
    assert successful_calls["count"] == 2
    assert retried.status == "completed"
    assert retried.failure_kind is None


# ---------------------------------------------------------------------------
# 9b. node_runner 返回非 completed/failed 状态 → 拒绝为 node_failed
# ---------------------------------------------------------------------------


async def test_invalid_node_status_is_rejected_as_node_failed() -> None:
    graph = compile_graph([node_payload("only", "coder")], preset="single")
    calls = {"count": 0}

    async def invalid_status(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls["count"] += 1
        return NodeResult(
            node_id=node.node_id,
            instance_id="only@1",
            run_id="run-1",
            status=NodeStatus.CANCELLED,
            output={},
            usage={},
            started_at=NOW,
            finished_at=NOW,
            policy_id="policy-read-only",
            error={"kind": "cancelled", "message": "not a legal handoff status"},
        )

    engine = RunEngineCore(graph, node_runner=invalid_status)
    settlement = await engine.run(
        run_id="run-1",
        workspace_id="workspace-1",
        snapshot_id="snapshot-1",
        policy_id="policy-read-only",
    )

    assert calls["count"] == 1
    assert settlement.status == "failed"
    assert settlement.failure_kind == "node_failed"
    assert settlement.node_results[0].error is not None
    assert settlement.node_results[0].error["kind"] == "invalid_node_status"


# ---------------------------------------------------------------------------
# 10. I11：interrupt + resume 不重复已完成节点
# ---------------------------------------------------------------------------

async def test_resume_does_not_repeat_completed_nodes() -> None:
    nodes = [
        node_payload("a", "retriever"),
        node_payload("b", "coder", ["a"]),
        node_payload("c", "reviewer", ["b"]),
        node_payload("d", "summarizer", ["c"]),
    ]
    graph = compile_graph(nodes)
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

    assert engine.interrupted is True
    assert interrupted.status == "failed"
    assert interrupted.failure_kind == "internal_error"
    assert calls == {"a": 1, "b": 1}
    assert [result.node_id for result in interrupted.node_results] == ["a", "b"]

    resumed = await engine.resume()

    assert engine.interrupted is False
    assert resumed.status == "completed"
    assert resumed.failure_kind is None
    assert calls == {"a": 1, "b": 1, "c": 1, "d": 1}
    assert [result.node_id for result in resumed.node_results] == [
        "a",
        "b",
        "c",
        "d",
    ]
    assert any(entry.type == "run/resumed" for entry in resumed.journal)
    assert [entry.seq for entry in resumed.journal] == list(
        range(1, len(resumed.journal) + 1)
    )

    events = engine.to_ledger_events(resumed, workspace_id="workspace-1")
    assert [event.seq for event in events] == [
        entry.seq for entry in resumed.journal
    ]
    assert all(
        LedgerEvent.model_validate(event.model_dump(mode="json")) == event
        for event in events
    )

    # 再次 resume 已完成 Run：纯 no-op，不新增调用 / journal 条目。
    journal_size = len(engine.journal)
    again = await engine.resume()
    assert again.status == "completed"
    assert calls == {"a": 1, "b": 1, "c": 1, "d": 1}
    assert len(engine.journal) == journal_size


# ---------------------------------------------------------------------------
# 11. quorum join：3 个依赖中 2 个 completed 即放行
# ---------------------------------------------------------------------------


async def test_quorum_join_releases_after_majority() -> None:
    def nodes(join: str) -> list[dict[str, Any]]:
        return [
            node_payload("a", "retriever"),
            node_payload("b", "retriever"),
            node_payload("c", "tester"),
            node_payload("d", "summarizer", ["a", "b", "c"], join=join),
        ]

    def runner_factory(calls: dict[str, int]) -> Any:
        async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
            calls[node.node_id] = calls.get(node.node_id, 0) + 1
            if node.node_id == "c":
                return failed_result(node.node_id)
            return completed_result(node.node_id)

        return runner

    quorum_calls: dict[str, int] = {}
    quorum_engine = RunEngineCore(
        compile_graph(nodes("quorum")),
        node_runner=runner_factory(quorum_calls),
    )
    quorum = await quorum_engine.run(
        run_id="run-1",
        workspace_id="workspace-1",
        snapshot_id="snapshot-1",
        policy_id="policy-read-only",
    )

    assert quorum_calls["d"] == 1
    assert [result.node_id for result in quorum.node_results] == ["a", "b", "c", "d"]
    assert [result.status for result in quorum.node_results] == [
        NodeStatus.COMPLETED,
        NodeStatus.COMPLETED,
        NodeStatus.FAILED,
        NodeStatus.COMPLETED,
    ]
    assert quorum.status == "failed"
    assert quorum.failure_kind == "node_failed"

    all_calls: dict[str, int] = {}
    all_engine = RunEngineCore(
        compile_graph(nodes("all")),
        node_runner=runner_factory(all_calls),
    )
    blocked = await all_engine.run(
        run_id="run-1",
        workspace_id="workspace-1",
        snapshot_id="snapshot-1",
        policy_id="policy-read-only",
    )

    assert "d" not in all_calls
    assert [entry.node_id for entry in blocked.journal if entry.type == "node/blocked"] == [
        "d"
    ]
    assert blocked.status == "failed"


# ---------------------------------------------------------------------------
# 12. any join：任一依赖 completed 即放行（不要求其余依赖成功）
# ---------------------------------------------------------------------------


async def test_any_join_runs_after_first_completion() -> None:
    nodes = [
        node_payload("a", "retriever"),
        node_payload("b", "retriever"),
        node_payload("c", "summarizer", ["a", "b"], join="any"),
    ]
    graph = compile_graph(nodes)
    calls: dict[str, int] = {}

    async def runner(node: Any, node_input: dict[str, Any]) -> NodeResult:
        calls[node.node_id] = calls.get(node.node_id, 0) + 1
        if node.node_id == "b":
            return failed_result(node.node_id)
        return completed_result(node.node_id)

    engine = RunEngineCore(graph, node_runner=runner)
    settlement = await engine.run(
        run_id="run-1",
        workspace_id="workspace-1",
        snapshot_id="snapshot-1",
        policy_id="policy-read-only",
    )

    assert calls == {"a": 1, "b": 1, "c": 1}
    assert [result.node_id for result in settlement.node_results] == ["a", "b", "c"]
    assert settlement.node_results[2].status is NodeStatus.COMPLETED
    assert settlement.status == "failed"
    assert settlement.failure_kind == "node_failed"
