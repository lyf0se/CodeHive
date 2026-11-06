"""H3 收口 2：apply_patch 写类工具接入审批编排（write_gate_bridge）的用例。

两层：

- 纯函数 / 本地层：effect / policy 构造、guard R3 fail-closed、ApplyGate 拒绝
  时的零副作用（真实文件内容对比 + 落盘计数器），不需要 PG；
- 真实 PG 层：``ApprovalStore`` 幂等登记、未批准 / 拒绝后的 fail-closed 复核、
  allowed-once + human_gate 的真实落盘与 ``workspace/applied`` 事件、pipeline
  全链、chat_tools 待审批形状。

真实 PG 的用例必须与 ``db_session``（session 级 loop）同 loop，逐个标注
``@pytest.mark.asyncio(loop_scope="session")``；纯函数用例不加 asyncio mark。
所有 PG 行使用唯一 ``stream-<uuid4>``，结束时按 stream 删除并 commit，避免污染
开发库。零副作用断言一律用真实文件内容对比或落盘计数器证明，而不是只看返回字段。
"""

from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select

from app.agents.chat_tools import run_builtin
from app.harness.approval_store import ApprovalStore
from app.harness.contracts import (
    Actor,
    ApprovalDecision,
    ApprovalMode,
    ApprovalOutcome,
    Enforcement,
    LedgerEvent,
    NetworkPolicy,
    SideEffectScope,
)
from app.harness.ledger_store import LedgerStore
from app.harness.sandbox import ApplyRejectedError, PatchOverlay, ReadOnlyView
from app.harness.tool_pipeline import evaluate_effect
from app.harness.write_gate_bridge import (
    apply_patch_execution_policy,
    apply_patch_tool_effect,
    approval_request_id,
    execute_approved_apply,
    request_apply_approval,
    run_apply_patch_via_pipeline,
)
from app.models.approval import ApprovalRequestRecord
from app.models.ledger import LedgerEventRecord

NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)
_PG_MARK = pytest.mark.asyncio(loop_scope="session")

PENDING_SHAPE_KEYS = {
    "ok",
    "pending_approval",
    "request_id",
    "tool",
    "paths",
    "error",
}

MULTI_PATCH = """\
*** Begin Patch
*** Update File: existing.txt
+replaced entirely
*** Add File: notes/new.txt
+created by apply_patch
*** End Patch
"""


def _workspace(tmp_path: Path) -> tuple[Path, Path]:
    """真实工作区：existing.txt 带可对比的原始内容。"""
    root = tmp_path / "ws"
    root.mkdir()
    target = root / "existing.txt"
    target.write_text("original content\n", encoding="utf-8")
    return root, target


def _decision(
    request_id: str,
    outcome: ApprovalOutcome = ApprovalOutcome.ALLOWED_ONCE,
    *,
    decided_seq: int = 1,
) -> ApprovalDecision:
    return ApprovalDecision(
        request_id=request_id,
        outcome=outcome,
        decided_seq=decided_seq,
        actor=Actor.HUMAN,
        reason="write gate test",
        decided_at=NOW,
    )


@pytest_asyncio.fixture(loop_scope="session")
async def gate_keys(db_session):
    """每个用例唯一的审批 stream 与 applied 事件 stream，结束时按 stream 清理。"""
    token = uuid.uuid4().hex
    values = SimpleNamespace(
        token=token,
        approval_stream=f"approval-{token}",
        event_stream=f"applied-{token}",
        call_id=f"tool-call-{token[:12]}",
    )
    try:
        yield values
    finally:
        await db_session.execute(
            delete(ApprovalRequestRecord).where(
                ApprovalRequestRecord.stream_id == values.approval_stream
            )
        )
        await db_session.execute(
            delete(LedgerEventRecord).where(
                LedgerEventRecord.stream_id == values.event_stream
            )
        )
        await db_session.commit()


async def _count_approvals(db_session: Any, stream_id: str) -> int:
    return int(
        await db_session.scalar(
            select(func.count())
            .select_from(ApprovalRequestRecord)
            .where(ApprovalRequestRecord.stream_id == stream_id)
        )
        or 0
    )


# ---------------------------------------------------------------------------
# 1. effect / policy：无审批写操作在 guard 处 fail-closed（R3），0 落盘
# ---------------------------------------------------------------------------


def test_apply_patch_effect_and_policy_declare_approval_required() -> None:
    effect = apply_patch_tool_effect()
    assert effect.read_only is False
    assert effect.side_effect_scope is SideEffectScope.WORKSPACE
    assert effect.needs_approval is True
    assert effect.network is NetworkPolicy.NONE
    assert effect.executable is False
    assert effect.enforcement is Enforcement.NOT_APPLICABLE

    policy = apply_patch_execution_policy()
    assert policy.profile == "workspace_write"
    # 契约硬约束：workspace_write 必须 approval=ask。
    assert policy.approval is ApprovalMode.ASK
    assert "${workspace_root}" in policy.write_roots
    assert policy.exec_allowlist == ()

    decision = evaluate_effect(policy, effect, approval=None)
    assert decision.allowed is False
    assert decision.needs_approval is True
    assert decision.failure_kind == "approval_unavailable"  # R3
    assert "no ApprovalDecision was supplied" in decision.reason


