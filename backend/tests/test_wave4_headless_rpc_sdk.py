"""Wave 4 #23 无头 CLI (-p/--output json)、JSON-RPC 2.0 进程模式与嵌入式 Python SDK 测试。"""

from __future__ import annotations

import asyncio
import io
import json
from pathlib import Path

import pytest

from app.ai.stream import ModelProvider
from app.ai.types import (
    AgentMessage,
    StreamEnd,
    StreamStart,
    TextBlock,
    TextDelta,
    ToolCallBlock,
    Usage,
)
from app.cli import (
    JSONRPC_METHOD_NOT_FOUND,
    JSONRPC_PARSE_ERROR,
    JsonRpcServer,
    run_print_mode,
)
from app.sdk import CodeHiveSDK, SDKConfig


class _FakeToolAndTextProvider(ModelProvider):
    def __init__(self) -> None:
        self.round = 0

    async def stream(
        self,
        messages,
        *,
        system_prompt: str = "",
        tools=None,
        tool_choice: str | None = "auto",
        temperature: float | None = 0.0,
        max_tokens: int | None = None,
        role: str | None = "chat",
        abort_event=None,
        thinking_level: str | None = None,
    ):
        self.round += 1
        yield StreamStart(model="mock-sdk")
        if self.round == 1:
            call = ToolCallBlock(
                id="call_sdk_read",
                name="read_file",
                arguments={"path": "hello.txt"},
            )
            yield StreamEnd(
                message=AgentMessage(role="assistant", blocks=[call]),
                usage=Usage(input_tokens=10, output_tokens=5),
                stop_reason="tool_use",
                model="mock-sdk",
            )
        else:
            last_text = "完成读取"
            yield TextDelta(delta=last_text)
            yield StreamEnd(
                message=AgentMessage(role="assistant", blocks=[TextBlock(text=last_text)]),
                usage=Usage(input_tokens=12, output_tokens=6),
                stop_reason="stop",
                model="mock-sdk",
            )


@pytest.mark.asyncio
async def test_sdk_run_prompt_and_cli_print_modes(tmp_path: Path) -> None:
    (tmp_path / "hello.txt").write_text("SDK Hello World\n", encoding="utf-8")

    sdk = CodeHiveSDK(
        SDKConfig(
            workspace_path=tmp_path,
            approval_mode="auto",
            enable_extensions=False,
        ),
        model_provider=_FakeToolAndTextProvider(),
    )
    init_info = await sdk.initialize()
    assert init_info["tools_count"] >= 4

    out_text = io.StringIO()
    err_text = io.StringIO()
    exit_code = await run_print_mode(sdk, "读取 hello.txt", output_format="text", stdout=out_text, stderr=err_text)
    assert exit_code == 0
    assert "完成读取" in out_text.getvalue()
    assert err_text.getvalue() == ""

    # 第二次在 JSON NDJSON 模式运行（独立实例）
    sdk_json = CodeHiveSDK(
        SDKConfig(workspace_path=tmp_path, approval_mode="auto", enable_extensions=False),
        model_provider=_FakeToolAndTextProvider(),
    )
    out_json = io.StringIO()
    exit_json = await run_print_mode(sdk_json, "读取 hello.txt", output_format="json", stdout=out_json)
    assert exit_json == 0
    lines = [json.loads(line) for line in out_json.getvalue().splitlines() if line.strip()]
    event_types = [item["type"] for item in lines]
    assert "agent_start" in event_types
    assert "tool_start" in event_types
    assert "tool_end" in event_types
    assert "text_delta" in event_types
    assert event_types[-1] == "done"


class _CapturingWriter:
    def __init__(self) -> None:
        self.lines: list[dict] = []

    def write(self, data: str | bytes) -> None:
        text = data.decode("utf-8") if isinstance(data, (bytes, bytearray)) else str(data)
        for line in text.splitlines():
            if line.strip():
                self.lines.append(json.loads(line))

    def flush(self) -> None:
        pass


@pytest.mark.asyncio
async def test_jsonrpc_server_lifecycle_stream_and_error_codes(tmp_path: Path) -> None:
    (tmp_path / "hello.txt").write_text("JSON-RPC test", encoding="utf-8")
    sdk = CodeHiveSDK(
        SDKConfig(
            workspace_path=tmp_path,
            approval_mode="auto",
            enable_extensions=False,
        ),
        model_provider=_FakeToolAndTextProvider(),
    )
    writer = _CapturingWriter()
    server = JsonRpcServer(sdk, reader=None, writer=writer)

    init_resp = await server.handle_line('{"jsonrpc":"2.0","id":1,"method":"initialize"}')
    assert init_resp is not None
    assert init_resp["result"]["server"] == "codehive"
    assert init_resp["result"]["protocolVersion"] == "2.0"

    tools_resp = await server.handle_line('{"jsonrpc":"2.0","id":2,"method":"tools/list"}')
    assert tools_resp is not None
    tool_names = [t["name"] for t in tools_resp["result"]["tools"]]
    assert "read_file" in tool_names

    writer.lines.clear()
    prompt_resp = await server.handle_line(
        json.dumps({"jsonrpc": "2.0", "id": 3, "method": "prompt", "params": {"prompt": "读取 hello.txt"}})
    )
    assert prompt_resp is not None
    assert prompt_resp["result"]["ok"] is True
    assert prompt_resp["result"]["text"] == "完成读取"

    notifications = [m for m in writer.lines if m.get("method") == "codehive/event"]
    assert any(n["params"]["type"] == "text_delta" for n in notifications)

    bad_json = await server.handle_line("{not valid json")
    assert bad_json is not None and bad_json["error"]["code"] == JSONRPC_PARSE_ERROR

    unknown_resp = await server.handle_line('{"jsonrpc":"2.0","id":4,"method":"unknown/op"}')
    assert unknown_resp is None
    assert writer.lines[-1]["error"]["code"] == JSONRPC_METHOD_NOT_FOUND

    reset_resp = await server.handle_line('{"jsonrpc":"2.0","id":5,"method":"session/reset"}')
    assert reset_resp is not None and reset_resp["result"]["ok"] is True

    # 测试真实 StreamReader.serve() 循环收到 shutdown 后优雅退出
    stream_reader = asyncio.StreamReader()
    stream_reader.feed_data(b'{"jsonrpc":"2.0","id":10,"method":"shutdown"}\n')
    stream_reader.feed_eof()
    srv2 = JsonRpcServer(sdk, reader=stream_reader, writer=writer)
    rc = await srv2.serve()
    assert rc == 0
    assert srv2._shutdown_requested is True
