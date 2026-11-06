"""Harness v2 H4 第二刀 · RunEngineCore 治理能力（human_gate / escalation / amend / supersede / Governor）。

本模块仍然是**纯 harness 层**的确定性调度器：

- 不调用 LLM / FS / Docker / DB，不发网络请求；
- 所有外部能力通过构造参数注入：``node_runner``（Driver Port 的测试替身）、
  ``approval_resolver``（人类审批查询）、``governor``（并发与预算闸门）；
- 真实执行语义（provider、ToolPipeline、审批持久化、沙箱）未接入，见 docs/41「明确未完成」。

调度语义（在第一刀基础上扩展）：

- 按 ``CompiledGraph.nodes`` 的稳定拓扑序（``(depth, node_id)``）逐节点调度；
- ``join="all"`` 要求全部依赖 completed，``join="any"`` 任一依赖 completed 即放行，
  ``quorum`` 要求 completed 数**过半**（``floor(n/2)+1``）；
- 依赖失败 / 不可满足的节点记为 ``blocked``，不会调用 ``node_runner``；
- ``budget["max_attempts"]`` 限制总尝试次数，异常耗尽后节点 ``failed`` +
  ``budget_exceeded``，不存在无界重试；
- ``cancel()`` 级联：未完成节点不再执行，结算 ``cancelled``；
- ``interrupt()`` 是可恢复的「停机」：结算 ``failed`` / ``internal_error``，未执行节点保持
  pending，供 ``resume()`` 从 journal 继续；``resume()`` 绝不重复调用已完成节点的
  ``node_runner``（I11 的纯内存夹具级证明）。

第二刀新增的治理语义：

- ``human_gate``：节点执行前必须拿到 ``outcome=allowed-once`` 的 ``ApprovalDecision``；
  无决定 / ``unavailable`` → **零执行**，结算 ``needs_human`` / ``approval_unavailable``；
  ``rejected`` → **零执行**，结算 ``failed`` / ``approval_rejected``。等待人类时下游保持
  pending（不是 blocked），``approve_and_resume()`` 补入决定后从 pending 继续。
- ``escalation``：``can_escalate=True`` 的节点可以返回 ``NodeStatus.NEEDS_HUMAN``；
  引擎记录 escalation、停止调度、结算 ``needs_human``；批准后重跑该节点，拒绝则
  ``failed`` / ``approval_rejected``。
- ``amend(graph)``：新图替换未完成部分；已完成节点按 ``node_id`` 复用结果、绝不重跑；
  新节点执行；被删除的非完成节点标记 ``SUPERSEDED``；journal 记 ``run/amended``。
- ``supersede(reason)``：整轮标记 ``superseded``，未执行节点零调用并标记
  ``SUPERSEDED``；journal 记 ``run/superseded``。
- ``ConcurrencyGovernor``：并发 seat 上限 + 全局 token/时间预算；引擎注入时逐节点
  ``acquire`` / ``release``，``BudgetExceededError`` → 节点 ``failed`` + ``budget_exceeded``，
  下游 blocked。

**并发**：``RunEngineCore`` 本刀仍是顺序调度；``ConcurrencyGovernor`` 提供的是 seat gate
契约（真正的并发调度 / provider 级并发未做）。因此 ``governor`` 在本引擎中主要验证
「同一时刻最多一个节点在跑」与预算超限语义，而不是并行加速。
"""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Any, Literal

from app.harness.contracts import (
    Actor,
    AgentNode,
    ApprovalDecision,
    ApprovalOutcome,
    LedgerEvent,
    NodeResult,
    NodeStatus,
    StreamKind,
)
from app.harness.graph_compiler import CompiledGraph, CompiledNode

RunStatus = Literal["completed", "failed", "cancelled", "needs_human", "superseded"]

_TERMINAL_STATUSES = frozenset(
    {"completed", "failed", "cancelled", "blocked", "needs_human", "superseded"}
)
_ACTOR_BY_ROLE = {
    "human_gate": Actor.HUMAN,
    "applier": Actor.TOOL,
}
_UNFINISHED_STATUSES = frozenset(
    {"pending", "blocked", "needs_human", "running"}
)


def _now() -> datetime:
    return datetime.now(UTC)


class BudgetExceededError(RuntimeError):
    """ConcurrencyGovernor 的预算超限异常，携带稳定的结构化字段。"""

    def __init__(self, node_id: str, resource: str, used: int, limit: int) -> None:
        self.node_id = node_id
        self.resource = resource
        self.used = used
        self.limit = limit
        super().__init__(
            f"budget exceeded on node {node_id!r}: {resource}={used} > {limit}"
        )


