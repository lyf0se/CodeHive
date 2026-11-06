"""Harness v2 H4 收口 · node_runner 真实 provider 适配层（可执行骨架）。

本模块把 ``AgentNode.role`` 映射到可注入的执行 provider（handler），并提供
``build_node_runner`` 工厂，使 ``RunEngineCore`` 能拿到「按角色分发」的真实
``node_runner``：

- ``NodeProviderSpec``：一个 role 的 provider 声明（输入/输出 schema 名、
  handler、是否要求证据）；``frozen`` dataclass，注册后不可被 handler 改写。
- ``NodeProviderRegistry``：纯内存注册表，按 role 注册；重复 role 抛
  ``ValueError``，未知 role ``resolve`` **fail-closed** 抛
  ``NodeProviderUnavailableError``（绝不静默退化到默认实现）。
- ``build_node_runner``：按 ``node.role`` 解析 handler，调用后校验输出结构、
  组装经 ``NodeResult.model_validate`` 校验的交接物；handler 抛异常 / 输出不
  符合 schema / provider 缺失都转成 ``NodeStatus.FAILED`` 的 ``NodeResult``
  （**不抛出**异常），交由 ``RunEngineCore`` 统一结算。
- ``default_in_memory_registry``：planner / coder / tester / reviewer /
  coordinator 五个角色的**占位** handler，用于测试与「A/B/C 三类图可编译并
  跑通」的证明。H4 #1 收口后真实 handler 在 ``app.harness.real_handlers``
  （``build_real_registry``），本模块的占位注册表行为保持不变。
- ``run_graph_with_providers``：把三类图跑通的便捷入口。

边界（**不声称 H4 Phase 完成**）：

- **不接真实 LLM / 工具 / 沙箱**：默认 handler 只返回固定结构占位输出，真实
  provider 实现属后续切片；
- 不做真实 schema 注册表（Typed Edge 深层校验）——仅以可注入的
  ``schema_validator`` 做「dict 且非空（可扩展必需键）」的浅结构校验；默认
  校验器只要求「必须 dict 且非空」；
- 不改 ``run_engine.py`` / ``graph_compiler.py`` / ``presets.py`` /
  ``assembly.py`` / ``contracts.py``，只消费它们的公开契约。

I8 结构性保证（子 Agent 不能提权）：

- handler 只收到 ``(node, inputs)`` 两个参数；runner 从不把 ``registry`` 或任何
  注册 / 变更接口交给 handler，handler 结构上无法调用 ``register`` 或替换其它
  role 的 provider；
- ``NodeProviderSpec`` 为 ``frozen`` dataclass，handler 无法通过它修改注册表；
- 这是**结构性约束**（参数面 / 数据面隔离），不是运行时沙箱；真正的权限隔离
  由后续 ToolPipeline / ExecutionPolicy 切片承担。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.harness.contracts import AgentNode, NodeResult, NodeStatus
from app.harness.graph_compiler import CompiledGraph
from app.harness.run_engine import RunEngineCore, RunSettlement

NodeHandler = Callable[[AgentNode, dict[str, Any]], Awaitable[dict[str, Any]]]
"""provider handler：接收 ``(AgentNode, inputs)``，返回 output dict（异步）。"""

SchemaValidator = Callable[[str, Any], bool]
"""可注入的浅结构校验器：``(schema_name, output) -> bool``；返回 False 即不合 schema。"""


def _now() -> datetime:
    return datetime.now(UTC)


class NodeProviderUnavailableError(RuntimeError):
    """``resolve`` 在某个 role 没有注册 provider 时抛出（fail-closed）。"""

    def __init__(self, role: str) -> None:
        self.role = role
        super().__init__(f"node provider unavailable: role={role!r}")


@dataclass(frozen=True)
class NodeProviderSpec:
    """一个 role 的 provider 声明。

    字段：

    - ``role``：目标的 ``AgentNode.role``；注册表内唯一。
    - ``input_schema`` / ``output_schema``：契约 schema 名（声明面，供诊断与
      未来 Typed Edge 深层校验；浅校验目标以 ``node.output_schema`` 为准）。
    - ``handler``：``Callable[[AgentNode, dict], Awaitable[dict]]``，返回 output
      dict。
    - ``requires_evidence``：该 role 是否要求证据（元数据；本骨架不强制）。
    """

    role: str
    input_schema: str
    output_schema: str
    handler: NodeHandler
    requires_evidence: bool


class NodeProviderRegistry:
    """按 ``role`` 注册 provider 的纯内存注册表（fail-closed）。

    - ``register``：重复 role 抛 ``ValueError``（不覆盖已有 provider）；
    - ``resolve``：未知 role 抛 ``NodeProviderUnavailableError``（不静默退化）；
    - ``roles``：按注册序返回 role 元组（确定性）。
    """

    def __init__(self) -> None:
        self._specs: dict[str, NodeProviderSpec] = {}

    def register(self, spec: NodeProviderSpec) -> None:
        if not isinstance(spec, NodeProviderSpec):
            raise TypeError("spec must be a NodeProviderSpec")
        if spec.role in self._specs:
            raise ValueError(f"role already registered: {spec.role!r}")
        self._specs[spec.role] = spec

    def resolve(self, role: str) -> NodeProviderSpec:
        spec = self._specs.get(role)
        if spec is None:
            raise NodeProviderUnavailableError(role)
        return spec

    def roles(self) -> tuple[str, ...]:
        return tuple(self._specs.keys())

    def __contains__(self, role: object) -> bool:
        return isinstance(role, str) and role in self._specs


def _default_schema_validator(schema_name: str, output: Any) -> bool:
    """默认浅校验：输出必须是「非空 dict」；``schema_name`` 仅用于报错上下文。"""

    del schema_name  # 默认校验器不区分 schema 名，仅做 dict 且非空的浅校验
    return isinstance(output, dict) and len(output) > 0


def _split_output(
    output: dict[str, Any],
) -> tuple[dict[str, Any], Any, list[Any], list[Any], dict[str, Any]]:
    """把 output 中的保留字段拆出，余下键作为 ``NodeResult.output`` 业务载荷。"""

    payload = dict(output)
    citations = payload.pop("citations", None) or []
    evidence_pack_ids = list(payload.pop("evidence_pack_ids", None) or [])
    artifacts = list(payload.pop("artifacts", None) or [])
    usage = dict(payload.pop("usage", None) or {})
    return payload, citations, evidence_pack_ids, artifacts, usage


def _failed_result(
    node: AgentNode,
    *,
    run_id: str,
    policy_id: str,
    started_at: datetime,
    error: dict[str, str],
) -> NodeResult:
    return NodeResult(
        node_id=node.node_id,
        instance_id=f"{run_id}:{node.node_id}@1",
        run_id=run_id,
        status=NodeStatus.FAILED,
        output={},
        citations=[],
        evidence_pack_ids=[],
        artifacts=[],
        usage={},
        started_at=started_at,
        finished_at=_now(),
        policy_id=policy_id,
        error=error,
    )


def build_node_runner(
    registry: NodeProviderRegistry,
    *,
    policy_id: str,
    run_id: str,
    schema_validator: SchemaValidator | None = None,
) -> Callable[[AgentNode, dict[str, Any]], Awaitable[NodeResult]]:
    """构造 ``RunEngineCore`` 可用的 ``node_runner``。

    I8 结构性保证（见模块 docstring）：本工厂只把 ``(node, inputs)`` 传给
    ``spec.handler``；``registry`` 只用于本函数内部只读 ``resolve``，从不传入
    handler，也不向 handler 暴露任何 ``register`` / 变更接口。因此 handler
    结构上无法提权、无法替换其它 role 的 provider。

    ``schema_validator`` 可注入；默认要求输出「必须 dict 且非空」。校验不通过、
    handler 抛异常、provider 缺失都会返回 ``NodeStatus.FAILED`` 的 ``NodeResult``
    （不向引擎抛出），由 ``RunEngineCore`` 结算为节点失败。
    """

    if not isinstance(registry, NodeProviderRegistry):
        raise TypeError("registry must be a NodeProviderRegistry")
    validator = schema_validator or _default_schema_validator

    async def node_runner(node: AgentNode, inputs: dict[str, Any]) -> NodeResult:
        started_at = _now()

        # 1) 按 role 解析 provider：缺失 → fail-closed 的 FAILED（不抛）。
        try:
            spec = registry.resolve(node.role)
        except NodeProviderUnavailableError as exc:
            return _failed_result(
                node,
                run_id=run_id,
                policy_id=policy_id,
                started_at=started_at,
                error={"kind": "provider_unavailable", "message": str(exc)},
            )

        # 2) 调用 handler：异常 → FAILED（带结构化 error，不让引擎重试逻辑吞错）。
        try:
            output = await spec.handler(node, inputs)
        except Exception as exc:  # noqa: BLE001 - provider 失败必须转成可结算的 FAILED
            return _failed_result(
                node,
                run_id=run_id,
                policy_id=policy_id,
                started_at=started_at,
                error={"message": str(exc), "type": type(exc).__name__},
            )

        # 3) 输出必须符合 node.output_schema 的浅结构契约。
        if not isinstance(output, dict):
            return _failed_result(
                node,
                run_id=run_id,
                policy_id=policy_id,
                started_at=started_at,
                error={
                    "kind": "schema_invalid",
                    "message": (
                        f"output for role {node.role!r} must be a dict, "
                        f"got {type(output).__name__}"
                    ),
                },
            )
        try:
            valid = bool(validator(node.output_schema, output))
        except Exception as exc:  # noqa: BLE001 - 注入校验器报错也按 schema_invalid 结算
            return _failed_result(
                node,
                run_id=run_id,
                policy_id=policy_id,
                started_at=started_at,
                error={
                    "kind": "schema_invalid",
                    "message": f"schema validator raised {type(exc).__name__}: {exc}",
                },
            )
        if not valid:
            return _failed_result(
                node,
                run_id=run_id,
                policy_id=policy_id,
                started_at=started_at,
                error={
                    "kind": "schema_invalid",
                    "message": (
                        f"output does not satisfy output_schema "
                        f"{node.output_schema!r}"
                    ),
                },
            )

        # 4) 组装 NodeResult，并强制 model_validate 往返通过。
        payload, citations, evidence_pack_ids, artifacts, usage = _split_output(output)
        try:
            result = NodeResult(
                node_id=node.node_id,
                instance_id=f"{run_id}:{node.node_id}@1",
                run_id=run_id,
                status=NodeStatus.COMPLETED,
                output=payload,
                citations=citations,
                evidence_pack_ids=evidence_pack_ids,
                artifacts=artifacts,
                usage=usage,
                started_at=started_at,
                finished_at=_now(),
                policy_id=policy_id,
            )
            NodeResult.model_validate(result.model_dump(mode="json"))
        except Exception as exc:  # noqa: BLE001 - 契约不合也必须结算成 FAILED
            return _failed_result(
                node,
                run_id=run_id,
                policy_id=policy_id,
                started_at=started_at,
                error={
                    "kind": "schema_invalid",
                    "message": f"result invalid: {type(exc).__name__}: {exc}",
                },
            )
        return result

    return node_runner


def make_placeholder_handler(role: str) -> NodeHandler:
    """构造一个占位 handler：不接真实 LLM/工具，只返回固定结构 output。

    H4 #1 收口起为公开函数：``real_handlers.build_real_registry`` 复用同一个
    实现注册 coordinator 占位，避免两处占位语义漂移。行为与既有占位完全一致。
    """

    async def handler(node: AgentNode, inputs: dict[str, Any]) -> dict[str, Any]:
        upstream = inputs.get("upstream", {})
        return {
            "summary": f"{role} placeholder completed",
            "result": {
                "role": role,
                "node_id": node.node_id,
                "upstream": sorted(upstream) if isinstance(upstream, dict) else [],
            },
        }

    return handler


#: 兼容既有私有名（H4 #1 收口起 ``make_placeholder_handler`` 为公开别名）。
_make_placeholder_handler = make_placeholder_handler


#: 默认占位 provider 集合：(role, requires_evidence)。
_DEFAULT_ROLES: tuple[tuple[str, bool], ...] = (
    ("planner", False),
    ("coder", True),
    ("tester", True),
    ("reviewer", True),
    ("coordinator", False),
)


def default_in_memory_registry() -> NodeProviderRegistry:
    """注册五个占位 role（planner/coder/tester/reviewer/coordinator）的注册表。"""

    registry = NodeProviderRegistry()
    for role, requires_evidence in _DEFAULT_ROLES:
        registry.register(
            NodeProviderSpec(
                role=role,
                input_schema="TurnInput",
                output_schema="TurnOutput",
                handler=make_placeholder_handler(role),
                requires_evidence=requires_evidence,
            )
        )
    return registry


async def run_graph_with_providers(
    graph: CompiledGraph,
    *,
    run_id: str,
    workspace_id: str,
    snapshot_id: str,
    policy_id: str,
    registry: NodeProviderRegistry | None = None,
    inputs: dict[str, Any] | None = None,
) -> RunSettlement:
    """便捷入口：用 provider 注册表构造 ``node_runner`` 并跑完一张图。

    ``registry`` 缺省使用 ``default_in_memory_registry()``。返回
    ``RunEngineCore.run`` 的 ``RunSettlement``（completed / failed / ...）。
    """

    active_registry = registry if registry is not None else default_in_memory_registry()
    node_runner = build_node_runner(
        active_registry,
        policy_id=policy_id,
        run_id=run_id,
    )
    engine = RunEngineCore(graph, node_runner=node_runner)
    return await engine.run(
        run_id=run_id,
        workspace_id=workspace_id,
        snapshot_id=snapshot_id,
        policy_id=policy_id,
        inputs=inputs,
    )
