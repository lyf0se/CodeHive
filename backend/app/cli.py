"""CodeHive 无头 CLI 与 JSON-RPC 2.0 进程服务端（#23）。

用法：
- Print 模式（纯文本）：``python -m app.cli -p "列出仓库目录" --workspace .``
- Print 模式（NDJSON 事件流）：``python -m app.cli -p "检查测试" --output json``
- JSON-RPC 2.0 模式：``python -m app.cli --mode jsonrpc --workspace .``
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import sys
import threading
from collections.abc import Mapping, Sequence
from typing import Any, TextIO

from app.agent.extensions.ui_bridge import PendingRequest
from app.core.security import redact_secrets
from app.sdk import CodeHiveSDK, SDKConfig, serialize_ndjson_event

JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603

MAX_RPC_LINE_BYTES = 2 * 1024 * 1024


class _OversizedFrameError(Exception):
    """单行输入超过 MAX_RPC_LINE_BYTES 上限。"""


class _ThreadedStdinReader:
    """跨平台（含 Windows ProactorEventLoop）安全异步行读取器，规避 ``connect_read_pipe`` 死锁与 64 KiB 上限。"""

    def __init__(
        self,
        stream: Any,
        *,
        loop: asyncio.AbstractEventLoop,
        max_line_bytes: int = MAX_RPC_LINE_BYTES,
    ) -> None:
        self._stream = getattr(stream, "buffer", stream)
        self._is_binary = hasattr(stream, "buffer") or hasattr(stream, "read1")
        self._loop = loop
        self._max_line_bytes = max(1024, int(max_line_bytes))
        self._queue: asyncio.Queue[bytes | BaseException | None] = asyncio.Queue(maxsize=64)
        self._stop_event = threading.Event()
        self._thread = threading.Thread(target=self._read_loop, daemon=True)
        self._thread.start()

    def _put_item(self, item: bytes | BaseException | None) -> None:
        if self._loop.is_closed():
            return
        try:
            fut = asyncio.run_coroutine_threadsafe(self._queue.put(item), self._loop)
            fut.result(timeout=5.0)
        except Exception:
            pass

    def _read_loop(self) -> None:
        buf = bytearray()
        oversized = False
        try:
            while not self._stop_event.is_set():
                line_raw = self._stream.readline()
                if not line_raw:
                    if buf:
                        self._put_item(_OversizedFrameError() if oversized else bytes(buf))
                    break
                chunk = (
                    line_raw
                    if isinstance(line_raw, (bytes, bytearray))
                    else str(line_raw).encode("utf-8", "replace")
                )
                if oversized:
                    if chunk.endswith(b"\n"):
                        self._put_item(_OversizedFrameError())
                        buf.clear()
                        oversized = False
                    continue
                if len(buf) + len(chunk) > self._max_line_bytes:
                    oversized = True
                    buf.clear()
                    if chunk.endswith(b"\n"):
                        self._put_item(_OversizedFrameError())
                        oversized = False
                    continue
                buf.extend(chunk)
                if chunk.endswith(b"\n"):
                    self._put_item(bytes(buf))
                    buf.clear()
        except Exception as exc:  # noqa: BLE001
            self._put_item(exc)
        finally:
            self._put_item(None)

    async def readline(self) -> bytes:
        item = await self._queue.get()
        if item is None:
            return b""
        if isinstance(item, BaseException):
            raise item
        return item

    def close(self) -> None:
        self._stop_event.set()


def _isolate_logging_to_stderr() -> None:
    """将绑定到 ``sys.stdout`` 的日志处理器改道至 ``sys.stderr``，确保 JSON/RPC 协议流零污染。"""
    seen_loggers = [logging.getLogger(), logging.getLogger("app")]
    for log_obj in seen_loggers:
        for handler in log_obj.handlers:
            if isinstance(handler, logging.StreamHandler) and handler.stream is sys.stdout:
                handler.setStream(sys.stderr)


def _valid_rpc_id(req_id: Any) -> bool:
    if req_id is None:
        return True
    if isinstance(req_id, bool):
        return False
    return isinstance(req_id, (str, int))


class JsonRpcServer:
    """按行通信的无头 JSON-RPC 2.0 服务端（支持流式事件、交互卡片往返与任务中止）。"""

    def __init__(
        self,
        sdk: CodeHiveSDK,
        *,
        reader: Any | None = None,
        writer: Any | None = None,
    ) -> None:
        self.sdk = sdk
        self.reader = reader
        self.writer = writer
        self._write_lock = asyncio.Lock()
        self._shutdown_requested = False
        self._active_prompt_task: asyncio.Task[None] | None = None
        if self.writer is not None:
            self._bind_ui_emitter(self.sdk.session.session_id)

    def _bind_ui_emitter(self, conversation_id: str) -> None:
        async def _emit_ui_request(req: PendingRequest) -> None:
            await self.send_notification(
                "codehive/ui_request",
                {
                    "request_id": req.id,
                    "kind": req.kind,
                    "conversation_id": req.conversation_id,
                    "payload": req.payload,
                },
            )

        self.sdk.runtime.ui.register_emitter(conversation_id, _emit_ui_request)

    async def _send_line(self, payload: dict[str, Any]) -> None:
        if self.writer is None:
            return
        line = json.dumps(payload, ensure_ascii=False, default=str) + "\n"
        async with self._write_lock:
            try:
                write_fn = self.writer.write
                write_fn(line.encode("utf-8") if hasattr(self.writer, "transport") else line)
                drain_fn = getattr(self.writer, "drain", None)
                if callable(drain_fn):
                    res = drain_fn()
                    if asyncio.iscoroutine(res):
                        await res
                flush_fn = getattr(self.writer, "flush", None)
                if callable(flush_fn):
                    flush_fn()
            except (BrokenPipeError, ConnectionResetError, OSError):
                # 下游管道关闭时立即收敛，中止活跃提示并优雅退出服务端循环。
                self._shutdown_requested = True
                self.sdk.abort()

    async def send_response(self, req_id: Any, result: Any) -> None:
        await self._send_line({"jsonrpc": "2.0", "id": req_id, "result": result})

    async def send_error(self, req_id: Any, code: int, message: str, data: Any = None) -> None:
        err: dict[str, Any] = {
            "code": int(code),
            "message": redact_secrets(str(message)),
        }
        if data is not None:
            err["data"] = redact_secrets(data) if isinstance(data, str) else data
        await self._send_line({"jsonrpc": "2.0", "id": req_id, "error": err})

    async def send_notification(self, method: str, params: dict[str, Any]) -> None:
        await self._send_line({"jsonrpc": "2.0", "method": method, "params": params})

    async def handle_line(self, raw_line: str) -> dict[str, Any] | None:
        """处理单条 JSON-RPC 请求行；Notification 返回 ``None`` 且不回传响应。"""
        stripped = (raw_line or "").strip()
        if not stripped:
            return None
        try:
            req = json.loads(stripped)
        except json.JSONDecodeError as exc:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {
                    "code": JSONRPC_PARSE_ERROR,
                    "message": redact_secrets(f"Parse error: {exc.msg}"),
                },
            }
            await self._send_line(err_resp)
            return err_resp

        if (
            not isinstance(req, Mapping)
            or req.get("jsonrpc") != "2.0"
            or not isinstance(req.get("method"), str)
            or not req.get("method")
            or ("id" in req and not _valid_rpc_id(req.get("id")))
        ):
            raw_id = req.get("id") if isinstance(req, Mapping) else None
            err_id = raw_id if _valid_rpc_id(raw_id) else None
            err_resp = {
                "jsonrpc": "2.0",
                "id": err_id,
                "error": {
                    "code": JSONRPC_INVALID_REQUEST,
                    "message": "Invalid JSON-RPC 2.0 Request",
                },
            }
            await self._send_line(err_resp)
            return err_resp

        req_id = req.get("id")
        is_notification = "id" not in req
        method = str(req["method"])
        params = req.get("params")
        if params is None:
            params = {}
        if not isinstance(params, Mapping):
            if not is_notification:
                await self.send_error(req_id, JSONRPC_INVALID_PARAMS, "params must be an object")
            return None

        try:
            if method == "initialize":
                info = await self.sdk.initialize()
                result = {
                    "server": "codehive",
                    "protocolVersion": "2.0",
                    "capabilities": {
                        "streaming": True,
                        "tools": True,
                        "ui": True,
                        "extensions": bool(self.sdk.config.enable_extensions),
                        "codemode": bool(self.sdk.config.enable_codemode),
                    },
                    **info,
                }
                if not is_notification:
                    await self.send_response(req_id, result)
                return (
                    None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": result}
                )

            if method == "tools/list":
                result = {"tools": self.sdk.list_tools()}
                if not is_notification:
                    await self.send_response(req_id, result)
                return (
                    None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": result}
                )

            if method == "extensions/reload":
                result = await self.sdk.reload_extensions()
                if not is_notification:
                    await self.send_response(req_id, result)
                return (
                    None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": result}
                )

            if method == "session/reset":
                old_id = self.sdk.session.session_id
                self.sdk.runtime.ui.unregister_emitter(old_id)
                self.sdk.reset_session()
                if self.writer is not None:
                    self._bind_ui_emitter(self.sdk.session.session_id)
                result = {"ok": True, "session_id": self.sdk.session.session_id}
                if not is_notification:
                    await self.send_response(req_id, result)
                return (
                    None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": result}
                )

            if method == "ui/respond":
                request_id = params.get("request_id")
                if not isinstance(request_id, str) or not request_id.strip():
                    if not is_notification:
                        await self.send_error(
                            req_id,
                            JSONRPC_INVALID_PARAMS,
                            "params.request_id must be a non-empty string",
                        )
                    return None
                resolved = self.sdk.runtime.ui.resolve(
                    request_id.strip(),
                    approved=params.get("approved")
                    if isinstance(params.get("approved"), bool)
                    else None,
                    answer=str(params.get("answer")) if params.get("answer") is not None else None,
                    scope=str(params.get("scope")) if params.get("scope") is not None else None,
                )
                result = {"ok": resolved}
                if not is_notification:
                    await self.send_response(req_id, result)
                return (
                    None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": result}
                )

            if method == "abort":
                self.sdk.abort()
                result = {"ok": True}
                if not is_notification:
                    await self.send_response(req_id, result)
                return (
                    None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": result}
                )

            if method == "shutdown":
                self._shutdown_requested = True
                if self._active_prompt_task and not self._active_prompt_task.done():
                    self.sdk.abort()
                result = {"ok": True}
                if not is_notification:
                    await self.send_response(req_id, result)
                return (
                    None if is_notification else {"jsonrpc": "2.0", "id": req_id, "result": result}
                )

            if method == "prompt":
                prompt_text = params.get("prompt")
                if not isinstance(prompt_text, str) or not prompt_text.strip():
                    if not is_notification:
                        await self.send_error(
                            req_id,
                            JSONRPC_INVALID_PARAMS,
                            "params.prompt must be a non-empty string",
                        )
                    return None
                sys_override = params.get("system_prompt")
                if sys_override is not None:
                    if not isinstance(sys_override, str):
                        if not is_notification:
                            await self.send_error(
                                req_id,
                                JSONRPC_INVALID_PARAMS,
                                "params.system_prompt must be a string",
                            )
                        return None
                    if not self.sdk.config.allow_system_prompt_override:
                        if not is_notification:
                            await self.send_error(
                                req_id,
                                JSONRPC_INVALID_PARAMS,
                                "params.system_prompt override is disabled by server policy",
                            )
                        return None
                sys_str = sys_override

                if self._active_prompt_task and not self._active_prompt_task.done():
                    if not is_notification:
                        await self.send_error(
                            req_id,
                            JSONRPC_INTERNAL_ERROR,
                            "A prompt task is already running",
                        )
                    return None

                async def _run_prompt_job() -> dict[str, Any]:
                    text_parts: list[str] = []
                    reasoning_parts: list[str] = []
                    final_text = ""
                    tool_calls: list[dict[str, Any]] = []
                    usage: dict[str, int] = {
                        "input_tokens": 0,
                        "output_tokens": 0,
                        "cache_read_tokens": 0,
                        "cache_write_tokens": 0,
                    }
                    errors: list[str] = []
                    aborted = False

                    async for ev in self.sdk.stream_prompt(prompt_text, system_prompt=sys_str):
                        await self.send_notification("codehive/event", ev)
                        etype = ev.get("type")
                        if etype == "text_delta":
                            text_parts.append(str(ev.get("delta") or ""))
                        elif etype == "thinking_delta":
                            reasoning_parts.append(str(ev.get("delta") or ""))
                        elif etype == "tool_end":
                            tool_calls.append(
                                {
                                    "id": ev.get("id"),
                                    "name": ev.get("name"),
                                    "is_error": ev.get("is_error"),
                                    "content": ev.get("content"),
                                }
                            )
                        elif etype == "message_end" and ev.get("text"):
                            final_text = str(ev["text"])
                        elif etype == "error":
                            errors.append(redact_secrets(str(ev.get("error") or "")))
                        elif etype == "done":
                            aborted = bool(ev.get("aborted"))
                            if isinstance(ev.get("usage"), dict):
                                usage = dict(ev["usage"])

                    res_dict = {
                        "ok": not errors and not aborted,
                        "text": final_text or "".join(text_parts),
                        "reasoning": "".join(reasoning_parts),
                        "tool_calls": tool_calls,
                        "usage": usage,
                        "error": redact_secrets("; ".join(errors)),
                        "aborted": aborted,
                    }
                    if not is_notification:
                        await self.send_response(req_id, res_dict)
                    return res_dict

                if self.reader is not None:

                    async def _task_wrapper() -> None:
                        try:
                            await _run_prompt_job()
                        except Exception as exc:  # noqa: BLE001
                            if not is_notification:
                                await self.send_error(
                                    req_id,
                                    JSONRPC_INTERNAL_ERROR,
                                    f"{type(exc).__name__}: {exc}",
                                )

                    self._active_prompt_task = asyncio.create_task(_task_wrapper())
                    return None

                res_dict = await _run_prompt_job()
                return (
                    None
                    if is_notification
                    else {"jsonrpc": "2.0", "id": req_id, "result": res_dict}
                )

            if not is_notification:
                await self.send_error(
                    req_id, JSONRPC_METHOD_NOT_FOUND, f"Method not found: {method}"
                )
            return None
        except PermissionError as exc:
            if not is_notification:
                await self.send_error(req_id, JSONRPC_INVALID_PARAMS, str(exc))
            return None
        except Exception as exc:  # noqa: BLE001
            if not is_notification:
                await self.send_error(
                    req_id, JSONRPC_INTERNAL_ERROR, f"{type(exc).__name__}: {exc}"
                )
            return None

    async def serve(self) -> int:
        """循环读取输入流直到 EOF、管道断开或收到 ``shutdown`` 请求。"""
        if self.reader is None:
            return 0
        try:
            while not self._shutdown_requested:
                try:
                    raw = await self.reader.readline()
                except (_OversizedFrameError, ValueError, asyncio.LimitOverrunError):
                    await self.send_error(
                        None,
                        JSONRPC_INVALID_REQUEST,
                        f"Request frame exceeds {MAX_RPC_LINE_BYTES} byte limit",
                    )
                    continue
                if not raw:
                    break
                line = (
                    raw.decode("utf-8", "replace")
                    if isinstance(raw, (bytes, bytearray))
                    else str(raw)
                )
                await self.handle_line(line)
        finally:
            if self._active_prompt_task and not self._active_prompt_task.done():
                if self._shutdown_requested:
                    self.sdk.abort()
                try:
                    await self._active_prompt_task
                except Exception:
                    pass
            close_fn = getattr(self.reader, "close", None)
            if callable(close_fn):
                close_fn()
        return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description="CodeHive 无头命令行与 JSON-RPC 2.0 代理运行时",
    )
    parser.add_argument(
        "-p",
        "--print",
        dest="prompt",
        default=None,
        help="无头单次执行提示词（传 '-' 从标准输入读取）",
    )
    parser.add_argument(
        "--mode", choices=("print", "jsonrpc"), default="print", help="运行模式：print | jsonrpc"
    )
    parser.add_argument(
        "--output",
        choices=("text", "json"),
        default="text",
        help="print 模式输出格式：text | json（NDJSON）",
    )
    parser.add_argument("--workspace", default=".", help="目标工作区根目录")
    parser.add_argument("--provider", default=None, help="模型供应商 ID（默认继承当前环境配置）")
    parser.add_argument(
        "--protocol",
        default=None,
        help="线协议（openai|responses|anthropic|gemini|vertex|bedrock|azure）",
    )
    parser.add_argument("--model", default=None, help="模型 ID（默认继承当前环境配置）")
    parser.add_argument("--base-url", default=None, help="上游接口基础 URL")
    parser.add_argument(
        "--api-key", default=None, help="API Key（建议优先使用 --api-key-env 避免暴露于进程表）"
    )
    parser.add_argument("--api-key-env", default=None, help="从指定环境变量名读取 API Key")
    parser.add_argument(
        "--approval-mode", choices=("ask", "auto", "full"), default="auto", help="工具审批策略"
    )
    parser.add_argument("--max-turns", type=int, default=16, help="最大工具轮次上限")
    parser.add_argument(
        "--no-extensions", action="store_true", help="禁用动态及非核心扩展加载（安全内核保留）"
    )
    parser.add_argument(
        "--enable-codemode", action="store_true", help="显式启用 Codemode 脚本编排工具"
    )
    parser.add_argument(
        "--no-codemode", action="store_true", help="显式关闭 Codemode 工具（默认关闭）"
    )
    return parser


def _write_safe(stream: TextIO, text: str) -> bool:
    try:
        stream.write(text)
        stream.flush()
        return True
    except (BrokenPipeError, ConnectionResetError, OSError):
        return False


async def run_print_mode(
    sdk: CodeHiveSDK,
    prompt: str,
    *,
    output_format: str = "text",
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """执行无头 Print 模式并向指定输出流打印文本或 NDJSON 事件流。"""
    out = stdout or sys.stdout
    err = stderr or sys.stderr

    if output_format == "json":
        had_error = False
        aborted = False
        async for ev in sdk.stream_prompt(prompt):
            if not _write_safe(out, serialize_ndjson_event(ev) + "\n"):
                sdk.abort()
                return 1
            if ev.get("type") == "error":
                had_error = True
            elif ev.get("type") == "done" and ev.get("aborted"):
                aborted = True
        return 1 if (had_error or aborted) else 0

    result = await sdk.run_prompt(prompt)
    if result.text:
        if not _write_safe(out, result.text.rstrip("\n") + "\n"):
            sdk.abort()
            return 1
    if not result.ok:
        msg = redact_secrets(result.error or ("Aborted" if result.aborted else "Execution failed"))
        _write_safe(err, msg + "\n")
        return 1
    return 0


async def _async_main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    if args.mode == "jsonrpc" or args.output == "json":
        _isolate_logging_to_stderr()

    resolved_api_key: str | None = args.api_key
    if args.api_key is not None:
        _write_safe(
            sys.stderr,
            "安全提示：命令行直接传入 --api-key 可能在系统进程列表中可见，建议改用 --api-key-env 或 .env 配置。\n",
        )
    elif args.api_key_env:
        env_val = str(os.environ.get(str(args.api_key_env)) or "").strip()
        if not env_val:
            _write_safe(sys.stderr, f"错误：环境变量 {args.api_key_env} 未设置或为空。\n")
            return 2
        resolved_api_key = env_val

    enable_codemode = bool(args.enable_codemode and not args.no_codemode)

    sdk = CodeHiveSDK(
        SDKConfig(
            workspace_path=args.workspace,
            provider=args.provider,
            protocol=args.protocol,
            model=args.model,
            base_url=args.base_url,
            api_key=resolved_api_key,
            approval_mode=args.approval_mode,
            max_turns=args.max_turns,
            enable_extensions=not args.no_extensions,
            enable_codemode=enable_codemode,
        )
    )

    try:
        if args.mode == "jsonrpc":
            loop = asyncio.get_running_loop()
            reader = _ThreadedStdinReader(sys.stdin, loop=loop, max_line_bytes=MAX_RPC_LINE_BYTES)
            server = JsonRpcServer(sdk, reader=reader, writer=sys.stdout)
            return await server.serve()

        if args.prompt is None:
            parser.error("print 模式必须传入 -p/--print 或切换 --mode jsonrpc")

        prompt_text = sys.stdin.read() if args.prompt == "-" else str(args.prompt)
        return await run_print_mode(sdk, prompt_text, output_format=args.output)
    finally:
        await sdk.aclose()


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(_async_main(argv))


if __name__ == "__main__":
    raise SystemExit(main())
