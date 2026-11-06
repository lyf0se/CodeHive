"""Harness v2 H3 第一刀：ToolPipeline、ExecutionPolicy 门禁与 Approval 状态机。

本模块是纯 harness 层切片，只有内存对象与纯函数：

- ``evaluate_effect``：把 H0 冻结的 ``ExecutionPolicy`` + ``ToolEffect`` 判定成
  ``GuardDecision``；除显式放行外一律 fail-closed。
- ``ToolPipeline``：固定 ``PRE → GUARD → (APPROVAL) → EXECUTE → POST → SETTLED``
  的确定性阶段机；在 guard / approval / pre-hook 任一阶段被拒绝时，executor 的调用
  次数必须为 0，产出的 ``FrozenToolResult`` 不可再变。
- ``ApprovalStateMachine``：进程内审批票据状态机（pending → decided / expired），
  ``expire`` 只产生 ``unavailable``，永远不会变成允许。

明确的未落地边界（本刀不声称 H3 Phase 完成，逐条见 docs/35）：

- 没有真实 Docker / subprocess / 文件系统探针：``sandbox_available`` 是调用方注入的
  布尔值，不是 capability probe；``ReadOnlyView`` / ``PatchOverlay`` /
  ``TestSandbox`` / ``ApplyGate`` 全部未实现。
- 审批只在进程内存里，未持久化 ``ApprovalRequest`` / ``ApprovalDecision``，
  未接 UI、Future、多 worker，进程重启即丢失。
- 未接入 Chat 工具、``!command``、Hooks、MCP、``run_tests`` / ``apply_patch`` /
  ``write_file`` 的真实调用路径；真实接入属于后续 H3 刀。
- 不写 ledger、不写数据库、不发网络、不启动任何进程。
"""

from __future__ import annotations

import inspect
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal

from app.harness.contracts import (
    Actor,
    ApprovalDecision,
    ApprovalMode,
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalStatus,
    Enforcement,
    ExecutionPolicy,
    NetworkPolicy,
    SideEffectScope,
    ToolEffect,
)

# ---------------------------------------------------------------------------
# §11.3 失败分类里与本刀相关的取值
# ---------------------------------------------------------------------------

FAILURE_POLICY_TOO_WEAK = "policy_too_weak"
FAILURE_APPROVAL_REJECTED = "approval_rejected"
FAILURE_APPROVAL_UNAVAILABLE = "approval_unavailable"
FAILURE_USER_CANCELLED = "user_cancelled"
FAILURE_SANDBOX_UNAVAILABLE = "sandbox_unavailable"
FAILURE_SANDBOX_PARTIAL = "sandbox_partial"
FAILURE_INTERNAL_ERROR = "internal_error"

_APPROVAL_FAILURE_BY_OUTCOME: dict[ApprovalOutcome, str] = {
    ApprovalOutcome.REJECTED: FAILURE_APPROVAL_REJECTED,
    ApprovalOutcome.CANCELLED: FAILURE_USER_CANCELLED,
    ApprovalOutcome.UNAVAILABLE: FAILURE_APPROVAL_UNAVAILABLE,
}


def _now() -> datetime:
    return datetime.now(UTC)


# ---------------------------------------------------------------------------
# ExecutionPolicy 门禁：evaluate_effect
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GuardDecision:
    """``ExecutionPolicy`` 门禁的判定结果（不可变）。

    ``failure_kind`` 取值来自 docs/25 §11.3 的失败分类，本刀会产生：
    ``policy_too_weak`` / ``approval_rejected`` / ``user_cancelled`` /
    ``approval_unavailable`` / ``sandbox_unavailable`` / ``sandbox_partial``。
    放行时 ``failure_kind`` 为 ``None``。
    """

    allowed: bool
    needs_approval: bool
    reason: str
    warnings: tuple[str, ...] = ()
    failure_kind: str | None = None


def _deny(
    failure_kind: str,
    reason: str,
    *,
    warnings: Sequence[str] = (),
    needs_approval: bool = False,
) -> GuardDecision:
    return GuardDecision(
        allowed=False,
        needs_approval=needs_approval,
        reason=reason,
        warnings=tuple(warnings),
        failure_kind=failure_kind,
    )


