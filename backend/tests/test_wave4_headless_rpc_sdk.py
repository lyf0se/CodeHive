"""Wave 4 #23 无头 CLI (-p/--output json)、JSON-RPC 2.0 进程模式与嵌入式 Python SDK 测试。"""

from __future__ import annotations

import asyncio
import io
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import pytest

from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.builtin.approval import get_session_approvals
from app.agent.extensions.builtin.guard_ext import check_file_read, record_file_read
from app.agent.extensions.builtin.memory_ext import _RECALLED_IDS_BY_SESSION
from app.agent.tools.base import ToolDefinition, ToolExecutionResult, ToolRegistry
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
    JSONRPC_INVALID_PARAMS,
    JSONRPC_INVALID_REQUEST,
    JSONRPC_METHOD_NOT_FOUND,
    JSONRPC_PARSE_ERROR,
    JsonRpcServer,
    run_print_mode,
)
from app.core.config import settings
from app.core.security import PathEscapeError
from app.sdk import CodeHiveSDK, SDKConfig, _build_ai_config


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

        # 非法 system_prompt 覆写与非 str 参数必须被拦截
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
        assert bad_sys is None
        assert writer.lines[-1]["error"]["code"] == JSONRPC_INVALID_PARAMS

        bad_json = await server.handle_line("{not valid json")
        assert bad_json is not None and bad_json["error"]["code"] == JSONRPC_PARSE_ERROR

        # 非法布尔 id 拒绝
        bad_id = await server.handle_line('{"jsonrpc":"2.0","id":true,"method":"tools/list"}')
        assert bad_id is not None and bad_id["error"]["code"] == JSONRPC_INVALID_REQUEST

        unknown_resp = await server.handle_line('{"jsonrpc":"2.0","id":4,"method":"unknown/op"}')
        assert unknown_resp is None
        assert writer.lines[-1]["error"]["code"] == JSONRPC_METHOD_NOT_FOUND

        # --no-extensions 禁用重载时 extensions/reload 拒绝绕过
        reload_denied = await server.handle_line(
            '{"jsonrpc":"2.0","id":12,"method":"extensions/reload"}'
        )
        assert reload_denied is None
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
