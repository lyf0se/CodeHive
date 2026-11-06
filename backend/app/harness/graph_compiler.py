"""Harness v2 H4 第一刀 · GraphCompiler（纯 harness 层静态编译）。

本模块只做**纯内存、纯策略级**的 RunSpec 编译与校验：

- 不调用 LLM / FS / Docker / DB，不发网络请求；
- 不修改 ``contracts.py``，只消费 ``RunSpec`` / ``AgentNode``；
- 拒绝理由的 ``reason`` 前缀取自 docs/25 §11.3 的失败分类（``graph_invalid`` /
  ``schema_invalid`` / ``policy_too_weak`` / ``budget_exceeded``），便于测试稳定断言。

编译产物 ``CompiledGraph`` 是运行引擎的只读输入：节点按 ``(depth, node_id)`` 排序，
保证同一 RunSpec 重复编译得到完全一致的节点序与 ``hash``。``hash`` 复用
``spec_hash(spec)``（规范化 JSON 的 sha256），用作 benchmark 的 ``spec_hash`` 口径。

真实边界（本刀不声称 H4 Phase 完成）：

- 未接真实 provider / orchestrator / supervisor，未做 v1 四臂兼容；
- ``CompiledNode.agent_node`` 保留完整契约节点（``repr=False`` / ``compare=False``），
  使 ``RunEngineCore.node_runner`` 拿到的是真实 ``AgentNode`` 而不是重建的占位对象；
  该字段不参与节点序、`hash` 与编译产物比较。
"""

from __future__ import annotations

import hashlib
import heapq
import json
from dataclasses import dataclass, field
from typing import NoReturn

from app.harness.contracts import AgentNode, RunPreset, RunSpec

GRAPH_INVALID = "graph_invalid"
SCHEMA_INVALID = "schema_invalid"
POLICY_TOO_WEAK = "policy_too_weak"
BUDGET_EXCEEDED = "budget_exceeded"

_JOIN_KINDS = frozenset({"all", "any", "quorum"})
_STANDALONE_ROLES = frozenset({"human_gate", "applier"})


class GraphCompilationError(ValueError):
    """GraphCompiler 的稳定拒绝异常。

    消息格式固定为 ``"{reason}: {detail}"``；``reason`` 从消息前缀解析，
    保证调用方（和测试）可以只依赖前缀做分类。
    """

    def __init__(self, message: str) -> None:
        self.reason, _, self.detail = message.partition(": ")
        super().__init__(message)


def _fail(reason: str, detail: str) -> NoReturn:
    raise GraphCompilationError(f"{reason}: {detail}")


@dataclass(frozen=True)
class CompiledNode:
    """编译后的节点投影：只保留调度 / 策略需要的字段。"""

    node_id: str
    role: str
    depends_on: tuple[str, ...]
    depth: int
    allowed_tools: tuple[str, ...]
    evidence_policy: str
    budget: dict[str, int]
    join: str
    human_gate: bool
    can_escalate: bool
    # 完整契约节点，供 RunEngineCore 传给 node_runner；不参与比较 / hash / 节点序。
    agent_node: AgentNode = field(repr=False, compare=False)


@dataclass(frozen=True)
class CompiledGraph:
    """编译产物：拓扑序稳定、可重复哈希。"""

    spec_id: str
    nodes: tuple[CompiledNode, ...]
    edges: tuple[tuple[str, str], ...]
    max_depth: int
    hash: str


