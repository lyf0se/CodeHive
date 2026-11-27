from __future__ import annotations

import json
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from app.mcp.client import call_tool, list_tools
from app.mcp.config import (
    MCPServer,
    load_servers,
    remove_server,
    save_server,
    update_server,
)

SERVER_SOURCE = """
import json
import sys


def send(payload):
    sys.stdout.write(json.dumps(payload) + "\\n")
    sys.stdout.flush()


for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    message = json.loads(line)
    method = message.get("method")
    request_id = message.get("id")
    if method == "initialize":
        send({"jsonrpc": "2.0", "id": request_id, "result": {
            "protocolVersion": "2024-11-05",
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "echo", "version": "0.1"},
        }})
    elif method == "notifications/initialized":
        continue
    elif method == "tools/list":
        send({"jsonrpc": "2.0", "id": request_id, "result": {"tools": [{
            "name": "echo",
            "description": "Echo text",
            "inputSchema": {"type": "object", "properties": {"text": {"type": "string"}}},
        }]}})
    elif method == "tools/call":
        arguments = (message.get("params") or {}).get("arguments") or {}
        send({"jsonrpc": "2.0", "id": request_id, "result": {
            "content": [{"type": "text", "text": "echo: " + str(arguments.get("text", ""))}],
        }})
    elif request_id is not None:
        send({"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": "nope"}})
"""


def test_load_servers_requires_explicit_enable(tmp_path: Path) -> None:
    (tmp_path / ".mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "echo": {
                        "command": "python",
                        "args": ["server.py"],
                        "enabled": True,
                        "requireApproval": False,
                    },
                    "idle": {"command": "python"},
                    "remote": {"url": "https://example.com/mcp"},
                }
            }
        ),
        encoding="utf-8",
    )

    servers = load_servers(tmp_path)

    assert [server.name for server in servers] == ["echo", "idle", "remote"]
    assert servers[0].enabled is True
    assert servers[0].args == ["server.py"]
    assert servers[1].enabled is False
    assert servers[0].require_approval is False
    assert servers[1].require_approval is True
    assert servers[2].url == "https://example.com/mcp"
    assert servers[2].transport == "http"


def test_load_servers_handles_missing_file(tmp_path: Path) -> None:
    assert load_servers(tmp_path) == []


@pytest.mark.asyncio
async def test_stdio_client_lists_and_calls_tools(tmp_path: Path) -> None:
    script = tmp_path / "server.py"
    script.write_text(SERVER_SOURCE, encoding="utf-8")
    server = MCPServer(name="echo", command=sys.executable, args=[str(script)], enabled=True)

    tools = await list_tools(server)
    result = await call_tool(server, "echo", {"text": "hi"})

    assert [tool["name"] for tool in tools] == ["echo"]
    assert result["content"][0]["text"] == "echo: hi"


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802 - http.server 的命名约定
        length = int(self.headers.get("content-length", 0))
        message = json.loads(self.rfile.read(length) or b"{}")
        method = message.get("method")
        request_id = message.get("id")
        if method == "notifications/initialized":
            self.send_response(202)
            self.end_headers()
            return
        if method == "initialize":
            result = {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "http-echo", "version": "0.1"},
            }
        elif method == "tools/list":
            result = {
                "tools": [
                    {
                        "name": "echo",
                        "description": "Echo text",
                        "inputSchema": {
                            "type": "object",
                            "properties": {"text": {"type": "string"}},
                        },
                    }
                ]
            }
        elif method == "tools/call":
            arguments = (message.get("params") or {}).get("arguments") or {}
            result = {
                "content": [{"type": "text", "text": "http: " + str(arguments.get("text", ""))}]
            }
        else:
            result = {}
        payload = json.dumps({"jsonrpc": "2.0", "id": request_id, "result": result}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args):  # noqa: D401 - 静默测试日志
        return


@pytest.mark.asyncio
async def test_http_client_lists_and_calls_tools() -> None:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{httpd.server_address[1]}"
        server = MCPServer(name="remote", url=url, enabled=True)

        tools = await list_tools(server)
        result = await call_tool(server, "echo", {"text": "hi"})

        assert [tool["name"] for tool in tools] == ["echo"]
        assert result["content"][0]["text"] == "http: hi"
    finally:
        httpd.shutdown()


def test_save_and_remove_server(tmp_path: Path) -> None:
    server = MCPServer(
        name="demo",
        command="npx",
        args=["-y", "some-server"],
        env={"TOKEN": "x"},
        enabled=True,
        require_approval=False,
    )

    path = save_server(tmp_path, server, require_approval=False)

    assert path == tmp_path / ".codehive" / "mcp.json"
    data = json.loads(path.read_text(encoding="utf-8"))
    assert data["mcpServers"]["demo"]["command"] == "npx"
    assert data["mcpServers"]["demo"]["enabled"] is True
    assert data["mcpServers"]["demo"]["requireApproval"] is False
    loaded = {item.name: item for item in load_servers(tmp_path)}
    assert loaded["demo"].env == {"TOKEN": "x"}

    remove_server(tmp_path, "demo")
    assert load_servers(tmp_path) == []


def test_save_server_refuses_overwrite(tmp_path: Path) -> None:
    save_server(tmp_path, MCPServer(name="demo", command="npx"))

    with pytest.raises(FileExistsError):
        save_server(tmp_path, MCPServer(name="demo", command="node"))

    save_server(tmp_path, MCPServer(name="demo", command="node"), overwrite=True)
    loaded = {item.name: item for item in load_servers(tmp_path)}
    assert loaded["demo"].command == "node"


def test_update_server_preserves_env_and_updates_flags(tmp_path: Path) -> None:
    save_server(
        tmp_path,
        MCPServer(name="demo", command="npx", env={"TOKEN": "x"}, enabled=True),
        require_approval=True,
    )

    update_server(
        tmp_path,
        "demo",
        command="node",
        enabled=False,
        require_approval=False,
    )

    loaded = {item.name: item for item in load_servers(tmp_path)}
    assert loaded["demo"].command == "node"
    assert loaded["demo"].env == {"TOKEN": "x"}
    assert loaded["demo"].enabled is False
    assert loaded["demo"].require_approval is False


def test_update_server_rejects_unknown_server(tmp_path: Path) -> None:
    with pytest.raises(KeyError):
        update_server(tmp_path, "missing", enabled=True)
