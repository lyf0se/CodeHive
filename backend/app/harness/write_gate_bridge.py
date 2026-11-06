"""H3 收口 2：apply_patch 写类工具接入审批编排（PatchOverlay + ApprovalStore + ApplyGate）。

本模块把 docs/25 §4.5 的 ``ApplyGate`` 语义（「审批后将 patch 写入真实工作区，
并写 ``workspace/applied`` 事件」）与 §7.2/§7.3 的 allowed-once / fail-closed
审批语义、§11.1 I6/I7（Apply 只在 human_gate 后）焊成一条最小完整闭环：

1. ``apply_patch_tool_effect`` / ``apply_patch_execution_policy``：写类 effect
   （``needs_approval=True``、``side_effect_scope=workspace``）与
   ``workspace_write`` + ``approval=ask`` 策略——guard 在无决定时 fail-closed；
2. ``request_apply_approval``：把 H0 ``ApprovalRequest`` 幂等地落进持久
   ``ApprovalStore``（``request_id`` 由 ``call_id`` 确定性派生，重投递不重复建行）；
3. ``execute_approved_apply``：先 ``store.is_executable`` 复核（以持久审批行为准
   的 fail-closed 二次校验），再 ``store.consume`` 原子认领 ``allowed-once`` 的
   执行权（已被消费 → ``ApplyRejectedError``，零落盘），最后走 ``ApplyGate.apply``
   （零副作用前置 + 逐路径校验 + 尽力回滚）写真实工作区；
4. ``run_apply_patch_via_pipeline``：组 ``ToolCall`` 走 ``ToolPipeline`` 固定阶段
   机；guard 拒绝时 executor（ApplyGate 落盘）调用次数为 0。

落盘成功后经 ``record_applied_event`` 构造 ``type="workspace/applied"`` 的 H0
``LedgerEvent`` 并经 ``LedgerStore.append`` 写入独立 stream：payload 只含
``change_id``、applied 路径列表与内容哈希引用，**不塞文件内容**。事务边界由
调用方控制：本模块所有持久化操作都只 flush、不 commit。

明确的未落地边界（本刀不声称 H3 Phase 完成）：

- 审批的 decide 端点 / 审批 UI 属后续 ``/api/v2`` 刀；本模块只提供 decide 之后
  的服务函数；
- ``ApplyGate`` 落盘成功后的索引增量 / 新快照触发未接（docs/25 §4.5 的后半句），
  由调用方或后续刀补齐；
- ``apply_patch`` 未加入 ``chat_tools.BUILTIN_SCHEMAS``（模型可见的工具列表是
  产品行为变化，与 decide 端点同属后续刀）；chat 分支在本刀恒为待审批形状。
"""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.harness.approval_store import ApprovalStore
from app.harness.contracts import (
    Actor,
    ApprovalDecision,
    ApprovalRequest,
    ApprovalStatus,
    Enforcement,
    ExecutionPolicy,
    LedgerEvent,
    NetworkPolicy,
    SideEffectScope,
    StreamKind,
    ToolEffect,
)
from app.harness.ledger_store import LedgerStore
from app.harness.sandbox import ApplyGate, ApplyRejectedError, PatchOverlay
from app.harness.tool_pipeline import FrozenToolResult, ToolCall, ToolPipeline

_APPLY_PATCH_POLICY_ID = "policy-chat-apply-patch"

#: payload 摘要与审批 description 的长度上限；审批行与事件都不承载 patch 全文。
_SUMMARY_LIMIT = 500

#: 审批通过后把 overlay 写入真实工作区的可替换落盘步骤（测试注入计数器用）。
ApplyFn = Callable[[ApprovalDecision | None], Awaitable[list[str]]]


# ---------------------------------------------------------------------------
# effect / policy
# ---------------------------------------------------------------------------


def apply_patch_tool_effect() -> ToolEffect:
    """``apply_patch`` 的效果分类（docs/25 §7.2 / §7.3 ApplyGate 世界）。

    - ``read_only=False`` + ``side_effect_scope=workspace``：唯一目的就是把
      patch 写进真实工作区；
    - ``needs_approval=True``：I6/I7 要求写真实工作区必须持有 allowed-once；
    - ``network=none``：patch 解析与落盘都是本地文件操作，零网络；
    - ``executable=False`` + ``enforcement=not_applicable``：不启动任何进程，
      路径越界由 ``ApplyGate`` 的 host path guard 负责（不是进程沙箱问题）。
    """
    return ToolEffect(
        read_only=False,
        side_effect_scope=SideEffectScope.WORKSPACE,
        needs_approval=True,
        network=NetworkPolicy.NONE,
        executable=False,
        enforcement=Enforcement.NOT_APPLICABLE,
    )


