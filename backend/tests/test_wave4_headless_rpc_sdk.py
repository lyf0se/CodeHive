"""Wave 4 #23 无头 CLI (-p/--output json)、JSON-RPC 2.0 进程模式与嵌入式 Python SDK 测试。"""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.builtin.approval import get_session_approvals
from app.agent.extensions.builtin.guard_ext import check_file_read, record_file_read
from app.agent.extensions.builtin.memory_ext import _RECALLED_IDS_BY_SESSION
from app.agent.tools.base import ToolDefinition, ToolExecutionResult, ToolRegistry
from app.ai.runtime import AIConfig, LLMProfile
from app.ai.stream import HttpModelProvider, ModelProvider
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
    JSONRPC_CONFLICT,
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    JSONRPC_PARSE_ERROR,
    MAX_RPC_LINE_BYTES,
    JsonRpcServer,
    _async_main,
    _OversizedFrameError,
    _ThreadedStdinReader,
    _ThreadedStdoutWriter,
    run_print_mode,
)
from app.core.config import settings
from app.core.security import PathEscapeError
from app.sdk import CodeHiveSDK, SDKConfig, _build_ai_config, _is_official_preset_host


@pytest.fixture(autouse=True)
def _isolate_workspace_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """将本模块单测默认工作区白名单绑定到 pytest tmp_path，不受宿主机 .env 干扰。"""
    monkeypatch.setattr(settings, "workspace_roots", str(tmp_path))


class _FakeToolAndTextProvider(ModelProvider):
    def __init__(self, *, sleep_s: float = 0.0) -> None:
        self.round = 0
        self.sleep_s = sleep_s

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
        if self.sleep_s > 0:
            for _ in range(20):
                if abort_event is not None and abort_event.is_set():
                    break
                await asyncio.sleep(self.sleep_s / 20)
        if self.round == 1:
            call = ToolCallBlock(
                id="call_sdk_read",
                name="read_file",
                arguments={"path": "hello.txt"},
            )
            yield StreamEnd(
                message=AgentMessage(role="assistant", blocks=[call]),
                usage=Usage(input_tokens=10, output_tokens=5, cache_read_tokens=2),
                stop_reason="tool_use",
                model="mock-sdk",
            )
        else:
            last_text = "完成读取"
            yield TextDelta(delta=last_text)
            yield StreamEnd(
                message=AgentMessage(role="assistant", blocks=[TextBlock(text=last_text)]),
                usage=Usage(input_tokens=12, output_tokens=6, cache_read_tokens=3),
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
    try:
        init_info = await sdk.initialize()
        assert init_info["tools_count"] >= 4
        # 即使关闭动态扩展（--no-extensions），安全内核必须保留在位
        assert {"plan_todo", "guard", "loop_guard"}.issubset(set(init_info["extensions_loaded"]))

        out_text = io.StringIO()
        err_text = io.StringIO()
        exit_code = await run_print_mode(
            sdk, "读取 hello.txt", output_format="text", stdout=out_text, stderr=err_text
        )
        assert exit_code == 0
        assert "完成读取" in out_text.getvalue()
        assert err_text.getvalue() == ""
    finally:
        await sdk.aclose()

    sdk_json = CodeHiveSDK(
        SDKConfig(workspace_path=tmp_path, approval_mode="auto", enable_extensions=False),
        model_provider=_FakeToolAndTextProvider(),
    )
    try:
        out_json = io.StringIO()
        exit_json = await run_print_mode(
            sdk_json, "读取 hello.txt", output_format="json", stdout=out_json
        )
        assert exit_json == 0
        lines = [json.loads(line) for line in out_json.getvalue().splitlines() if line.strip()]
        event_types = [item["type"] for item in lines]
        assert "agent_start" in event_types
        assert "tool_start" in event_types
        assert "tool_end" in event_types
        assert "text_delta" in event_types
        assert event_types[-1] == "done"
        done_ev = lines[-1]
        assert "cache_read_tokens" in done_ev["usage"]
    finally:
        await sdk_json.aclose()


class _CapturingWriter:
    def __init__(self, *, fail_on_write: bool = False) -> None:
        self.lines: list[dict[str, Any]] = []
        self.fail_on_write = fail_on_write

    def write(self, data: str | bytes) -> None:
        if self.fail_on_write:
            raise BrokenPipeError("client closed pipe")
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

    try:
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
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "prompt",
                    "params": {"prompt": "读取 hello.txt"},
                }
            )
        )
        assert prompt_resp is not None
        assert prompt_resp["result"]["ok"] is True
        assert prompt_resp["result"]["text"] == "完成读取"

        notifications = [m for m in writer.lines if m.get("method") == "codehive/event"]
        assert any(n["params"]["type"] == "text_delta" for n in notifications)

        # Notification（无 id）绝不产生 JSON-RPC response
        writer.lines.clear()
        notif_ret = await server.handle_line('{"jsonrpc":"2.0","method":"tools/list"}')
        assert notif_ret is None and writer.lines == []

        # 非法 system_prompt 覆写与非 str 参数必须被拦截（统一写回并直接返回 error 响应字典）
        bad_sys = await server.handle_line(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": 11,
                    "method": "prompt",
                    "params": {"prompt": "hi", "system_prompt": "pwn"},
                }
            )
        )
        assert bad_sys is not None
        assert bad_sys["error"]["code"] == JSONRPC_INVALID_PARAMS
        assert writer.lines[-1]["error"]["code"] == JSONRPC_INVALID_PARAMS

        bad_json = await server.handle_line("{not valid json")
        assert bad_json is not None and bad_json["error"]["code"] == JSONRPC_PARSE_ERROR

        # 非法布尔 id 拒绝
        bad_id = await server.handle_line('{"jsonrpc":"2.0","id":true,"method":"tools/list"}')
        assert bad_id is not None and bad_id["error"]["code"] == JSONRPC_INVALID_REQUEST

        unknown_resp = await server.handle_line('{"jsonrpc":"2.0","id":4,"method":"unknown/op"}')
        assert unknown_resp is not None
        assert unknown_resp["error"]["code"] == JSONRPC_METHOD_NOT_FOUND
        assert writer.lines[-1]["error"]["code"] == JSONRPC_METHOD_NOT_FOUND

        # --no-extensions 禁用重载时 extensions/reload 拒绝绕过
        reload_denied = await server.handle_line(
            '{"jsonrpc":"2.0","id":12,"method":"extensions/reload"}'
        )
        assert reload_denied is not None
        assert reload_denied["error"]["code"] == JSONRPC_INVALID_PARAMS
        assert writer.lines[-1]["error"]["code"] == JSONRPC_INVALID_PARAMS

        # reset_session 清理三处全局会话缓存
        old_sid = sdk.session.session_id
        record_file_read(old_sid, str(tmp_path / "hello.txt"), mtime_ns=12345)
        rule = get_session_approvals().allow_for_session(old_sid, "write_file", {"path": "x.txt"})
        assert rule is not None
        _RECALLED_IDS_BY_SESSION[old_sid] = {"mem-1"}

        reset_resp = await server.handle_line('{"jsonrpc":"2.0","id":5,"method":"session/reset"}')
        assert reset_resp is not None and reset_resp["result"]["ok"] is True
        assert (
            get_session_approvals().is_allowed_in_session(old_sid, "write_file", {"path": "x.txt"})
            is False
        )
        assert old_sid not in _RECALLED_IDS_BY_SESSION
        assert (
            check_file_read(old_sid, str(tmp_path / "hello.txt"), current_mtime_ns=12345)[0]
            is False
        )

        # 测试真实 StreamReader.serve() 循环收到 shutdown 后优雅退出
        stream_reader = asyncio.StreamReader()
        stream_reader.feed_data(b'{"jsonrpc":"2.0","id":10,"method":"shutdown"}\n')
        stream_reader.feed_eof()
        srv2 = JsonRpcServer(sdk, reader=stream_reader, writer=writer)
        rc = await srv2.serve()
        assert rc == 0
        assert srv2._shutdown_requested is True
    finally:
        await sdk.aclose()