def evaluate_effect(
    policy: ExecutionPolicy,
    effect: ToolEffect,
    *,
    approval: ApprovalDecision | None = None,
    sandbox_available: bool = True,
) -> GuardDecision:
    """判定一个 ``ToolEffect`` 在给定 ``ExecutionPolicy`` 下能否执行。

    规则按**能力硬约束优先、审批其次**的顺序求值：sandbox 不可用、策略强度不足
    这类约束是审批无法解除的（即使 allowed-once 也不能凭空变出 Docker），所以它们
    先报告；审批只决定“是否已获得人的许可”。

    规则表（全部 fail-closed，命中即拒绝）：

    ===== ==================================================== ======================
    编号  条件                                                 失败分类
    ===== ==================================================== ======================
    R1    ``not read_only`` 或 ``executable``，但                ``policy_too_weak``
          ``needs_approval=False``
    R2    ``not read_only`` 且 policy 审批模式为 NEVER/DENY     ``policy_too_weak``
    R3    ``needs_approval`` 且没有可用决定：ASK+None           ``approval_unavailable``
          或 NEVER/DENY（只读但声明需要审批的情形）
    R4    给出决定的 outcome 不是 ``allowed-once``              rejected →
          （rejected→approval_rejected，cancelled→              ``approval_rejected``
          user_cancelled，unavailable→approval_unavailable）     cancelled →
                                                                ``user_cancelled``
                                                                unavailable →
                                                                ``approval_unavailable``
    R5    ``executable`` 且 effect ``enforcement=partial``，     ``sandbox_partial``
          而 policy ``enforcement=full``
    R6    ``executable`` 且 effect ``enforcement=full``，         ``sandbox_unavailable``
          而 ``sandbox_available=False``（Docker 缺失）
    R7    effect ``network=allowlist`` 而 policy ``network=none`` ``policy_too_weak``
    ===== ==================================================== ======================

    放行条件：只读且 ``side_effect_scope=none`` 的 effect 无需审批即可放行；
    其它 effect 必须要么拿到 ``allowed-once``，要么由
    ``policy.approval=preapproved`` 的策略级预授权覆盖（后者只记 warning，因为
    ``preapproval_id`` 尚未与持久 ``ApprovalDecision`` 校验）。

    参数 ``sandbox_available`` 是注入的能力事实，不是真实探针；本刀不启动 Docker。
    """
    warnings: list[str] = []

    read_only = bool(effect.read_only)
    executable = bool(effect.executable)
    needs_approval = bool(effect.needs_approval)

    # R1：能力声明与审批声明必须自洽；契约层已禁止这种形状，这里仍防御一次，
    # 因为 model_construct / 反序列化旧数据都可能绕过契约校验。
    if (not read_only or executable) and not needs_approval:
        return _deny(
            FAILURE_POLICY_TOO_WEAK,
            "tool effect declares mutating/executing capability but needs_approval=False; "
            "the policy gate refuses high-risk effects without an approval requirement",
        )

    # R2：策略的审批模式必须真的能承载不变量 I6 的写操作。
    if not read_only and policy.approval in (ApprovalMode.NEVER, ApprovalMode.DENY):
        return _deny(
            FAILURE_POLICY_TOO_WEAK,
            f"policy approval mode is {policy.approval.value}; a non-read_only tool effect "
            "can never be authorized under it",
        )

    # R5：可执行工具声称的 enforcement 必须与策略要求对齐。
    if executable:
        if effect.enforcement is Enforcement.NOT_APPLICABLE:
            return _deny(
                FAILURE_POLICY_TOO_WEAK,
                "executable tool effect must declare enforcement=full|partial",
            )
        if effect.enforcement is Enforcement.PARTIAL:
            if policy.enforcement is Enforcement.FULL:
                return _deny(
                    FAILURE_SANDBOX_PARTIAL,
                    "executable tool only guarantees partial enforcement while the policy "
                    "demands full enforcement; refusing to run a high-risk command without "
                    "a real sandbox",
                )
            warnings.append(
                "partial enforcement: subprocess 只是便利边界，不是安全边界；"
                "高风险命令不得依赖它"
            )
        elif effect.enforcement is Enforcement.FULL and (
            policy.enforcement is not Enforcement.FULL
        ):
            warnings.append(
                "policy 未声明 full enforcement，但工具声称 full；"
                "能力探针未落地，按工具声明继续并保留该差异"
            )

        # R6：Docker/沙箱缺失时高风险工具 fail-closed，绝不降级成裸 shell（I9）。
        if effect.enforcement is Enforcement.FULL and not sandbox_available:
            return _deny(
                FAILURE_SANDBOX_UNAVAILABLE,
                "sandbox provider unavailable (e.g. Docker missing); executable tool is "
                "fail-closed instead of downgrading to a bare shell",
            )

    # R7：网络能力必须由策略显式允许。
    if effect.network is NetworkPolicy.ALLOWLIST:
        if policy.network is not NetworkPolicy.ALLOWLIST:
            return _deny(
                FAILURE_POLICY_TOO_WEAK,
                "tool effect requests a network allowlist but policy declares network=none",
            )
        warnings.append(
            "network allowlist permitted by policy; 出口限制仍应由 provider 强制（本刀未实现）"
        )

    # R4：已经给出的审批决定是权威的，非 allowed-once 一律按拒绝处理。
    approved = False
    if approval is not None:
        if approval.outcome is not ApprovalOutcome.ALLOWED_ONCE:
            failure_kind = _APPROVAL_FAILURE_BY_OUTCOME.get(
                approval.outcome, FAILURE_APPROVAL_UNAVAILABLE
            )
            return _deny(
                failure_kind,
                f"approval outcome is {approval.outcome.value}; non allowed-once decisions "
                "are rejections, never a partial permission",
                warnings=tuple(warnings),
            )
        approved = needs_approval
        if not needs_approval:
            warnings.append(
                "allowed-once 决定被提供给一个不需要审批的只读调用；已忽略该决定"
            )

    # R3：需要审批但当前没有可用决定。
    if needs_approval and not approved:
        mode = policy.approval
        if mode is ApprovalMode.PREAPPROVED:
            approved = True
            warnings.append(
                "policy preapproval_id 满足审批，但未与持久 ApprovalDecision 校验"
                "（H3 持久审批未落地）"
            )
        elif mode is ApprovalMode.ASK:
            return _deny(
                FAILURE_APPROVAL_UNAVAILABLE,
                "approval is required but no ApprovalDecision was supplied; fail-closed "
                "before any side effect",
                warnings=tuple(warnings),
                needs_approval=True,
            )
        else:  # NEVER / DENY 走不到写操作，但只读且声明需要审批时会命中
            return _deny(
                FAILURE_APPROVAL_UNAVAILABLE,
                f"policy approval mode is {mode.value}; it cannot produce an allowed-once "
                "decision",
                warnings=tuple(warnings),
                needs_approval=True,
            )

    if read_only and effect.side_effect_scope is SideEffectScope.NONE:
        reason = "read_only effect with side_effect_scope=none: no approval required"
    elif approved:
        reason = (
            "policy guard passed with an allowed-once approval"
            if approval is not None
            else "policy guard passed via policy-level preapproval"
        )
    else:
        reason = "policy guard passed"
    return GuardDecision(
        allowed=True,
        needs_approval=False,
        reason=reason,
        warnings=tuple(warnings),
        failure_kind=None,
    )


