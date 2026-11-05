from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_db
from app.models.workspace import Workspace
from app.schemas.git import GitDiffOut, GitStatusOut, WorktreeCreate, WorktreeOut
from app.schemas.workspace import (
    ExecTrustIn,
    ExecTrustOut,
    WorkspaceCloneCreate,
    WorkspaceLocalCreate,
    WorkspaceOut,
    WorkspaceUpdate,
)
from app.services import git_service, workspace_service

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


@router.get("/{workspace_id}/git", response_model=GitStatusOut)
async def workspace_git_status(
    workspace_id: uuid.UUID,
    base: str = "",
    db: AsyncSession = Depends(get_db),
) -> GitStatusOut:
    """只读的 git 状态；非 git 工作区返回 available=false。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    return GitStatusOut.model_validate(
        await git_service.status(Path(workspace.root_path), base)
    )


@router.get("/{workspace_id}/git/diff", response_model=GitDiffOut)
async def workspace_git_diff(
    workspace_id: uuid.UUID,
    path: str,
    base: str = "",
    db: AsyncSession = Depends(get_db),
) -> GitDiffOut:
    """单个文件的 base ↔ 工作区对比；路径必须落在工作区内。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    return GitDiffOut.model_validate(
        await git_service.file_diff(Path(workspace.root_path), path, base)
    )


@router.get("/{workspace_id}/worktrees", response_model=list[WorktreeOut])
async def workspace_worktrees(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> list[WorktreeOut]:
    """列出工作区的 git worktree，包含主工作区与 CodeHive 管理的任务 worktree。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    rows = await git_service.list_worktrees(Path(workspace.root_path))
    return [WorktreeOut.model_validate(item) for item in rows]


@router.post(
    "/{workspace_id}/worktrees", response_model=WorktreeOut, status_code=201
)
async def create_workspace_worktree(
    workspace_id: uuid.UUID,
    payload: WorktreeCreate,
    db: AsyncSession = Depends(get_db),
) -> WorktreeOut:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    return WorktreeOut.model_validate(
        await git_service.create_worktree(
            Path(workspace.root_path), payload.name, payload.base
        )
    )


@router.post("/{workspace_id}/worktrees/open", response_model=WorkspaceOut)
async def open_workspace_worktree(
    workspace_id: uuid.UUID,
    path: str,
    db: AsyncSession = Depends(get_db),
) -> Workspace:
    """把受管理的 worktree 注册为工作区；已注册时直接返回。"""
    parent = await workspace_service.get_workspace(db, workspace_id)
    return await workspace_service.open_worktree(db, parent, path)


@router.delete("/{workspace_id}/worktrees", status_code=204)
async def remove_workspace_worktree(
    workspace_id: uuid.UUID,
    path: str,
    force: bool = False,
    db: AsyncSession = Depends(get_db),
) -> Response:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    await git_service.remove_worktree(Path(workspace.root_path), path, force)
    return Response(status_code=204)


@router.get("/{workspace_id}/exec-trust", response_model=ExecTrustOut)
async def get_exec_trust(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> ExecTrustOut:
    """仓库级执行配置（hooks/mcp/skills）的信任状态。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    return ExecTrustOut(
        trusted=workspace_service.is_exec_trusted(Path(workspace.root_path)),
        global_allow=settings.workspace_exec_config_allows_repo,
    )


@router.post("/{workspace_id}/exec-trust", response_model=ExecTrustOut)
async def set_exec_trust(
    workspace_id: uuid.UUID,
    payload: ExecTrustIn,
    db: AsyncSession = Depends(get_db),
) -> ExecTrustOut:
    """创建/删除 `.codehive/TRUSTED` 信任标记（仅操作员可改）。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    trusted = workspace_service.set_exec_trust(
        Path(workspace.root_path), payload.trusted
    )
    return ExecTrustOut(
        trusted=trusted,
        global_allow=settings.workspace_exec_config_allows_repo,
    )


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