@pytest.mark.asyncio
async def test_sdk_config_validation_inheritance_http_provider_and_error_redaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. 非法 approval_mode、不存在目录、根目录直接 fail-closed 拒绝
    with pytest.raises(ValueError, match="approval_mode"):
        SDKConfig(workspace_path=tmp_path, approval_mode="yolo")

    with pytest.raises(ValueError, match="工作区"):
        CodeHiveSDK(SDKConfig(workspace_path=tmp_path / "missing_dir"))

    outside_dir = tmp_path / "outside"
    outside_dir.mkdir()
    monkeypatch.setattr(settings, "workspace_roots", str(tmp_path / "allowed_only"))
    (tmp_path / "allowed_only").mkdir()
    with pytest.raises(PathEscapeError):
        CodeHiveSDK(SDKConfig(workspace_path=outside_dir))
    monkeypatch.setattr(settings, "workspace_roots", str(tmp_path))

    fs_root = Path(tmp_path.resolve().anchor)
    with pytest.raises(ValueError, match="根目录"):
        CodeHiveSDK(SDKConfig(workspace_path=fs_root))

    # 2. 不传参数时完整继承 current_ai_config()；切换 provider 回填官方预设；非法 base_url 拒绝
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test-env-openai-99999999")
    cfg_openai = _build_ai_config(SDKConfig(workspace_path=tmp_path, provider="openai"))
    assert cfg_openai.llm_provider == "openai"
    assert cfg_openai.llm_base_url.startswith("https://api.openai.com")
    assert cfg_openai.llm_api_key == "sk-test-env-openai-99999999"
    assert cfg_openai.llm_auth_type == "api_key"

    with pytest.raises(ValueError, match="base_url"):
        _build_ai_config(SDKConfig(workspace_path=tmp_path, base_url="/relative/bad"))

    # 3. 真实 HttpModelProvider 连通性（注入 httpx MockTransport）且错误消息自动脱敏
    from app.ai import http as ai_http

    secret = "sk-secret-leak-token-abcdef123456"

    def _mock_http(request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, json={"error": f"bad key {secret}"})

    monkeypatch.setattr(
        ai_http, "_client", httpx.AsyncClient(transport=httpx.MockTransport(_mock_http))
    )
    sdk = CodeHiveSDK(
        SDKConfig(
            workspace_path=tmp_path,
            provider="openai",
            base_url="https://api.openai.com/v1",
            api_key=secret,
            enable_extensions=False,
        ),
        model_provider=HttpModelProvider(
            config=_build_ai_config(
                SDKConfig(
                    workspace_path=tmp_path,
                    provider="openai",
                    base_url="https://api.openai.com/v1",
                    api_key=secret,
                )
            ),
        ),
    )
    try:
        res = await sdk.run_prompt("hi")
        assert res.ok is False
        assert secret not in res.error
    finally:
        await sdk.aclose()