async def test_guard_denial_writes_zero_files(tmp_path: Path) -> None:
    """无决定走 pipeline：needs_approval 终态、apply_fn 0 次、真实文件未变。"""
    root, target = _workspace(tmp_path)
    calls: list[ApprovalDecision | None] = []

    async def counting_apply(_decision: ApprovalDecision | None) -> list[str]:
        calls.append(_decision)
        return []

    overlay = PatchOverlay(base=ReadOnlyView(root))
    frozen, request_id = await run_apply_patch_via_pipeline(
        MULTI_PATCH,
        overlay=overlay,
        workspace_root=root,
        call_id="call-guard-deny",
        apply_fn=counting_apply,
    )

    assert frozen.status == "needs_approval"
    assert frozen.error is not None and frozen.error.startswith("approval_unavailable")
    assert frozen.side_effects_applied is False
    assert frozen.stages[-1] == "settled"
    assert "execute" not in frozen.stages
    assert calls == []  # I6：guard 拒绝 → ApplyGate 落盘 0 次
    assert request_id == approval_request_id("call-guard-deny")
    # 内容对比：真实工作区未被触碰。
    assert target.read_text(encoding="utf-8") == "original content\n"
    assert not (root / "notes").exists()
    # patch 只进了内存 overlay，不落盘。
    assert overlay.changed_paths() == ["existing.txt", "notes/new.txt"]


def test_approval_request_id_is_deterministic() -> None:
    assert approval_request_id("call-1") == "approval-apply_patch-call-1"
    assert approval_request_id("call-1") == approval_request_id("call-1")
    assert approval_request_id("call-1", tool="write_file") == (
        "approval-write_file-call-1"
    )
    with pytest.raises(ValueError, match="call_id"):
        approval_request_id("   ")


# ---------------------------------------------------------------------------
# 2. request_apply_approval 幂等（真实 PG）
# ---------------------------------------------------------------------------


@_PG_MARK
async def test_request_apply_approval_is_idempotent(db_session, gate_keys) -> None:
    store = ApprovalStore(db_session)

    first = await request_apply_approval(
        store,
        call_id=gate_keys.call_id,
        patch_summary="apply_patch: 2 file(s)",
        stream_id=gate_keys.approval_stream,
    )
    second = await request_apply_approval(
        store,
        call_id=gate_keys.call_id,
        patch_summary="redelivery of the same call",
        stream_id=gate_keys.approval_stream,
    )

    assert first["request_id"] == approval_request_id(gate_keys.call_id)
    assert first["status"] == "pending"
    assert first["outcome"] is None
    assert first["payload"] == {"description": "apply_patch: 2 file(s)"}
    # 重投递是幂等读：不覆盖 payload，也不新增第二行。
    assert second == first
    assert await _count_approvals(db_session, gate_keys.approval_stream) == 1


# ---------------------------------------------------------------------------
# 3. 未批准拒绝：不 decide → is_executable=False → ApplyRejectedError，0 写
# ---------------------------------------------------------------------------


@_PG_MARK
async def test_unapproved_apply_rejects_and_writes_nothing(
    db_session, gate_keys, tmp_path
) -> None:
    root, target = _workspace(tmp_path)
    store = ApprovalStore(db_session)
    row = await request_apply_approval(
        store,
        call_id=gate_keys.call_id,
        patch_summary="pending approval",
        stream_id=gate_keys.approval_stream,
    )
    request_id = row["request_id"]

    overlay = PatchOverlay(base=ReadOnlyView(root))
    overlay.apply_patch(MULTI_PATCH)

    assert await store.is_executable(request_id) is False
    with pytest.raises(ApplyRejectedError, match="not executable"):
        await execute_approved_apply(
            store, _decision(request_id), overlay=overlay, workspace_root=root
        )
    # 内容对比：真实工作区未被触碰。
    assert target.read_text(encoding="utf-8") == "original content\n"
    assert not (root / "notes").exists()


# ---------------------------------------------------------------------------
# 4. 拒绝后拒绝：decide(rejected) → 仍拒、0 写
# ---------------------------------------------------------------------------