def spec_hash(spec: RunSpec) -> str:
    """对 ``model_dump(mode="json")`` 的规范化 JSON 求 sha256（小写 hex）。"""

    canonical = json.dumps(
        spec.model_dump(mode="json"),
        ensure_ascii=False,
        separators=(",", ":"),
        sort_keys=True,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _effective_dependencies(spec: RunSpec) -> dict[str, tuple[str, ...]]:
    """把 ``depends_on`` 与 ``edges`` 取并集，作为有效依赖（去重、排序）。"""

    dependencies: dict[str, set[str]] = {
        node.node_id: set(node.depends_on) for node in spec.nodes
    }
    declared = set(dependencies)
    for node in spec.nodes:
        unknown = sorted(set(node.depends_on) - declared)
        if unknown:
            _fail(
                GRAPH_INVALID,
                f"depends_on references undeclared nodes on {node.node_id!r}: {unknown}",
            )
    for edge in spec.edges:
        source = edge.get("from")
        target = edge.get("to")
        if source not in declared or target not in declared:
            _fail(
                GRAPH_INVALID,
                f"edge references undeclared node: {source!r} -> {target!r}",
            )
        dependencies[target].add(source)
    return {node_id: tuple(sorted(deps)) for node_id, deps in dependencies.items()}


def _depths_and_order(
    dependencies: dict[str, tuple[str, ...]],
) -> tuple[dict[str, int], int]:
    """Kahn 拓扑排序 + 最长路径深度；有环则拒绝。

    深度从 1 开始（根节点 depth=1），与 docs/25 §5.7 的 ``max_depth`` 同口径。
    """

    indegree = {node_id: len(deps) for node_id, deps in dependencies.items()}
    dependents: dict[str, list[str]] = {node_id: [] for node_id in dependencies}
    for node_id, deps in dependencies.items():
        for dependency in deps:
            dependents[dependency].append(node_id)
    for targets in dependents.values():
        targets.sort()

    ready = [node_id for node_id, degree in indegree.items() if degree == 0]
    heapq.heapify(ready)
    depth = {node_id: 1 for node_id in ready}
    visited: list[str] = []
    while ready:
        current = heapq.heappop(ready)
        visited.append(current)
        for target in dependents[current]:
            indegree[target] -= 1
            depth[target] = max(depth.get(target, 1), depth[current] + 1)
            if indegree[target] == 0:
                heapq.heappush(ready, target)

    if len(visited) != len(dependencies):
        cycle_nodes = sorted(
            node_id for node_id, degree in indegree.items() if degree > 0
        )
        _fail(GRAPH_INVALID, "cycle detected among nodes: " + ", ".join(cycle_nodes))

    return depth, max(depth.values(), default=0)


def _ancestors(node_id: str, dependencies: dict[str, tuple[str, ...]]) -> set[str]:
    seen: set[str] = set()
    stack = list(dependencies[node_id])
    while stack:
        current = stack.pop()
        if current in seen:
            continue
        seen.add(current)
        stack.extend(dependencies[current])
    return seen


def _check_node_count(spec: RunSpec, max_nodes: int) -> None:
    if len(spec.nodes) > max_nodes:
        _fail(
            BUDGET_EXCEEDED,
            f"node count {len(spec.nodes)} exceeds max_nodes={max_nodes}",
        )


def _check_node_fields(
    spec: RunSpec,
    *,
    known_schemas: set[str] | None,
    known_tools: set[str] | None,
) -> None:
    if known_schemas is not None:
        for node in spec.nodes:
            for field_name, schema in (
                ("input_schema", node.input_schema),
                ("output_schema", node.output_schema),
            ):
                if schema not in known_schemas:
                    _fail(
                        SCHEMA_INVALID,
                        f"unknown {field_name} {schema!r} on node {node.node_id!r}",
                    )
    if known_tools is not None:
        for node in spec.nodes:
            unknown = sorted(set(node.allowed_tools) - known_tools)
            if unknown:
                _fail(
                    SCHEMA_INVALID,
                    f"unknown allowed_tools {unknown} on node {node.node_id!r}",
                )
    for node in spec.nodes:
        if node.join not in _JOIN_KINDS:
            _fail(
                SCHEMA_INVALID,
                f"invalid join {node.join!r} on node {node.node_id!r}"
                " (expected all/any/quorum)",
            )


def _check_budgets(spec: RunSpec) -> None:
    for node in spec.nodes:
        negative = sorted(key for key, value in node.budget.items() if value < 0)
        if negative:
            _fail(
                BUDGET_EXCEEDED,
                f"negative budget fields {negative} on node {node.node_id!r}",
            )
    negative_global = sorted(
        key for key, value in spec.global_budget.items() if value < 0
    )
    if negative_global:
        _fail(
            BUDGET_EXCEEDED,
            f"negative global_budget fields {negative_global}",
        )


def _check_applier_gates(
    spec: RunSpec, dependencies: dict[str, tuple[str, ...]]
) -> None:
    gate_ids = {
        node.node_id
        for node in spec.nodes
        if node.role == "human_gate" or node.human_gate
    }
    appliers = [node.node_id for node in spec.nodes if node.role == "applier"]
    if not appliers:
        return
    if not gate_ids:
        _fail(
            GRAPH_INVALID,
            "applier nodes require a human_gate node in the graph",
        )
    for applier in appliers:
        if not (gate_ids & _ancestors(applier, dependencies)):
            _fail(
                POLICY_TOO_WEAK,
                f"applier {applier!r} is not gated by a human_gate ancestor",
            )


def _check_preset(spec: RunSpec) -> None:
    if spec.preset is RunPreset.SINGLE:
        if len(spec.nodes) != 1:
            _fail(
                GRAPH_INVALID,
                f"preset=single requires exactly one node, got {len(spec.nodes)}",
            )
        role = spec.nodes[0].role
        if role in _STANDALONE_ROLES:
            _fail(
                GRAPH_INVALID,
                f"preset=single cannot compile role {role!r}"
                " (human_gate/applier require a multi-node graph)",
            )


def compile_spec(
    spec: RunSpec,
    *,
    known_schemas: set[str] | None = None,
    known_tools: set[str] | None = None,
    max_nodes: int = 32,
    max_depth: int = 6,
) -> CompiledGraph:
    """编译并静态校验 RunSpec；任何一条违反都以稳定 ``reason`` 前缀拒绝。

    ``known_schemas`` / ``known_tools`` 为 ``None`` 时跳过对应注册表校验（纯策略级
    默认）；深度从 1 开始计数，超过 ``max_depth`` 即拒绝。
    """

    if max_nodes < 1:
        raise ValueError("max_nodes must be >= 1")
    if max_depth < 1:
        raise ValueError("max_depth must be >= 1")
    if not spec.nodes:
        _fail(GRAPH_INVALID, "graph has no nodes")

    identifiers = [node.node_id for node in spec.nodes]
    if len(identifiers) != len(set(identifiers)):
        duplicated = sorted(
            {node_id for node_id in identifiers if identifiers.count(node_id) > 1}
        )
        _fail(GRAPH_INVALID, f"duplicate node_id values: {duplicated}")

    _check_node_count(spec, max_nodes)
    dependencies = _effective_dependencies(spec)
    _check_node_fields(
        spec,
        known_schemas=known_schemas,
        known_tools=known_tools,
    )
    _check_budgets(spec)
    depth, max_depth_found = _depths_and_order(dependencies)
    if max_depth_found > max_depth:
        _fail(
            BUDGET_EXCEEDED,
            f"graph depth {max_depth_found} exceeds max_depth={max_depth}",
        )
    _check_applier_gates(spec, dependencies)
    _check_preset(spec)

    nodes = tuple(
        CompiledNode(
            node_id=node.node_id,
            role=node.role,
            depends_on=dependencies[node.node_id],
            depth=depth[node.node_id],
            allowed_tools=tuple(sorted(node.allowed_tools)),
            evidence_policy=node.evidence_policy,
            budget=dict(node.budget),
            join=node.join,
            human_gate=node.human_gate,
            can_escalate=node.can_escalate,
            agent_node=node.model_copy(deep=True),
        )
        for node in sorted(
            spec.nodes, key=lambda item: (depth[item.node_id], item.node_id)
        )
    )
    edges = tuple(
        sorted(
            {
                (source, node_id)
                for node_id, sources in dependencies.items()
                for source in sources
            }
        )
    )
    return CompiledGraph(
        spec_id=spec.spec_id,
        nodes=nodes,
        edges=edges,
        max_depth=max_depth_found,
        hash=spec_hash(spec),
    )