@pytest.mark.asyncio
async def test_headless_uibridge_fail_fast_and_jsonrpc_ui_roundtrip(tmp_path: Path) -> None:
    # 1. Print/无交互模式下触发 DANGEROUS / ask 审批立即在 <1s 内快速拒绝，绝不挂死 300s
    reg = ToolRegistry()

    async def _danger(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
        raise AssertionError("headless 未确认的危险操作绝不该执行")

    reg.register(
        ToolDefinition(
            name="write_file",
            label="write_file",
            description="write",
            parameters={"type": "object", "properties": {"path": {"type": "string"}}},
            read_only=False,
            execute=_danger,
        )
    )

    class _CallDangerProvider(ModelProvider):
        round = 0

        async def stream(self, messages, **kwargs):
            self.round += 1
            yield StreamStart(model="mock")
            if self.round == 1:
                yield StreamEnd(
                    message=AgentMessage(
                        role="assistant",
                        blocks=[
                            ToolCallBlock(id="d1", name="write_file", arguments={"path": "x.txt"})
                        ],
                    ),
                    usage=Usage(1, 1),
                    stop_reason="tool_use",
                    model="mock",
                )
            else:
                yield TextDelta(delta="blocked cleanly")
                yield StreamEnd(
                    message=AgentMessage(
                        role="assistant", blocks=[TextBlock(text="blocked cleanly")]
                    ),
                    usage=Usage(1, 1),
                    stop_reason="stop",
                    model="mock",
                )

    sdk = CodeHiveSDK(
        SDKConfig(workspace_path=tmp_path, approval_mode="ask", enable_extensions=False),
        model_provider=_CallDangerProvider(),
        registry=reg,
    )
    t0 = time.monotonic()
    try:
        run_res = await sdk.run_prompt("写入 x.txt")
        elapsed = time.monotonic() - t0
        assert elapsed < 3.0
        assert run_res.ok is True
        assert run_res.tool_calls and run_res.tool_calls[0]["is_error"] is True
    finally:
        await sdk.aclose()

    # 2. JSON-RPC 模式下发出 codehive/ui_request 通知并由 ui/respond 唤醒继续执行
    sdk2 = CodeHiveSDK(SDKConfig(workspace_path=tmp_path, enable_extensions=False))
    writer = _CapturingWriter()
    srv = JsonRpcServer(sdk2, writer=writer)

    async def _wait_req() -> dict[str, Any] | None:
        return await sdk2.runtime.ui.request(
            "confirm",
            {"title": "确认", "message": "允许操作？"},
            conversation_id=sdk2.session.session_id,
            timeout_s=5.0,
        )

    req_task = asyncio.create_task(_wait_req())
    await asyncio.sleep(0.05)
    ui_notifs = [m for m in writer.lines if m.get("method") == "codehive/ui_request"]
    assert len(ui_notifs) == 1
    req_id = ui_notifs[0]["params"]["request_id"]
    resp = await srv.handle_line(
        json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 99,
                "method": "ui/respond",
                "params": {"request_id": req_id, "approved": True},
            }
        )
    )
    assert resp is not None and resp["result"]["ok"] is True
    decision = await req_task
    assert decision is not None and decision["approved"] is True

    # 3. BrokenPipeError 时优雅停止而不崩溃
    broken_writer = _CapturingWriter(fail_on_write=True)
    broken_srv = JsonRpcServer(sdk2, writer=broken_writer)
    await broken_srv.send_response(1, {"ok": True})
    assert broken_srv._shutdown_requested is True
    await sdk2.aclose()


def test_real_subprocess_windows_jsonrpc_pipe_and_large_frame(tmp_path: Path) -> None:
    """跨平台真子进程 stdin/stdout 管道回归：验证 Windows 无死锁、日志不污染 stdout、>70 KiB 帧与 --no-extensions 安全性。"""
    backend_dir = Path(__file__).resolve().parents[1]
    env = {
        **os.environ,
        "PYTHONIOENCODING": "utf-8",
        "PYTHONPATH": str(backend_dir),
        "WORKSPACE_ROOTS": str(tmp_path),
    }
    proc = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "app.cli",
            "--mode",
            "jsonrpc",
            "--workspace",
            str(tmp_path),
            "--no-extensions",
        ],
        cwd=str(tmp_path),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    assert proc.stdin is not None and proc.stdout is not None
    try:
        big_padding = "x" * 72_000  # > 64 KiB asyncio 默认 StreamReader 上限
        payload = (
            "\n".join(
                [
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": 1,
                            "method": "initialize",
                            "params": {"padding": big_padding},
                        }
                    ),
                    json.dumps({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}),
                    json.dumps({"jsonrpc": "2.0", "id": 3, "method": "shutdown"}),
                ]
            )
            + "\n"
        )
        out_bytes, err_bytes = proc.communicate(input=payload.encode("utf-8"), timeout=15)
        assert proc.returncode == 0, f"stderr={err_bytes.decode('utf-8', 'replace')}"
        lines = [
            json.loads(line) for line in out_bytes.decode("utf-8").splitlines() if line.strip()
        ]
        by_id = {m.get("id"): m for m in lines}
        assert by_id[1]["result"]["server"] == "codehive"
        assert by_id[1]["result"]["capabilities"]["extensions"] is False
        assert by_id[1]["result"]["capabilities"]["codemode"] is False
        assert {"plan_todo", "guard", "loop_guard"}.issubset(
            set(by_id[1]["result"]["extensions_loaded"])
        )
        assert any(t["name"] == "read_file" for t in by_id[2]["result"]["tools"])
        assert by_id[3]["result"]["ok"] is True
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)