def apply_patch_execution_policy() -> ExecutionPolicy:
    """与 ``apply_patch_tool_effect`` 配套的执行策略。

    ``profile=workspace_write``：``write_roots`` 覆盖工作区；契约硬约束
    ``workspace_write`` 必须 ``approval=ask`` 且不得 ``enforcement=partial``，
    故这里 ``approval=ask``、``enforcement=full``。``exec_allowlist`` 为空：
    apply 不执行任何命令。
    """
    return ExecutionPolicy.model_validate(
        {
            "policy_id": _APPLY_PATCH_POLICY_ID,
            "profile": "workspace_write",
            "fs_roots": ["${workspace_root}"],
            "write_roots": ["${workspace_root}"],
            "network": "none",
            "exec_allowlist": [],
            "env_allowlist": [],
            "approval": "ask",
            "resources": {
                "cpu": 1,
                "memory_mb": 512,
                "timeout_seconds": 60,
                "max_output_bytes": 65536,
                "max_processes": 1,
            },
            "enforcement": "full",
        }
    )


def approval_request_id(call_id: str, *, tool: str = "apply_patch") -> str:
    """由 ``call_id`` 确定性派生审批 ``request_id``。

    幂等的关键：同一次工具调用重投递（网络重试 / resume 重放）得到同一个
    ``request_id``，``ApprovalStore.ask`` 退化为幂等读，不会产生第二行 pending
    审批（I11 的审批半侧）。
    """
    if not isinstance(call_id, str) or not call_id.strip():
        raise ValueError("call_id must be a non-empty string")
    if not isinstance(tool, str) or not tool.strip():
        raise ValueError("tool must be a non-empty string")
    return f"approval-{tool}-{call_id}"


# ---------------------------------------------------------------------------
# 审批 pending：幂等登记
# ---------------------------------------------------------------------------


async def request_apply_approval(
    store: ApprovalStore,
    *,
    call_id: str,
    tool: str = "apply_patch",
    patch_summary: str,
    stream_id: str,
    asked_seq: int = 0,
    expires_at: datetime | None = None,
) -> dict[str, Any]:
    """为一次 ``apply_patch`` 调用幂等登记一条 pending 审批，返回持久行视图。

    构造 H0 ``ApprovalRequest``（``kind="tool"``、``status=pending``、
    ``policy_id`` 与 :func:`apply_patch_execution_policy` 一致）后交给
    ``store.ask``：同一 ``request_id`` 重复调用直接返回既有行，不覆盖已
    decided 状态，也不新增第二行。``asked_seq <= 0`` 时退回合同的
    ``asked_seq=1``（与 ``ApprovalStore.ask`` 的覆盖约定一致）。
    """
    request_id = approval_request_id(call_id, tool=tool)
    request = ApprovalRequest(
        request_id=request_id,
        stream_id=stream_id,
        kind="tool",
        status=ApprovalStatus.PENDING,
        asked_seq=1,
        policy_id=_APPLY_PATCH_POLICY_ID,
        description=patch_summary[:_SUMMARY_LIMIT],
    )
    return await store.ask(
        request,
        stream_id=stream_id,
        asked_seq=asked_seq,
        expires_at=expires_at,
    )


# ---------------------------------------------------------------------------
# workspace/applied 事件
# ---------------------------------------------------------------------------


def _content_fingerprint(contents: dict[str, str]) -> str:
    """对 ``{路径: 内容}`` 计算确定性指纹；只存哈希引用，不存内容。"""
    digest = hashlib.sha256()
    for path in sorted(contents):
        digest.update(path.encode("utf-8"))
        digest.update(b"\x00")
        digest.update(hashlib.sha256(contents[path].encode("utf-8")).digest())
    return digest.hexdigest()


