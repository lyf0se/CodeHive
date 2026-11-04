from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import httpx

from app.mcp.config import MCPServer
from app.sandbox.subprocess_runner import sanitized_environment

logger = logging.getLogger(__name__)

PROTOCOL_VERSION = "2024-11-05"
DEFAULT_TIMEOUT = 30.0
INITIALIZE_PARAMS = {
    "protocolVersion": PROTOCOL_VERSION,
    "capabilities": {},
    "clientInfo": {"name": "codehive", "version": "0.1"},
}


class MCPError(RuntimeError):
    pass


def _child_env(server: MCPServer) -> dict[str, str]:
    """审计发现 8：MCP 子进程环境与 hooks/skills 一致使用
    sanitized_environment（按名字过滤 KEY/TOKEN/SECRET/PASSWORD/CREDENTIAL）；
    服务器自带的 env 仍然生效，但不能继承后端的全部明文密钥。
    """
    return {**sanitized_environment(), **server.env}


class _StdioSession:
    """stdio MCP 客户端：一行一个 JSON-RPC 消息。"""

    def __init__(self, server: MCPServer, timeout: float = DEFAULT_TIMEOUT) -> None:
        self.server = server
        self.timeout = timeout
        self._id = 0
        self.proc: asyncio.subprocess.Process | None = None

    async def __aenter__(self) -> "_StdioSession":
        try:
            self.proc = await asyncio.create_subprocess_exec(
                self.server.command,
                *self.server.args,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
                env=_child_env(self.server),
            )
        except OSError as exc:
            raise MCPError(f"cannot start {self.server.name}: {exc}") from exc

        await self.request("initialize", INITIALIZE_PARAMS)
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


class _HttpSession:
    """Streamable HTTP MCP 客户端：JSON 或 SSE 响应都支持。"""

    def __init__(self, server: MCPServer, timeout: float = DEFAULT_TIMEOUT) -> None:
        self.server = server
        self.timeout = timeout
        self._id = 0
        self.session_id: str | None = None

    async def __aenter__(self) -> "_HttpSession":
        await self.request("initialize", INITIALIZE_PARAMS)
        await self.notify("notifications/initialized", {})
        return self

    async def __aexit__(self, *args: Any) -> None:
        return None

    async def _post(self, payload: dict[str, Any]) -> httpx.Response:
        headers = {
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        try:
            async with httpx.AsyncClient(timeout=self.timeout, trust_env=False) as client:
                response = await client.post(self.server.url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            detail = str(exc) or type(exc).__name__
            raise MCPError(f"{self.server.name} request failed: {detail}") from exc
        session = response.headers.get("mcp-session-id")
        if session:
            self.session_id = session
        if response.status_code >= 400:
            raise MCPError(
                f"{self.server.name} HTTP {response.status_code}: {response.text[:200]}"
            )
        return response

    async def notify(self, method: str, params: dict[str, Any]) -> None:
        await self._post({"jsonrpc": "2.0", "method": method, "params": params})

    async def request(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        self._id += 1
        request_id = self._id
        response = await self._post(
            {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params}
        )

        if "text/event-stream" in response.headers.get("content-type", ""):
            message = self._read_sse(response.text, request_id)
        else:
            try:
                message = response.json()
            except json.JSONDecodeError as exc:
                raise MCPError(f"{self.server.name} returned invalid JSON") from exc

        if "error" in message:
            raise MCPError(str(message["error"]))
        result = message.get("result")
        return result if isinstance(result, dict) else {"result": result}

    @staticmethod
    def _read_sse(body: str, request_id: int) -> dict[str, Any]:
        for line in body.splitlines():
            line = line.strip()
            if not line.startswith("data:"):
                continue
            data = line[5:].strip()
            if data == "[DONE]":
                continue
            try:
                message = json.loads(data)
            except json.JSONDecodeError:
                continue
            if message.get("id") == request_id:
                return message
        raise MCPError("no matching response in SSE stream")


def _session(server: MCPServer, timeout: float):
    return _HttpSession(server, timeout) if server.url else _StdioSession(server, timeout)


async def list_tools(server: MCPServer, timeout: float = DEFAULT_TIMEOUT) -> list[dict[str, Any]]:
    async with _session(server, timeout) as session:
        result = await session.request("tools/list", {})
    tools = result.get("tools") or []
    return [tool for tool in tools if isinstance(tool, dict) and tool.get("name")]


async def call_tool(
    server: MCPServer,
    tool: str,
    arguments: dict[str, Any],
    timeout: float = DEFAULT_TIMEOUT,
) -> dict[str, Any]:
    async with _session(server, timeout) as session:
        return await session.request(
            "tools/call", {"name": tool, "arguments": arguments}
        )