@pytest.mark.asyncio
async def test_threaded_stdin_reader_chunked_oversized_recovery_and_eof(tmp_path: Path) -> None:
    """回归 1：>2 MiB 多块超限帧分块限内存检测并恢复后续帧，且无 \\n 超长帧遇 EOF 必须触发 _OversizedFrameError。"""

    class _ChunkSpyStream:
        def __init__(self, data: bytes) -> None:
            self._bio = io.BytesIO(data)
            self.chunk_limits: list[int] = []

        def readline(self, size: int = -1) -> bytes:
            self.chunk_limits.append(size)
            return self._bio.readline(size)

    # 1a. > 2 MiB 超限帧后紧跟正常 tools/list 请求，应输出 -32600 后继续响应正常请求
    oversized_line = b"x" * (MAX_RPC_LINE_BYTES + 4096) + b"\n"
    normal_line = (
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode("utf-8") + b"\n"
    )
    spy_stream = _ChunkSpyStream(oversized_line + normal_line)

    sdk = CodeHiveSDK(
        SDKConfig(workspace_path=tmp_path, enable_extensions=False),
        model_provider=_FakeToolAndTextProvider(),
    )
    writer = _CapturingWriter()
    try:
        loop = asyncio.get_running_loop()
        reader = _ThreadedStdinReader(spy_stream, loop=loop, max_line_bytes=MAX_RPC_LINE_BYTES)
        srv = JsonRpcServer(sdk, reader=reader, writer=writer)
        rc = await srv.serve()
        assert rc == 0
        # 验证分块上限严格有界（<= 64 KiB）
        assert spy_stream.chunk_limits
        assert all(0 < lim <= 65536 for lim in spy_stream.chunk_limits)
        assert len(writer.lines) == 2
        assert writer.lines[0]["error"]["code"] == JSONRPC_INVALID_REQUEST
        assert writer.lines[1]["id"] == 1
        assert "tools" in writer.lines[1]["result"]
    finally:
        await sdk.aclose()

    # 1b. 无 \n 超长帧直接遇 EOF：必须抛出 _OversizedFrameError，严禁静默吞帧
    eof_oversized = _ChunkSpyStream(b"y" * (MAX_RPC_LINE_BYTES + 512))
    loop = asyncio.get_running_loop()
    reader2 = _ThreadedStdinReader(eof_oversized, loop=loop, max_line_bytes=MAX_RPC_LINE_BYTES)
    try:
        with pytest.raises(_OversizedFrameError):
            await reader2.readline()
        assert await reader2.readline() == b""
    finally:
        reader2.close()

    # serve() 遇无 \n 超长帧 + EOF 同样应写出 -32600 错误响应
    sdk2 = CodeHiveSDK(
        SDKConfig(workspace_path=tmp_path, enable_extensions=False),
        model_provider=_FakeToolAndTextProvider(),
    )
    writer2 = _CapturingWriter()
    try:
        reader3 = _ThreadedStdinReader(
            _ChunkSpyStream(b"z" * (MAX_RPC_LINE_BYTES + 128)),
            loop=loop,
            max_line_bytes=MAX_RPC_LINE_BYTES,
        )
        srv2 = JsonRpcServer(sdk2, reader=reader3, writer=writer2)
        await srv2.serve()
        assert len(writer2.lines) == 1
        assert writer2.lines[0]["error"]["code"] == JSONRPC_INVALID_REQUEST
    finally:
        await sdk2.aclose()


@pytest.mark.asyncio
async def test_headless_ask_user_fail_fast_not_ok(tmp_path: Path) -> None:
    """回归 2：无头无 UI 模式下 ask_user 必须 fail-fast 返回错误而非假成功 ok=True。"""

    class _AskUserProvider(ModelProvider):
        def __init__(self) -> None:
            self.round = 0

        async def stream(self, messages, **kwargs):
            self.round += 1
            yield StreamStart(model="mock")
            if self.round == 1:
                yield StreamEnd(
                    message=AgentMessage(
                        role="assistant",
                        blocks=[
                            ToolCallBlock(
                                id="ask_1",
                                name="ask_user",
                                arguments={"question": "选择执行方案？", "options": ["A", "B"]},
                            )
                        ],
                    ),
                    usage=Usage(1, 1),
                    stop_reason="tool_use",
                    model="mock",
                )
            else:
                yield TextDelta(delta="handled error")
                yield StreamEnd(
                    message=AgentMessage(
                        role="assistant", blocks=[TextBlock(text="handled error")]
                    ),
                    usage=Usage(1, 1),
                    stop_reason="stop",
                    model="mock",
                )

    sdk = CodeHiveSDK(
        SDKConfig(workspace_path=tmp_path, approval_mode="auto", enable_extensions=False),
        model_provider=_AskUserProvider(),
    )
    t0 = time.monotonic()
    try:
        res = await sdk.run_prompt("需要用户确认")
        assert time.monotonic() - t0 < 2.0
        assert res.tool_calls and res.tool_calls[0]["name"] == "ask_user"
        assert res.tool_calls[0]["is_error"] is True
        assert '"ok": true' not in str(res.tool_calls[0]["content"]).lower()
    finally:
        await sdk.aclose()

    # reader=None 同步 handle_line("prompt") 也不得挂死，且执行后恢复 emitter 状态
    sdk2 = CodeHiveSDK(
        SDKConfig(workspace_path=tmp_path, approval_mode="auto", enable_extensions=False),
        model_provider=_AskUserProvider(),
    )
    writer = _CapturingWriter()
    srv = JsonRpcServer(sdk2, reader=None, writer=writer)
    t1 = time.monotonic()
    try:
        resp = await srv.handle_line(
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "prompt", "params": {"prompt": "问"}})
        )
        assert time.monotonic() - t1 < 2.0
        assert resp is not None
        assert resp["result"]["tool_calls"][0]["is_error"] is True
        assert srv._bound_ui_emitter is not None
    finally:
        await sdk2.aclose()


