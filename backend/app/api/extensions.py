"""工作区动态扩展查询与 /reload 热重载端点（#19）。"""

from __future__ import annotations

import asyncio
import uuid
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.extensions.builtin import create_default_extensions
from app.agent.extensions.loader import (
    get_dynamic_extension_records,
    reload_workspace_extensions,
)
from app.core.config import settings
from app.core.db import get_db
from app.core.security import is_repo_exec_config_trusted
from app.services import workspace_service

router = APIRouter(prefix="/workspaces/{workspace_id}/extensions", tags=["extensions"])


def _builtin_views() -> list[dict[str, str]]:
    return [
        {"name": getattr(ext, "name", type(ext).__name__), "source": "builtin", "status": "loaded"}
        for ext in create_default_extensions()
    ]


@router.get("")
async def list_workspace_extensions(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """列出当前工作区的内置扩展与用户/项目级动态扩展只读状态（绝不执行扩展代码）。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    root = Path(workspace.root_path).resolve()
    records = await asyncio.to_thread(get_dynamic_extension_records, root)
    return {
        "enabled": bool(settings.dynamic_extensions_enabled),
        "trusted": is_repo_exec_config_trusted(root),
        "builtin": _builtin_views(),
        "dynamic": [rec.to_dict() for rec in records],
    }


@router.post("/reload")
async def reload_workspace_extensions_endpoint(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """在工作线程热重载工作区动态扩展并仅清空当前工作区 Hooks 缓存。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    root = Path(workspace.root_path).resolve()
    _, records = await asyncio.to_thread(reload_workspace_extensions, root)
    return {
        "reloaded": True,
        "enabled": bool(settings.dynamic_extensions_enabled),
        "trusted": is_repo_exec_config_trusted(root),
        "loaded_count": sum(1 for r in records if r.status == "loaded"),
        "blocked_count": sum(1 for r in records if r.status == "blocked_untrusted"),
        "error_count": sum(1 for r in records if r.status == "error"),
        "builtin": _builtin_views(),
        "dynamic": [rec.to_dict() for rec in records],
    }