class ConcurrencyGovernor:
    """并发 seat 与全局预算闸门（纯内存、无锁；单线程 asyncio 足够）。

    - ``acquire(node_id)``：并发未达 ``max_parallel`` 时占用 seat 并返回 ``True``；
      同一 ``node_id`` 重复 acquire 是幂等的（不重复计数）；达到上限返回 ``False``。
    - ``release(node_id)``：释放 seat；未知 / 已释放的 node 是 no-op。
    - ``charge(node_id, usage)``：**先累加再校验**，任一累计值超过预算即抛
      ``BudgetExceededError``（已发生的用量不会被回滚）；预算 key 支持
      ``max_tokens`` ↔ ``tokens``、``max_wall_time_sec`` ↔ ``wall_time_sec`` 这类
      ``max_`` 前缀映射，也支持 key 完全同名。
    - ``snapshot()``：返回当前并发数、活动节点、已用预算与累计 acquire/release 计数。
    """

    def __init__(
        self,
        *,
        max_parallel: int = 4,
        global_budget: dict[str, int] | None = None,
    ) -> None:
        if max_parallel < 1:
            raise ValueError("max_parallel must be >= 1")
        budget = {str(key): int(value) for key, value in (global_budget or {}).items()}
        negative = sorted(key for key, value in budget.items() if value < 0)
        if negative:
            raise ValueError(f"global_budget must be non-negative: {negative}")
        self._max_parallel = max_parallel
        self._budget = budget
        self._active: set[str] = set()
        self._usage: dict[str, int] = {}
        self._charged: dict[str, dict[str, int]] = {}
        self._acquired_total = 0
        self._released_total = 0

    @property
    def max_parallel(self) -> int:
        return self._max_parallel

    def acquire(self, node_id: str) -> bool:
        if node_id in self._active:
            return True
        if len(self._active) >= self._max_parallel:
            return False
        self._active.add(node_id)
        self._acquired_total += 1
        return True

    def release(self, node_id: str) -> None:
        if node_id in self._active:
            self._active.discard(node_id)
            self._released_total += 1

    def charge(self, node_id: str, usage: dict[str, int]) -> None:
        if not usage:
            return
        charged = {str(key): int(value) for key, value in usage.items()}
        negative = sorted(key for key, value in charged.items() if value < 0)
        if negative:
            raise ValueError(f"usage must be non-negative: {negative}")
        node_usage = self._charged.setdefault(node_id, {})
        for key, value in charged.items():
            self._usage[key] = self._usage.get(key, 0) + value
            node_usage[key] = node_usage.get(key, 0) + value
        violation = self._first_violation()
        if violation is not None:
            resource, used, limit = violation
            raise BudgetExceededError(node_id, resource, used, limit)

    def snapshot(self) -> dict[str, Any]:
        return {
            "inflight": len(self._active),
            "active_nodes": sorted(self._active),
            "max_parallel": self._max_parallel,
            "usage": dict(self._usage),
            "budget": dict(self._budget),
            "charged_nodes": {
                node_id: dict(usage)
                for node_id, usage in sorted(self._charged.items())
            },
            "acquired_total": self._acquired_total,
            "released_total": self._released_total,
        }

    def _limit_for(self, resource: str) -> tuple[str, int] | None:
        if resource in self._budget:
            return resource, self._budget[resource]
        prefixed = f"max_{resource}"
        if prefixed in self._budget:
            return prefixed, self._budget[prefixed]
        return None

    def _first_violation(self) -> tuple[str, int, int] | None:
        for resource in sorted(self._usage):
            limit_entry = self._limit_for(resource)
            if limit_entry is None:
                continue
            _, limit = limit_entry
            used = self._usage[resource]
            if used > limit:
                return resource, used, limit
        return None


@dataclass
class RunJournalEntry:
    """RunJournal 的一条事实记录；``seq`` 在 run 内从 1 连续递增。"""

    seq: int
    type: str
    node_id: str | None
    payload: dict[str, Any]
    created_at: datetime


@dataclass(frozen=True)
class RunSettlement:
    """Run 终态；必须携带 journal 与已产生的 NodeResult。"""

    run_id: str
    status: RunStatus
    node_results: tuple[NodeResult, ...]
    failure_kind: str | None
    journal: tuple[RunJournalEntry, ...]

    @property
    def ok(self) -> bool:
        return self.status == "completed"


@dataclass(frozen=True)
class _RunContext:
    run_id: str
    workspace_id: str
    snapshot_id: str
    policy_id: str
    inputs: dict[str, Any]
    spec_hash: str