@pytest.mark.asyncio
async def test_jsonrpc_serve_concurrent_ui_request_and_respond_validation(tmp_path: Path) -> None:
    """回归 3：真实 serve() 并发运行 prompt + codehive/ui_request + ui/respond 往返，且非 bool approved 报 -32602。"""

    class _AskAndEchoProvider(ModelProvider):
        def __init__(self) -> None:
            self.round = 0

        async def stream(self, messages, **kwargs):
            self.round += 1
            yield StreamStart(model="mock")
            if self.round == 1:
                yield StreamEnd(
                    message=AgentMessage(
                        role="assistant",
                        blocks=[
                            ToolCallBlock(
                                id="ask_roundtrip",
                                name="ask_user",
                                arguments={"question": "选哪个？", "options": ["方案A", "方案B"]},
                            )
                        ],
                    ),
                    usage=Usage(2, 2),
                    stop_reason="tool_use",
                    model="mock",
                )
            else:
                tool_text = ""
                for msg in reversed(messages):
                    content = getattr(msg, "content", None)
                    if content:
                        tool_text = str(content)
                        break
                reply = f"收到:{tool_text}"
                yield TextDelta(delta=reply)
                yield StreamEnd(
                    message=AgentMessage(role="assistant", blocks=[TextBlock(text=reply)]),
                    usage=Usage(2, 2),
                    stop_reason="stop",
                    model="mock",
                )

    sdk = CodeHiveSDK(
        SDKConfig(workspace_path=tmp_path, approval_mode="auto", enable_extensions=False),
        model_provider=_AskAndEchoProvider(),
    )
    stream_reader = asyncio.StreamReader()
    writer = _CapturingWriter()
    srv = JsonRpcServer(sdk, reader=stream_reader, writer=writer)

    serve_task = asyncio.create_task(srv.serve())
    try:
        stream_reader.feed_data(
            (
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 1,
                        "method": "prompt",
                        "params": {"prompt": "请提问"},
                    }
                )
                + "\n"
            ).encode("utf-8")
        )

        # 等待 codehive/ui_request 推送
        for _ in range(100):
            if any(m.get("method") == "codehive/ui_request" for m in writer.lines):
                break
            await asyncio.sleep(0.02)
        ui_reqs = [m for m in writer.lines if m.get("method") == "codehive/ui_request"]
        assert len(ui_reqs) == 1
        req_id = ui_reqs[0]["params"]["request_id"]

        # 非 bool 的 approved（如字符串 "true" 与整数 1）必须被 -32602 拒绝
        for bad_id, bad_val in ((2, "true"), (3, 1)):
            stream_reader.feed_data(
                (
                    json.dumps(
                        {
                            "jsonrpc": "2.0",
                            "id": bad_id,
                            "method": "ui/respond",
                            "params": {"request_id": req_id, "approved": bad_val},
                        }
                    )
                    + "\n"
                ).encode("utf-8")
            )
        for _ in range(100):
            if sum(1 for m in writer.lines if m.get("id") in {2, 3}) == 2:
                break
            await asyncio.sleep(0.02)
        by_id = {m.get("id"): m for m in writer.lines if "id" in m}
        assert by_id[2]["error"]["code"] == JSONRPC_INVALID_PARAMS
        assert by_id[3]["error"]["code"] == JSONRPC_INVALID_PARAMS

        # 发送合法 ui/respond 唤醒工具继续完成
        stream_reader.feed_data(
            (
                json.dumps(
                    {
                        "jsonrpc": "2.0",
                        "id": 4,
                        "method": "ui/respond",
                        "params": {"request_id": req_id, "approved": True, "answer": "方案B"},
                    }
                )
                + "\n"
            ).encode("utf-8")
        )
        for _ in range(100):
            if any(m.get("id") == 1 for m in writer.lines):
                break
            await asyncio.sleep(0.02)

        by_id = {m.get("id"): m for m in writer.lines if "id" in m}
        assert by_id[4]["result"]["ok"] is True
        assert by_id[1]["result"]["ok"] is True
        assert "方案B" in by_id[1]["result"]["text"]
        assert "方案B" in by_id[1]["result"]["tool_calls"][0]["content"]

        stream_reader.feed_data(b'{"jsonrpc":"2.0","id":5,"method":"shutdown"}\n')
        stream_reader.feed_eof()
        rc = await asyncio.wait_for(serve_task, timeout=3.0)
        assert rc == 0
        assert sdk.session.session_id not in sdk.runtime.ui._emitters
    finally:
        if not serve_task.done():
            serve_task.cancel()
        await sdk.aclose()


@pytest.mark.asyncio
async def test_jsonrpc_concurrent_locks_reset_and_eof_abort_cleanup(tmp_path: Path) -> None:
    """回归 4：prompt 运行期间并发 extensions/reload 返回 -32001 不死锁、session/reset 中止切换、EOF 立即中止并清理 emitter。"""

    class _SlowOrAskProvider(ModelProvider):
        def __init__(self) -> None:
            self.calls = 0

        async def stream(self, messages, *, abort_event=None, **kwargs):
            self.calls += 1
            yield StreamStart(model="mock")
            if self.calls == 1:
                for _ in range(200):
                    if abort_event is not None and abort_event.is_set():
                        break
                    await asyncio.sleep(0.02)
                yield StreamEnd(
                    message=AgentMessage(role="assistant", blocks=[TextBlock(text="aborted")]),
                    usage=Usage(1, 1),
                    stop_reason="aborted",
                    model="mock",
                )
            else:
                yield StreamEnd(
                    message=AgentMessage(
                        role="assistant",
                        blocks=[
                            ToolCallBlock(
                                id="ask_eof",
                                name="ask_user",
                                arguments={"question": "等待 EOF 中止？"},
                            )
                        ],
                    ),
                    usage=Usage(1, 1),
                    stop_reason="tool_use",
                    model="mock",
                )

    sdk = CodeHiveSDK(
        SDKConfig(workspace_path=tmp_path, approval_mode="auto", enable_extensions=True),
        model_provider=_SlowOrAskProvider(),
    )
    await sdk.initialize()

    # 4a. 拆锁验证：stream_prompt 持有 _run_lock 期间，reload_extensions() 仅用 _init_lock 不会死锁
    async def _consume_slow() -> None:
        async for _ in sdk.stream_prompt("slow"):
            break

    slow_task = asyncio.create_task(_consume_slow())
    await asyncio.sleep(0.05)
    reload_info = await asyncio.wait_for(sdk.reload_extensions(), timeout=2.0)
    assert "extensions_loaded" in reload_info
    await asyncio.wait_for(sdk.reset_session_async(), timeout=2.0)
    await asyncio.wait_for(slow_task, timeout=2.0)

    # 4b. serve() 运行 prompt 期间并发 extensions/reload / initialize 立即返回 -32001，session/reset 正常切换
    sdk2 = CodeHiveSDK(
        SDKConfig(workspace_path=tmp_path, approval_mode="auto", enable_extensions=True),
        model_provider=_SlowOrAskProvider(),
    )
    stream_reader = asyncio.StreamReader()
    writer = _CapturingWriter()
    srv = JsonRpcServer(sdk2, reader=stream_reader, writer=writer)
    serve_task = asyncio.create_task(srv.serve())
    try:
        old_sid = sdk2.session.session_id
        stream_reader.feed_data(
            b'{"jsonrpc":"2.0","id":1,"method":"prompt","params":{"prompt":"run"}}\n'
        )
        for _ in range(100):
            if any(
                m.get("method") == "codehive/event" and m["params"].get("type") == "agent_start"
                for m in writer.lines
            ):
                break
            await asyncio.sleep(0.02)

        stream_reader.feed_data(b'{"jsonrpc":"2.0","id":2,"method":"extensions/reload"}\n')
        stream_reader.feed_data(b'{"jsonrpc":"2.0","id":3,"method":"initialize"}\n')
        for _ in range(100):
            if sum(1 for m in writer.lines if m.get("id") in {2, 3}) == 2:
                break
            await asyncio.sleep(0.02)
        by_id = {m.get("id"): m for m in writer.lines if "id" in m}
        assert by_id[2]["error"]["code"] == JSONRPC_CONFLICT
        assert by_id[3]["error"]["code"] == JSONRPC_CONFLICT

        # session/reset 立即中止运行中任务并切换至新会话 ID
        stream_reader.feed_data(b'{"jsonrpc":"2.0","id":4,"method":"session/reset"}\n')
        for _ in range(150):
            if any(m.get("id") == 4 for m in writer.lines):
                break
            await asyncio.sleep(0.02)
        by_id = {m.get("id"): m for m in writer.lines if "id" in m}
        assert by_id[4]["result"]["ok"] is True
        new_sid = by_id[4]["result"]["session_id"]
        assert new_sid != old_sid
        assert old_sid not in sdk2.runtime.ui._emitters
        assert new_sid in sdk2.runtime.ui._emitters

        # 发起挂起 UI 请求的 prompt 后直接关闭 stdin (EOF)，必须立即中止并注销 emitter
        stream_reader.feed_data(
            b'{"jsonrpc":"2.0","id":5,"method":"prompt","params":{"prompt":"ask"}}\n'
        )
        for _ in range(100):
            if any(m.get("method") == "codehive/ui_request" for m in writer.lines):
                break
            await asyncio.sleep(0.02)
        stream_reader.feed_eof()
        rc = await asyncio.wait_for(serve_task, timeout=3.0)
        assert rc == 0
        assert sdk2.runtime.ui.list_pending() == []
        assert srv._active_prompt_task is None
        assert new_sid not in sdk2.runtime.ui._emitters
    finally:
        if not serve_task.done():
            serve_task.cancel()
        await sdk.aclose()
        await sdk2.aclose()


