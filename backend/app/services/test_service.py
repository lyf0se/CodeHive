from __future__ import annotations

import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.kb.registry import detect_language
from app.models.test import TestRun
from app.models.workspace import Workspace
from app.sandbox.base import validate_target
from app.sandbox.runner import get_runner
from app.schemas.test import TestRunRequest


def _resolve_language(workspace: Workspace, target: str | None) -> str:
    if target:
        language = detect_language(target)
        if language:
            return language
    if workspace.primary_language:
        return workspace.primary_language
    if workspace.languages:
        return workspace.languages[0]
    raise AppError(400, "language_unknown", "cannot determine the workspace language")


async def run_tests(
    db: AsyncSession, workspace: Workspace, payload: TestRunRequest
) -> TestRun:
    language = _resolve_language(workspace, payload.target)
    try:
        validate_target(payload.target)
    except ValueError as exc:
        raise AppError(400, "invalid_test_target", str(exc)) from exc

    runner = get_runner()
    result = await runner.run(
        Path(workspace.root_path),
        language,
        payload.target,
        payload.timeout_seconds,
    )
    command = (
        f"python -m pytest -q {payload.target or ''}".strip()
        if language == "python"
        else f"mvn -B test {('-Dtest=' + payload.target) if payload.target else ''}".strip()
    )
    test_run = TestRun(
        workspace_id=workspace.id,
        agent_run_id=payload.agent_run_id,
        language=language,
        command=command,
        status=result.status,
        exit_code=result.exit_code,
        stdout=result.stdout,
        stderr=result.stderr,
        duration_ms=result.duration_ms,
        summary=result.summary,
    )
    db.add(test_run)
    await db.commit()
    await db.refresh(test_run)
    return test_run


async def list_test_runs(
    db: AsyncSession, workspace_id: uuid.UUID, limit: int = 30
) -> list[TestRun]:
    result = await db.execute(
        select(TestRun)
        .where(TestRun.workspace_id == workspace_id)
        .order_by(TestRun.created_at.desc())
        .limit(limit)
    )
    return list(result.scalars().all())
