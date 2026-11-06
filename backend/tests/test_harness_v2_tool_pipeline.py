"""H3 第一刀：ToolPipeline / ExecutionPolicy 门禁 / Approval 状态机的聚焦用例。

纯本地：不连数据库、不发网络、不启 Docker、不读写真实工作区，也没有 skip。
所有“零副作用”断言都用 ``RecordingExecutor.calls`` 计数器证明 executor 真的没被调用，
而不是只看结果字段。
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from typing import Any

import pytest

from app.harness.contracts import (
    ApprovalDecision,
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalStatus,
    Enforcement,
    ExecutionPolicy,
    NetworkPolicy,
    SideEffectScope,
    ToolEffect,
)
from app.harness.tool_pipeline import (
    ApprovalStateMachine,
    ApprovalTicket,
    FrozenToolResult,
    GuardDecision,
    ToolCall,
    ToolPipeline,
    evaluate_effect,
)

NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# 夹具：策略 / 效果 / 审批决定 / executor
# ---------------------------------------------------------------------------


def policy_payload(**overrides: Any) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "policy_id": "policy-read-only",
        "profile": "read_only",
        "fs_roots": ["${workspace_root}"],
        "write_roots": [],
        "network": "none",
        "exec_allowlist": [],
        "env_allowlist": ["PATH"],
        "approval": "preapproved",
        "preapproval_id": "world:read-only-view",
        "resources": {
            "cpu": 1,
            "memory_mb": 256,
            "timeout_seconds": 30,
            "max_output_bytes": 65536,
            "max_processes": 1,
        },
        "enforcement": "full",
    }
    payload.update(overrides)
    return payload


READ_ONLY_POLICY = ExecutionPolicy.model_validate(policy_payload())
NETWORK_POLICY = ExecutionPolicy.model_validate(
    policy_payload(policy_id="policy-read-only-net", network="allowlist")
)
WRITE_POLICY = ExecutionPolicy.model_validate(
    policy_payload(
        policy_id="policy-workspace-write",
        profile="workspace_write",
        write_roots=["${workspace_root}"],
        approval="ask",
        preapproval_id=None,
    )
)
TEST_DOCKER_POLICY = ExecutionPolicy.model_validate(
    policy_payload(
        policy_id="policy-test-docker",
        profile="test",
        fs_roots=["${patch_overlay}"],
        write_roots=["${tmpfs}"],
        exec_allowlist=["python -m pytest"],
        approval="ask",
        preapproval_id=None,
    )
)
TEST_SUBPROCESS_POLICY = ExecutionPolicy.model_validate(
    policy_payload(
        policy_id="policy-test-subprocess",
        profile="test",
        fs_roots=["${patch_overlay}"],
        write_roots=["${tmpfs}"],
        exec_allowlist=["python -m pytest"],
        approval="ask",
        preapproval_id=None,
        enforcement="partial",
    )
)
NEVER_POLICY = ExecutionPolicy.model_validate(
    policy_payload(
        policy_id="policy-test-never",
        profile="test",
        fs_roots=["${patch_overlay}"],
        write_roots=["${tmpfs}"],
        exec_allowlist=["python -m pytest"],
        approval="never",
        preapproval_id=None,
    )
)

READ_FILE_EFFECT = ToolEffect(
    read_only=True,
    side_effect_scope="none",
    needs_approval=False,
    network="none",
    executable=False,
    enforcement="not_applicable",
)
WRITE_EFFECT = ToolEffect(
    read_only=False,
    side_effect_scope="workspace",
    needs_approval=True,
    network="none",
    executable=False,
    enforcement="full",
)
EXEC_FULL_EFFECT = ToolEffect(
    read_only=False,
    side_effect_scope="artifact",
    needs_approval=True,
    network="none",
    executable=True,
    enforcement="full",
)
EXEC_PARTIAL_EFFECT = ToolEffect(
    read_only=False,
    side_effect_scope="artifact",
    needs_approval=True,
    network="none",
    executable=True,
    enforcement="partial",
)
NETWORK_EFFECT = ToolEffect(
    read_only=True,
    side_effect_scope="none",
    needs_approval=False,
    network="allowlist",
    executable=False,
    enforcement="not_applicable",
)
NEEDS_APPROVAL_READ_ONLY_EFFECT = ToolEffect(
    read_only=True,
    side_effect_scope="none",
    needs_approval=True,
    network="none",
    executable=False,
    enforcement="not_applicable",
)


def approval_decision(
    outcome: str = "allowed-once", request_id: str = "request-1"
) -> ApprovalDecision:
    return ApprovalDecision.model_validate(
        {
            "request_id": request_id,
            "outcome": outcome,
            "decided_seq": 8,
            "actor": "human",
            "reason": "reviewed in UI",
            "decided_at": NOW.isoformat(),
        }
    )


ALLOWED_ONCE = approval_decision()


class RecordingExecutor:
    """真实的 async executor，用 ``calls`` 计数证明“有没有被调用”。"""

    def __init__(self, output: dict[str, Any] | None = None) -> None:
        self.calls: list[ToolCall] = []
        self.output = {"ok": True} if output is None else output

    async def __call__(self, call: ToolCall) -> dict[str, Any]:
        self.calls.append(call)
        return dict(self.output)


def make_call(
    effect: ToolEffect,
    policy: ExecutionPolicy,
    *,
    call_id: str = "call-1",
    tool: str = "read_file",
    approval: ApprovalDecision | None = None,
) -> ToolCall:
    return ToolCall(
        call_id=call_id,
        tool=tool,
        arguments={"path": "backend/app/main.py"},
        effect=effect,
        policy=policy,
        approval=approval,
    )


def make_request(
    request_id: str = "request-1",
    *,
    status: ApprovalStatus = ApprovalStatus.PENDING,
    decided_seq: int | None = None,
    expires_at: datetime | None = None,
) -> ApprovalRequest:
    return ApprovalRequest.model_validate(
        {
            "request_id": request_id,
            "stream_id": "run-1",
            "kind": "tool",
            "status": status,
            "asked_seq": 1,
            "decided_seq": decided_seq,
            "expires_at": expires_at.isoformat() if expires_at else None,
            "policy_id": "policy-apply",
            "description": "run pytest",
        }
    )


# ---------------------------------------------------------------------------
# 1. 只读 effect：无审批直接放行，executor 1 次
# ---------------------------------------------------------------------------


def test_read_only_effect_is_allowed_without_approval() -> None:
    decision = evaluate_effect(READ_ONLY_POLICY, READ_FILE_EFFECT)
    assert isinstance(decision, GuardDecision)
    assert decision.allowed is True
    assert decision.needs_approval is False
    assert decision.failure_kind is None
    assert decision.warnings == ()
    assert "read_only" in decision.reason


async def test_read_only_pipeline_executes_exactly_once() -> None:
    executor = RecordingExecutor()
    pipeline = ToolPipeline(executor=executor)
    result = await pipeline.run(make_call(READ_FILE_EFFECT, READ_ONLY_POLICY))

    assert result.status == "completed"
    assert result.stages == ("pre", "guard", "execute", "post", "settled")
    assert result.approved is False
    assert result.side_effects_applied is True
    assert result.output == {"ok": True}
    assert result.error is None
    assert len(executor.calls) == 1


# ---------------------------------------------------------------------------
# 2. 写操作 + policy ApprovalMode.NEVER：拒绝，executor 0 次
# ---------------------------------------------------------------------------


def test_write_under_never_policy_is_policy_too_weak() -> None:
    decision = evaluate_effect(NEVER_POLICY, WRITE_EFFECT)
    assert decision.allowed is False
    assert decision.needs_approval is False
    assert decision.failure_kind == "policy_too_weak"


async def test_write_under_never_policy_never_reaches_executor() -> None:
    executor = RecordingExecutor()
    pipeline = ToolPipeline(executor=executor)
    result = await pipeline.run(make_call(WRITE_EFFECT, NEVER_POLICY))

    assert result.status == "denied"
    assert result.stages == ("pre", "guard", "settled")
    assert result.side_effects_applied is False
    assert result.approved is False
    assert result.error is not None
    assert result.error.startswith("policy_too_weak")
    assert len(executor.calls) == 0


# ---------------------------------------------------------------------------
# 3. 写操作需要审批但 approval=None：needs_approval，executor 0 次
# ---------------------------------------------------------------------------


def test_write_without_approval_requires_approval() -> None:
    decision = evaluate_effect(WRITE_POLICY, WRITE_EFFECT)
    assert decision.allowed is False
    assert decision.needs_approval is True
    assert decision.failure_kind == "approval_unavailable"


async def test_write_without_approval_stops_before_executor() -> None:
    executor = RecordingExecutor()
    pipeline = ToolPipeline(executor=executor)
    result = await pipeline.run(make_call(WRITE_EFFECT, WRITE_POLICY))

    assert result.status == "needs_approval"
    assert result.stages == ("pre", "guard", "approval", "settled")
    assert result.approved is False
    assert result.side_effects_applied is False
    assert result.error is not None
    assert result.error.startswith("approval_unavailable")
    assert len(executor.calls) == 0


# ---------------------------------------------------------------------------
# 4. rejected / cancelled / unavailable 一律拒绝（fail-closed，参数化）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("outcome", "expected_kind"),
    [
        ("rejected", "approval_rejected"),
        ("cancelled", "user_cancelled"),
        ("unavailable", "approval_unavailable"),
    ],
)
def test_non_allowed_outcomes_are_denied(
    outcome: str, expected_kind: str
) -> None:
    decision = evaluate_effect(
        WRITE_POLICY, WRITE_EFFECT, approval=approval_decision(outcome)
    )
    assert decision.allowed is False
    assert decision.needs_approval is False
    assert decision.failure_kind == expected_kind


@pytest.mark.parametrize(
    ("outcome", "expected_status"),
    [
        ("rejected", "denied"),
        ("cancelled", "cancelled"),
        ("unavailable", "denied"),
    ],
)
async def test_non_allowed_outcomes_never_reach_executor(
    outcome: str, expected_status: str
) -> None:
    executor = RecordingExecutor()
    pipeline = ToolPipeline(executor=executor)
    result = await pipeline.run(
        make_call(WRITE_EFFECT, WRITE_POLICY, approval=approval_decision(outcome))
    )

    assert result.status == expected_status
    assert result.stages == ("pre", "guard", "settled")
    assert result.approved is False
    assert result.side_effects_applied is False
    assert result.error is not None
    assert result.error.startswith(
        {
            "rejected": "approval_rejected",
            "cancelled": "user_cancelled",
            "unavailable": "approval_unavailable",
        }[outcome]
    )
    assert len(executor.calls) == 0


# ---------------------------------------------------------------------------
# 5. allowed-once：执行，approved=True，executor 1 次
# ---------------------------------------------------------------------------


async def test_allowed_once_executes_and_marks_approved() -> None:
    executor = RecordingExecutor()
    pipeline = ToolPipeline(executor=executor)
    result = await pipeline.run(
        make_call(WRITE_EFFECT, WRITE_POLICY, approval=ALLOWED_ONCE)
    )

    assert result.status == "completed"
    assert result.stages == ("pre", "guard", "approval", "execute", "post", "settled")
    assert result.approved is True
    assert result.side_effects_applied is True
    assert result.error is None
    assert len(executor.calls) == 1
    assert executor.calls[0].call_id == "call-1"


# ---------------------------------------------------------------------------
# 6. Docker/沙箱缺失：executable + enforcement=FULL 必须 fail-closed
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("approval", [None, ALLOWED_ONCE], ids=["no-approval", "allowed-once"])
def test_sandbox_unavailable_is_reported_even_with_approval(
    approval: ApprovalDecision | None,
) -> None:
    decision = evaluate_effect(
        TEST_DOCKER_POLICY,
        EXEC_FULL_EFFECT,
        approval=approval,
        sandbox_available=False,
    )
    assert decision.allowed is False
    assert decision.failure_kind == "sandbox_unavailable"
    assert "downgrad" in decision.reason


async def test_sandbox_unavailable_never_reaches_executor() -> None:
    executor = RecordingExecutor()
    pipeline = ToolPipeline(sandbox_available=False, executor=executor)
    result = await pipeline.run(
        make_call(EXEC_FULL_EFFECT, TEST_DOCKER_POLICY, approval=ALLOWED_ONCE)
    )

    assert result.status == "denied"
    assert result.stages == ("pre", "guard", "settled")
    assert result.side_effects_applied is False
    assert result.error is not None
    assert result.error.startswith("sandbox_unavailable")
    assert len(executor.calls) == 0


# ---------------------------------------------------------------------------
# 7. effect 自相矛盾（写操作却不声明需要审批）→ policy_too_weak
# ---------------------------------------------------------------------------


def weak_effect() -> ToolEffect:
    # 契约层禁止这种形状，这里用 model_construct 绕过，验证门禁自身的防御性。
    return ToolEffect.model_construct(
        read_only=False,
        side_effect_scope=SideEffectScope.WORKSPACE,
        needs_approval=False,
        network=NetworkPolicy.NONE,
        executable=False,
        enforcement=Enforcement.FULL,
    )


def test_mutating_effect_without_approval_requirement_is_rejected() -> None:
    decision = evaluate_effect(WRITE_POLICY, weak_effect())
    assert decision.allowed is False
    assert decision.failure_kind == "policy_too_weak"
    assert "needs_approval" in decision.reason


async def test_mutating_effect_without_approval_requirement_never_executes() -> None:
    executor = RecordingExecutor()
    pipeline = ToolPipeline(executor=executor)
    result = await pipeline.run(make_call(weak_effect(), WRITE_POLICY))

    assert result.status == "denied"
    assert result.side_effects_applied is False
    assert len(executor.calls) == 0


# ---------------------------------------------------------------------------
# 8. pre-hook 异常 → failed 且不执行；post-hook 异常 → 仍 completed，只加 warning
# ---------------------------------------------------------------------------


def exploding_pre_hook(call: ToolCall) -> None:
    raise RuntimeError("active workspace mutation detected")


async def test_pre_hook_failure_prevents_executor() -> None:
    executor = RecordingExecutor()
    pipeline = ToolPipeline(
        executor=executor, hooks={"pre_hooks": [exploding_pre_hook]}
    )
    result = await pipeline.run(make_call(READ_FILE_EFFECT, READ_ONLY_POLICY))

    assert result.status == "failed"
    assert result.stages == ("pre", "settled")
    assert result.side_effects_applied is False
    assert result.error is not None
    assert "internal_error" in result.error
    assert "active workspace mutation detected" in result.error
    assert len(executor.calls) == 0


async def test_pre_hooks_run_in_registration_order_and_merge_output() -> None:
    order: list[str] = []

    def first(call: ToolCall) -> dict[str, Any]:
        order.append("first")
        return {"pre_flag": True}

    def second(call: ToolCall) -> None:
        order.append("second")

    executor = RecordingExecutor(output={"ok": True})
    pipeline = ToolPipeline(executor=executor, hooks={"pre_hooks": [first, second]})
    result = await pipeline.run(make_call(READ_FILE_EFFECT, READ_ONLY_POLICY))

    assert order == ["first", "second"]
    assert result.status == "completed"
    assert result.output == {"pre_flag": True, "ok": True}
    assert len(executor.calls) == 1


async def test_post_hook_failure_keeps_completed_result() -> None:
    seen: list[FrozenToolResult] = []

    def bad_post(call: ToolCall, result: FrozenToolResult) -> None:
        seen.append(result)
        raise RuntimeError("post boom")

    def good_post(call: ToolCall, result: FrozenToolResult) -> list[str]:
        return ["post note"]

    executor = RecordingExecutor()
    pipeline = ToolPipeline(
        executor=executor, hooks={"post_hooks": [bad_post, good_post]}
    )
    result = await pipeline.run(make_call(READ_FILE_EFFECT, READ_ONLY_POLICY))

    assert result.status == "completed"
    assert result.error is None
    assert result.output == {"ok": True}
    assert len(executor.calls) == 1
    assert seen and seen[0].status == "completed"
    assert any("post hook bad_post raised" in warning for warning in result.warnings)
    assert "post note" in result.warnings
    assert result.stages == ("pre", "guard", "execute", "post", "settled")


# ---------------------------------------------------------------------------
# 9. 默认没有 executor：failed + internal_error，证明“没有 provider 就不执行”
# ---------------------------------------------------------------------------


async def test_default_pipeline_without_executor_fails_closed() -> None:
    pipeline = ToolPipeline()
    result = await pipeline.run(make_call(READ_FILE_EFFECT, READ_ONLY_POLICY))

    assert result.status == "failed"
    assert result.stages == ("pre", "guard", "execute", "settled")
    assert result.side_effects_applied is False
    assert result.error is not None
    assert "internal_error" in result.error
    assert "no executor" in result.error


async def test_executor_exception_becomes_failed_result_not_a_crash() -> None:
    class ExplodingExecutor:
        def __init__(self) -> None:
            self.calls = 0

        async def __call__(self, call: ToolCall) -> dict[str, Any]:
            self.calls += 1
            raise RuntimeError("sandbox crashed")

    executor = ExplodingExecutor()
    pipeline = ToolPipeline(executor=executor)
    result = await pipeline.run(make_call(READ_FILE_EFFECT, READ_ONLY_POLICY))

    assert result.status == "failed"
    assert result.stages == ("pre", "guard", "execute", "settled")
    # executor 已被调用：副作用可能已部分发生，不能谎称 False。
    assert result.side_effects_applied is True
    assert result.error is not None
    assert "internal_error" in result.error
    assert "sandbox crashed" in result.error
    assert executor.calls == 1


async def test_policy_resolver_can_tighten_the_call_policy() -> None:
    def resolver(call: ToolCall) -> ExecutionPolicy:
        return NEVER_POLICY

    executor = RecordingExecutor()
    pipeline = ToolPipeline(policy_resolver=resolver, executor=executor)
    result = await pipeline.run(
        make_call(WRITE_EFFECT, WRITE_POLICY, approval=ALLOWED_ONCE)
    )

    assert result.status == "denied"
    assert result.side_effects_applied is False
    assert len(executor.calls) == 0


def test_unknown_hook_group_is_rejected_at_construction() -> None:
    with pytest.raises(ValueError):
        ToolPipeline(hooks={"pre_hook": []})


# ---------------------------------------------------------------------------
# 补充门禁：partial enforcement、network allowlist、preapproved
# ---------------------------------------------------------------------------


def test_partial_executable_under_full_policy_is_denied() -> None:
    decision = evaluate_effect(
        TEST_DOCKER_POLICY, EXEC_PARTIAL_EFFECT, approval=ALLOWED_ONCE
    )
    assert decision.allowed is False
    assert decision.failure_kind == "sandbox_partial"


async def test_partial_executable_under_full_policy_never_executes() -> None:
    executor = RecordingExecutor()
    pipeline = ToolPipeline(executor=executor)
    result = await pipeline.run(
        make_call(EXEC_PARTIAL_EFFECT, TEST_DOCKER_POLICY, approval=ALLOWED_ONCE)
    )

    assert result.status == "denied"
    assert result.side_effects_applied is False
    assert len(executor.calls) == 0


def test_partial_executable_under_partial_policy_warns_but_allows() -> None:
    decision = evaluate_effect(
        TEST_SUBPROCESS_POLICY, EXEC_PARTIAL_EFFECT, approval=ALLOWED_ONCE
    )
    assert decision.allowed is True
    assert any("partial enforcement" in warning for warning in decision.warnings)


async def test_partial_executable_under_partial_policy_executes_with_warning() -> None:
    executor = RecordingExecutor()
    pipeline = ToolPipeline(executor=executor)
    result = await pipeline.run(
        make_call(EXEC_PARTIAL_EFFECT, TEST_SUBPROCESS_POLICY, approval=ALLOWED_ONCE)
    )

    assert result.status == "completed"
    assert result.approved is True
    assert len(executor.calls) == 1
    assert any("partial enforcement" in warning for warning in result.warnings)


def test_network_allowlist_requires_policy_permission() -> None:
    denied = evaluate_effect(READ_ONLY_POLICY, NETWORK_EFFECT)
    assert denied.allowed is False
    assert denied.failure_kind == "policy_too_weak"

    allowed = evaluate_effect(NETWORK_POLICY, NETWORK_EFFECT)
    assert allowed.allowed is True
    assert any("network allowlist" in warning for warning in allowed.warnings)


async def test_network_allowlist_denied_never_executes() -> None:
    executor = RecordingExecutor()
    pipeline = ToolPipeline(executor=executor)
    result = await pipeline.run(make_call(NETWORK_EFFECT, READ_ONLY_POLICY))

    assert result.status == "denied"
    assert result.side_effects_applied is False
    assert len(executor.calls) == 0


def test_preapproved_policy_satisfies_declared_approval_with_warning() -> None:
    decision = evaluate_effect(READ_ONLY_POLICY, NEEDS_APPROVAL_READ_ONLY_EFFECT)
    assert decision.allowed is True
    assert decision.needs_approval is False
    assert any("preapproval" in warning for warning in decision.warnings)


# ---------------------------------------------------------------------------
# run_many：顺序执行，单次拒绝不影响后续调用
# ---------------------------------------------------------------------------


async def test_run_many_runs_sequentially_and_skips_denied_calls() -> None:
    executor = RecordingExecutor()
    pipeline = ToolPipeline(executor=executor)
    calls = [
        make_call(READ_FILE_EFFECT, READ_ONLY_POLICY, call_id="call-1"),
        make_call(WRITE_EFFECT, NEVER_POLICY, call_id="call-2"),
        make_call(
            WRITE_EFFECT, WRITE_POLICY, call_id="call-3", approval=ALLOWED_ONCE
        ),
    ]
    results = await pipeline.run_many(calls)

    assert [result.call_id for result in results] == ["call-1", "call-2", "call-3"]
    assert [result.status for result in results] == ["completed", "denied", "completed"]
    assert [call.call_id for call in executor.calls] == ["call-1", "call-3"]
    assert len(executor.calls) == 2


# ---------------------------------------------------------------------------
# 10. ApprovalStateMachine：单次决定、过期不允许、未知 id fail-closed
# ---------------------------------------------------------------------------


def test_approval_request_starts_pending_and_not_executable() -> None:
    machine = ApprovalStateMachine()
    ticket = machine.request(make_request())

    assert isinstance(ticket, ApprovalTicket)
    assert ticket.status is ApprovalStatus.PENDING
    assert ticket.outcome is None
    assert ticket.decided_at is None
    assert machine.is_executable("request-1") is False


def test_approval_allowed_once_makes_ticket_executable() -> None:
    machine = ApprovalStateMachine()
    machine.request(make_request())
    decision = machine.decide(
        "request-1", ApprovalOutcome.ALLOWED_ONCE, decided_seq=8, reason="ok"
    )

    assert decision.allows_execution is True
    assert machine.is_executable("request-1") is True
    assert machine.ticket("request-1").status is ApprovalStatus.DECIDED
    assert machine.decision_for("request-1") is decision


def test_approval_decide_twice_raises_and_keeps_first_decision() -> None:
    machine = ApprovalStateMachine()
    machine.request(make_request())
    machine.decide("request-1", ApprovalOutcome.ALLOWED_ONCE)

    with pytest.raises(ValueError):
        machine.decide("request-1", ApprovalOutcome.REJECTED)

    assert machine.is_executable("request-1") is True
    assert machine.ticket("request-1").outcome is ApprovalOutcome.ALLOWED_ONCE


def test_approval_expire_becomes_unavailable_and_not_executable() -> None:
    machine = ApprovalStateMachine()
    machine.request(make_request(expires_at=NOW))
    ticket = machine.expire("request-1", at=NOW)

    assert ticket.status is ApprovalStatus.DECIDED
    assert ticket.outcome is ApprovalOutcome.UNAVAILABLE
    assert machine.is_executable("request-1") is False

    with pytest.raises(ValueError):
        machine.decide("request-1", ApprovalOutcome.ALLOWED_ONCE)


def test_approval_expire_cannot_rewrite_an_existing_decision() -> None:
    machine = ApprovalStateMachine()
    machine.request(make_request())
    machine.decide("request-1", ApprovalOutcome.ALLOWED_ONCE)

    with pytest.raises(ValueError):
        machine.expire("request-1")
    assert machine.is_executable("request-1") is True


@pytest.mark.parametrize(
    "outcome",
    [ApprovalOutcome.REJECTED, ApprovalOutcome.CANCELLED, ApprovalOutcome.UNAVAILABLE],
)
def test_approval_non_allowed_outcomes_are_not_executable(
    outcome: ApprovalOutcome,
) -> None:
    machine = ApprovalStateMachine()
    machine.request(make_request())
    machine.decide("request-1", outcome)

    assert machine.is_executable("request-1") is False


@pytest.mark.parametrize("action", ["decide", "expire", "is_executable", "ticket"])
def test_approval_unknown_request_id_raises_key_error(action: str) -> None:
    machine = ApprovalStateMachine()
    with pytest.raises(KeyError):
        if action == "decide":
            machine.decide("missing", ApprovalOutcome.ALLOWED_ONCE)
        elif action == "expire":
            machine.expire("missing")
        elif action == "is_executable":
            machine.is_executable("missing")
        else:
            machine.ticket("missing")


def test_approval_duplicate_request_id_raises() -> None:
    machine = ApprovalStateMachine()
    machine.request(make_request())
    with pytest.raises(ValueError):
        machine.request(make_request())


def test_approval_cannot_open_ticket_for_decided_request() -> None:
    machine = ApprovalStateMachine()
    decided = make_request(status=ApprovalStatus.DECIDED, decided_seq=2)
    with pytest.raises(ValueError):
        machine.request(decided)


# ---------------------------------------------------------------------------
# 11. FrozenToolResult / GuardDecision 不可变
# ---------------------------------------------------------------------------


async def test_frozen_tool_result_rejects_mutation() -> None:
    executor = RecordingExecutor()
    pipeline = ToolPipeline(executor=executor)
    result = await pipeline.run(make_call(READ_FILE_EFFECT, READ_ONLY_POLICY))

    with pytest.raises(FrozenInstanceError):
        result.status = "failed"  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        result.approved = True  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        result.side_effects_applied = True  # type: ignore[misc]


def test_guard_decision_is_frozen() -> None:
    decision = GuardDecision(allowed=True, needs_approval=False, reason="ok")
    with pytest.raises(FrozenInstanceError):
        decision.allowed = False  # type: ignore[misc]
