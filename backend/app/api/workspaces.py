from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.models.workspace import Workspace
from app.schemas.workspace import (
    WorkspaceCloneCreate,
    WorkspaceLocalCreate,
    WorkspaceOut,
    WorkspaceUpdate,
)
from app.services import workspace_service

router = APIRouter(prefix="/workspaces", tags=["workspaces"])


@router.get("", response_model=list[WorkspaceOut])
async def list_workspaces(db: AsyncSession = Depends(get_db)) -> list[Workspace]:
    return await workspace_service.list_workspaces(db)


@router.post("/local", response_model=WorkspaceOut, status_code=201)
async def create_local_workspace(
    payload: WorkspaceLocalCreate,
    db: AsyncSession = Depends(get_db),
) -> Workspace:
    return await workspace_service.create_local(db, payload)


@router.post("/clone", response_model=WorkspaceOut, status_code=201)
async def clone_workspace(
    payload: WorkspaceCloneCreate,
    db: AsyncSession = Depends(get_db),
) -> Workspace:
    return await workspace_service.create_clone(db, payload)


@router.get("/{workspace_id}", response_model=WorkspaceOut)
async def get_workspace(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> Workspace:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    await workspace_service.touch(db, workspace)
    return workspace


@router.patch("/{workspace_id}", response_model=WorkspaceOut)
async def update_workspace(
    workspace_id: uuid.UUID,
    payload: WorkspaceUpdate,
    db: AsyncSession = Depends(get_db),
) -> Workspace:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    if payload.name is not None:
        workspace.name = payload.name
        await db.commit()
        await db.refresh(workspace)
    return workspace


@router.delete("/{workspace_id}", status_code=204)
async def delete_workspace(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> Response:
    await workspace_service.delete_workspace(db, workspace_id)
    return Response(status_code=204)