# ---------------------------------------------------------------------------
# Approval 状态机（进程内，fail-closed）
# ---------------------------------------------------------------------------


@dataclass
class ApprovalTicket:
    """一次审批请求在进程内的票据；``expire`` 只会变成 unavailable。"""

    request_id: str
    status: ApprovalStatus
    outcome: ApprovalOutcome | None
    decided_at: datetime | None
    expires_at: datetime | None

    @property
    def executable(self) -> bool:
        return (
            self.status is ApprovalStatus.DECIDED
            and self.outcome is ApprovalOutcome.ALLOWED_ONCE
        )


class ApprovalStateMachine:
    """进程内审批状态机：``pending → decided`` / ``pending → expired(unavailable)``。

    fail-closed 约定：

    - 未知 ``request_id`` 一律 ``KeyError``，不默认放行；
    - 同一个 request 只允许 ``decide`` 一次，重复决定抛 ``ValueError``；
    - ``expire`` 只把票据置为 ``unavailable``，``is_executable`` 恒为 False；
    - ``rejected`` / ``cancelled`` / ``unavailable`` 全部 ``is_executable=False``。

    这是**状态机级**实现：``ApprovalRequest`` / ``ApprovalDecision`` 没有持久化，
    也没有接 UI、Future 或跨 worker 一致性。
    """

    def __init__(self) -> None:
        self._tickets: dict[str, ApprovalTicket] = {}
        self._decisions: dict[str, ApprovalDecision] = {}

    def request(self, request: ApprovalRequest) -> ApprovalTicket:
        """登记一个 pending 票据；重复 request_id 或已决定请求都拒绝。"""
        if request.request_id in self._tickets:
            raise ValueError(f"duplicate approval request_id: {request.request_id!r}")
        if request.status is ApprovalStatus.DECIDED:
            raise ValueError(
                "cannot open a ticket for an already decided ApprovalRequest: "
                f"{request.request_id!r}"
            )
        ticket = ApprovalTicket(
            request_id=request.request_id,
            status=ApprovalStatus.PENDING,
            outcome=None,
            decided_at=None,
            expires_at=request.expires_at,
        )
        self._tickets[request.request_id] = ticket
        return ticket

    def decide(
        self,
        request_id: str,
        outcome: ApprovalOutcome,
        *,
        actor: Actor = Actor.HUMAN,
        decided_seq: int = 1,
        reason: str = "",
        decided_at: datetime | None = None,
    ) -> ApprovalDecision:
        """单次决定；重复决定抛 ``ValueError``（幂等重放属于 H2 持久层）。"""
        ticket = self._require_ticket(request_id)
        if ticket.status is ApprovalStatus.DECIDED:
            raise ValueError(
                f"approval request {request_id!r} was already decided; decisions are "
                "single-shot"
            )
        decided = decided_at or _now()
        decision = ApprovalDecision(
            request_id=request_id,
            outcome=outcome,
            decided_seq=decided_seq,
            actor=actor,
            reason=reason,
            decided_at=decided,
        )
        ticket.status = ApprovalStatus.DECIDED
        ticket.outcome = outcome
        ticket.decided_at = decided
        self._decisions[request_id] = decision
        return decision

    def expire(self, request_id: str, *, at: datetime | None = None) -> ApprovalTicket:
        """超时：票据变为 ``unavailable``，不是允许；已决定的票据不允许被改写。"""
        ticket = self._require_ticket(request_id)
        if ticket.status is ApprovalStatus.DECIDED:
            raise ValueError(
                f"approval request {request_id!r} was already decided; expire must not "
                "rewrite an existing decision"
            )
        decided = at or _now()
        ticket.status = ApprovalStatus.DECIDED
        ticket.outcome = ApprovalOutcome.UNAVAILABLE
        ticket.decided_at = decided
        return ticket

    def is_executable(self, request_id: str) -> bool:
        """只有 ``allowed-once`` 且已 decided 才可执行；其它一律 False。"""
        return self._require_ticket(request_id).executable

    def ticket(self, request_id: str) -> ApprovalTicket:
        return self._require_ticket(request_id)

    def decision_for(self, request_id: str) -> ApprovalDecision | None:
        self._require_ticket(request_id)
        return self._decisions.get(request_id)

    def _require_ticket(self, request_id: str) -> ApprovalTicket:
        try:
            return self._tickets[request_id]
        except KeyError:
            raise KeyError(f"unknown approval request_id: {request_id!r}") from None


