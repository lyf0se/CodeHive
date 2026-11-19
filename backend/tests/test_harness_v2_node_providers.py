"""Harness v2 H4 收口 · node provider 适配层测试（纯本地，无 DB / 无网络）。

覆盖：
1. registry 注册 / 重复抛错 / 未知 role fail-closed；
2. build_node_runner 正常路径 → COMPLETED 且 model_validate 通过、instance_id/
   citations/usage 正确；
3. output 不合 schema（非 dict / 空 / 缺失必需键）→ FAILED（不抛）；
4. handler 抛异常 → FAILED + error（不抛）；
5. A 类图（presets.single）→ completed；
6. B 类图（presets.fixed）→ completed，节点数正确；
7. C 类图（presets.supervisor）→ completed；
8. 未知 role 进图 → 结算 failed（provider_unavailable 语义），不抛；
9. 确定性：同图两次 run，节点顺序/结果一致；
10. runner 不暴露 registry 变更（handler 只收到 node / inputs；spec frozen）；
11. `build_real_registry` 注册 5 role，`build_node_runner` 对 coder 走注入的
    `search_fn`（调用 1 次 + output 含 citations）；
12. coder 在 search 失败 / 无索引时降级为 `citations: []`，NodeResult 仍 COMPLETED；
13. tester 用注入 runner 返回固定 `CommandResult` → 含 returncode/enforcement；
    runner 抛异常 → 降级不抛；
14. reviewer：上游有 citations（或 evidence_pack_ids）→ approve；无 → reject；
15. A/B/C 三类图用 `build_real_registry` 跑通，均 completed；
16. planner 确定性 + 注入失败回退（不抛）。
"""

from __future__ import annotations

import dataclasses
from typing import Any

import pytest

from app.harness.contracts import AgentNode, Enforcement, NodeResult, NodeStatus, RunSpec
from app.harness.graph_compiler import CompiledGraph, compile_spec
from app.harness.node_providers import (
    NodeProviderRegistry,
    NodeProviderSpec,
    NodeProviderUnavailableError,
    build_node_runner,
    default_in_memory_registry,
    run_graph_with_providers,
)
from app.harness.presets import v1_to_v2_run
from app.harness.real_handlers import (
    DEFAULT_TEST_COMMAND,
    build_real_registry,
    make_coder_handler,
    make_planner_handler,
    make_reviewer_handler,
    make_tester_handler,
)
from app.harness.sandbox import CommandResult


# ---------------------------------------------------------------------------
# 辅助构造
# ---------------------------------------------------------------------------


def make_node(
    node_id: str = "coder",
    role: str = "coder",
    *,
    input_schema: str = "TurnInput",
    output_schema: str = "TurnOutput",
    depends_on: list[str] | None = None,
    can_escalate: bool = False,
) -> AgentNode:
    return AgentNode(
        node_id=node_id,
        role=role,  # type: ignore[arg-type]
        depends_on=list(depends_on or []),
        input_schema=input_schema,
        output_schema=output_schema,
        allowed_tools=[],
        evidence_policy="optional",
        execution_policy="policy-chat",
        budget={"max_attempts": 1},
        retry={},
        join="all",
        human_gate=False,
        can_escalate=can_escalate,
    )


def compile_single_graph(node: AgentNode) -> CompiledGraph:
    spec = RunSpec(
        spec_id="spec-unknown-role",
        workspace_id="ws-1",
        session_id="sess-1",
        snapshot_id="snap-1",
        goal="目标",
        preset="single",
        nodes=[node],
        edges=[],
        global_budget={"max_nodes": 8, "max_tokens": 1000, "max_depth": 6},
        permission_mode="guarded",
        approval_gates=[],
        knowledge_policy={"source": "test"},
    )
    return compile_spec(spec)


async def ok_handler(node: AgentNode, inputs: dict[str, Any]) -> dict[str, Any]:
    return {"summary": "ok", "result": "done"}


# ---------------------------------------------------------------------------
# 1. registry：注册 / 重复 / 未知 role fail-closed
# ---------------------------------------------------------------------------


