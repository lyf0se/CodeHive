from __future__ import annotations

import asyncio
import json
import logging
import os
from typing import Any

from app.mcp.config import MCPServer

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = "2024-11-05"
DEFAULT_TIMEOUT = 30.0


class MCPError(RuntimeError):
    pass


class _Session:
    """最小 stdio MCP 客户端：initialize → tools/list / tools/call。"""

    def __init__(self, server: MCPServer, timeout: float = DEFAULT_TIMEOUT) -> None:
        self.server = server
        self.timeout = timeout
        self._id = 0
        self.proc: asyncio.subprocess.Process | None = None

    async def __aenter__(self) -> "_Session":
        env = {**os.environ, **self.server.env}
        try:
            self.proc = await asyncio.create_subprocess_exec(
                self.server.command,
                *self.server.args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env=env,
            )
        except OSError as exc:
            raise MCPError(f"cannot start {self.server.name}: {exc}") from exc

        await self.request(
            "initialize",
            {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {},
                "clientInfo": {"name": "codehive", "version": "0.1"},
            },
        )
        await self.notify("notifications/initialized", {})
        return self

    async def __aexit__(self, *args: Any) -> None:
        process = self.proc
        if process is None:
            return
        if process.stdin is not None:
            process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), timeout=2)
        except asyncio.TimeoutError:
            process.kill()

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        assert self.proc is not None and self.proc.stdin is not None
        payload = json.dumps(
            {"jsonrpc": "2.0", "method": method, "params": params}, ensure_ascii=False
        )
        self.proc.stdin.write((payload + "\n").encode("utf-8"))
        await self.proc.stdin.drain()

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        assert self.proc is not None and self.proc.stdin is not None
        assert self.proc.stdout is not None
        self._id += 1
        request_id = self._id
        payload = json.dumps(
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params},
            ensure_ascii=False,
        )
        self.proc.stdin.write((payload + "\n").encode("utf-8"))
        await self.proc.stdin.drain()

        while True:
            try:
                line = await asyncio.wait_for(self.proc.stdout.readline(), timeout=self.timeout)
            except asyncio.TimeoutError as exc:
                raise MCPError(f"{self.server.name} timed out on {method}") from exc
            if not line:
                raise MCPError(f"{self.server.name} closed the connection")
            try:
                message = json.loads(line.decode("utf-8", "replace"))
            except json.JSONDecodeError:
                continue
            if message.get("id") != request_id:
                continue
            if "error" in message:
                raise MCPError(str(message["error"]))
            result = message.get("result")
            return result if isinstance(result, dict) else {"result": result}


async def list_tools(server: MCPServer, timeout: float = DEFAULT_TIMEOUT) -> list[dict[str, Any]]:
    async with _Session(server, timeout) as session:
        result = await session.request("tools/list", {})
    tools = result.get("tools") or []
    return [tool for tool in tools if isinstance(tool, dict) and tool.get("name")]


async def call_tool(
    server: MCPServer,
    tool: str,
    arguments: dict[str, Any],
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    async with _Session(server, timeout) as session:
        return await session.request(
            "tools/call", {"name": tool, "arguments": arguments}
        )