# ---------------------------------------------------------------------------
# ToolPipeline 阶段机
# ---------------------------------------------------------------------------


class PipelineStage(StrEnum):
    PRE = "pre"
    GUARD = "guard"
    APPROVAL = "approval"
    EXECUTE = "execute"
    POST = "post"
    SETTLED = "settled"


ToolStatus = Literal["completed", "failed", "cancelled", "denied", "needs_approval"]


@dataclass(frozen=True)
class ToolCall:
    """一次工具调用。``approval`` 是调用方已经持有的决定（若有）。

    ``ToolCall`` 本身是冻结的；``arguments`` 的字典内容不做深拷贝（本刀不修改它）。
    """

    call_id: str
    tool: str
    arguments: dict[str, Any]
    effect: ToolEffect
    policy: ExecutionPolicy
    approval: ApprovalDecision | None = None


@dataclass(frozen=True)
class FrozenToolResult:
    """工具调用的终态结果（不可变）。

    - ``status``：``completed`` / ``failed`` / ``cancelled`` / ``denied`` /
      ``needs_approval``。
    - ``stages``：按顺序记录已经走过的阶段，最后一个恒为 ``settled``。
    - ``approved``：本次调用是否由 ``allowed-once`` 决定或策略级预授权放行。
    - ``side_effects_applied``：executor 是否**已被调用**（可能已产生副作用）。
      guard / approval / pre-hook 拒绝时为 False，这是 I6 的可观测断言点。
    - ``warnings``：门禁与 post-hook 的附加提示；它不改变 ``status``。
    """

    call_id: str
    tool: str
    status: ToolStatus
    output: dict[str, Any] = field(default_factory=dict)
    error: str | None = None
    stages: tuple[str, ...] = ()
    approved: bool = False
    side_effects_applied: bool = False
    warnings: tuple[str, ...] = ()