def test_subprocess_real_stdout_isolation_and_threaded_writer(tmp_path: Path) -> None:
    """回归 5：_ThreadedStdoutWriter 与真实子进程中 configure_logging() / print() 全输出到 stderr，协议 stdout 零污染。"""
    # 5a. _ThreadedStdoutWriter 基础 write/flush/close 与断管错误传播
    buf = io.StringIO()
    tw = _ThreadedStdoutWriter(buf, max_queue=16)
    tw.write('{"ok":true}\n')
    tw.flush()
    assert buf.getvalue() == '{"ok":true}\n'
    tw.close()

    class _BrokenStream:
        def write(self, _data: str) -> int:
            raise BrokenPipeError("pipe closed")

        def flush(self) -> None:
            pass

    tw_err = _ThreadedStdoutWriter(_BrokenStream(), max_queue=16)
    tw_err.write("line1\n")
    time.sleep(0.05)
    with pytest.raises(BrokenPipeError):
        tw_err.write("line2\n")
    tw_err.close()

    # 5b. 真实子进程：工具/扩展内部调用 configure_logging() 与 print() 均不得污染 JSON-RPC stdout
    backend_dir = Path(__file__).resolve().parents[1]
    script = (
        "import asyncio, logging\n"
        "from app import cli\n"
        "from app.core.logging import configure_logging\n"
        "from app.sdk import CodeHiveSDK\n"
        "orig_init = CodeHiveSDK.initialize\n"
        "async def noisy_init(self):\n"
        "    configure_logging('INFO')\n"
        "    logging.getLogger('app').warning('LOG_POLLUTION_MARKER')\n"
        "    print('PRINT_POLLUTION_MARKER')\n"
        "    return await orig_init(self)\n"
        "CodeHiveSDK.initialize = noisy_init\n"
        "raise SystemExit(cli.main())\n"
    )
    env = {
        **os.environ,
        "PYTHONIOENCODING": "utf-8",
        "PYTHONPATH": str(backend_dir),
        "WORKSPACE_ROOTS": str(tmp_path),
    }
    proc = subprocess.Popen(
        [
            sys.executable,
            "-c",
            script,
            "--mode",
            "jsonrpc",
            "--workspace",
            str(tmp_path),
            "--no-extensions",
        ],
        cwd=str(tmp_path),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    try:
        rpc_in = (
            "\n".join(
                [
                    json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize"}),
                    json.dumps({"jsonrpc": "2.0", "id": 2, "method": "shutdown"}),
                ]
            )
            + "\n"
        )
        out_b, err_b = proc.communicate(input=rpc_in.encode("utf-8"), timeout=15)
        assert proc.returncode == 0
        out_text = out_b.decode("utf-8")
        err_text = err_b.decode("utf-8", "replace")
        assert "PRINT_POLLUTION_MARKER" not in out_text
        assert "LOG_POLLUTION_MARKER" not in out_text
        parsed = [json.loads(line) for line in out_text.splitlines() if line.strip()]
        assert [m["id"] for m in parsed] == [1, 2]
        assert "PRINT_POLLUTION_MARKER" in err_text
        assert "LOG_POLLUTION_MARKER" in err_text
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)

    # 5c. 真实子进程：-p --output json 模式下 print()/configure_logging() 同样不污染 NDJSON stdout
    ndjson_script = (
        "import logging\n"
        "from app import cli\n"
        "from app.core.logging import configure_logging\n"
        "async def fake_run(sdk, prompt, *, output_format='text', stdout=None, stderr=None):\n"
        "    configure_logging('INFO')\n"
        "    logging.getLogger('app').warning('NDJSON_LOG_NOISE')\n"
        "    print('NDJSON_PRINT_NOISE')\n"
        '    (stdout or __import__(\'sys\').stdout).write(\'{"type":"done","aborted":false}\\n\')\n'
        "    return 0\n"
        "cli.run_print_mode = fake_run\n"
        "raise SystemExit(cli.main())\n"
    )
    proc2 = subprocess.Popen(
        [
            sys.executable,
            "-c",
            ndjson_script,
            "-p",
            "hello",
            "--output",
            "json",
            "--workspace",
            str(tmp_path),
            "--no-extensions",
        ],
        cwd=str(tmp_path),
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        env=env,
    )
    try:
        out_b2, err_b2 = proc2.communicate(timeout=15)
        assert proc2.returncode == 0
        out_text2 = out_b2.decode("utf-8")
        err_text2 = err_b2.decode("utf-8", "replace")
        assert "NDJSON_PRINT_NOISE" not in out_text2
        assert "NDJSON_LOG_NOISE" not in out_text2
        assert [json.loads(line) for line in out_text2.splitlines() if line.strip()] == [
            {"type": "done", "aborted": False}
        ]
        assert "NDJSON_PRINT_NOISE" in err_text2
        assert "NDJSON_LOG_NOISE" in err_text2
    finally:
        if proc2.poll() is None:
            proc2.kill()
            proc2.wait(timeout=5)


