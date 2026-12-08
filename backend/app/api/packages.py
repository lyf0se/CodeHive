"""工作区扩展/技能包管理 REST API（#25）。"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.extensions.loader import reload_workspace_extensions
from app.agent.extensions.packages import (
    PackageScope,
    install_package,
    list_installed_packages,
    remove_package,
)
from app.core.db import get_db
from app.core.security import is_repo_exec_config_trusted
from app.services import workspace_service

router = APIRouter(prefix="/workspaces/{workspace_id}/packages", tags=["packages"])


class PackageInstallIn(BaseModel):
    source: str = Field(
        ..., min_length=1, max_length=500, description="包来源（本地路径、git URL 或 npm 包名）"
    )
    scope: PackageScope = Field(default="user", description="安装作用域：user | project")
    source_type: Literal["local", "git", "npm"] | None = Field(
        default=None, description="可选显式来源类型"
    )
    name: str | None = Field(default=None, max_length=100, description="可选包显示名称")
    confirm_trusted: bool = Field(
        default=False, description="显式确认信任并允许加载可执行扩展（用户级/远程包必填）"
    )


@router.get("")
async def list_workspace_packages(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """列出当前工作区可用的用户级与项目级扩展/技能包。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    root = Path(workspace.root_path).resolve()
    packages = await asyncio.to_thread(list_installed_packages, root)
    return {
        "trusted": is_repo_exec_config_trusted(root),
        "packages": [pkg.to_dict() for pkg in packages],
    }


@router.post("/install")
async def install_workspace_package(
    workspace_id: uuid.UUID,
    body: PackageInstallIn,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """安装包到用户目录或受信任项目目录，并按信任策略决定是否重载动态扩展。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    root = Path(workspace.root_path).resolve()
    installed = await install_package(
        root,
        source=body.source,
        scope=body.scope,
        source_type=body.source_type,
        name=body.name,
        confirm_trusted=body.confirm_trusted,
    )
    ext_records = []
    reloaded = False
    if installed.trusted:
        _, ext_records = await asyncio.to_thread(reload_workspace_extensions, root)
        reloaded = True
    return {
        "installed": installed.to_dict(),
        "reloaded": reloaded,
        "loaded_extensions": [r.to_dict() for r in ext_records],
    }


@router.delete("/{package_name:path}")
async def remove_workspace_package(
    workspace_id: uuid.UUID,
    package_name: str,
    scope: PackageScope = Query(default="user"),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """卸载指定包并同步重载工作区动态扩展。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    root = Path(workspace.root_path).resolve()
    removed = await asyncio.to_thread(remove_package, root, package_name, scope=scope)
    if removed:
        await asyncio.to_thread(reload_workspace_extensions, root)
    return {
        "removed": removed,
        "name": package_name,
        "scope": scope,
    }