def _hook_name(hook: Any) -> str:
    return str(getattr(hook, "__name__", None) or repr(hook))


def _normalize_hooks(
    hooks: Mapping[str, Sequence[Callable[..., Any]]] | None,
) -> tuple[list[Callable[..., Any]], list[Callable[..., Any]]]:
    if hooks is None:
        return [], []
    if not isinstance(hooks, Mapping):
        raise TypeError("hooks must be a mapping with 'pre_hooks' and 'post_hooks' keys")
    unknown = set(hooks) - {"pre_hooks", "post_hooks"}
    if unknown:
        raise ValueError(f"unknown hook group(s): {sorted(unknown)}")
    pre = list(hooks.get("pre_hooks") or ())
    post = list(hooks.get("post_hooks") or ())
    for group_name, group in (("pre_hooks", pre), ("post_hooks", post)):
        for hook in group:
            if not callable(hook):
                raise TypeError(f"{group_name} entries must be callable: {hook!r}")
    return pre, post


def _terminal_stages(stages: Sequence[str]) -> tuple[str, ...]:
    values = list(stages)
    if not values or values[-1] != PipelineStage.SETTLED.value:
        values.append(PipelineStage.SETTLED.value)
    return tuple(values)


def _approval_was_granted(call: ToolCall, policy: ExecutionPolicy) -> bool:
    """``evaluate_effect`` 放行后，判断本次调用是否由审批/预授权支撑。

    ``GuardDecision`` 只暴露 allowed / needs_approval / failure_kind，不再复制一份
    审批结果；这里按已经放行的事实还原：声明需要审批的 effect，要么持有
    ``allowed-once`` 决定，要么由 ``approval=preapproved`` 的策略级预授权覆盖。
    """
    if not call.effect.needs_approval:
        return False
    if (
        call.approval is not None
        and call.approval.outcome is ApprovalOutcome.ALLOWED_ONCE
    ):
        return True
    return policy.approval is ApprovalMode.PREAPPROVED


