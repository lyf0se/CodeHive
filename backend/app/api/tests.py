from __future__ import annotations

import uuid

from fastapi import APIRouter, BackgroundTasks, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.schemas.test import TestGenerationRequest, TestRunOut, TestRunRequest
from app.services import test_generation_service, test_service, workspace_service

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["tests"])


@router.post("/tests/run", response_model=TestRunOut, status_code=202)
async def run_tests(
    workspace_id: uuid.UUID,
    payload: TestRunRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
) -> TestRunOut:
    """提交测试运行：立即返回 queued 记录，执行放到后台，前端轮询 /tests。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    test_run = await test_service.start_test_run(db, workspace, payload)
    background_tasks.add_task(test_service.execute_test_run, test_run.id)
    return TestRunOut.model_validate(test_run)


@router.post("/tests/generate", response_model=TestRunOut, status_code=202)
async def generate_tests(
    workspace_id: uuid.UUID,
    payload: TestGenerationRequest,
    background_tasks: BackgroundTasks,
    db: AsyncSession = Depends(get_db),
) -> TestRunOut:
    """为指定符号生成测试：立即返回 queued 记录，生成与执行在后台进行。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    test_run = await test_generation_service.start_generation(
        db, workspace, payload.target, payload.timeout_seconds
    )
    background_tasks.add_task(test_generation_service.execute_generation, test_run.id)
    return TestRunOut.model_validate(test_run)


@router.get("/tests", response_model=list[TestRunOut])
async def list_tests(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> list[TestRunOut]:
    await workspace_service.get_workspace(db, workspace_id)
    rows = await test_service.list_test_runs(db, workspace_id)
    return [TestRunOut.model_validate(row) for row in rows]
