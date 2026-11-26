from __future__ import annotations

import json
import logging
import re
import time
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.mcp.client import call_tool, list_tools
from app.mcp.config import MCPServer, load_servers

logger = logging.getLogger(__name__)

CACHE_TTL = 60
_TOOLS_CACHE: dict[tuple[str, ...], tuple[float, list[dict[str, Any]]]] = {}


def enabled_servers(root: Path) -> list[MCPServer]:
    if not settings.mcp_enabled:
        return []
    return [server for server in load_servers(root) if server.enabled]


async def cached_tools(server: MCPServer) -> list[dict[str, Any]]:
    key = (server.command, *server.args)
    now = time.time()
    hit = _TOOLS_CACHE.get(key)
    if hit is not None and now - hit[0] < CACHE_TTL:
        return hit[1]
    tools = await list_tools(server)
    _TOOLS_CACHE[key] = (now, tools)
    return tools


async def chat_tools(
    root: Path,
) -> tuple[list[dict[str, Any]], dict[str, tuple[MCPServer, str]]]:
    """把启用的 MCP 工具转成 OpenAI function schema，并给出名字到服务器的映射。"""
    tools: list[dict[str, Any]] = []
    mapping: dict[str, tuple[MCPServer, str]] = {}
    for server in enabled_servers(root):
        try:
            items = await cached_tools(server)
        except Exception as exc:
            logger.warning("mcp server %s unavailable: %s", server.name, exc)
            continue
        for tool in items:
            safe = re.sub(r"[^a-zA-Z0-9_-]", "_", f"{server.name}__{tool['name']}")
            mapping[safe] = (server, str(tool["name"]))
            tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": safe,
                        "description": str(tool.get("description") or "")[:500],
                        "parameters": tool.get("inputSchema")
                        or {"type": "object", "properties": {}},
                    },
                }
            )
    return tools, mapping


async def call_chat_tool(
    mapping: dict[str, tuple[MCPServer, str]], name: str, arguments: str
) -> dict[str, Any]:
    entry = mapping.get(name)
    if entry is None:
        return {"ok": False, "error": f"unknown tool: {name}"}
    try:
        parsed = json.loads(arguments or "{}")
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"invalid arguments: {exc}"}
    if not isinstance(parsed, dict):
        return {"ok": False, "error": "arguments must be a JSON object"}

    server, tool = entry
    try:
        result = await call_tool(server, tool, parsed)
        return {"ok": True, "result": result}
    except Exception as exc:
        logger.warning("mcp tool %s failed: %s", name, exc)
        return {"ok": False, "error": str(exc)[:500]}