class RunEngineCore:
    """确定性的纯内存调度器；外部执行能力由 ``node_runner`` 注入。"""

    def __init__(
        self,
        graph: CompiledGraph,
        *,
        node_runner: Callable[[AgentNode, dict[str, Any]], Awaitable[NodeResult]],
        max_concurrency: int = 4,
        approval_resolver: Callable[[str], ApprovalDecision | None] | None = None,
        governor: ConcurrencyGovernor | None = None,
    ) -> None:
        if max_concurrency < 1:
            raise ValueError("max_concurrency must be >= 1")
        if not graph.nodes:
            raise ValueError("graph must contain at least one node")
        if approval_resolver is not None and not callable(approval_resolver):
            raise TypeError("approval_resolver must be callable or None")
        if governor is not None and not isinstance(governor, ConcurrencyGovernor):
            raise TypeError("governor must be a ConcurrencyGovernor or None")
        self._graph = graph
        self._node_runner = node_runner
        self._max_concurrency = max_concurrency
        self._approval_resolver = approval_resolver
        self._governor = governor
        self._nodes: dict[str, CompiledNode] = {
            node.node_id: node for node in graph.nodes
        }
        self._order: tuple[str, ...] = tuple(node.node_id for node in graph.nodes)
        self._status: dict[str, str] = {node_id: "pending" for node_id in self._order}
        self._results: dict[str, NodeResult] = {}
        self._attempts: dict[str, int] = {node_id: 0 for node_id in self._order}
        self._failure_kinds: dict[str, str] = {}
        self._journal: list[RunJournalEntry] = []
        self._settlement: RunSettlement | None = None
        self._context: _RunContext | None = None
        self._cancel_requested = False
        self._cancel_reason = ""
        self._interrupt_requested = False
        self._interrupt_reason = ""
        self._approvals: dict[str, ApprovalDecision] = {}
        self._decided_logged: set[str] = set()
        self._awaiting_human: set[str] = set()
        self._superseded_reason: str | None = None
        self._retired: list[str] = []
        self._retired_nodes: dict[str, CompiledNode] = {}

    # ------------------------------------------------------------------
    # 只读视图
    # ------------------------------------------------------------------

    @property
    def graph(self) -> CompiledGraph:
        return self._graph

    @property
    def max_concurrency(self) -> int:
        return self._max_concurrency

    @property
    def settlement(self) -> RunSettlement | None:
        return self._settlement

    @property
    def journal(self) -> tuple[RunJournalEntry, ...]:
        return tuple(self._journal)

    @property
    def interrupted(self) -> bool:
        return self._interrupt_requested

    @property
    def awaiting_human(self) -> frozenset[str]:
        return frozenset(self._awaiting_human)

    # ------------------------------------------------------------------
    # 控制面
    # ------------------------------------------------------------------

    def cancel(self, reason: str = "user_cancelled") -> None:
        """请求取消；正在执行的节点完成后停止调度，未完成节点不再执行。

        ``cancel`` 是不可恢复的终态（``resume()`` 会拒绝），与 docs/25 §5.6 的
        cancel cascade 口径一致。
        """

        self._cancel_requested = True
        self._cancel_reason = reason or "user_cancelled"

    def interrupt(self, reason: str = "interrupted") -> None:
        """可恢复的停机钩子（模拟进程中断 / 测试用）。

        与 ``cancel`` 不同：未执行节点保持 ``pending``，``resume()`` 可以继续；结算为
        ``failed`` + ``internal_error``，因为本刀没有真实进程崩溃恢复机制。真实
        journal 持久化与跨进程 resume 未做。
        """

        self._interrupt_requested = True
        self._interrupt_reason = reason or "interrupted"

    # ------------------------------------------------------------------
    # 调度入口
    # ------------------------------------------------------------------

    async def run(
        self,
        *,
        run_id: str,
        workspace_id: str,
        snapshot_id: str,
        policy_id: str,
        inputs: dict[str, Any] | None = None,
    ) -> RunSettlement:
        """从零开始跑完（或取消 / 停机 / 等待人类）一次 Run。"""

        if self._context is not None:
            raise RuntimeError("run() already started; use resume()")
        self._context = _RunContext(
            run_id=run_id,
            workspace_id=workspace_id,
            snapshot_id=snapshot_id,
            policy_id=policy_id,
            inputs=dict(inputs or {}),
            spec_hash=self._graph.hash,
        )
        self._new_entry(
            "run/started",
            None,
            {
                "run_id": run_id,
                "workspace_id": workspace_id,
                "snapshot_id": snapshot_id,
                "policy_id": policy_id,
                "spec_id": self._graph.spec_id,
                "spec_hash": self._graph.hash,
                "node_count": len(self._order),
                "input_keys": sorted(self._context.inputs),
            },
        )
        if self._cancel_requested:
            self._mark_pending_cancelled()
            return self._settle()
        await self._drive()
        return self._settle()

    async def resume(self) -> RunSettlement:
        """在已有 settlement 的 journal 上继续，只执行未完成节点（I11）。

        仅支持 ``interrupt()`` 造成的停机：已完成节点不会再次调用 ``node_runner``；
        ``needs_human`` 必须走 ``approve_and_resume()``；``cancelled`` / ``superseded``
        不可恢复；失败节点的重试策略与副作用回放需要后续切片决定。
        """

        if self._context is None or self._settlement is None:
            raise RuntimeError("resume() requires a prior run()")
        if self._settlement.status == "completed":
            return self._settlement
        if self._settlement.status == "cancelled":
            raise RuntimeError("cannot resume a cancelled run")
        if self._settlement.status == "superseded":
            raise RuntimeError("cannot resume a superseded run")
        if self._settlement.status == "needs_human":
            raise RuntimeError(
                "run is waiting for a human decision; use approve_and_resume()"
            )
        if not self._interrupt_requested:
            raise RuntimeError(
                "resume() only supports an interrupted run in this slice"
            )

        pending = [
            node_id for node_id in self._order if self._status[node_id] == "pending"
        ]
        self._interrupt_requested = False
        self._interrupt_reason = ""
        self._new_entry(
            "run/resumed",
            None,
            {
                "resumed_from_seq": self._journal[-1].seq,
                "pending_nodes": pending,
                "reason": "interrupt_recovery",
            },
        )
        await self._drive()
        return self._settle()

    async def approve_and_resume(
        self,
        node_id: str,
        decision: ApprovalDecision,
    ) -> RunSettlement:
        """补入一个人类决定后从 pending 继续；已完成 / 已拒绝节点不重复执行。

        语义（与 docs/41 §4 对应）：

        - ``allowed-once``：等待中的 gate / escalation 节点回到 ``pending`` 并重新调度；
          其它 ``pending`` 节点保持不变，已完成节点调用次数不增加（I11）。
        - ``rejected`` / ``cancelled``：不调用 ``node_runner``，该节点 ``failed``，
          下游 ``blocked``，Run 结算 ``failed``（``approval_rejected`` / ``user_cancelled``）。
        - 节点已经 ``completed`` / ``failed`` / ``superseded``：纯 no-op（不重跑），
          返回当前 settlement。
        """

        if not isinstance(decision, ApprovalDecision):
            raise TypeError("decision must be an ApprovalDecision")
        if self._context is None or self._settlement is None:
            raise RuntimeError("approve_and_resume() requires a prior run()")
        if node_id not in self._nodes and node_id not in self._status:
            raise RuntimeError(f"unknown node_id: {node_id!r}")
        if self._settlement.status == "cancelled":
            raise RuntimeError("cannot resume a cancelled run")
        if self._settlement.status == "superseded":
            raise RuntimeError("cannot resume a superseded run")

        status = self._status.get(node_id)
        if status in {"completed", "failed", "superseded"}:
            self._new_entry(
                "approval/ignored",
                node_id,
                {
                    "reason": "node is already terminal",
                    "node_status": status,
                    "outcome": decision.outcome.value,
                },
            )
            return self._settlement

        self._approvals[node_id] = decision
        self._log_decision(node_id, decision, force=True)
        self._awaiting_human.discard(node_id)

        if not decision.allows_execution:
            self._fail_node_for_approval(node_id, decision)
            await self._drive()
            return self._settle()

        prior = self._results.get(node_id)
        was_escalation = prior is not None and prior.status is NodeStatus.NEEDS_HUMAN
        if status == "needs_human":
            self._status[node_id] = "pending"
            self._results.pop(node_id, None)
            self._failure_kinds.pop(node_id, None)
            # NEEDS_HUMAN 那次调用不是失败尝试：归还 attempt，避免 resume 即耗尽预算。
            self._attempts[node_id] = max(0, self._attempts[node_id] - 1)
        if was_escalation:
            self._new_entry(
                "escalation/resolved",
                node_id,
                {
                    "outcome": decision.outcome.value,
                    "request_id": decision.request_id,
                    "actor": decision.actor.value,
                },
            )
        self._new_entry(
            "run/resumed",
            None,
            {
                "resumed_from_seq": self._journal[-1].seq,
                "pending_nodes": [
                    candidate
                    for candidate in self._order
                    if self._status[candidate] == "pending"
                ],
                "reason": "approval_allowed",
                "approved_node": node_id,
            },
        )
        await self._drive()
        return self._settle()

    async def amend(self, graph: CompiledGraph) -> RunSettlement:
        """用新图替换未完成部分，已完成节点结果按 ``node_id`` 复用（不重跑）。

        - 新图包含的 completed 节点：保留结果与 attempts，状态仍为 completed；
        - 新图包含的其它节点：回到 ``pending``，attempts 归零（新图是新的计划）；
        - 旧图有、新图没有的非完成节点：标记 ``SUPERSEDED`` 并生成审计用
          ``NodeResult``；被删除的 completed 节点结果仍保留在结算中；
        - journal 记 ``run/amended``（含 old/new spec hash 与节点差异）与
          ``node/superseded``；随后继续调度新图中可执行的节点。
        """

        if not isinstance(graph, CompiledGraph):
            raise TypeError("graph must be a CompiledGraph")
        if not graph.nodes:
            raise ValueError("graph must contain at least one node")
        if self._context is None or self._settlement is None:
            raise RuntimeError("amend() requires a prior run()")
        if self._settlement.status == "cancelled":
            raise RuntimeError("cannot amend a cancelled run")
        if self._settlement.status == "superseded" or self._superseded_reason:
            raise RuntimeError("cannot amend a superseded run")

        old_context = self._context
        old_spec_id = self._graph.spec_id
        old_nodes = dict(self._nodes)
        old_order = list(self._order)
        old_ids = set(old_order)
        new_nodes = {node.node_id: node for node in graph.nodes}
        new_order = tuple(node.node_id for node in graph.nodes)
        added = [node_id for node_id in new_order if node_id not in old_ids]
        removed = [node_id for node_id in old_order if node_id not in new_nodes]
        retained = [
            node_id
            for node_id in new_order
            if self._status.get(node_id) == "completed"
        ]
        reset = [node_id for node_id in new_order if node_id not in retained]

        new_status: dict[str, str] = {}
        for node_id in new_order:
            new_status[node_id] = "completed" if node_id in retained else "pending"
        for node_id in removed:
            new_status[node_id] = (
                "completed"
                if self._status.get(node_id) == "completed"
                else "superseded"
            )

        new_results: dict[str, NodeResult] = {}
        for node_id in retained:
            if node_id in self._results:
                new_results[node_id] = self._results[node_id]
        superseded_ids: list[str] = []
        retired = [
            node_id for node_id in self._retired if node_id not in new_nodes
        ]
        for node_id in removed:
            retired.append(node_id)
            self._retired_nodes.setdefault(node_id, old_nodes[node_id])
            existing = self._results.get(node_id)
            if (
                self._status.get(node_id) == "completed"
                and existing is not None
                and existing.status is NodeStatus.COMPLETED
            ):
                new_results[node_id] = existing
                continue
            new_results[node_id] = self._synthetic_status_result(
                node_id,
                NodeStatus.SUPERSEDED,
                error_kind="run_superseded",
                message=f"node {node_id!r} was removed by amend",
            )
            superseded_ids.append(node_id)

        self._retired = retired
        self._retired_nodes = {
            node_id: node
            for node_id, node in self._retired_nodes.items()
            if node_id not in new_nodes
        }
        self._graph = graph
        self._nodes = new_nodes
        self._order = new_order
        self._status = new_status
        self._results = new_results
        self._attempts = {
            node_id: (self._attempts.get(node_id, 0) if node_id in retained else 0)
            for node_id in new_order
        }
        self._failure_kinds = {}
        self._awaiting_human.clear()
        self._interrupt_requested = False
        self._interrupt_reason = ""
        self._context = replace(old_context, spec_hash=graph.hash)

        self._new_entry(
            "run/amended",
            None,
            {
                "old_spec_id": old_spec_id,
                "new_spec_id": graph.spec_id,
                "old_spec_hash": old_context.spec_hash,
                "new_spec_hash": graph.hash,
                "added_nodes": added,
                "removed_nodes": removed,
                "retained_nodes": retained,
                "reset_nodes": reset,
                "superseded_nodes": superseded_ids,
            },
        )
        for node_id in superseded_ids:
            node = old_nodes[node_id]
            self._new_entry(
                "node/superseded",
                node_id,
                {
                    "role": node.role,
                    "reason": "node removed by amend",
                },
            )
        await self._drive()
        return self._settle()

    async def supersede(self, reason: str = "superseded") -> RunSettlement:
        """整轮标记 ``superseded``；未执行节点零调用并标记 ``SUPERSEDED``。

        已完成的节点结果原样保留（docs/25 §5.6：保留前驱结果与 supersedes 边），
        journal 记 ``run/superseded`` 与逐节点 ``node/superseded``。
        """

        if self._context is None or self._settlement is None:
            raise RuntimeError("supersede() requires a prior run()")
        if self._superseded_reason is not None:
            return self._settlement
        self._superseded_reason = reason or "superseded"
        superseded_ids: list[str] = []
        for node_id in self._order:
            if self._status[node_id] not in _UNFINISHED_STATUSES:
                continue
            self._status[node_id] = "superseded"
            self._results[node_id] = self._synthetic_status_result(
                node_id,
                NodeStatus.SUPERSEDED,
                error_kind="run_superseded",
                message=f"run superseded: {self._superseded_reason}",
            )
            self._new_entry(
                "node/superseded",
                node_id,
                {
                    "role": self._nodes[node_id].role,
                    "reason": self._superseded_reason,
                },
            )
            superseded_ids.append(node_id)
        self._awaiting_human.clear()
        self._new_entry(
            "run/superseded",
            None,
            {
                "reason": self._superseded_reason,
                "superseded_nodes": superseded_ids,
            },
        )
        return self._settle()

    # ------------------------------------------------------------------
    # 调度核心
    # ------------------------------------------------------------------

    async def _drive(self) -> None:
        while True:
            progressed = False
            for node_id in self._order:
                if self._cancel_requested or self._interrupt_requested:
                    break
                if self._status[node_id] != "pending":
                    continue
                node = self._nodes[node_id]
                decision = self._join_decision(node)
                if decision == "blocked":
                    self._status[node_id] = "blocked"
                    self._new_entry(
                        "node/blocked",
                        node_id,
                        {
                            "role": node.role,
                            "join": node.join,
                            "depends_on": list(node.depends_on),
                            "dependency_status": {
                                dependency: self._status[dependency]
                                for dependency in node.depends_on
                            },
                            "reason": "dependency join is unsatisfiable",
                        },
                    )
                    progressed = True
                    continue
                if decision != "ready":
                    continue
                if self._is_human_gate(node):
                    approval = self._resolve_decision(node_id)
                    if approval is None:
                        self._mark_gate_needs_human(node)
                        progressed = True
                        break
                    self._log_decision(node_id, approval)
                    if (
                        not approval.allows_execution
                        and approval.outcome is ApprovalOutcome.UNAVAILABLE
                    ):
                        self._mark_gate_needs_human(node, decision=approval)
                        progressed = True
                        break
                    if not approval.allows_execution:
                        self._reject_gate(node, approval)
                        progressed = True
                        continue
                await self._execute(node)
                progressed = True
                if self._awaiting_human:
                    break
                if self._cancel_requested or self._interrupt_requested:
                    break
            if (
                self._cancel_requested
                or self._interrupt_requested
                or self._awaiting_human
            ):
                break
            if not progressed:
                break

    @staticmethod
    def _is_human_gate(node: CompiledNode) -> bool:
        return bool(node.human_gate) or node.role == "human_gate"

    def _join_decision(
        self, node: CompiledNode
    ) -> Literal["ready", "waiting", "blocked"]:
        dependencies = node.depends_on
        if not dependencies:
            return "ready"
        states = {dependency: self._status[dependency] for dependency in dependencies}
        completed = sum(state == "completed" for state in states.values())
        total = len(dependencies)
        terminal = sum(state in _TERMINAL_STATUSES for state in states.values())
        possible = completed + sum(
            state in {"pending", "running"} for state in states.values()
        )
        if node.join == "all":
            if completed == total:
                return "ready"
            if terminal == total:
                return "blocked"
            return "waiting"
        if node.join == "any":
            if completed >= 1:
                return "ready"
            if terminal == total:
                return "blocked"
            return "waiting"
        # quorum：过半（严格大于 n/2）
        needed = total // 2 + 1
        if completed >= needed:
            return "ready"
        if possible < needed:
            return "blocked"
        return "waiting"

    async def _execute(self, node: CompiledNode) -> None:
        acquired = False
        if self._governor is not None:
            acquired = self._governor.acquire(node.node_id)
            if not acquired:
                self._status[node.node_id] = "blocked"
                self._new_entry(
                    "node/blocked",
                    node.node_id,
                    {
                        "role": node.role,
                        "join": node.join,
                        "depends_on": list(node.depends_on),
                        "reason": "governor concurrency limit",
                    },
                )
                return
        try:
            await self._execute_attempts(node)
        finally:
            if acquired and self._governor is not None:
                self._governor.release(node.node_id)

    async def _execute_attempts(self, node: CompiledNode) -> None:
        max_attempts = self._max_attempts(node)
        while True:
            if self._cancel_requested:
                self._status[node.node_id] = "cancelled"
                self._new_entry(
                    "node/cancelled",
                    node.node_id,
                    {"role": node.role, "reason": self._cancel_reason},
                )
                return
            if self._interrupt_requested:
                # 尚未开始的尝试不消耗实例；保持 pending 供 resume 继续。
                self._status[node.node_id] = "pending"
                return
            attempt = self._attempts[node.node_id] + 1
            if attempt > max_attempts:
                self._record_synthetic_failure(
                    node,
                    attempt=attempt,
                    started_at=_now(),
                    finished_at=_now(),
                    failure_kind="budget_exceeded",
                    error_kind="max_attempts_exhausted",
                    message=f"max_attempts={max_attempts} exhausted",
                )
                return
            self._attempts[node.node_id] = attempt
            self._status[node.node_id] = "running"
            started_at = _now()
            self._new_entry(
                "node/started",
                node.node_id,
                {
                    "role": node.role,
                    "depth": node.depth,
                    "attempt": attempt,
                    "max_attempts": max_attempts,
                },
            )
            try:
                result = await self._node_runner(
                    node.agent_node,
                    self._node_input(node, attempt),
                )
            except Exception as exc:  # 注入的 runner 失败：有界重试，不吞 BaseException
                finished_at = _now()
                if attempt < max_attempts:
                    self._new_entry(
                        "node/retry",
                        node.node_id,
                        {
                            "role": node.role,
                            "attempt": attempt,
                            "next_attempt": attempt + 1,
                            "error": f"{type(exc).__name__}: {exc}",
                        },
                    )
                    continue
                self._record_synthetic_failure(
                    node,
                    attempt=attempt,
                    started_at=started_at,
                    finished_at=finished_at,
                    failure_kind="budget_exceeded",
                    error_kind="retry_exhausted",
                    message=f"{type(exc).__name__}: {exc}",
                )
                return

            finished_at = _now()
            if not isinstance(result, NodeResult):
                self._record_synthetic_failure(
                    node,
                    attempt=attempt,
                    started_at=started_at,
                    finished_at=finished_at,
                    failure_kind="node_failed",
                    error_kind="contract_violation",
                    message="node_runner must return NodeResult",
                )
                return
            if result.node_id != node.node_id or result.run_id != self._context.run_id:
                self._record_synthetic_failure(
                    node,
                    attempt=attempt,
                    started_at=started_at,
                    finished_at=finished_at,
                    failure_kind="node_failed",
                    error_kind="result_identity_mismatch",
                    message=(
                        f"node_id={result.node_id!r} run_id={result.run_id!r} "
                        f"does not match node={node.node_id!r} run={self._context.run_id!r}"
                    ),
                )
                return
            if (
                result.status is NodeStatus.NEEDS_HUMAN
                and not node.agent_node.can_escalate
                and not node.can_escalate
            ):
                self._record_synthetic_failure(
                    node,
                    attempt=attempt,
                    started_at=started_at,
                    finished_at=finished_at,
                    failure_kind="node_failed",
                    error_kind="invalid_node_status",
                    message=(
                        "node_runner returned status 'needs_human' for a node "
                        "without can_escalate"
                    ),
                )
                return
            if not self._charge_governor(
                node,
                attempt=attempt,
                started_at=started_at,
                finished_at=finished_at,
                result=result,
            ):
                return
            if result.status is NodeStatus.COMPLETED:
                self._results[node.node_id] = result
                self._status[node.node_id] = "completed"
                self._new_entry(
                    "node/completed",
                    node.node_id,
                    {
                        "role": node.role,
                        "attempt": attempt,
                        **_light_result_payload(result),
                    },
                )
                return
            if result.status is NodeStatus.FAILED:
                self._results[node.node_id] = result
                self._status[node.node_id] = "failed"
                self._failure_kinds[node.node_id] = "node_failed"
                self._new_entry(
                    "node/failed",
                    node.node_id,
                    {
                        "role": node.role,
                        "attempt": attempt,
                        "failure_kind": "node_failed",
                        **_light_result_payload(result),
                    },
                )
                return
            if result.status is NodeStatus.NEEDS_HUMAN:
                self._results[node.node_id] = result
                self._status[node.node_id] = "needs_human"
                self._failure_kinds[node.node_id] = "approval_unavailable"
                self._awaiting_human.add(node.node_id)
                self._new_entry(
                    "escalation/raised",
                    node.node_id,
                    {
                        "role": node.role,
                        "attempt": attempt,
                        "output_keys": sorted(result.output),
                        "error": dict(result.error) if result.error is not None else None,
                    },
                )
                return
            self._record_synthetic_failure(
                node,
                attempt=attempt,
                started_at=started_at,
                finished_at=finished_at,
                failure_kind="node_failed",
                error_kind="invalid_node_status",
                message=(
                    "node_runner returned status "
                    f"{result.status.value!r}; expected completed/failed/needs_human"
                ),
            )
            return

    def _charge_governor(
        self,
        node: CompiledNode,
        *,
        attempt: int,
        started_at: datetime,
        finished_at: datetime,
        result: NodeResult,
    ) -> bool:
        """把本次 NodeResult.usage 计入 Governor；超限则记录节点失败并返回 False。"""

        if self._governor is None or not result.usage:
            return True
        try:
            self._governor.charge(node.node_id, dict(result.usage))
        except BudgetExceededError as exc:
            self._record_synthetic_failure(
                node,
                attempt=attempt,
                started_at=started_at,
                finished_at=finished_at,
                failure_kind="budget_exceeded",
                error_kind="budget_exceeded",
                message=str(exc),
            )
            return False
        return True

    def _resolve_decision(self, node_id: str) -> ApprovalDecision | None:
        decision = self._approvals.get(node_id)
        if decision is not None:
            return decision
        if self._approval_resolver is None:
            return None
        resolved = self._approval_resolver(node_id)
        if resolved is None:
            return None
        if not isinstance(resolved, ApprovalDecision):
            raise TypeError("approval_resolver must return ApprovalDecision or None")
        self._approvals[node_id] = resolved
        return resolved

    def _log_decision(
        self, node_id: str, decision: ApprovalDecision, *, force: bool = False
    ) -> None:
        if not force and node_id in self._decided_logged:
            return
        self._decided_logged.add(node_id)
        self._new_entry(
            "approval/decided",
            node_id,
            {
                "request_id": decision.request_id,
                "outcome": decision.outcome.value,
                "actor": decision.actor.value,
                "reason": decision.reason,
                "allows_execution": decision.allows_execution,
                "decided_at": decision.decided_at.isoformat(),
            },
        )

    def _mark_gate_needs_human(
        self,
        node: CompiledNode,
        *,
        decision: ApprovalDecision | None = None,
    ) -> None:
        context = self._context
        if context is None:  # pragma: no cover - 只在 run() 之后调用
            raise RuntimeError("run context is missing")
        reason = (
            "approval_unavailable"
            if decision is None
            else f"approval_{decision.outcome.value.replace('-', '_')}"
        )
        self._results[node.node_id] = NodeResult(
            node_id=node.node_id,
            instance_id=f"{node.node_id}@{self._attempts[node.node_id] + 1}",
            run_id=context.run_id,
            status=NodeStatus.NEEDS_HUMAN,
            output={},
            citations=[],
            evidence_pack_ids=[],
            artifacts=[],
            usage={},
            started_at=_now(),
            finished_at=_now(),
            policy_id=context.policy_id,
            error={
                "kind": reason,
                "message": "human gate requires an allowed-once approval decision",
            },
        )
        self._status[node.node_id] = "needs_human"
        self._failure_kinds[node.node_id] = reason
        self._awaiting_human.add(node.node_id)
        self._new_entry(
            "approval/asked",
            node.node_id,
            {
                "role": node.role,
                "human_gate": True,
                "reason": reason,
                "outcome": decision.outcome.value if decision is not None else None,
                "request_id": decision.request_id if decision is not None else None,
            },
        )

    def _reject_gate(
        self, node: CompiledNode, decision: ApprovalDecision
    ) -> None:
        failure_kind = (
            "user_cancelled"
            if decision.outcome is ApprovalOutcome.CANCELLED
            else "approval_rejected"
        )
        self._record_synthetic_failure(
            node,
            attempt=self._attempts.get(node.node_id, 0),
            started_at=_now(),
            finished_at=_now(),
            failure_kind=failure_kind,
            error_kind=failure_kind,
            message=(
                f"human gate decision outcome={decision.outcome.value!r} "
                f"(request_id={decision.request_id!r})"
            ),
        )

    def _fail_node_for_approval(
        self, node_id: str, decision: ApprovalDecision
    ) -> None:
        node = self._nodes.get(node_id) or self._retired_nodes.get(node_id)
        if node is None:  # pragma: no cover - 调用方已校验 node_id
            raise RuntimeError(f"unknown node_id: {node_id!r}")
        failure_kind = (
            "user_cancelled"
            if decision.outcome is ApprovalOutcome.CANCELLED
            else "approval_rejected"
        )
        self._record_synthetic_failure(
            node,
            attempt=self._attempts.get(node_id, 0),
            started_at=_now(),
            finished_at=_now(),
            failure_kind=failure_kind,
            error_kind=failure_kind,
            message=(
                f"human decision outcome={decision.outcome.value!r} "
                f"(request_id={decision.request_id!r})"
            ),
        )

    def _record_synthetic_failure(
        self,
        node: CompiledNode,
        *,
        attempt: int,
        started_at: datetime,
        finished_at: datetime,
        failure_kind: str,
        error_kind: str,
        message: str,
    ) -> None:
        context = self._context
        if context is None:  # pragma: no cover - _execute 只在 run() 之后调用
            raise RuntimeError("run context is missing")
        result = NodeResult(
            node_id=node.node_id,
            instance_id=f"{node.node_id}@{max(attempt, 0)}",
            run_id=context.run_id,
            status=NodeStatus.FAILED,
            output={},
            citations=[],
            evidence_pack_ids=[],
            artifacts=[],
            usage={},
            started_at=started_at,
            finished_at=finished_at,
            policy_id=context.policy_id,
            error={"kind": error_kind, "message": message[:2000]},
        )
        self._results[node.node_id] = result
        self._status[node.node_id] = "failed"
        self._failure_kinds[node.node_id] = failure_kind
        self._new_entry(
            "node/failed",
            node.node_id,
            {
                "role": node.role,
                "attempt": attempt,
                "failure_kind": failure_kind,
                "error_kind": error_kind,
                "error": message[:2000],
            },
        )

    def _synthetic_status_result(
        self,
        node_id: str,
        status: NodeStatus,
        *,
        error_kind: str,
        message: str,
    ) -> NodeResult:
        context = self._context
        if context is None:  # pragma: no cover - 只在 run() 之后调用
            raise RuntimeError("run context is missing")
        return NodeResult(
            node_id=node_id,
            instance_id=f"{node_id}@{self._attempts.get(node_id, 0)}",
            run_id=context.run_id,
            status=status,
            output={},
            citations=[],
            evidence_pack_ids=[],
            artifacts=[],
            usage={},
            started_at=_now(),
            finished_at=_now(),
            policy_id=context.policy_id,
            error={"kind": error_kind, "message": message[:2000]},
        )

    def _max_attempts(self, node: CompiledNode) -> int:
        return max(1, int(node.budget.get("max_attempts", 1)))

    def _node_input(self, node: CompiledNode, attempt: int) -> dict[str, Any]:
        context = self._context
        if context is None:  # pragma: no cover - _execute 只在 run() 之后调用
            raise RuntimeError("run context is missing")
        upstream = {
            dependency: self._results[dependency].model_dump(mode="json")
            for dependency in node.depends_on
            if dependency in self._results
        }
        payload: dict[str, Any] = {
            "run_inputs": dict(context.inputs),
            "upstream": upstream,
            "attempt": attempt,
        }
        decision = self._approvals.get(node.node_id)
        if decision is not None:
            payload["approval"] = decision.model_dump(mode="json")
        return payload

    # ------------------------------------------------------------------
    # 终态与 journal
    # ------------------------------------------------------------------

    def _settle(self) -> RunSettlement:
        context = self._context
        if context is None:  # pragma: no cover - run() 已建立 context
            raise RuntimeError("run context is missing")
        if self._cancel_requested:
            # 中途 cancel 后，尚未开始 / 仍 pending 的节点补记 cancelled（不调 runner）。
            self._mark_pending_cancelled()
        all_completed = all(
            self._status[node_id] == "completed" for node_id in self._order
        )
        failure_values = set(self._failure_kinds.values())
        awaiting = any(
            self._status[node_id] == "needs_human" for node_id in self._order
        )
        if self._cancel_requested:
            status: RunStatus = "cancelled"
            failure_kind: str | None = "user_cancelled"
        elif self._superseded_reason is not None:
            status = "superseded"
            failure_kind = "run_superseded"
        elif all_completed:
            status = "completed"
            failure_kind = None
        elif self._interrupt_requested:
            status = "failed"
            failure_kind = "internal_error"
        elif any(
            self._status[node_id] == "failed" for node_id in self._order
        ):
            status = "failed"
            if "budget_exceeded" in failure_values:
                failure_kind = "budget_exceeded"
            elif "approval_rejected" in failure_values:
                failure_kind = "approval_rejected"
            elif "user_cancelled" in failure_values:
                failure_kind = "user_cancelled"
            else:
                failure_kind = "node_failed"
        elif awaiting:
            status = "needs_human"
            failure_kind = "approval_unavailable"
        else:
            status = "failed"
            failure_kind = "internal_error"

        counts = {
            state: 0
            for state in (
                "completed",
                "failed",
                "cancelled",
                "blocked",
                "pending",
                "needs_human",
                "superseded",
            )
        }
        for state in self._status.values():
            if state in counts:
                counts[state] += 1
        attempts = {
            node_id: count
            for node_id, count in self._attempts.items()
            if count > 0
        }
        self._new_entry(
            "run/settled",
            None,
            {
                "status": status,
                "failure_kind": failure_kind,
                "spec_hash": context.spec_hash,
                **counts,
                "attempts": attempts,
                "cancel_reason": self._cancel_reason or None,
                "interrupt_reason": self._interrupt_reason or None,
                "awaiting_human": sorted(self._awaiting_human),
                "superseded_reason": self._superseded_reason,
            },
        )
        result_order = [
            node_id for node_id in self._order if node_id in self._results
        ] + [
            node_id for node_id in self._retired if node_id in self._results
        ]
        results = tuple(self._results[node_id] for node_id in result_order)
        settlement = RunSettlement(
            run_id=context.run_id,
            status=status,
            node_results=results,
            failure_kind=failure_kind,
            journal=tuple(self._journal),
        )
        self._settlement = settlement
        return settlement

    def _mark_pending_cancelled(self) -> None:
        for node_id in self._order:
            if self._status[node_id] != "pending":
                continue
            self._status[node_id] = "cancelled"
            self._new_entry(
                "node/cancelled",
                node_id,
                {
                    "role": self._nodes[node_id].role,
                    "reason": self._cancel_reason or "user_cancelled",
                },
            )

    def _new_entry(
        self,
        entry_type: str,
        node_id: str | None,
        payload: dict[str, Any],
    ) -> RunJournalEntry:
        entry = RunJournalEntry(
            seq=len(self._journal) + 1,
            type=entry_type,
            node_id=node_id,
            payload=payload,
            created_at=_now(),
        )
        self._journal.append(entry)
        return entry

    # ------------------------------------------------------------------
    # Journal → H0 LedgerEvent
    # ------------------------------------------------------------------

    def to_ledger_events(
        self,
        settlement: RunSettlement,
        *,
        workspace_id: str,
    ) -> list[LedgerEvent]:
        """把 journal 翻译成 ``StreamKind.RUN`` 的 H0 LedgerEvent（只构造、不落库）。

        ``stream_id=run_id``，``seq`` 与 journal 一一对应，``payload`` 只保留轻量字段；
        所有事件 ``model_visible=False``（journal 不进入模型上下文）。
        """

        context = self._context
        snapshot_id = context.snapshot_id if context is not None else None
        policy_id = context.policy_id if context is not None else None
        events: list[LedgerEvent] = []
        previous_event_id: str | None = None
        for entry in settlement.journal:
            payload = dict(entry.payload)
            if entry.node_id is not None:
                payload.setdefault("node_id", entry.node_id)
            event_id = f"{settlement.run_id}-{entry.seq}"
            event = LedgerEvent(
                event_id=event_id,
                stream_id=settlement.run_id,
                stream_kind=StreamKind.RUN,
                seq=entry.seq,
                type=entry.type,
                actor=self._actor_for(entry.node_id),
                workspace_id=workspace_id,
                snapshot_id=snapshot_id,
                policy_id=policy_id,
                model_visible=False,
                payload=payload,
                causation_id=previous_event_id,
                correlation_id=settlement.run_id,
                created_at=entry.created_at,
            )
            events.append(event)
            previous_event_id = event_id
        return events

    def _actor_for(self, node_id: str | None) -> Actor:
        if node_id is None:
            return Actor.SYSTEM
        node = self._nodes.get(node_id) or self._retired_nodes.get(node_id)
        if node is None:  # pragma: no cover - 节点必须来自 graph
            return Actor.SYSTEM
        return _ACTOR_BY_ROLE.get(node.role, Actor.AGENT)


def _light_result_payload(result: NodeResult) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "instance_id": result.instance_id,
        "status": result.status.value,
        "usage": dict(result.usage),
        "citation_count": len(result.citations),
        "evidence_pack_ids": list(result.evidence_pack_ids),
        "artifact_count": len(result.artifacts),
        "output_keys": sorted(result.output),
    }
    if result.error is not None:
        payload["error"] = dict(result.error)
    return payload
