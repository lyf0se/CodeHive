"""Harness v2 H4 第三刀 · v1 四臂 → preset 映射测试。

纯本地：无 DB、无网络、无 skip。覆盖：

1. 四臂 + ``multi`` 别名 + 大小写/空白归一化 → preset 正确、节点数/角色符合映射定义；
2. 未知 mode → ``ValueError``；
3. 每个映射 ``build_run_spec → compile_spec`` 成功（``RunSpec.model_validate`` +
   ``compile_spec`` 不抛），节点拓扑符合预期顺序；
4. ``spec_hash`` 对同 mode 两次构建一致；不同 mode 不同；
5. ``v1_to_v2_run`` 返回 ``(RunSpec, CompiledGraph)`` 且 ``graph.hash == spec_hash(spec)``；
6. fixture 一致性：``run_v1_presets.json`` 的全部 mode 都被映射表覆盖（防漂移）。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.harness.contracts import RunPreset, RunSpec
from app.harness.graph_compiler import CompiledGraph, compile_spec, spec_hash
from app.harness.presets import (
    PresetMapping,
    build_run_spec,
    map_agent_mode,
    v1_to_v2_run,
)

FIXTURES = Path(__file__).parent / "fixtures" / "harness_v2"

# 各 mode 的期望形状：preset、node_id 序列（按声明序）、每节点 role、边集合。
EXPECTED_SHAPES: dict[str, dict] = {
    "single": {
        "preset": RunPreset.SINGLE,
        "node_ids": ("coder",),
        "roles": ("coder",),
        "edge_pairs": set(),
        "escalation_nodes": set(),
    },
    "direct": {
        "preset": RunPreset.DIRECT,
        "node_ids": ("planner", "coder"),
        "roles": ("planner", "coder"),
        "edge_pairs": {("planner", "coder")},
        "escalation_nodes": set(),
    },
    "fixed": {
        "preset": RunPreset.FIXED,
        "node_ids": ("planner", "coder", "tester", "reviewer"),
        "roles": ("planner", "coder", "tester", "reviewer"),
        "edge_pairs": {
            ("planner", "coder"),
            ("planner", "tester"),
            ("coder", "reviewer"),
            ("tester", "reviewer"),
        },
        "escalation_nodes": set(),
    },
    "supervisor": {
        "preset": RunPreset.SUPERVISOR,
        "node_ids": ("supervisor", "worker", "reviewer"),
        "roles": ("coordinator", "coder", "reviewer"),
        "edge_pairs": {("supervisor", "worker"), ("worker", "reviewer")},
        "escalation_nodes": {"supervisor"},
    },
    "dynamic": {
        "preset": RunPreset.DYNAMIC,
        "node_ids": ("planner",),
        "roles": ("planner",),
        "edge_pairs": set(),
        "escalation_nodes": {"planner"},
    },
}

# v1 四臂（含 multi 别名）；dynamic 是 v2 占位，不属于 v1 benchmark 臂。
V1_MODES = ["single", "direct", "fixed", "multi", "supervisor"]
ALL_MODES = V1_MODES + ["dynamic"]


def assert_shape(mapping: PresetMapping, mode: str) -> None:
    """断言映射的 preset、节点数/角色/escalation 与期望形状一致。

    ``multi`` 是 ``fixed`` 的别名，形状键归一到 ``fixed``。
    """

    expected = EXPECTED_SHAPES["fixed" if mode == "multi" else mode]
    assert mapping.preset is expected["preset"]
    assert tuple(node.node_id for node in mapping.nodes) == expected["node_ids"]
    assert tuple(node.role for node in mapping.nodes) == expected["roles"]
    assert {
        (edge["from"], edge["to"]) for edge in mapping.edges
    } == expected["edge_pairs"]
    escalating = {
        node.node_id for node in mapping.nodes if node.can_escalate
    }
    assert escalating == expected["escalation_nodes"]
    # 固定策略：human_gate 全 False、execution_policy 占位、budget 占位、
    # evidence_policy 按角色（planner/supervisor/coordinator=optional，其余 required）。
    for node in mapping.nodes:
        assert node.human_gate is False
        assert node.execution_policy == "policy-chat"
        assert node.budget == {"max_attempts": 1}
        optional_roles = {"planner", "supervisor", "coordinator"}
        if node.role in optional_roles:
            assert node.evidence_policy == "optional"
        else:
            assert node.evidence_policy == "required"


# --------------------------------------------------------------------- 1. 映射


@pytest.mark.parametrize("mode", ALL_MODES)
def test_map_agent_mode_shape(mode: str) -> None:
    mapping = map_agent_mode(mode)
    assert_shape(mapping, mode)
    # ``multi`` 是 fixed 的别名：映射结果与 fixed 完全一致（notes 除外）。
    if mode == "multi":
        fixed = map_agent_mode("fixed")
        assert mapping.preset is fixed.preset
        assert mapping.nodes == fixed.nodes
        assert mapping.edges == fixed.edges


@pytest.mark.parametrize(
    ("raw", "canonical"),
    [
        ("  SINGLE  ", "single"),
        ("Direct", "direct"),
        ("\tMulti\n", "fixed"),
        ("SUPERVISOR ", "supervisor"),
        ("Dynamic", "dynamic"),
    ],
)
def test_map_agent_mode_normalizes_case_and_whitespace(raw: str, canonical: str) -> None:
    mapping = map_agent_mode(raw)
    assert_shape(mapping, canonical)
    assert mapping.agent_mode == canonical


# ----------------------------------------------------------------- 2. 未知 mode


@pytest.mark.parametrize("bad", ["unknown", "", "   ", "SINGLEx", "multi ", "multi_"])
def test_map_agent_mode_unknown_raises(bad: str) -> None:
    # ``"multi "`` 归一化后是合法的 fixed，因此从坏值列表中排除它造成的误读：
    # 这里显式区分：空白归一化后的合法值不应抛错。
    if bad.strip().lower() == "multi":
        map_agent_mode(bad)  # 不抛
        return
    with pytest.raises(ValueError, match="unknown agent_mode"):
        map_agent_mode(bad)


def test_map_agent_mode_error_message_contains_input() -> None:
    with pytest.raises(ValueError) as excinfo:
        map_agent_mode("does-not-exist")
    assert "does-not-exist" in str(excinfo.value)


# ---------------------------------------------------- 3. build + compile 兼容


@pytest.mark.parametrize("mode", ALL_MODES)
def test_build_run_spec_and_compile_success(mode: str) -> None:
    mapping = map_agent_mode(mode)
    spec = build_run_spec(mapping, spec_id=f"spec-{mode}", run_id=f"run-{mode}", goal="修复登录缺陷")
    # RunSpec.model_validate 已在 build_run_spec 内部往返；这里再显式验证一次。
    validated = RunSpec.model_validate(spec.model_dump(mode="json"))
    assert validated is not None
    graph = compile_spec(spec)
    assert graph.spec_id == spec.spec_id
    # 拓扑序：依赖必须出现在被依赖者之后。
    order = [node.node_id for node in graph.nodes]
    for edge in spec.edges:
        assert order.index(edge["from"]) < order.index(edge["to"])
    # 有效依赖对 = edges 与 depends_on 的并集，与映射的边集合一致。
    assert set(graph.edges) == EXPECTED_SHAPES["fixed" if mode == "multi" else mode][
        "edge_pairs"
    ]
    # v1 四臂无人工门：approval_gates 恒为空。
    assert spec.approval_gates == []


def test_fixed_join_all_on_reviewer_fanin() -> None:
    mapping = map_agent_mode("fixed")
    spec = build_run_spec(mapping, spec_id="spec-fixed", run_id="run-fixed", goal="目标")
    by_id = {node.node_id: node for node in spec.nodes}
    # coder/tester/reviewer 及其余节点 join 均为默认 all（本刀口径）。
    assert all(node.join == "all" for node in spec.nodes)
    # reviewer 汇聚两路输入。
    assert set(by_id["reviewer"].depends_on) == {"coder", "tester"}


def test_supervisor_worker_is_placeholder_coder() -> None:
    mapping = map_agent_mode("supervisor")
    spec = build_run_spec(mapping, spec_id="spec-sup", run_id="run-sup", goal="目标")
    by_id = {node.node_id: node for node in spec.nodes}
    assert by_id["supervisor"].role == "coordinator"
    assert by_id["supervisor"].can_escalate is True
    assert by_id["worker"].role == "coder"
    assert set(by_id["worker"].depends_on) == {"supervisor"}
    assert by_id["reviewer"].can_escalate is False


# ----------------------------------------------------------------- 4. spec_hash


def test_spec_hash_stable_for_same_mode() -> None:
    first = build_run_spec(
        map_agent_mode("fixed"), spec_id="spec-h", run_id="run-h", goal="目标"
    )
    second = build_run_spec(
        map_agent_mode("fixed"), spec_id="spec-h", run_id="run-h", goal="目标"
    )
    assert spec_hash(first) == spec_hash(second)


def test_spec_hash_differs_across_modes() -> None:
    # ``multi`` 是 fixed 的别名，映射产物与 fixed 完全一致，哈希必然相同；
    # 断言对象是 5 个规范 mode（single/direct/fixed/supervisor/dynamic）。
    canonical_modes = ["single", "direct", "fixed", "supervisor", "dynamic"]
    hashes = set()
    for mode in canonical_modes:
        spec = build_run_spec(
            map_agent_mode(mode), spec_id="spec-x", run_id="run-x", goal="目标"
        )
        hashes.add(spec_hash(spec))
    assert len(hashes) == len(canonical_modes)


# --------------------------------------------------------------- 5. v1_to_v2_run


@pytest.mark.parametrize("mode", ALL_MODES)
def test_v1_to_v2_run_returns_spec_and_graph(mode: str) -> None:
    spec, graph = v1_to_v2_run(
        mode, spec_id=f"spec-{mode}", run_id=f"run-{mode}", goal="目标"
    )
    assert isinstance(spec, RunSpec)
    assert isinstance(graph, CompiledGraph)
    assert graph.hash == spec_hash(spec)


def test_v1_to_v2_run_routes_identity_kwargs() -> None:
    spec, graph = v1_to_v2_run(
        "single",
        spec_id="spec-route",
        run_id="run-route",
        goal="目标",
        snapshot_id="snap-1",
        workspace_id="ws-1",
        session_id="sess-1",
        global_budget={"max_nodes": 8, "max_tokens": 1000},
    )
    assert spec.snapshot_id == "snap-1"
    assert spec.workspace_id == "ws-1"
    assert spec.session_id == "sess-1"
    assert spec.global_budget == {"max_nodes": 8, "max_tokens": 1000}
    assert graph.hash == spec_hash(spec)


def test_v1_to_v2_run_requires_run_id() -> None:
    # 缺 run_id：build_run_spec 的 keyword-only 形参直接报 TypeError。
    with pytest.raises(TypeError, match="run_id"):
        v1_to_v2_run("single", spec_id="spec-no-run", goal="目标")


# ----------------------------------------------------------- 6. fixture 一致性


def test_fixture_modes_are_covered_by_mapping() -> None:
    """run_v1_presets.json 的全部 mode（含 aliases）都能映射，防漂移。"""

    payload = json.loads((FIXTURES / "run_v1_presets.json").read_text("utf-8"))
    assert payload["schema"] == "codehive.run.v1.presets"
    covered: list[str] = []
    for preset in payload["presets"]:
        mode = preset["name"]
        mapping = map_agent_mode(mode)
        assert_shape(mapping, mode)
        covered.append(mode)
        for alias in preset.get("aliases", []):
            alias_mapping = map_agent_mode(alias)
            assert alias_mapping.preset is mapping.preset
            assert alias_mapping.nodes == mapping.nodes
            covered.append(alias)
    # v1 四臂必须全部被覆盖。
    assert set(covered) >= {"single", "direct", "fixed", "multi", "supervisor"}


def test_fixture_v1_arms_are_all_mappable() -> None:
    """fixture 里标了 v1_benchmark_arm 的每个 preset 都能 build+compile。"""

    payload = json.loads((FIXTURES / "run_v1_presets.json").read_text("utf-8"))
    arms = [p for p in payload["presets"] if p.get("v1_benchmark_arm")]
    assert len(arms) == 4
    for preset in arms:
        spec, graph = v1_to_v2_run(
            preset["name"],
            spec_id=f"spec-{preset['name']}",
            run_id=f"run-{preset['name']}",
            goal="benchmark 目标",
        )
        assert graph.hash == spec_hash(spec)