def test_registry_register_duplicate_and_unknown_role_fail_closed() -> None:
    registry = NodeProviderRegistry()
    spec = NodeProviderSpec(
        role="coder",
        input_schema="In",
        output_schema="Out",
        handler=ok_handler,
        requires_evidence=False,
    )
    registry.register(spec)
    assert registry.roles() == ("coder",)
    assert "coder" in registry
    assert registry.resolve("coder") is spec

    with pytest.raises(ValueError, match="already registered"):
        registry.register(spec)

    with pytest.raises(NodeProviderUnavailableError) as excinfo:
        registry.resolve("planner")
    assert excinfo.value.role == "planner"
    assert "planner" in str(excinfo.value)


def test_default_registry_registers_five_roles() -> None:
    registry = default_in_memory_registry()
    assert set(registry.roles()) == {
        "planner",
        "coder",
        "tester",
        "reviewer",
        "coordinator",
    }
    assert len(registry.roles()) == 5


# ---------------------------------------------------------------------------
# 2. build_node_runner：正常路径 → COMPLETED / model_validate / 字段正确
# ---------------------------------------------------------------------------


async def test_build_node_runner_returns_completed_and_valid_result() -> None:
    registry = NodeProviderRegistry()

    async def handler(node: AgentNode, inputs: dict[str, Any]) -> dict[str, Any]:
        return {
            "summary": "ok",
            "citations": [
                {
                    "path": "app/x.py",
                    "start_line": 1,
                    "end_line": 2,
                    "snapshot_id": "snap-1",
                    "artifact_hash": "hash-1",
                }
            ],
            "evidence_pack_ids": ["pack-1"],
            "usage": {"tokens": 7},
        }

    registry.register(
        NodeProviderSpec("coder", "TurnInput", "TurnOutput", handler, True)
    )
    runner = build_node_runner(registry, policy_id="policy-1", run_id="run-1")
    node = make_node()

    result = await runner(node, {"run_inputs": {}})

    assert isinstance(result, NodeResult)
    assert result.status is NodeStatus.COMPLETED
    assert result.instance_id == "run-1:coder@1"
    assert result.run_id == "run-1"
    assert result.policy_id == "policy-1"
    assert result.node_id == "coder"
    # citations / evidence_pack_ids / usage 从 output 拆出。
    assert len(result.citations) == 1
    assert result.citations[0].path == "app/x.py"
    assert result.evidence_pack_ids == ["pack-1"]
    assert result.usage == {"tokens": 7}
    # 保留字段被拆出，业务载荷只剩余下键。
    assert result.output == {"summary": "ok"}
    # 契约往返：构造结果必须能通过 model_validate。
    assert NodeResult.model_validate(result.model_dump(mode="json")) == result


# ---------------------------------------------------------------------------
# 3. output 不合 schema → FAILED（不抛）
# ---------------------------------------------------------------------------


async def test_output_that_violates_schema_returns_failed_not_raise() -> None:
    async def list_handler(node: AgentNode, inputs: dict[str, Any]) -> Any:
        return ["not", "a", "dict"]

    registry = NodeProviderRegistry()
    registry.register(
        NodeProviderSpec("coder", "TurnInput", "TurnOutput", list_handler, False)
    )
    runner = build_node_runner(registry, policy_id="p", run_id="r")
    result = await runner(make_node(), {})
    assert result.status is NodeStatus.FAILED
    assert result.error is not None
    assert result.error["kind"] == "schema_invalid"

    async def empty_handler(node: AgentNode, inputs: dict[str, Any]) -> dict[str, Any]:
        return {}

    registry2 = NodeProviderRegistry()
    registry2.register(
        NodeProviderSpec("coder", "TurnInput", "TurnOutput", empty_handler, False)
    )
    runner2 = build_node_runner(registry2, policy_id="p", run_id="r")
    result2 = await runner2(make_node(), {})
    assert result2.status is NodeStatus.FAILED
    assert result2.error is not None
    assert result2.error["kind"] == "schema_invalid"


