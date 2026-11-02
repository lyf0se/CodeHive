from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.models.enums import IndexStatus
from app.models.workspace import Workspace
from app.schemas.index import IndexJobOut, IndexStartRequest, IndexStats, RepoMapOut
from app.services import index_service, workspace_service

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["index"])


@router.post("/index", response_model=IndexJobOut, status_code=202)
async def start_index(
    workspace_id: uuid.UUID,
    payload: IndexStartRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
) -> IndexJobOut:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    job = await index_service.start_index(
        db, workspace, payload.force, payload.chunk_strategy
    )
    background_tasks.add_task(index_service.run_index_job, job.id)
    return IndexJobOut.model_validate(job)


@router.get("/index", response_model=IndexStats)
async def active_index(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> IndexStats:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    if workspace.active_index_job_id is None:
        return IndexStats()
    job = await index_service.get_job(db, workspace.active_index_job_id)
    if job is None:
        return IndexStats()
    languages = (job.stats or {}).get("languages", {})
    return IndexStats(
        index_job_id=job.id,
        status=job.status,
        files=job.indexed_file_count,
        symbols=job.symbol_count,
        chunks=job.chunk_count,
        relations=job.relation_count,
        resolved=job.resolved_count,
        ambiguous=job.ambiguous_count,
        unresolved=job.unresolved_count,
        languages=languages if isinstance(languages, dict) else {},
        finished_at=job.finished_at,
    )


@router.get("/map", response_model=RepoMapOut)
async def repo_map(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> RepoMapOut:
    """返回活动快照的仓库地图：子系统、核心符号、入口点、导入环。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    if workspace.active_index_job_id is None:
        return RepoMapOut()
    job = await index_service.get_job(db, workspace.active_index_job_id)
    if job is None:
        return RepoMapOut()
    insights = (job.stats or {}).get("insights") or {}
    return RepoMapOut(
        index_job_id=job.id,
        available=bool(insights),
        communities=insights.get("communities") or [],
        god_nodes=insights.get("god_nodes") or [],
        entry_points=insights.get("entry_points") or [],
        cycles=insights.get("cycles") or [],
        stats=insights.get("stats") or {},
    )


@router.get("/index/jobs", response_model=list[IndexJobOut])
async def list_index_jobs(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> list[IndexJobOut]:
    await workspace_service.get_workspace(db, workspace_id)
    jobs = await index_service.list_jobs(db, workspace_id)
    return [IndexJobOut.model_validate(job) for job in jobs]


@router.get("/index/jobs/{job_id}", response_model=IndexJobOut)
async def get_index_job(
    workspace_id: uuid.UUID,
    job_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> IndexJobOut:
    await workspace_service.get_workspace(db, workspace_id)
    job = await index_service.get_job(db, job_id)
    if job is None or job.workspace_id != workspace_id:
        from app.core.errors import NotFoundError

        raise NotFoundError("index_job_not_found", f"index job {job_id} not found")
    return IndexJobOut.model_validate(job)
