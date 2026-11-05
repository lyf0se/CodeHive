from __future__ import annotations

import uuid

import pytest
from sqlalchemy import delete

from app.api.agents import cancel_run
from app.core.errors import ConflictError
from app.models.agent import AgentRun
from app.models.enums import IndexStatus, RunStatus
from app.models.index import IndexJob
from app.services.recovery import recover_interrupted

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def _make_run(db_session, workspace_id: uuid.UUID, status: str) -> AgentRun:
    run = AgentRun(workspace_id=workspace_id, status=status, goal="demo")
    db_session.add(run)
    await db_session.commit()
    return run


async def test_cancel_running_run_sets_flag(db_session, workspace) -> None:
    run = await _make_run(db_session, workspace.id, RunStatus.RUNNING.value)

    payload = await cancel_run(run.id, db_session)

    assert payload["status"] == RunStatus.RUNNING.value
    assert payload["cancel_requested"] is True
    await db_session.refresh(run)
    assert (run.result or {}).get("cancel_requested") is True


async def test_cancel_pending_run_cancels_immediately(db_session, workspace) -> None:
    run = await _make_run(db_session, workspace.id, RunStatus.PENDING.value)

    payload = await cancel_run(run.id, db_session)

    assert payload["status"] == RunStatus.CANCELLED.value
    assert payload["cancel_requested"] is False
    await db_session.refresh(run)
    assert (run.result or {}).get("error") == "cancelled_by_user"


async def test_cancel_finished_run_conflicts(db_session, workspace) -> None:
    run = await _make_run(db_session, workspace.id, RunStatus.COMPLETED.value)

    with pytest.raises(ConflictError) as excinfo:
        await cancel_run(run.id, db_session)
    assert excinfo.value.code == "run_finished"


async def test_recover_interrupted_marks_stale_running_failed(
    db_session, workspace
) -> None:
    stale_run = await _make_run(db_session, workspace.id, RunStatus.RUNNING.value)
    job = IndexJob(
        workspace_id=workspace.id,
        status=IndexStatus.RUNNING.value,
    )
    db_session.add(job)
    done_run = await _make_run(db_session, workspace.id, RunStatus.COMPLETED.value)
    await db_session.commit()

    runs, jobs = await recover_interrupted(db_session)

    assert runs >= 1 and jobs >= 1
    await db_session.refresh(stale_run)
    await db_session.refresh(job)
    await db_session.refresh(done_run)
    assert stale_run.status == RunStatus.FAILED.value
    assert stale_run.finished_at is not None
    assert job.status == IndexStatus.FAILED.value
    assert job.error_message == "interrupted by restart"
    assert done_run.status == RunStatus.COMPLETED.value

    await db_session.execute(
        delete(AgentRun).where(AgentRun.id.in_([stale_run.id, done_run.id]))
    )
    await db_session.execute(delete(IndexJob).where(IndexJob.id == job.id))
    await db_session.commit()