async def test_injected_schema_validator_requires_keys() -> None:
    """可注入的 validator 可以把「必须含必需键」的约束加进来。"""

    def validator(schema_name: str, output: Any) -> bool:
        return isinstance(output, dict) and "result" in output

    async def missing_key(node: AgentNode, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"summary": "no result key"}

    registry = NodeProviderRegistry()
    registry.register(
        NodeProviderSpec("coder", "TurnInput", "TurnOutput", missing_key, False)
    )
    runner = build_node_runner(
        registry, policy_id="p", run_id="r", schema_validator=validator
    )
    result = await runner(make_node(), {})
    assert result.status is NodeStatus.FAILED
    assert result.error is not None
    assert result.error["kind"] == "schema_invalid"

    async def has_key(node: AgentNode, inputs: dict[str, Any]) -> dict[str, Any]:
        return {"summary": "ok", "result": 1}

    registry_ok = NodeProviderRegistry()
    registry_ok.register(
        NodeProviderSpec("coder", "TurnInput", "TurnOutput", has_key, False)
    )
    runner_ok = build_node_runner(
        registry_ok, policy_id="p", run_id="r", schema_validator=validator
    )
    result_ok = await runner_ok(make_node(), {})
    assert result_ok.status is NodeStatus.COMPLETED


# ---------------------------------------------------------------------------
# 4. handler 抛异常 → FAILED + error（不抛）
# ---------------------------------------------------------------------------


