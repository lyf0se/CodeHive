"""Harness v2 H4 第三刀 · v1 四臂 → RunSpec.preset 映射 + 兼容层（纯函数层）。

本模块是 ``agent_mode → RunSpec（preset + 节点图）`` 的**纯映射层**：

- 只消费 ``contracts.py`` 的 ``RunPreset`` / ``AgentNode`` / ``RunSpec`` 与
  ``graph_compiler.py`` 的 ``compile_spec``，不修改任何既有文件；
- 不接运行时：``orchestrator`` / ``supervisor`` / ``api/*`` 的现有编排行为不变，
  本层为后续「orchestrator 改为 RunSpec provider」准备语言；
- v1 四臂口径以 ``tests/fixtures/harness_v2/run_v1_presets.json`` 为权威：
  ``single`` / ``direct`` / ``fixed``（别名 ``multi``）/ ``supervisor``；
  ``dynamic`` 是 v2 预设的占位映射（受限 DSL 属 H6）。

每个映射都必须能被 ``compile_spec`` 成功编译（``tests/test_harness_v2_presets.py``
对每个映射做 ``RunSpec.model_validate`` + ``compile_spec`` 的真实验证）。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.harness.contracts import AgentNode, RunPreset, RunSpec
from app.harness.graph_compiler import CompiledGraph, compile_spec

#: v1 四臂无人工门/无真实执行策略注册表，所有节点用同一占位 execution_policy。
_EXECUTION_POLICY_PLACEHOLDER = "policy-chat"
#: 节点级预算占位：与 RunEngineCore 的重试上限口径一致（默认 1 次尝试）。
_NODE_BUDGET = {"max_attempts": 1}
#: 占位 schema 名：真实 schema 注册表（Typed Edge 校验）属后续切片。
_INPUT_SCHEMA = "TurnInput"
_OUTPUT_SCHEMA = "TurnOutput"
#: 全局预算占位，字段名对齐 docs/25 §5.7。
_DEFAULT_GLOBAL_BUDGET = {
    "max_nodes": 32,
    "max_tokens": 200000,
    "max_wall_time_sec": 1800,
    "max_tool_calls": 200,
    "max_fanout": 4,
    "max_depth": 6,
}

#: v1 benchmark 口径里的 ``multi`` 是 ``fixed`` 的别名（见 run_v1_presets.json）。
_MODE_ALIASES = {"multi": "fixed"}


def _node(
    node_id: str,
    role: str,
    *,
    depends_on: tuple[str, ...] = (),
    allowed_tools: tuple[str, ...] = (),
    evidence_policy: str,
    can_escalate: bool = False,
) -> AgentNode:
    """按本刀的占位策略构造一个 ``AgentNode``。"""

    return AgentNode(
        node_id=node_id,
        role=role,  # type: ignore[arg-type]
        depends_on=list(depends_on),
        input_schema=_INPUT_SCHEMA,
        output_schema=_OUTPUT_SCHEMA,
        allowed_tools=list(allowed_tools),
        evidence_policy=evidence_policy,  # type: ignore[arg-type]
        execution_policy=_EXECUTION_POLICY_PLACEHOLDER,
        budget=dict(_NODE_BUDGET),
        retry={},
        join="all",
        human_gate=False,
        can_escalate=can_escalate,
    )


def _edge(source: str, target: str) -> dict[str, str]:
    return {"from": source, "to": target}


@dataclass(frozen=True)
class PresetMapping:
    """一个 ``agent_mode`` 到 v2 preset 图的不可变映射。

    除任务要求的五个字段外，附带 ``snapshot_id`` / ``workspace_id`` /
    ``session_id``：``map_agent_mode`` 接收它们、``build_run_spec`` 消费它们
    （``RunSpec`` 契约需要这三个身份字段），因此存放在映射上以保持两个函数
    签名与任务口径一致。
    """

    agent_mode: str
    preset: RunPreset
    nodes: tuple[AgentNode, ...]
    edges: tuple[dict[str, str], ...]
    notes: str
    snapshot_id: str = "snapshot"
    workspace_id: str = "workspace"
    session_id: str = "session"


def _map_single(
    *, snapshot_id: str, workspace_id: str, session_id: str
) -> PresetMapping:
    return PresetMapping(
        agent_mode="single",
        preset=RunPreset.SINGLE,
        nodes=(
            _node(
                "coder",
                "coder",
                allowed_tools=("read_file", "write_file"),
                evidence_policy="required",
            ),
        ),
        edges=(),
        notes="v1 single 臂：单 coder 直接产出，无规划与审查。",
        snapshot_id=snapshot_id,
        workspace_id=workspace_id,
        session_id=session_id,
    )


def _map_direct(
    *, snapshot_id: str, workspace_id: str, session_id: str
) -> PresetMapping:
    nodes = (
        _node(
            "planner",
            "planner",
            allowed_tools=("read_file",),
            evidence_policy="optional",
        ),
        _node(
            "coder",
            "coder",
            depends_on=("planner",),
            allowed_tools=("read_file", "write_file"),
            evidence_policy="required",
        ),
    )
    return PresetMapping(
        agent_mode="direct",
        preset=RunPreset.DIRECT,
        nodes=nodes,
        edges=(_edge("planner", "coder"),),
        notes="v1 direct 臂：固定 planner → coder 流水线，无 reviewer 返工。",
        snapshot_id=snapshot_id,
        workspace_id=workspace_id,
        session_id=session_id,
    )


def _map_fixed(
    *, snapshot_id: str, workspace_id: str, session_id: str
) -> PresetMapping:
    nodes = (
        _node(
            "planner",
            "planner",
            allowed_tools=("read_file",),
            evidence_policy="optional",
        ),
        _node(
            "coder",
            "coder",
            depends_on=("planner",),
            allowed_tools=("read_file", "write_file"),
            evidence_policy="required",
        ),
        _node(
            "tester",
            "tester",
            depends_on=("planner",),
            allowed_tools=("run_tests",),
            evidence_policy="required",
        ),
        _node(
            "reviewer",
            "reviewer",
            depends_on=("coder", "tester"),
            allowed_tools=("read_file",),
            evidence_policy="required",
        ),
    )
    return PresetMapping(
        agent_mode="fixed",
        preset=RunPreset.FIXED,
        nodes=nodes,
        edges=(
            _edge("planner", "coder"),
            _edge("planner", "tester"),
            _edge("coder", "reviewer"),
            _edge("tester", "reviewer"),
        ),
        notes="v1 fixed 臂（别名 multi）：planner → [coder, tester] → reviewer，join=all。",
        snapshot_id=snapshot_id,
        workspace_id=workspace_id,
        session_id=session_id,
    )


def _map_supervisor(
    *, snapshot_id: str, workspace_id: str, session_id: str
) -> PresetMapping:
    nodes = (
        _node(
            "supervisor",
            "coordinator",
            allowed_tools=("read_file",),
            evidence_policy="optional",
            can_escalate=True,
        ),
        _node(
            "worker",
            "coder",
            depends_on=("supervisor",),
            allowed_tools=("read_file", "write_file"),
            evidence_policy="required",
        ),
        _node(
            "reviewer",
            "reviewer",
            depends_on=("worker",),
            allowed_tools=("read_file",),
            evidence_policy="required",
        ),
    )
    return PresetMapping(
        agent_mode="supervisor",
        preset=RunPreset.SUPERVISOR,
        nodes=nodes,
        edges=(
            _edge("supervisor", "worker"),
            _edge("worker", "reviewer"),
        ),
        notes=(
            "v1 supervisor 臂：coordinator 可委派受限占位 worker（1 个 coder 占位），"
            "结果经 reviewer 汇总；动态 fanout 由 RunEngineCore 的 SubagentProvider "
            "在后续切片展开。"
        ),
        snapshot_id=snapshot_id,
        workspace_id=workspace_id,
        session_id=session_id,
    )


def _map_dynamic(
    *, snapshot_id: str, workspace_id: str, session_id: str
) -> PresetMapping:
    return PresetMapping(
        agent_mode="dynamic",
        preset=RunPreset.DYNAMIC,
        nodes=(
            _node(
                "planner",
                "planner",
                allowed_tools=("read_file",),
                evidence_policy="optional",
                can_escalate=True,
            ),
        ),
        edges=(),
        notes=(
            "v2 dynamic 预设占位：仅 1 个可 escalate 的 planner；"
            "按任务特征生成 fanout/loop/join 的受限 DSL 属 H6，本映射不是实现。"
        ),
        snapshot_id=snapshot_id,
        workspace_id=workspace_id,
        session_id=session_id,
    )


_BUILDERS = {
    "single": _map_single,
    "direct": _map_direct,
    "fixed": _map_fixed,
    "supervisor": _map_supervisor,
    "dynamic": _map_dynamic,
}


def map_agent_mode(
    agent_mode: str,
    *,
    snapshot_id: str = "snapshot",
    workspace_id: str = "workspace",
    session_id: str = "session",
) -> PresetMapping:
    """把 v1 ``agent_mode`` 映射为 ``PresetMapping``（纯函数，无副作用）。

    输入大小写不敏感、去首尾空白；``multi`` 是 ``fixed`` 的 v1 别名。
    未知 mode 抛 ``ValueError("unknown agent_mode: ...")``。
    """

    if not isinstance(agent_mode, str) or not agent_mode.strip():
        raise ValueError(f"unknown agent_mode: {agent_mode!r}")
    normalized = agent_mode.strip().lower()
    canonical = _MODE_ALIASES.get(normalized, normalized)
    builder = _BUILDERS.get(canonical)
    if builder is None:
        raise ValueError(f"unknown agent_mode: {agent_mode!r}")
    return builder(
        snapshot_id=snapshot_id,
        workspace_id=workspace_id,
        session_id=session_id,
    )


def build_run_spec(
    mapping: PresetMapping,
    *,
    spec_id: str,
    run_id: str,
    goal: str,
    global_budget: dict[str, int] | None = None,
) -> RunSpec:
    """把 ``PresetMapping`` 组装为合法 ``RunSpec``（``model_validate`` 必须通过）。

    - ``approval_gates=[]``：v1 四臂无 ``human_gate``；
    - ``knowledge_policy`` 用占位 ``{"source": "harness_v2"}``；
    - ``run_id`` 不在 ``RunSpec`` 契约字段中（契约只有 ``spec_id``），此处仅做
      非空校验，供后续 ``run_specs`` 表冻结行（``spec_id, run_id, ...``）使用；
    - ``global_budget`` 缺省用 docs/25 §5.7 全字段占位值。
    """

    if not isinstance(spec_id, str) or not spec_id.strip():
        raise ValueError("spec_id must be a non-empty identifier")
    if not isinstance(run_id, str) or not run_id.strip():
        raise ValueError("run_id must be a non-empty identifier")
    if not isinstance(goal, str) or not goal.strip():
        raise ValueError("goal must be a non-empty identifier")
    spec = RunSpec(
        spec_id=spec_id,
        workspace_id=mapping.workspace_id,
        session_id=mapping.session_id,
        snapshot_id=mapping.snapshot_id,
        goal=goal,
        preset=mapping.preset,
        nodes=[node.model_copy(deep=True) for node in mapping.nodes],
        edges=[dict(edge) for edge in mapping.edges],
        global_budget=dict(_DEFAULT_GLOBAL_BUDGET if global_budget is None else global_budget),
        permission_mode="guarded",
        approval_gates=[],
        knowledge_policy={"source": "harness_v2"},
    )
    # 契约往返校验：确保组装结果能通过 RunSpec.model_validate（含严格模式）。
    return RunSpec.model_validate(spec.model_dump(mode="json"))


#: ``v1_to_v2_run`` 中路由给 ``map_agent_mode`` 的关键字参数。
_MAPPING_KWARGS = frozenset({"snapshot_id", "workspace_id", "session_id"})


def v1_to_v2_run(agent_mode: str, **kwargs) -> tuple[RunSpec, CompiledGraph]:
    """便捷函数：``map_agent_mode → build_run_spec → compile_spec``。

    ``snapshot_id`` / ``workspace_id`` / ``session_id`` 路由给
    ``map_agent_mode``；其余关键字参数（``spec_id`` / ``run_id`` / ``goal`` /
    ``global_budget``）路由给 ``build_run_spec``。
    """

    mapping_kwargs = {
        key: kwargs.pop(key) for key in list(kwargs) if key in _MAPPING_KWARGS
    }
    mapping = map_agent_mode(agent_mode, **mapping_kwargs)
    spec = build_run_spec(mapping, **kwargs)
    return spec, compile_spec(spec)
