from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from app.mcp.client import call_tool, list_tools
from app.mcp.config import MCPServer, load_servers

SERVER_SOURCE = '''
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
'''


def test_load_servers_requires_explicit_enable(tmp_path: Path) -> None:
    (tmp_path / ".mcp.json").write_text(
        json.dumps(
            {
                "mcpServers": {
                    "echo": {"command": "python", "args": ["server.py"], "enabled": True},
                    "idle": {"command": "python"},
                    "remote": {"url": "https://example.com/mcp"},
                }
            }
        ),
        encoding="utf-8",
    )

    servers = load_servers(tmp_path)

    assert [server.name for server in servers] == ["echo", "idle"]
    assert servers[0].enabled is True
    assert servers[0].args == ["server.py"]
    assert servers[1].enabled is False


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