def applied_event(
    *,
    stream_id: str,
    workspace_id: str,
    seq: int,
    paths: list[str] | tuple[str, ...],
    contents: dict[str, str],
    change_id: str | None = None,
    actor: Actor = Actor.AGENT,
    created_at: datetime | None = None,
) -> LedgerEvent:
    """构造 ``type="workspace/applied"`` 的 H0 ``LedgerEvent``（纯函数，不写库）。

    payload 只含 ``change_id``、排序后的 applied 路径列表与内容指纹
    （``content_hash``），不塞文件内容（docs/25 §6.1：大对象走 hash 引用）。
    ``seq`` 由调用方按目标 stream 的 ``latest_seq + 1`` 提供。
    """
    if not paths:
        raise ValueError("applied event requires at least one written path")
    resolved_change = change_id or f"change-{uuid.uuid4().hex}"
    return LedgerEvent.model_validate(
        {
            "event_id": f"{stream_id}:{seq}",
            "stream_id": stream_id,
            "stream_kind": StreamKind.SESSION,
            "seq": seq,
            "type": "workspace/applied",
            "actor": actor,
            "workspace_id": workspace_id,
            "model_visible": True,
            "payload": {
                "change_id": resolved_change,
                "paths": sorted(paths),
                "content_hash": _content_fingerprint(contents),
            },
            "created_at": created_at or datetime.now(UTC),
        }
    )


async def record_applied_event(
    ledger_store: LedgerStore,
    *,
    stream_id: str,
    workspace_id: str,
    paths: list[str] | tuple[str, ...],
    contents: dict[str, str],
    change_id: str | None = None,
    actor: Actor = Actor.AGENT,
) -> LedgerEvent:
    """把 ``workspace/applied`` 事件追加到独立 stream（只 flush，不 commit）。

    序号取 ``ledger_store.latest_seq(stream_id) + 1``，避免 seq gap。
    """
    seq = await ledger_store.latest_seq(stream_id) + 1
    event = applied_event(
        stream_id=stream_id,
        workspace_id=workspace_id,
        seq=seq,
        paths=paths,
        contents=contents,
        change_id=change_id,
        actor=actor,
    )
    return await ledger_store.append(event)


# ---------------------------------------------------------------------------
# 审批 allowed-once：ApplyGate 落盘
# ---------------------------------------------------------------------------


async def execute_approved_apply(
    store: ApprovalStore,
    decision: ApprovalDecision,
    *,
    overlay: PatchOverlay,
    workspace_root: Path,
    human_gate_passed: bool = True,
    ledger_store: LedgerStore | None = None,
    event_stream_id: str | None = None,
    workspace_id: str | None = None,
    change_id: str | None = None,
    actor: Actor = Actor.AGENT,
    consumed_by: str | None = None,
) -> list[str]:
    """持久审批复核 + 原子消费 + ``ApplyGate`` 落盘，返回写入的相对路径（排序后）。

    fail-closed 二次校验：即使内存里的 ``decision.outcome`` 是 allowed-once，
    也必须以持久审批行为准——``store.is_executable(request_id)`` 为 False
    （pending / rejected / cancelled / unavailable / 不存在）时直接抛
    ``ApplyRejectedError``，此时一个字节都没写。

    exactly-once：通过复核后，先 ``store.consume(request_id,
    consumed_by=...)`` 原子认领执行权；并发下只有一个 worker 拿到 True，其余
    拿到 False 并抛 ``ApplyRejectedError("approval already consumed")``，零落盘。
    consume 成功后才走 ``ApplyGate.apply``（零副作用前置：非 allowed-once、
    human_gate 未过、路径越界都在写盘前拒绝）。

    ``consumed_by`` 是消费方标识（worker / run），仅用于审计；缺省由
    ``request_id`` 派生一个稳定值。

    ``ledger_store`` 提供时，落盘成功后把 ``workspace/applied`` 事件写入
    ``event_stream_id`` 指定的独立 stream（需同时给 ``workspace_id``）；
    只 flush 不 commit，事务边界由调用方控制。
    """
    if not await store.is_executable(decision.request_id):
        raise ApplyRejectedError(
            "apply rejected: persistent approval store says the request is not "
            f"executable (request_id={decision.request_id!r}); zero files were written"
        )
    if not await store.consume(
        decision.request_id,
        consumed_by=consumed_by or f"apply_patch:{decision.request_id}",
    ):
        raise ApplyRejectedError(
            "apply rejected: approval already consumed "
            f"(request_id={decision.request_id!r}); zero files were written"
        )
    gate = ApplyGate(overlay, workspace_root=workspace_root)
    written = gate.apply(decision, human_gate_passed=human_gate_passed)
    if ledger_store is not None and written:
        if not event_stream_id or not workspace_id:
            raise ValueError(
                "ledger_store requires event_stream_id and workspace_id to record "
                "the workspace/applied event"
            )
        contents = {path: overlay.files()[path] for path in written}
        await record_applied_event(
            ledger_store,
            stream_id=event_stream_id,
            workspace_id=workspace_id,
            paths=written,
            contents=contents,
            change_id=change_id,
            actor=actor,
        )
    return written