class ToolPipeline:
    """固定阶段机的工具流水线。

    阶段顺序严格是 ``pre → guard → (approval) → execute → post → settled``：
    guard 或 approval 的拒绝、pre-hook 的异常都不会触碰 executor。

    ``policy_resolver`` 是可选钩子：返回 ``ExecutionPolicy`` 时覆盖
    ``call.policy``（用于按会话/快照动态选策略），返回 ``None`` 时沿用调用自带策略。
    executor 默认是 ``None``，表示“没有 provider 就不执行”，此时结果是
    ``failed`` + ``internal_error``，不是静默成功。

    hooks 形如 ``{"pre_hooks": [...], "post_hooks": [...]}``，按注册顺序执行：
    pre-hook 抛异常 → ``failed`` 且不执行 executor；post-hook 抛异常 → 结果仍是
    ``completed``，只追加 warning（已冻结的结果不被改写）。
    """

    def __init__(
        self,
        policy_resolver: Callable[[ToolCall], Any] | None = None,
        sandbox_available: bool = True,
        executor: Callable[[ToolCall], Any] | None = None,
        hooks: Mapping[str, Sequence[Callable[..., Any]]] | None = None,
    ) -> None:
        if policy_resolver is not None and not callable(policy_resolver):
            raise TypeError("policy_resolver must be callable or None")
        if executor is not None and not callable(executor):
            raise TypeError("executor must be callable or None")
        pre_hooks, post_hooks = _normalize_hooks(hooks)
        self._policy_resolver = policy_resolver
        self._sandbox_available = bool(sandbox_available)
        self._executor = executor
        self._pre_hooks = pre_hooks
        self._post_hooks = post_hooks

    # -- 公共入口 ---------------------------------------------------------

    async def run(self, call: ToolCall) -> FrozenToolResult:
        """执行一次工具调用，返回不可变的终态结果。"""
        stages: list[str] = [PipelineStage.PRE.value]
        warnings: list[str] = []
        pre_output: dict[str, Any] = {}

        # PRE：解析策略，再按注册顺序跑 pre-hook。
        try:
            policy = call.policy
            if self._policy_resolver is not None:
                resolved = self._policy_resolver(call)
                if inspect.isawaitable(resolved):
                    resolved = await resolved
                if resolved is not None:
                    policy = resolved
        except Exception as exc:  # noqa: BLE001 - 任何解析失败都必须 fail-closed
            return self._failed(
                call,
                stages=stages,
                error=f"{FAILURE_INTERNAL_ERROR}: policy resolver failed: {exc}",
                warnings=warnings,
            )
        if policy is None:
            return self._failed(
                call,
                stages=stages,
                error=f"{FAILURE_INTERNAL_ERROR}: no execution policy available",
                warnings=warnings,
            )

        for hook in self._pre_hooks:
            try:
                produced = hook(call)
                if inspect.isawaitable(produced):
                    produced = await produced
            except Exception as exc:  # noqa: BLE001 - pre-hook 失败即拒绝执行
                warnings.append(
                    f"pre hook {_hook_name(hook)} raised {type(exc).__name__}: {exc}"
                )
                return self._failed(
                    call,
                    stages=stages,
                    error=(
                        f"{FAILURE_INTERNAL_ERROR}: pre hook {_hook_name(hook)} failed: "
                        f"{exc}"
                    ),
                    warnings=warnings,
                )
            if isinstance(produced, Mapping):
                pre_output.update(produced)
            elif produced is not None:
                warnings.append(
                    f"pre hook {_hook_name(hook)} returned non-mapping "
                    f"{type(produced).__name__}; ignored"
                )

        # GUARD：策略门禁，拒绝时绝不进入 execute。
        stages.append(PipelineStage.GUARD.value)
        try:
            decision = evaluate_effect(
                policy,
                call.effect,
                approval=call.approval,
                sandbox_available=self._sandbox_available,
            )
        except Exception as exc:  # noqa: BLE001 - 门禁自身异常也必须 fail-closed
            return self._failed(
                call,
                stages=stages,
                error=f"{FAILURE_INTERNAL_ERROR}: policy guard failed: {exc}",
                warnings=warnings,
            )
        warnings.extend(decision.warnings)

        if decision.needs_approval:
            stages.append(PipelineStage.APPROVAL.value)
            return FrozenToolResult(
                call_id=call.call_id,
                tool=call.tool,
                status="needs_approval",
                output={},
                error=f"{decision.failure_kind}: {decision.reason}",
                stages=_terminal_stages(stages),
                approved=False,
                side_effects_applied=False,
                warnings=tuple(warnings),
            )

        if not decision.allowed:
            status: ToolStatus = (
                "cancelled"
                if decision.failure_kind == FAILURE_USER_CANCELLED
                else "denied"
            )
            return FrozenToolResult(
                call_id=call.call_id,
                tool=call.tool,
                status=status,
                output={},
                error=f"{decision.failure_kind}: {decision.reason}",
                stages=_terminal_stages(stages),
                approved=False,
                side_effects_applied=False,
                warnings=tuple(warnings),
            )

        approved = _approval_was_granted(call, policy)
        if approved or call.effect.needs_approval or call.approval is not None:
            stages.append(PipelineStage.APPROVAL.value)

        # EXECUTE：只有走到这里才允许触碰真实世界。
        stages.append(PipelineStage.EXECUTE.value)
        if self._executor is None:
            return self._failed(
                call,
                stages=stages,
                error=(
                    f"{FAILURE_INTERNAL_ERROR}: no executor provider is registered; "
                    "the tool is not executed (default deny)"
                ),
                warnings=warnings,
            )
        try:
            raw = self._executor(call)
            if inspect.isawaitable(raw):
                raw = await raw
        except Exception as exc:  # noqa: BLE001 - executor 失败必须变成终态而不是崩溃
            warnings.append(
                "executor raised; 副作用可能已部分发生，结果不可回滚（未实现补偿）"
            )
            return FrozenToolResult(
                call_id=call.call_id,
                tool=call.tool,
                status="failed",
                output={},
                error=f"{FAILURE_INTERNAL_ERROR}: executor raised {type(exc).__name__}: {exc}",
                stages=_terminal_stages(stages),
                approved=approved,
                side_effects_applied=True,
                warnings=tuple(warnings),
            )
        if not isinstance(raw, Mapping):
            return self._failed(
                call,
                stages=stages,
                error=(
                    f"{FAILURE_INTERNAL_ERROR}: executor must return a mapping, got "
                    f"{type(raw).__name__}"
                ),
                warnings=warnings,
                side_effects_applied=True,
                approved=approved,
            )
        output: dict[str, Any] = {**pre_output, **dict(raw)}

        # POST：post-hook 只能追加 warning，不能改写状态或产生第二份真源。
        stages.append(PipelineStage.POST.value)
        provisional = FrozenToolResult(
            call_id=call.call_id,
            tool=call.tool,
            status="completed",
            output=dict(output),
            error=None,
            stages=_terminal_stages(stages),
            approved=approved,
            side_effects_applied=True,
            warnings=tuple(warnings),
        )
        for hook in self._post_hooks:
            try:
                returned = hook(call, provisional)
                if inspect.isawaitable(returned):
                    returned = await returned
            except Exception as exc:  # noqa: BLE001 - post-hook 失败不推翻已完成结果
                warnings.append(
                    f"post hook {_hook_name(hook)} raised {type(exc).__name__}: {exc}; "
                    "frozen result unchanged"
                )
                continue
            if returned is None:
                continue
            if isinstance(returned, str):
                warnings.append(returned)
            elif isinstance(returned, Sequence):
                warnings.extend(str(item) for item in returned)
            else:
                warnings.append(
                    f"post hook {_hook_name(hook)} returned unsupported "
                    f"{type(returned).__name__}; ignored"
                )

        return FrozenToolResult(
            call_id=call.call_id,
            tool=call.tool,
            status="completed",
            output=output,
            error=None,
            stages=_terminal_stages(stages),
            approved=approved,
            side_effects_applied=True,
            warnings=tuple(warnings),
        )

    async def run_many(self, calls: list[ToolCall]) -> list[FrozenToolResult]:
        """顺序执行（不做并发，避免副作用顺序不确定）；单个失败不影响后续调用。"""
        results: list[FrozenToolResult] = []
        for call in calls:
            results.append(await self.run(call))
        return results

    # -- 内部工具 ---------------------------------------------------------

    def _failed(
        self,
        call: ToolCall,
        *,
        stages: Sequence[str],
        error: str,
        warnings: Sequence[str],
        side_effects_applied: bool = False,
        approved: bool = False,
    ) -> FrozenToolResult:
        return FrozenToolResult(
            call_id=call.call_id,
            tool=call.tool,
            status="failed",
            output={},
            error=error,
            stages=_terminal_stages(stages),
            approved=approved,
            side_effects_applied=side_effects_applied,
            warnings=tuple(warnings),
        )
