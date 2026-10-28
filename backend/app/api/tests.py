from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.schemas.test import TestRunOut, TestRunRequest
from app.services import test_service, workspace_service

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["tests"])


@router.post("/tests/run", response_model=TestRunOut)
async def run_tests(
    workspace_id: uuid.UUID,
    payload: TestRunRequest,
    db: AsyncSession = Depends(get_db),
) -> TestRunOut:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    test_run = await test_service.run_tests(db, workspace, payload)
    return TestRunOut.model_validate(test_run)


@router.get("/tests", response_model=list[TestRunOut])
async def list_tests(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> list[TestRunOut]:
    await workspace_service.get_workspace(db, workspace_id)
    rows = await test_service.list_test_runs(db, workspace_id)
    return [TestRunOut.model_validate(row) for row in rows]
