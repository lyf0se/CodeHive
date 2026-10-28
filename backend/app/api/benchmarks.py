from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.models.benchmark import BenchmarkRun
from app.schemas.benchmark import BenchmarkRunCreate, BenchmarkRunOut

router = APIRouter(prefix="/benchmarks", tags=["benchmarks"])


@router.post("/runs", response_model=BenchmarkRunOut, status_code=201)
async def create_run(
    payload: BenchmarkRunCreate,
    db: AsyncSession = Depends(get_db),
) -> BenchmarkRunOut:
    run = BenchmarkRun(
        suite=payload.suite,
        version=payload.version,
        run_label=payload.run_label,
        model=payload.model,
        prompt_version=payload.prompt_version,
        index_job_id=payload.index_job_id,
        metrics=payload.metrics,
    )
    db.add(run)
    await db.commit()
    await db.refresh(run)
    return BenchmarkRunOut.model_validate(run)


@router.get("/runs", response_model=list[BenchmarkRunOut])
async def list_runs(
    suite: str | None = Query(default=None, max_length=16),
    limit: int = Query(default=50, ge=1, le=500),
    db: AsyncSession = Depends(get_db),
) -> list[BenchmarkRunOut]:
    statement = select(BenchmarkRun).order_by(BenchmarkRun.created_at.desc()).limit(limit)
    if suite:
        statement = statement.where(BenchmarkRun.suite == suite)
    rows = (await db.execute(statement)).scalars()
    return [BenchmarkRunOut.model_validate(run) for run in rows]