# ---------------------------------------------------------------------------
# pipeline 全链
# ---------------------------------------------------------------------------


def _patch_summary(paths: list[str]) -> str:
    listing = ", ".join(paths)
    return f"apply_patch: {len(paths)} file(s): {listing}"[:_SUMMARY_LIMIT]


async def run_apply_patch_via_pipeline(
    patch_text: str,
    *,
    overlay: PatchOverlay,
    workspace_root: Path,
    call_id: str | None = None,
    decision: ApprovalDecision | None = None,
    store: ApprovalStore | None = None,
    human_gate_passed: bool = True,
    ledger_store: LedgerStore | None = None,
    event_stream_id: str | None = None,
    workspace_id: str | None = None,
    apply_fn: ApplyFn | None = None,
    pipeline: ToolPipeline | None = None,
    effect: ToolEffect | None = None,
    policy: ExecutionPolicy | None = None,
) -> tuple[FrozenToolResult, str]:
    """把一次 ``apply_patch`` 调用跑过 ToolPipeline，返回 ``(frozen, request_id)``。

    流程：patch 先解析进内存 ``PatchOverlay``（I7：解析失败 / 格式不支持 /
    与 base 冲突都在这里抛出，真实工作区未被触碰）→ 组
    ``ToolCall(tool="apply_patch", effect=写类, policy=ask)`` →
    ``ToolPipeline.run``：guard 无决定时按 R3 fail-closed（executor 调用次数
    为 0）；持 allowed-once 决定时 executor 走 :func:`execute_approved_apply`
    真实落盘。

    ``request_id`` 由 ``call_id`` 确定性派生（见 :func:`approval_request_id`），
    供外部决定流程（后续 ``/api/v2`` 刀）在 pending 时登记审批、decide 后复核。

    ``store`` / ``decision`` / ``apply_fn`` / ledger 相关参数由调用方注入：
    chat 分支（无决定）只传 ``overlay`` / ``workspace_root``；测试可注入
    ``apply_fn`` 计数落盘次数来证明 fail-closed。``pipeline`` 参数允许注入
    自定义流水线（此时其自带 executor 生效，``apply_fn`` 被忽略）；
    ``effect`` / ``policy`` 仅供测试构造对照实验。
    """
    resolved_call_id = call_id or f"tool-call-{uuid.uuid4().hex[:12]}"
    request_id = approval_request_id(resolved_call_id)

    # patch 解析只进 overlay（纯内存）；失败不进入 pipeline、不触碰真实工作区。
    changed = overlay.apply_patch(patch_text)

    async def _default_apply(approved: ApprovalDecision | None) -> list[str]:
        if store is None or approved is None:
            raise RuntimeError(
                "apply_patch executor requires an ApprovalStore and an allowed-once "
                "ApprovalDecision; refusing to touch the workspace"
            )
        return await execute_approved_apply(
            store,
            approved,
            overlay=overlay,
            workspace_root=workspace_root,
            human_gate_passed=human_gate_passed,
            ledger_store=ledger_store,
            event_stream_id=event_stream_id,
            workspace_id=workspace_id,
        )

    async def _executor(tool_call: ToolCall) -> dict[str, Any]:
        apply_step = apply_fn if apply_fn is not None else _default_apply
        written = await apply_step(tool_call.approval)
        return {"written_paths": written}

    call = ToolCall(
        call_id=resolved_call_id,
        tool="apply_patch",
        arguments={"patch_summary": _patch_summary(changed)},
        effect=effect or apply_patch_tool_effect(),
        policy=policy or apply_patch_execution_policy(),
        approval=decision,
    )
    runner = pipeline if pipeline is not None else ToolPipeline(executor=_executor)
    frozen = await runner.run(call)
    return frozen, request_id


__all__ = [
    "ApplyFn",
    "applied_event",
    "approval_request_id",
    "apply_patch_execution_policy",
    "apply_patch_tool_effect",
    "execute_approved_apply",
    "record_applied_event",
    "request_apply_approval",
    "run_apply_patch_via_pipeline",
]
