from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Query
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.models.agent import AgentRun
from app.models.enums import RunStatus, TestStatus
from app.models.test import TestRun
from app.models.workspace import Workspace
from app.schemas.agent import AgentRunOut
from app.services import usage_service

router = APIRouter(prefix="/metrics", tags=["metrics"])


async def _count(db: AsyncSession, statement) -> int:
    return int(await db.scalar(statement) or 0)


@router.get("/overview")
async def overview(
    workspace_id: uuid.UUID | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    run_filter = [] if workspace_id is None else [AgentRun.workspace_id == workspace_id]
    test_filter = [] if workspace_id is None else [TestRun.workspace_id == workspace_id]

    total_workspaces = await _count(db, select(func.count()).select_from(Workspace))
    indexed_workspaces = await _count(
        db,
        select(func.count())
        .select_from(Workspace)
        .where(Workspace.active_index_job_id.is_not(None)),
    )

    runs_total = await _count(db, select(func.count()).select_from(AgentRun).where(*run_filter))
    runs_completed = await _count(
        db,
        select(func.count())
        .select_from(AgentRun)
        .where(*run_filter, AgentRun.status == RunStatus.COMPLETED.value),
    )
    runs_failed = await _count(
        db,
        select(func.count())
        .select_from(AgentRun)
        .where(*run_filter, AgentRun.status == RunStatus.FAILED.value),
    )
    runs_waiting = await _count(
        db,
        select(func.count())
        .select_from(AgentRun)
        .where(*run_filter, AgentRun.status == RunStatus.WAITING_APPROVAL.value),
    )

    tests_total = await _count(db, select(func.count()).select_from(TestRun).where(*test_filter))
    tests_passed = await _count(
        db,
        select(func.count())
        .select_from(TestRun)
        .where(*test_filter, TestRun.status == TestStatus.PASSED.value),
    )
    avg_duration = await db.scalar(
        select(func.avg(TestRun.duration_ms)).where(*test_filter)
    )

    recent = (
        await db.execute(
            select(AgentRun).where(*run_filter).order_by(AgentRun.created_at.desc()).limit(6)
        )
    ).scalars()

    language_rows = (
        await db.execute(select(Workspace.primary_language, func.count()).group_by(Workspace.primary_language))
    ).all()
    languages = {
        (language or "unknown"): int(count) for language, count in language_rows
    }

    return {
        "workspaces": {"total": total_workspaces, "indexed": indexed_workspaces},
        "runs": {
            "total": runs_total,
            "completed": runs_completed,
            "failed": runs_failed,
            "waiting": runs_waiting,
        },
        "tests": {
            "total": tests_total,
            "passed": tests_passed,
            "failed": tests_total - tests_passed,
            "pass_rate": round(tests_passed / tests_total, 4) if tests_total else 0.0,
            "avg_duration_ms": int(avg_duration or 0),
        },
        "languages": languages,
        "recent_runs": [AgentRunOut.model_validate(run).model_dump(mode="json") for run in recent],
    }


@router.get("/usage")
async def usage(
    workspace_id: uuid.UUID | None = Query(default=None),
    days: int = Query(default=30, ge=1, le=365),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """Token 用量（Phase 4 仪表盘）：对话与多智能体两条链路按天聚合。"""
    return await usage_service.usage_summary(db, workspace_id, days=days)