@_PG_MARK
async def test_rejected_decision_never_writes(
    db_session, gate_keys, tmp_path
) -> None:
    root, target = _workspace(tmp_path)
    store = ApprovalStore(db_session)
    row = await request_apply_approval(
        store,
        call_id=gate_keys.call_id,
        patch_summary="will be rejected",
        stream_id=gate_keys.approval_stream,
    )
    request_id = row["request_id"]
    await store.decide(request_id, _decision(request_id, ApprovalOutcome.REJECTED))
    await db_session.commit()

    overlay = PatchOverlay(base=ReadOnlyView(root))
    overlay.apply_patch(MULTI_PATCH)

    assert await store.is_executable(request_id) is False
    with pytest.raises(ApplyRejectedError, match="not executable"):
        await execute_approved_apply(
            store, _decision(request_id, ApprovalOutcome.REJECTED), overlay=overlay,
            workspace_root=root,
        )
    assert target.read_text(encoding="utf-8") == "original content\n"
    assert not (root / "notes").exists()


# ---------------------------------------------------------------------------
# 5. allowed-once + human_gate：真实写入 + workspace/applied 事件
# ---------------------------------------------------------------------------


@_PG_MARK
async def test_allowed_once_with_human_gate_writes_and_records_event(
    db_session, gate_keys, tmp_path
) -> None:
    root, target = _workspace(tmp_path)
    store = ApprovalStore(db_session)
    row = await request_apply_approval(
        store,
        call_id=gate_keys.call_id,
        patch_summary="approved patch",
        stream_id=gate_keys.approval_stream,
    )
    request_id = row["request_id"]
    decision = _decision(request_id)
    await store.decide(request_id, decision)
    await db_session.commit()
    assert await store.is_executable(request_id) is True

    overlay = PatchOverlay(base=ReadOnlyView(root))
    overlay.apply_patch(MULTI_PATCH)
    ledger = LedgerStore(db_session)
    written = await execute_approved_apply(
        store,
        decision,
        overlay=overlay,
        workspace_root=root,
        ledger_store=ledger,
        event_stream_id=gate_keys.event_stream,
        workspace_id=f"ws-{gate_keys.token}",
        change_id=f"change-{gate_keys.token}",
    )
    await db_session.commit()

    assert written == ["existing.txt", "notes/new.txt"]
    # 真实落盘内容正确（含新目录）。
    assert target.read_text(encoding="utf-8") == "replaced entirely\n"
    assert (root / "notes" / "new.txt").read_text(
        encoding="utf-8"
    ) == "created by apply_patch\n"

    events = await ledger.window(gate_keys.event_stream)
    assert len(events) == 1
    event = events[0]
    assert event.type == "workspace/applied"
    assert event.stream_id == gate_keys.event_stream
    assert event.stream_id != gate_keys.approval_stream  # 独立 stream
    assert event.actor is Actor.AGENT
    # H0 合同可 model_validate（JSON 往返后仍合法）。
    revalidated = LedgerEvent.model_validate(event.model_dump(mode="json"))
    assert set(revalidated.payload) == {"change_id", "paths", "content_hash"}
    assert revalidated.payload["change_id"] == f"change-{gate_keys.token}"
    assert revalidated.payload["paths"] == written
    assert len(revalidated.payload["content_hash"]) == 64
    # payload 不塞内容：文件正文不出现在事件里。
    assert "created by apply_patch" not in json.dumps(revalidated.payload)


# ---------------------------------------------------------------------------
# 6. pipeline 全链：无决定 0 次；提供决定后执行 1 次
# ---------------------------------------------------------------------------


@_PG_MARK
async def test_pipeline_full_chain_zero_side_effect_then_one_apply(
    db_session, gate_keys, tmp_path
) -> None:
    root, target = _workspace(tmp_path)
    store = ApprovalStore(db_session)
    row = await request_apply_approval(
        store,
        call_id=gate_keys.call_id,
        patch_summary="full chain",
        stream_id=gate_keys.approval_stream,
    )
    request_id = row["request_id"]
    calls: list[ApprovalDecision | None] = []
    overlay_by_run: dict[str, PatchOverlay] = {}

    async def counting_apply(_decision: ApprovalDecision | None) -> list[str]:
        calls.append(_decision)
        return await execute_approved_apply(
            store, _decision, overlay=overlay_by_run["overlay"],
            workspace_root=root,
        )

    # 第一段：无决定 → guard fail-closed，落盘 0 次，真实文件未变。
    overlay_pending = PatchOverlay(base=ReadOnlyView(root))
    overlay_by_run["overlay"] = overlay_pending
    frozen_pending, derived_id = await run_apply_patch_via_pipeline(
        MULTI_PATCH,
        overlay=overlay_pending,
        workspace_root=root,
        call_id=gate_keys.call_id,
        store=store,
        apply_fn=counting_apply,
    )
    assert frozen_pending.status == "needs_approval"
    assert frozen_pending.side_effects_applied is False
    assert derived_id == request_id
    assert calls == []
    assert target.read_text(encoding="utf-8") == "original content\n"

    # 第二段：外部决定 allowed-once → executor 恰好 1 次，真实落盘。
    decision = _decision(request_id)
    await store.decide(request_id, decision)
    await db_session.commit()
    overlay_approved = PatchOverlay(base=ReadOnlyView(root))
    overlay_by_run["overlay"] = overlay_approved
    frozen_applied, _ = await run_apply_patch_via_pipeline(
        MULTI_PATCH,
        overlay=overlay_approved,
        workspace_root=root,
        call_id=gate_keys.call_id,
        store=store,
        decision=decision,
        apply_fn=counting_apply,
    )

    assert frozen_applied.status == "completed"
    assert frozen_applied.approved is True
    assert frozen_applied.side_effects_applied is True
    assert frozen_applied.stages == ("pre", "guard", "approval", "execute", "post", "settled")
    assert frozen_applied.output["written_paths"] == ["existing.txt", "notes/new.txt"]
    assert len(calls) == 1  # executor（ApplyGate 落盘）恰好执行 1 次
    assert calls[0] is decision
    assert target.read_text(encoding="utf-8") == "replaced entirely\n"
    assert (root / "notes" / "new.txt").read_text(
        encoding="utf-8"
    ) == "created by apply_patch\n"