async def test_handler_exception_returns_failed_not_raise() -> None:
    async def boom(node: AgentNode, inputs: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("handler exploded")

    registry = NodeProviderRegistry()
    registry.register(
        NodeProviderSpec("coder", "TurnInput", "TurnOutput", boom, False)
    )
    runner = build_node_runner(registry, policy_id="p", run_id="r")
    result = await runner(make_node(), {})

    assert result.status is NodeStatus.FAILED
    assert result.error == {"message": "handler exploded", "type": "RuntimeError"}
    # FAILED 结果本身仍必须满足 NodeResult 契约。
    assert NodeResult.model_validate(result.model_dump(mode="json")) == result


# ---------------------------------------------------------------------------
# 5/6/7. A / B / C 三类图跑通
# ---------------------------------------------------------------------------


async def test_single_preset_graph_runs_completed() -> None:
    _spec, graph = v1_to_v2_run(
        "single",
        spec_id="spec-single",
        run_id="run-single",
        goal="目标",
        snapshot_id="snap-1",
        workspace_id="ws-1",
        session_id="sess-1",
    )
    settlement = await run_graph_with_providers(
        graph,
        run_id="run-single",
        workspace_id="ws-1",
        snapshot_id="snap-1",
        policy_id="policy-chat",
    )

    assert settlement.status == "completed"
    assert settlement.ok is True
    assert [r.node_id for r in settlement.node_results] == ["coder"]
    assert all(r.status is NodeStatus.COMPLETED for r in settlement.node_results)


async def test_fixed_preset_graph_runs_completed_with_four_nodes() -> None:
    _spec, graph = v1_to_v2_run(
        "fixed",
        spec_id="spec-fixed",
        run_id="run-fixed",
        goal="目标",
        snapshot_id="snap-1",
        workspace_id="ws-1",
        session_id="sess-1",
    )
    settlement = await run_graph_with_providers(
        graph,
        run_id="run-fixed",
        workspace_id="ws-1",
        snapshot_id="snap-1",
        policy_id="policy-chat",
    )

    assert settlement.status == "completed"
    assert len(settlement.node_results) == 4
    assert [r.node_id for r in settlement.node_results] == [
        "planner",
        "coder",
        "tester",
        "reviewer",
    ]
    assert all(r.status is NodeStatus.COMPLETED for r in settlement.node_results)


async def test_supervisor_preset_graph_runs_completed() -> None:
    _spec, graph = v1_to_v2_run(
        "supervisor",
        spec_id="spec-supervisor",
        run_id="run-supervisor",
        goal="目标",
        snapshot_id="snap-1",
        workspace_id="ws-1",
        session_id="sess-1",
    )
    assert [node.role for node in graph.nodes] == ["coordinator", "coder", "reviewer"]

    settlement = await run_graph_with_providers(
        graph,
        run_id="run-supervisor",
        workspace_id="ws-1",
        snapshot_id="snap-1",
        policy_id="policy-chat",
    )

    assert settlement.status == "completed"
    assert len(settlement.node_results) == 3
    assert [r.node_id for r in settlement.node_results] == [
        "supervisor",
        "worker",
        "reviewer",
    ]


# ---------------------------------------------------------------------------
# 8. 未知 role 进图 → 结算 failed（provider_unavailable），不抛
# ---------------------------------------------------------------------------


async def test_graph_with_unknown_role_settles_failed_closed() -> None:
    # summarizer 不在默认注册表里（默认只有五个 role）。
    node = make_node("orphan", "summarizer")
    graph = compile_single_graph(node)

    settlement = await run_graph_with_providers(
        graph,
        run_id="run-unknown",
        workspace_id="ws-1",
        snapshot_id="snap-1",
        policy_id="policy-chat",
    )

    assert settlement.status == "failed"
    assert settlement.failure_kind in {
        "provider_unavailable",
        "node_failed",
        "budget_exceeded",
    }
    assert len(settlement.node_results) == 1
    failed = settlement.node_results[0]
    assert failed.status is NodeStatus.FAILED
    assert failed.error is not None
    assert failed.error["kind"] == "provider_unavailable"


# ---------------------------------------------------------------------------
# 9. 确定性：同图两次 run，节点顺序 / 结果一致
# ---------------------------------------------------------------------------


async def test_same_graph_runs_deterministically() -> None:
    _spec, graph = v1_to_v2_run(
        "fixed",
        spec_id="spec-deterministic",
        run_id="run-det",
        goal="目标",
        snapshot_id="snap-1",
        workspace_id="ws-1",
        session_id="sess-1",
    )

    first = await run_graph_with_providers(
        graph,
        run_id="run-det",
        workspace_id="ws-1",
        snapshot_id="snap-1",
        policy_id="policy-chat",
    )
    second = await run_graph_with_providers(
        graph,
        run_id="run-det",
        workspace_id="ws-1",
        snapshot_id="snap-1",
        policy_id="policy-chat",
    )

    seq_first = [(r.node_id, r.status, r.output) for r in first.node_results]
    seq_second = [(r.node_id, r.status, r.output) for r in second.node_results]
    assert seq_first == seq_second
    assert [entry.type for entry in first.journal] == [
        entry.type for entry in second.journal
    ]


# ---------------------------------------------------------------------------
# 10. runner 不暴露 registry 变更（I8 结构性断言）
# ---------------------------------------------------------------------------


async def test_handler_receives_only_node_and_inputs_and_spec_is_frozen() -> None:
    registry = NodeProviderRegistry()
    seen: list[tuple[int, Any, Any]] = []

    async def spy(*args: Any) -> dict[str, Any]:
        seen.append((len(args), args[0], args[1]))
        return {"summary": "ok"}

    registry.register(
        NodeProviderSpec("coder", "TurnInput", "TurnOutput", spy, False)
    )
    runner = build_node_runner(registry, policy_id="p", run_id="r")
    node = make_node()
    inputs = {"run_inputs": {"goal": "g"}}

    await runner(node, inputs)

    assert len(seen) == 1
    argc, got_node, got_inputs = seen[0]
    assert argc == 2  # handler 只收到 (node, inputs)，没有 registry 之类的第三个参数
    assert got_node is node
    assert got_inputs is inputs

    # NodeProviderSpec 为 frozen：handler 无法通过 spec 篡改 role / handler。
    spec = registry.resolve("coder")
    with pytest.raises(dataclasses.FrozenInstanceError):
        spec.role = "planner"  # type: ignore[misc]


# ---------------------------------------------------------------------------
# 11. build_real_registry：5 role + coder 走注入 search_fn
# ---------------------------------------------------------------------------


def make_citation(path: str = "app/x.py") -> dict[str, Any]:
    """契约合格的引用：带 snapshot_id / artifact_hash。"""

    return {
        "path": path,
        "start_line": 1,
        "end_line": 2,
        "snapshot_id": "snap-1",
        "artifact_hash": "hash-1",
        "score": 0.9,
    }


async def test_real_registry_registers_five_roles_and_coder_calls_search_fn() -> None:
    calls: list[str] = []

    async def search_fn(query: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        calls.append(query)
        return (
            {"ok": True, "hits": [{"path": "app/x.py", "preview": "def f(): ..."}]},
            [make_citation()],
        )

    registry = build_real_registry(search_fn=search_fn)
    assert registry.roles() == (
        "planner",
        "coder",
        "tester",
        "reviewer",
        "coordinator",
    )
    assert len(registry.roles()) == 5

    runner = build_node_runner(registry, policy_id="policy-1", run_id="run-real")
    result = await runner(
        make_node("coder", "coder"), {"run_inputs": {"goal": "找 citation 支持"}}
    )

    assert result.status is NodeStatus.COMPLETED
    assert calls == ["找 citation 支持"]
    # output 含 citations（业务载荷）与 preview。
    assert result.output["result"]["citations"][0]["path"] == "app/x.py"
    assert result.output["result"]["preview"] == "app/x.py:1-2"
    # 具备 snapshot_id / artifact_hash 的引用升格为契约字段。
    assert [citation.path for citation in result.citations] == ["app/x.py"]
    assert NodeResult.model_validate(result.model_dump(mode="json")) == result


# ---------------------------------------------------------------------------
# 12. coder 降级：search 抛异常 / 无索引 → citations 为空且不抛
# ---------------------------------------------------------------------------


async def test_coder_degrades_without_raising_when_search_fails_or_missing() -> None:
    async def boom(query: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        raise RuntimeError("index down")

    handler = make_coder_handler(search_fn=boom)
    output = await handler(make_node("coder", "coder"), {"run_inputs": {"goal": "g"}})
    assert output == {"summary": "no evidence", "result": {"citations": []}}

    registry = build_real_registry(search_fn=boom)
    result = await build_node_runner(registry, policy_id="p", run_id="r")(
        make_node("coder", "coder"), {"run_inputs": {"goal": "g"}}
    )
    # 降级不是 provider 失败：handler 不抛 → COMPLETED，citations 为空。
    assert result.status is NodeStatus.COMPLETED
    assert result.error is None
    assert result.citations == []
    assert result.output["result"]["citations"] == []

    # 默认路径（无 search_fn / 无 db）：真实走 ToolPipeline，但 fail-closed 降级。
    default_output = await make_coder_handler()(make_node("coder", "coder"), {})
    assert default_output == {"summary": "no evidence", "result": {"citations": []}}


# ---------------------------------------------------------------------------
# 13. tester：注入 runner 走真实执行接口；超时 / 异常降级不抛
# ---------------------------------------------------------------------------


async def test_tester_uses_injected_runner_and_degrades_on_failure() -> None:
    seen: list[list[str]] = []

    def runner(command: list[str]) -> CommandResult:
        seen.append(list(command))
        return CommandResult(
            returncode=0,
            stdout="1\n",
            stderr="",
            duration_s=0.02,
            enforcement=Enforcement.PARTIAL,
            timed_out=False,
        )

    handler = make_tester_handler(runner=runner)
    output = await handler(make_node("tester", "tester"), {})
    assert seen == [list(DEFAULT_TEST_COMMAND)]
    assert output["result"]["returncode"] == 0
    assert output["result"]["duration_s"] == 0.02
    assert output["result"]["enforcement"] == "partial"
    assert output["summary"] == "test command exited 0"

    def timeout_runner(command: list[str]) -> CommandResult:
        return CommandResult(
            returncode=-1,
            stdout="",
            stderr="timed out",
            duration_s=10.0,
            enforcement=Enforcement.PARTIAL,
            timed_out=True,
        )

    timed_out = await make_tester_handler(runner=timeout_runner)(
        make_node("tester", "tester"), {}
    )
    assert timed_out["result"]["returncode"] == -1
    assert "timed out" in timed_out["summary"]

    def boom(command: list[str]) -> CommandResult:
        raise RuntimeError("spawn failed")

    degraded = await make_tester_handler(runner=boom)(make_node("tester", "tester"), {})
    assert degraded["result"]["returncode"] == -1
    assert degraded["result"]["enforcement"] == "not_applicable"
    assert "degraded" in degraded["summary"]
    assert "spawn failed" in degraded["summary"]


# ---------------------------------------------------------------------------
# 14. reviewer：有证据 approve / 无证据 reject
# ---------------------------------------------------------------------------


async def test_reviewer_approves_with_upstream_evidence_and_rejects_without() -> None:
    handler = make_reviewer_handler()
    node = make_node("reviewer", "reviewer")

    approved = await handler(
        node,
        {
            "upstream": {
                "coder": {
                    "citations": [make_citation()],
                    "evidence_pack_ids": [],
                    "output": {
                        "summary": "s",
                        "result": {"citations": [make_citation()]},
                    },
                }
            }
        },
    )
    assert approved["result"]["verdict"] == "approve"
    assert approved["result"]["reasons"]

    rejected = await handler(
        node,
        {
            "upstream": {
                "coder": {
                    "citations": [],
                    "evidence_pack_ids": [],
                    "output": {"result": {"citations": []}},
                }
            }
        },
    )
    assert rejected["result"]["verdict"] == "reject"
    assert "no upstream citations or evidence_pack_ids" in rejected["result"]["reasons"]

    # evidence_pack_ids 非空同样 approve（两条证据通道都覆盖）。
    packed = await handler(
        node,
        {
            "upstream": {
                "planner": {
                    "citations": [],
                    "evidence_pack_ids": ["pack-1"],
                    "output": {},
                }
            }
        },
    )
    assert packed["result"]["verdict"] == "approve"

    # 无 upstream（首节点 / 单节点图）→ reject，且不抛。
    empty = await handler(node, {})
    assert empty["result"]["verdict"] == "reject"


# ---------------------------------------------------------------------------
# 15. A/B/C 三类图用 build_real_registry 跑通
# ---------------------------------------------------------------------------


async def test_real_registry_runs_abc_graphs_completed() -> None:
    async def search_fn(query: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
        return (
            {"ok": True, "hits": [{"path": "app/x.py", "preview": "def f(): ..."}]},
            [make_citation()],
        )

    registry = build_real_registry(search_fn=search_fn)
    cases = (
        ("single", ["coder"]),
        ("fixed", ["planner", "coder", "tester", "reviewer"]),
        ("supervisor", ["supervisor", "worker", "reviewer"]),
    )

    for mode, expected_nodes in cases:
        _spec, graph = v1_to_v2_run(
            mode,
            spec_id=f"spec-real-{mode}",
            run_id=f"run-real-{mode}",
            goal="目标",
            snapshot_id="snap-1",
            workspace_id="ws-1",
            session_id="sess-1",
        )
        settlement = await run_graph_with_providers(
            graph,
            run_id=f"run-real-{mode}",
            workspace_id="ws-1",
            snapshot_id="snap-1",
            policy_id="policy-chat",
            registry=registry,
            inputs={"goal": "接入真实 handler"},
        )

        assert settlement.status == "completed", mode
        assert settlement.ok is True
        assert [r.node_id for r in settlement.node_results] == expected_nodes
        assert all(
            r.status is NodeStatus.COMPLETED for r in settlement.node_results
        ), mode

        reviewers = [r for r in settlement.node_results if r.node_id == "reviewer"]
        if reviewers:
            assert reviewers[0].output["result"]["verdict"] == "approve"


# ---------------------------------------------------------------------------
# 16. planner：确定性 + 注入失败回退
# ---------------------------------------------------------------------------


async def test_planner_is_deterministic_and_degrades_when_hook_fails() -> None:
    node = make_node("planner", "planner")
    handler = make_planner_handler()

    first = await handler(node, {"run_inputs": {"goal": "接入真实 handler"}})
    second = await handler(node, {"run_inputs": {"goal": "接入真实 handler"}})
    assert first == second
    assert first["result"]["goal"] == "接入真实 handler"
    assert first["result"]["steps"][0] == "restate goal: 接入真实 handler"
    assert len(first["result"]["steps"]) == 6

    async def boom(goal: str) -> list[str]:
        raise RuntimeError("planner hook down")

    degraded = await make_planner_handler(planner=boom)(
        node, {"run_inputs": {"goal": "g"}}
    )
    assert degraded["result"]["steps"][0] == "restate goal: g"

    injected = await make_planner_handler(planner=lambda goal: ["only step"])(
        node, {"run_inputs": {"goal": "g"}}
    )
    assert injected["result"]["steps"] == ["only step"]


# ---------------------------------------------------------------------------
# 17. reviewer 进阶：结构化 severity 判定与测试硬证据阻断
# ---------------------------------------------------------------------------


async def test_reviewer_blocks_on_failed_upstream_test_hard_evidence() -> None:
    """硬测试证据阻断：即使有 citations，若上游 tester 执行失败（exit code != 0），必判 reject。"""
    handler = make_reviewer_handler()
    node = make_node("reviewer", "reviewer")

    inputs = {
        "upstream": {
            "coder": {
                "citations": [make_citation()],
                "evidence_pack_ids": [],
                "output": {"result": {"citations": [make_citation()]}},
            },
            "tester": {
                "output": {
                    "result": {
                        "returncode": 1,
                        "ok": False,
                        "timed_out": False,
                        "enforcement": "partial",
                    }
                }
            },
        }
    }

    res = await handler(node, inputs)
    result = res["result"]
    assert result["verdict"] == "reject"
    assert result["passed"] is False
    assert result["severity"] == "BLOCKER"
    assert any(i["category"] == "test_failure" and i["severity"] == "BLOCKER" for i in result["issues"])
    assert result["evidence_summary"]["tests_passed"] is False


async def test_reviewer_allows_minor_and_nit_without_false_positives() -> None:
    """消除子串误杀：包含 'nullable' 或 'style' 字样但只是 NIT/MINOR 软建议时，必须 approve。"""
    async def review_policy(evidence: dict[str, Any]) -> dict[str, Any]:
        return {
            "issues": [
                {
                    "severity": "NIT",
                    "category": "style",
                    "message": "Consider renaming nullable field 'description' to 'optional_desc'",
                },
                {
                    "severity": "MINOR",
                    "category": "docstring",
                    "message": "Missing docstring on helper function",
                },
            ],
            "reasons": ["minor style improvements suggested"],
        }

    handler = make_reviewer_handler(reviewer=review_policy)
    node = make_node("reviewer", "reviewer")

    inputs = {
        "upstream": {
            "coder": {
                "citations": [make_citation()],
                "evidence_pack_ids": [],
                "output": {"result": {"citations": [make_citation()]}},
            },
            "tester": {
                "output": {
                    "result": {
                        "returncode": 0,
                        "ok": True,
                        "timed_out": False,
                        "enforcement": "full",
                    }
                }
            },
        }
    }

    res = await handler(node, inputs)
    result = res["result"]
    # 关键：不再因为包含 'nullable' 或 'style' 关键字而被误杀为 reject！
    assert result["verdict"] == "approve"
    assert result["passed"] is True
    assert result["severity"] == "MINOR"
    assert len(result["issues"]) == 2
    assert result["evidence_summary"]["tests_passed"] is True


async def test_reviewer_rejects_on_major_issues() -> None:
    """逻辑缺陷 MAJOR 级别正确阻断合并。"""
    async def review_policy(evidence: dict[str, Any]) -> dict[str, Any]:
        return {
            "issues": [
                {
                    "severity": "MAJOR",
                    "category": "logic_error",
                    "message": "User balance check does not account for pending transactions",
                }
            ],
            "reasons": ["unhandled race condition detected"],
        }

    handler = make_reviewer_handler(reviewer=review_policy)
    node = make_node("reviewer", "reviewer")

    inputs = {
        "upstream": {
            "coder": {
                "citations": [make_citation()],
                "evidence_pack_ids": [],
                "output": {"result": {"citations": [make_citation()]}},
            }
        }
    }

    res = await handler(node, inputs)
    result = res["result"]
    assert result["verdict"] == "reject"
    assert result["passed"] is False
    assert result["severity"] == "MAJOR"
    assert any(i["category"] == "logic_error" for i in result["issues"])


