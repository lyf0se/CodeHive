from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_db
from app.core.errors import AppError
from app.mcp.claude_import import import_servers
from app.mcp.config import (
    MCPServer,
    load_servers,
    remove_server,
    save_server,
    update_server,
)
from app.mcp.registry import cached_tools
from app.schemas.mcp import (
    MCPImportOut,
    MCPServerIn,
    MCPServerOut,
    MCPServerUpdate,
    MCPToolOut,
    MCPWriteOut,
)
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
                url=server.url,
                args=server.args,
                transport=server.transport,
                enabled=active,
                require_approval=server.require_approval,
                env_keys=sorted(server.env),
                tools=tools,
                error=error,
            )
        )
    return result


@router.post("/mcp/servers", response_model=MCPWriteOut, status_code=201)
async def create_mcp_server(
    workspace_id: uuid.UUID,
    payload: MCPServerIn,
    db: AsyncSession = Depends(get_db),
) -> MCPWriteOut:
    """把服务器写入项目级 `.codehive/mcp.json`（同名需要 overwrite）。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    command = payload.command.strip()
    url = payload.url.strip()
    if not command and not url:
        raise AppError(400, "mcp_invalid", "command 或 url 至少填一个")
    if url and not url.startswith(("http://", "https://")):
        raise AppError(400, "mcp_invalid", "url 必须是 http(s) 地址")
    server = MCPServer(
        name=payload.name.strip(),
        command=command,
        args=[item for item in payload.args if item.strip()],
        env={key: value for key, value in payload.env.items() if key.strip()},
        url=url,
        enabled=payload.enabled,
        require_approval=payload.require_approval,
    )
    try:
        path = save_server(
            Path(workspace.root_path),
            server,
            overwrite=payload.overwrite,
            require_approval=payload.require_approval,
        )
    except FileExistsError as exc:
        raise AppError(409, "mcp_exists", str(exc)) from exc
    return MCPWriteOut(name=server.name, path=str(path))


@router.patch("/mcp/servers/{name}", response_model=MCPWriteOut)
async def update_mcp_server(
    workspace_id: uuid.UUID,
    name: str,
    payload: MCPServerUpdate,
    db: AsyncSession = Depends(get_db),
) -> MCPWriteOut:
    """局部更新项目级服务器；env 不传表示保留原有环境变量。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    url = payload.url.strip() if isinstance(payload.url, str) else None
    if url and not url.startswith(("http://", "https://")):
        raise AppError(400, "mcp_invalid", "url 必须是 http(s) 地址")
    try:
        path = update_server(
            Path(workspace.root_path),
            name,
            command=payload.command.strip() if isinstance(payload.command, str) else None,
            args=payload.args,
            env=payload.env,
            url=url,
            enabled=payload.enabled,
            require_approval=payload.require_approval,
        )
    except KeyError as exc:
        raise AppError(404, "mcp_not_found", str(exc)) from exc
    except ValueError as exc:
        raise AppError(400, "mcp_invalid", str(exc)) from exc
    return MCPWriteOut(name=name, path=str(path))


@router.delete("/mcp/servers/{name}", status_code=204)
async def delete_mcp_server(
    workspace_id: uuid.UUID,
    name: str,
    db: AsyncSession = Depends(get_db),
) -> None:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    remove_server(Path(workspace.root_path), name)


@router.post("/mcp/import", response_model=MCPImportOut)
async def import_from_claude(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> MCPImportOut:
    """把 ~/.claude.json 里的 MCP 服务器导入到 .codehive/mcp.json（已存在的不覆盖）。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    path, added = import_servers(Path(workspace.root_path))
    return MCPImportOut(path=str(path), imported=added)