@_PG_MARK
async def test_pipeline_rejected_decision_is_denied_without_apply(
    db_session, gate_keys, tmp_path
) -> None:
    """R4：rejected 决定 → denied 终态，executor 0 次。"""
    root, target = _workspace(tmp_path)
    store = ApprovalStore(db_session)
    row = await request_apply_approval(
        store,
        call_id=gate_keys.call_id,
        patch_summary="rejected decision",
        stream_id=gate_keys.approval_stream,
    )
    request_id = row["request_id"]
    rejected = _decision(request_id, ApprovalOutcome.REJECTED)
    await store.decide(request_id, rejected)
    await db_session.commit()

    calls: list[ApprovalDecision | None] = []

    async def counting_apply(_decision: ApprovalDecision | None) -> list[str]:
        calls.append(_decision)
        return []

    overlay = PatchOverlay(base=ReadOnlyView(root))
    frozen, _ = await run_apply_patch_via_pipeline(
        MULTI_PATCH,
        overlay=overlay,
        workspace_root=root,
        call_id=gate_keys.call_id,
        decision=rejected,
        apply_fn=counting_apply,
    )

    assert frozen.status == "denied"
    assert frozen.error is not None and frozen.error.startswith("approval_rejected")
    assert frozen.side_effects_applied is False
    assert calls == []
    assert target.read_text(encoding="utf-8") == "original content\n"


# ---------------------------------------------------------------------------
# 7. chat_tools 集成：无审批 → 待审批形状、真实文件系统未变
# ---------------------------------------------------------------------------


@_PG_MARK
async def test_run_builtin_apply_patch_returns_pending_shape_without_writing(
    db_session, tmp_path
) -> None:
    root, target = _workspace(tmp_path)

    output, citations = await run_builtin(
        "apply_patch",
        {"patch": MULTI_PATCH},
        db=db_session,
        index_job_id=None,
        root=root,
    )

    assert citations == []
    assert output["ok"] is False
    assert output["pending_approval"] is True
    # wire 形状锁：待审批形状的字段集合固定（docs/52 §3）。
    assert set(output) == PENDING_SHAPE_KEYS
    assert output["tool"] == "apply_patch"
    assert output["paths"] == ["existing.txt", "notes/new.txt"]
    assert output["request_id"].startswith("approval-apply_patch-tool-call-")
    assert output["error"] is not None and output["error"].startswith(
        "approval_unavailable"
    )
    # 真实文件系统未变。
    assert target.read_text(encoding="utf-8") == "original content\n"
    assert not (root / "notes").exists()


@_PG_MARK
async def test_run_builtin_apply_patch_input_validation(db_session, tmp_path) -> None:
    root, _target = _workspace(tmp_path)

    empty, _ = await run_builtin(
        "apply_patch", {"patch": "   "}, db=db_session, index_job_id=None, root=root
    )
    assert empty == {"ok": False, "error": "patch is required"}

    unsupported, _ = await run_builtin(
        "apply_patch",
        {"patch": "*** Begin Patch\n*** Delete File: existing.txt\n*** End Patch\n"},
        db=db_session,
        index_job_id=None,
        root=root,
    )
    assert unsupported["ok"] is False
    assert "pending_approval" not in unsupported
    assert "patch rejected" in unsupported["error"]

    conflict, _ = await run_builtin(
        "apply_patch",
        {"patch": "*** Begin Patch\n*** Add File: existing.txt\n+duplicate\n*** End Patch\n"},
        db=db_session,
        index_job_id=None,
        root=root,
    )
    assert conflict["ok"] is False
    assert "patch rejected" in conflict["error"]
