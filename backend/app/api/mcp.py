from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_db
from app.mcp.claude_import import import_servers
from app.mcp.config import load_servers
from app.mcp.registry import cached_tools
from app.schemas.mcp import MCPImportOut, MCPServerOut, MCPToolOut
from app.services import workspace_service

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["mcp"])


@router.get("/mcp", response_model=list[MCPServerOut])
async def list_mcp_servers(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> list[MCPServerOut]:
    """列出工作区 .mcp.json 里的服务器；只对 enabled 的服务器探测工具。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    servers = load_servers(Path(workspace.root_path))
    result: list[MCPServerOut] = []
    for server in servers:
        active = bool(server.enabled and settings.mcp_enabled)
        tools: list[MCPToolOut] = []
        error = ""
        if active:
            try:
                items = await cached_tools(server)
                tools = [
                    MCPToolOut(
                        name=str(item["name"]),
                        description=str(item.get("description") or ""),
                    )
                    for item in items
                ]
            except Exception as exc:
                error = str(exc)[:300]
        result.append(
            MCPServerOut(
                name=server.name,
                command=server.command,
                enabled=active,
                tools=tools,
                error=error,
            )
        )
    return result


@router.post("/mcp/import", response_model=MCPImportOut)
async def import_from_claude(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> MCPImportOut:
    """把 ~/.claude.json 里的 MCP 服务器导入到 .codehive/mcp.json（已存在的不覆盖）。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    path, added = import_servers(Path(workspace.root_path))
    return MCPImportOut(path=str(path), imported=added)
