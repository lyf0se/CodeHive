from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from fastapi import APIRouter, BackgroundTasks, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.orchestrator import (
    launch_run,
    resume_failed_run as retry_failed_run,
    resume_run,
)
from app.core.db import get_db
from app.core.errors import AppError, ConflictError, NotFoundError
from app.models.agent import AgentRun, AgentStep, ToolCall
from app.kb.patch import PatchError, apply_patch
from app.models.chat import Conversation, Message
from app.models.enums import MessageRole, RunStatus
from app.models.workspace import Workspace
from app.schemas.agent import (
    AgentDiffOut,
    AgentRunCreate,
    AgentRunOut,
    AgentStepDetail,
    AgentStepOut,
    AgentTestReportOut,
    ApplyDiffOut,
    ApprovalRequest,
    PrChecksOut,
    PrCreateOut,
    PrCreateRequest,
    PrDraftOut,
    RunDetail,
    RunEvent,
    ToolCallOut,
)
from app.services import ai_settings_service, pr_service, workspace_service

router = APIRouter(tags=["agents"])


async def _load_run(db: AsyncSession, run_id: uuid.UUID) -> AgentRun:
    run = await db.get(AgentRun, run_id)
    if run is None:
        raise NotFoundError("agent_run_not_found", f"agent run {run_id} not found")
    return run


async def _workspace_for_run(db: AsyncSession, run: AgentRun) -> Workspace:
    workspace = await db.get(Workspace, run.workspace_id)
    if workspace is None:
        raise NotFoundError("workspace_not_found", "workspace not found")
    return workspace


def _run_message_content(goal: str, task_type: str) -> str:
    label = {
        "change": "变更运行",
        "analysis": "分析运行",
        "review": "评审运行",
    }.get(task_type, "智能体运行")
    text = goal.strip()[:1000]
    return f"已提交{label}：{text}\n\n运行状态和本轮改动会随执行更新。"


@router.post(
    "/workspaces/{workspace_id}/agent-runs",
    response_model=AgentRunOut,
    status_code=202,
)
async def create_run(
    workspace_id: uuid.UUID,
    payload: AgentRunCreate,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
) -> AgentRunOut:
    # CR-14：多 worker 下先对齐 AI 配置，再启动会用到 LLM 的运行。
    await ai_settings_service.ensure_current(db)
    await workspace_service.get_workspace(db, workspace_id)
    conversation: Conversation | None = None
    if payload.conversation_id is not None:
        conversation = await db.get(Conversation, payload.conversation_id)
        if conversation is None or conversation.workspace_id != workspace_id:
            raise NotFoundError(
                "conversation_not_found",
                f"conversation {payload.conversation_id} not found",
            )
    elif payload.attach_conversation:
        conversation = Conversation(
            workspace_id=workspace_id,
            title=payload.goal.strip()[:60] or "新会话",
        )
        db.add(conversation)
        await db.flush()
    if conversation is not None and conversation.title in ("", "新会话"):
        conversation.title = payload.goal.strip()[:60] or "新会话"

    task_type = "analysis" if payload.dry_run else payload.task_type
    run = AgentRun(
        workspace_id=workspace_id,
        conversation_id=conversation.id if conversation is not None else None,
        task_type=task_type,
        agent_mode=payload.agent_mode,
        status=RunStatus.PENDING.value,
        goal=payload.goal,
        plan=[],
        blackboard={},
        result={},
        budget={
            "max_steps": 12,
            "max_tokens": 60000 if payload.agent_mode == "supervisor" else 20000,
            "reviewer": payload.reviewer,
            "spec": payload.spec,
        },
    )
    db.add(run)
    await db.flush()
    if conversation is not None:
        db.add(
            Message(
                conversation_id=conversation.id,
                role=MessageRole.ASSISTANT.value,
                content=_run_message_content(payload.goal, task_type),
                citations=[],
                steps=[],
                todos=[],
                changed_files=[],
                agent_run_id=run.id,
            )
        )
        conversation.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(run)
    background_tasks.add_task(launch_run, run.id)
    return AgentRunOut.model_validate(run)


@router.get("/workspaces/{workspace_id}/agent-runs", response_model=list[AgentRunOut])
async def list_runs(
    workspace_id: uuid.UUID,
    limit: int = 30,
    db: AsyncSession = Depends(get_db),
) -> list[AgentRunOut]:
    await workspace_service.get_workspace(db, workspace_id)
    rows = (
        await db.execute(
            select(AgentRun)
            .where(AgentRun.workspace_id == workspace_id)
            .order_by(AgentRun.created_at.desc())
            .limit(min(limit, 100))
        )
    ).scalars()
    return [AgentRunOut.model_validate(run) for run in rows]