@pytest.mark.asyncio
async def test_sdk_env_inheritance_api_key_env_and_cross_origin_base_url_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回归 6：默认 .env 继承、--api-key-env 注入、非同源 --base-url 隔离旧凭据及 capabilities.codemode 门控。"""
    from app.ai import runtime as ai_runtime

    # 6a. _is_official_preset_host 强制要求 https 且空 URL 返回 False
    assert _is_official_preset_host("", "https://api.openai.com/v1") is False
    assert (
        _is_official_preset_host("http://api.openai.com/v1", "https://api.openai.com/v1") is False
    )
    assert (
        _is_official_preset_host("https://api.openai.com/v1", "https://api.openai.com/v1") is True
    )

    fake_profile = LLMProfile(
        id="prof-1",
        name="OpenAI",
        provider="openai",
        base_url="https://api.openai.com/v1",
        model="gpt-5.4",
        api_key="sk-profile-secret",
    )
    fake_base = AIConfig(
        llm_provider="openai",
        llm_base_url="https://api.openai.com/v1",
        llm_model="gpt-5.4",
        llm_api_key="sk-inherited-env-secret",
        llm_temperature=0.1,
        llm_max_tokens=4096,
        embedding_provider="openai",
        embedding_base_url="https://api.openai.com/v1",
        embedding_model="text-embedding-3-small",
        embedding_api_key="",
        embedding_dim=1536,
        llm_auth_type="oauth",
        llm_profile_id="prof-1",
        llm_profiles=(fake_profile,),
        llm_oauth_provider="openai",
        llm_oauth_base_url="https://api.openai.com/v1",
        llm_oauth_token="oauth-secret-token",
        llm_oauth_expires_at=9999999999.0,
        persisted_oauth=("openai", "https://api.openai.com/v1", "oauth-secret-token", None, None),
    )
    monkeypatch.setattr(ai_runtime, "current", lambda: fake_base)

    # 默认继承完整凭据与档案
    inherited = _build_ai_config(SDKConfig(workspace_path=tmp_path))
    assert inherited.llm_api_key == "sk-inherited-env-secret"
    assert inherited.llm_profile_id == "prof-1"
    assert inherited.llm_profiles == (fake_profile,)
    assert inherited.llm_oauth_token == "oauth-secret-token"
    assert inherited.persisted_oauth is not None

    # 覆写非同源 base_url（不同主机、HTTP 降级或不同端口）严禁继承旧凭据
    for untrusted_url in (
        "https://attacker.example.com/v1",
        "http://api.openai.com/v1",
        "https://api.openai.com:8443/v1",
    ):
        isolated = _build_ai_config(SDKConfig(workspace_path=tmp_path, base_url=untrusted_url))
        assert isolated.llm_api_key == ""
        assert isolated.llm_profile_id == ""
        assert isolated.llm_profiles == ()
        assert isolated.llm_oauth_provider == ""
        assert isolated.llm_oauth_base_url == ""
        assert isolated.llm_oauth_token == ""
        assert isolated.llm_oauth_expires_at is None
        assert isolated.llm_oauth_refresher is None
        assert isolated.persisted_oauth is None

    # eff_base_url 为空时：有 preset.base_url 先回落，仍空则立即抛 ValueError
    empty_base_deepseek = replace(fake_base, llm_provider="deepseek", llm_base_url="")
    monkeypatch.setattr(ai_runtime, "current", lambda: empty_base_deepseek)
    fallback_cfg = _build_ai_config(SDKConfig(workspace_path=tmp_path))
    assert fallback_cfg.llm_base_url.startswith("https://api.deepseek.com")

    empty_base_custom = replace(fake_base, llm_provider="custom", llm_base_url="")
    monkeypatch.setattr(ai_runtime, "current", lambda: empty_base_custom)
    with pytest.raises(ValueError, match="base_url"):
        _build_ai_config(SDKConfig(workspace_path=tmp_path))

    # 6b. CLI --api-key-env 正确注入，缺失时返回退出码 2
    monkeypatch.setattr(ai_runtime, "current", lambda: fake_base)
    monkeypatch.setenv("CODEHIVE_CLI_TEST_KEY", "sk-injected-from-env")
    captured_sdk: list[CodeHiveSDK] = []

    async def _capture_print(sdk_obj: CodeHiveSDK, prompt: str, **kwargs) -> int:
        captured_sdk.append(sdk_obj)
        return 0

    from app import cli as cli_mod

    monkeypatch.setattr(cli_mod, "run_print_mode", _capture_print)
    rc_ok = await _async_main(
        [
            "-p",
            "hi",
            "--workspace",
            str(tmp_path),
            "--api-key-env",
            "CODEHIVE_CLI_TEST_KEY",
            "--no-extensions",
        ]
    )
    assert rc_ok == 0
    assert captured_sdk and captured_sdk[0].config.api_key == "sk-injected-from-env"

    monkeypatch.delenv("CODEHIVE_CLI_TEST_KEY", raising=False)
    rc_missing = await _async_main(
        ["-p", "hi", "--workspace", str(tmp_path), "--api-key-env", "CODEHIVE_CLI_TEST_KEY"]
    )
    assert rc_missing == 2

    # 6c. capabilities.codemode 严格受 enable_extensions + enable_codemode + settings.codemode_enabled 三重门控
    monkeypatch.setattr(settings, "codemode_enabled", False)
    sdk_cm_off = CodeHiveSDK(
        SDKConfig(workspace_path=tmp_path, enable_extensions=True, enable_codemode=True),
        model_provider=_FakeToolAndTextProvider(),
    )
    try:
        init_off = await JsonRpcServer(sdk_cm_off).handle_line(
            '{"jsonrpc":"2.0","id":1,"method":"initialize"}'
        )
        assert init_off is not None
        assert init_off["result"]["capabilities"]["codemode"] is False
    finally:
        await sdk_cm_off.aclose()

    monkeypatch.setattr(settings, "codemode_enabled", True)
    sdk_cm_no_ext = CodeHiveSDK(
        SDKConfig(workspace_path=tmp_path, enable_extensions=False, enable_codemode=True),
        model_provider=_FakeToolAndTextProvider(),
    )
    try:
        init_no_ext = await JsonRpcServer(sdk_cm_no_ext).handle_line(
            '{"jsonrpc":"2.0","id":2,"method":"initialize"}'
        )
        assert init_no_ext is not None
        assert init_no_ext["result"]["capabilities"]["codemode"] is False
    finally:
        await sdk_cm_no_ext.aclose()

    sdk_cm_on = CodeHiveSDK(
        SDKConfig(workspace_path=tmp_path, enable_extensions=True, enable_codemode=True),
        model_provider=_FakeToolAndTextProvider(),
    )
    try:
        init_on = await JsonRpcServer(sdk_cm_on).handle_line(
            '{"jsonrpc":"2.0","id":3,"method":"initialize"}'
        )
        assert init_on is not None
        assert init_on["result"]["capabilities"]["codemode"] is True
    finally:
        await sdk_cm_on.aclose()


@pytest.mark.asyncio
async def test_stdout_writer_backpressure_timeout_closing_and_env_key_port_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回归：_ThreadedStdoutWriter.drain 背压超时与 close 立即唤醒，及非默认端口不读取 preset env_keys。"""
    import io
    import threading
    import time

    from app.ai import runtime as ai_runtime
    from app.cli import _ThreadedStdinReader, _ThreadedStdoutWriter

    # 1. 阻塞型 stream 填满 high_water=128 后，drain() 必须按超时抛 BrokenPipeError 而非永久死锁。
    write_entered = threading.Event()
    release_stream = threading.Event()

    class _BlockedStream:
        def write(self, data: str) -> int:
            write_entered.set()
            release_stream.wait(timeout=3.0)
            return len(data)

        def flush(self) -> None:
            pass

    writer = _ThreadedStdoutWriter(_BlockedStream(), max_queue=256)
    try:
        writer.write("first\n")
        assert write_entered.wait(timeout=2.0)
        for i in range(130):
            writer.write(f"line-{i}\n")
        t0 = time.monotonic()
        with pytest.raises(BrokenPipeError, match="backpressure timeout"):
            await asyncio.to_thread(writer._wait_below_high_water, 0.2)
        assert time.monotonic() - t0 < 1.5
    finally:
        release_stream.set()
        writer.close(timeout=2.0)

    # 2. close() 置位 _closing 时正在等待背压的 _wait_below_high_water 必须立刻退出。
    write_entered2 = threading.Event()
    release_stream2 = threading.Event()

    class _BlockedStream2:
        def write(self, data: str) -> int:
            write_entered2.set()
            release_stream2.wait(timeout=3.0)
            return len(data)

        def flush(self) -> None:
            pass

    writer2 = _ThreadedStdoutWriter(_BlockedStream2(), max_queue=256)
    try:
        writer2.write("first\n")
        assert write_entered2.wait(timeout=2.0)
        for i in range(130):
            writer2.write(f"line-{i}\n")
        wait_task = asyncio.create_task(writer2.drain())
        await asyncio.sleep(0.05)
        with writer2._cond:
            writer2._closing = True
            writer2._cond.notify_all()
        await asyncio.wait_for(wait_task, timeout=1.0)
    finally:
        release_stream2.set()
        writer2.close(timeout=2.0)

    # 3. _ThreadedStdinReader._put_item 对 None EOF 哨兵在队列短暂满载恢复后仍确保送达。
    reader_box = _ThreadedStdinReader(io.BytesIO(b""), loop=asyncio.get_running_loop())
    await asyncio.to_thread(reader_box._thread.join, 1.0)
    while not reader_box._queue.empty():
        reader_box._queue.get_nowait()
    reader_box._stop_event.clear()
    for _i in range(64):
        reader_box._queue.put_nowait(b"x\n")

    async def _drain_one_later() -> None:
        await asyncio.sleep(0.1)
        reader_box._queue.get_nowait()

    drainer = asyncio.create_task(_drain_one_later())
    await asyncio.to_thread(reader_box._put_item, None)
    await drainer
    items = []
    while not reader_box._queue.empty():
        items.append(reader_box._queue.get_nowait())
    assert items[-1] is None

    # 4. 非默认端口官方域名（如 https://api.openai.com:8443/v1）不得回填环境 OPENAI_API_KEY。
    monkeypatch.setenv("OPENAI_API_KEY", "sk-should-not-leak-on-nondefault-port")
    base_cfg = ai_runtime.env_config()
    monkeypatch.setattr(ai_runtime, "current", lambda: base_cfg)
    port_cfg = _build_ai_config(
        SDKConfig(
            workspace_path=tmp_path,
            provider="openai",
            base_url="https://api.openai.com:8443/v1",
        )
    )
    assert port_cfg.llm_api_key == ""