@router.get("/agent-runs/{run_id}", response_model=RunDetail)
async def get_run(run_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> RunDetail:
    run = await _load_run(db, run_id)
    steps = list(
        (
            await db.execute(
                select(AgentStep)
                .where(AgentStep.run_id == run_id)
                .order_by(AgentStep.step_index)
            )
        ).scalars()
    )
    step_ids = [step.id for step in steps]
    tool_calls: dict[uuid.UUID, list[ToolCallOut]] = {step_id: [] for step_id in step_ids}
    if step_ids:
        rows = (
            await db.execute(
                select(ToolCall).where(ToolCall.step_id.in_(step_ids)).order_by(ToolCall.created_at)
            )
        ).scalars()
        for call in rows:
            tool_calls.setdefault(call.step_id, []).append(ToolCallOut.model_validate(call))

    base = AgentRunOut.model_validate(run)
    return RunDetail(
        **base.model_dump(),
        steps=[
            AgentStepDetail(
                **AgentStepOut.model_validate(step).model_dump(),
                tool_calls=tool_calls.get(step.id, []),
            )
            for step in steps
        ],
        blackboard=run.blackboard or {},
    )


@router.post("/agent-runs/{run_id}/approve", response_model=AgentRunOut)
async def approve_run(
    run_id: uuid.UUID,
    payload: ApprovalRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
) -> AgentRunOut:
    run = await _load_run(db, run_id)
    if run.status != RunStatus.WAITING_APPROVAL.value:
        raise ConflictError(
            "invalid_run_state", "run is not waiting for approval"
        )
    current_gate = (run.result or {}).get("approval_gate", "plan")
    if payload.gate != current_gate:
        raise ConflictError(
            "invalid_gate",
            f"run is waiting for the {current_gate} gate, not {payload.gate}",
        )
    background_tasks.add_task(
        resume_run, run.id, payload.approve, payload.comment, payload.gate
    )
    return AgentRunOut.model_validate(run)


@router.post("/agent-runs/{run_id}/resume", response_model=AgentRunOut)
async def resume_failed_run(
    run_id: uuid.UUID,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
) -> AgentRunOut:
    """Retry a failed run; the ledger lets change runs reuse their last patch."""
    run = await _load_run(db, run_id)
    if run.status != RunStatus.FAILED.value:
        raise ConflictError(
            "invalid_run_state", "only failed runs can be resumed"
        )
    workspace = await db.get(Workspace, run.workspace_id)
    if workspace is None:
        raise NotFoundError("workspace_not_found", "workspace not found")
    background_tasks.add_task(retry_failed_run, run.id)
    return AgentRunOut.model_validate(run)


@router.post("/agent-runs/{run_id}/apply", response_model=ApplyDiffOut)
async def apply_run_diff(
    run_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> ApplyDiffOut:
    """把运行产出的 patch 重新应用到工作区（用于已结束但未落盘的运行）。"""
    run = await _load_run(db, run_id)
    result = dict(run.result or {})
    patch = result.get("patch") or {}
    diff = str(patch.get("diff") or "")
    if not diff.strip():
        raise ConflictError("no_patch", "run has no patch to apply")
    if result.get("applied"):
        raise ConflictError("already_applied", "patch is already applied")
    approvals = result.get("approvals") or {}
    diff_gate = approvals.get("diff") or {}
    if diff_gate.get("approved") is False or run.status == RunStatus.CANCELLED:
        # 审计发现 4：被用户拒绝的补丁不允许经此端点重放（绕过 diff 审批）。
        raise ConflictError(
            "diff_rejected",
            "this run's diff was rejected; create a new run instead",
        )
    workspace = await db.get(Workspace, run.workspace_id)
    if workspace is None:
        raise NotFoundError("workspace_not_found", "workspace not found")
    try:
        files = apply_patch(Path(workspace.root_path), diff)
    except PatchError as exc:
        raise AppError(409, "patch_failed", str(exc)) from exc
    result["applied"] = True
    result["applied_manually_at"] = datetime.now(timezone.utc).isoformat()
    run.result = result
    await db.commit()
    return ApplyDiffOut(run_id=run.id, applied=True, files=files)


@router.post("/agent-runs/{run_id}/cancel")
async def cancel_run(
    run_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> dict[str, Any]:
    """取消一次运行（审计后 CR-11）。

    - PENDING：直接标 CANCELLED，不会被执行；
    - RUNNING：写入 cancel_requested 标志，change 流水线在下一个迭代边界
      检查并优雅收尾；COMPLETED/FAILED/CANCELLED 返回 409。
    """
    run = await _load_run(db, run_id)
    terminal = {
        RunStatus.COMPLETED.value,
        RunStatus.FAILED.value,
        RunStatus.CANCELLED.value,
    }
    if run.status in terminal:
        raise ConflictError("run_finished", f"run already finished: {run.status}")
    result = dict(run.result or {})
    if run.status == RunStatus.PENDING.value:
        run.status = RunStatus.CANCELLED.value
        run.finished_at = datetime.now(timezone.utc)
        result["error"] = "cancelled_by_user"
        requested = False
    else:
        result["cancel_requested"] = True
        requested = True
    run.result = result
    await db.commit()
    return {
        "run_id": str(run.id),
        "status": run.status,
        "cancel_requested": requested,
    }


@router.get("/agent-runs/{run_id}/diff", response_model=AgentDiffOut)
async def get_run_diff(
    run_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> AgentDiffOut:
    run = await _load_run(db, run_id)
    result = run.result or {}
    patch = result.get("patch") or {}
    approvals = result.get("approvals") or {}
    diff_gate = approvals.get("diff") or {}

    if result.get("applied"):
        status = "applied"
    elif diff_gate and diff_gate.get("approved") is False:
        status = "rejected"
    elif patch:
        status = "proposed"
    else:
        status = "none"

    return AgentDiffOut(
        run_id=run.id,
        status=status,  # type: ignore[arg-type]
        diff=str(patch.get("diff") or ""),
        files=[str(item) for item in (patch.get("files") or [])],
        iterations=int(result.get("iterations") or 0),
        applied=bool(result.get("applied")),
        note=str(result.get("error") or ""),
    )


@router.get("/agent-runs/{run_id}/pr-draft", response_model=PrDraftOut)
async def get_pr_draft(
    run_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> PrDraftOut:
    run = await _load_run(db, run_id)
    workspace = await _workspace_for_run(db, run)
    return PrDraftOut.model_validate(
        await pr_service.build_pr_draft(run, workspace)
    )


@router.post("/agent-runs/{run_id}/pr", response_model=PrCreateOut)
async def create_pr(
    run_id: uuid.UUID,
    payload: PrCreateRequest,
    db: AsyncSession = Depends(get_db),
) -> PrCreateOut:
    run = await _load_run(db, run_id)
    workspace = await _workspace_for_run(db, run)
    result = await pr_service.create_pull_request(
        run,
        workspace,
        payload.title,
        payload.body,
        payload.base,
        payload.draft,
    )
    run.result = {
        **(run.result or {}),
        "pr": {**result, "created_at": datetime.now(timezone.utc).isoformat()},
    }
    await db.commit()
    return PrCreateOut.model_validate(result)


@router.get("/agent-runs/{run_id}/checks", response_model=PrChecksOut)
async def get_pr_checks(
    run_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> PrChecksOut:
    run = await _load_run(db, run_id)
    workspace = await _workspace_for_run(db, run)
    return PrChecksOut.model_validate(
        await pr_service.get_pr_checks(run, workspace)
    )


@router.get("/agent-runs/{run_id}/tests", response_model=AgentTestReportOut)
async def get_run_tests(
    run_id: uuid.UUID, db: AsyncSession = Depends(get_db)
) -> AgentTestReportOut:
    run = await _load_run(db, run_id)
    report = (run.result or {}).get("test_report") or {}
    return AgentTestReportOut(
        run_id=run.id,
        status=str(report.get("status") or "none"),
        passed=bool(report.get("passed")),
        language=str(report.get("language") or ""),
        exit_code=report.get("exit_code"),
        summary=report.get("summary") or {},
        stdout=str(report.get("stdout") or ""),
        stderr=str(report.get("stderr") or ""),
        duration_ms=int(report.get("duration_ms") or 0),
        affected_tests=list(report.get("affected_tests") or []),
        test_target=report.get("test_target") or None,
    )


@router.get("/agent-runs/{run_id}/events", response_model=list[RunEvent])
async def run_events(run_id: uuid.UUID, db: AsyncSession = Depends(get_db)) -> list[RunEvent]:
    run = await _load_run(db, run_id)
    steps = list(
        (
            await db.execute(
                select(AgentStep)
                .where(AgentStep.run_id == run_id)
                .order_by(AgentStep.step_index)
            )
        ).scalars()
    )
    events: list[RunEvent] = [
        RunEvent(
            seq=1,
            type="run.created",
            run_id=run.id,
            payload={"status": RunStatus.PENDING.value, "goal": run.goal},
            at=run.created_at,
        )
    ]
    seq = 2
    for step in steps:
        events.append(
            RunEvent(
                seq=seq,
                type="step.completed" if step.status == "completed" else f"step.{step.status}",
                run_id=run.id,
                payload={
                    "agent": step.agent,
                    "step_index": step.step_index,
                    "status": step.status,
                    "output": step.output,
                },
                at=step.finished_at or step.created_at,
            )
        )
        seq += 1
    for gate, decision in ((run.result or {}).get("approvals") or {}).items():
        events.append(
            RunEvent(
                seq=seq,
                type=f"approval.{gate}",
                run_id=run.id,
                payload={"gate": gate, **(decision or {})},
                at=run.finished_at or datetime.now(timezone.utc),
            )
        )
        seq += 1
    events.append(
        RunEvent(
            seq=seq,
            type="run.status",
            run_id=run.id,
            payload={"status": run.status},
            at=run.finished_at or datetime.now(timezone.utc),
        )
    )
    return events
