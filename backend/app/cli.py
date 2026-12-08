"""CodeHive 无头 CLI 与 JSON-RPC 2.0 进程服务端（#23）。

用法：
- Print 模式（纯文本）：``python -m app.cli -p "列出仓库目录" --workspace .``
- Print 模式（NDJSON 事件流）：``python -m app.cli -p "检查测试" --output json``
- JSON-RPC 2.0 模式：``python -m app.cli --mode jsonrpc --workspace .``
"""

from __future__ import annotations

import argparse
import asyncio
import io
import json
import logging
import os
import sys
import threading
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, TextIO

from app.agent.extensions.ui_bridge import PendingRequest
from app.core.config import settings
from app.core.security import redact_secrets
from app.sdk import CodeHiveSDK, SDKConfig, serialize_ndjson_event

JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603
JSONRPC_CONFLICT = -32001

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

    def _try_put_eof_nowait(self) -> None:
        try:
            self._queue.put_nowait(None)
        except asyncio.QueueFull:
            pass

    def _put_item(self, item: bytes | BaseException | None) -> None:
        if self._loop.is_closed():
            return
        if item is None:
            # EOF 哨兵绝不能因短暂队列拥塞而被静默丢弃，否则消费端会永久等待。
            while not self._loop.is_closed():
                if self._stop_event.is_set():
                    try:
                        self._loop.call_soon_threadsafe(self._try_put_eof_nowait)
                    except RuntimeError:
                        pass
                    return
                fut = None
                try:
                    fut = asyncio.run_coroutine_threadsafe(self._queue.put(None), self._loop)
                    fut.result(timeout=1.0)
                    return
                except Exception:
                    if fut is not None:
                        fut.cancel()
            return
        fut = None
        try:
            fut = asyncio.run_coroutine_threadsafe(self._queue.put(item), self._loop)
            fut.result(timeout=5.0)
        except Exception:
            if fut is not None:
                fut.cancel()

    def _read_loop(self) -> None:
        buf = bytearray()
        oversized = False
        # 按 64 KiB 分块读取，避免无换行超长输入一次性撑爆内存
        chunk_size = min(65536, self._max_line_bytes + 1)
        try:
            while not self._stop_event.is_set():
                line_raw = self._stream.readline(chunk_size)
                if not line_raw:
                    if oversized or buf:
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


class _ThreadedStdoutWriter:
    """有界队列 + 后台写线程的标准输出写入器，防止管道背压阻塞事件循环。"""

    def __init__(self, stream: Any, *, max_queue: int = 256) -> None:
        self._stream = stream
        self._max_queue = max(8, int(max_queue))
        self._high_water = max(4, self._max_queue // 2)
        self._is_binary = isinstance(stream, (io.RawIOBase, io.BufferedIOBase))
        self._cond = threading.Condition()
        self._buf: deque[str] = deque()
        self._enqueued_seq = 0
        self._written_seq = 0
        self._closing = False
        self._closed = False
        self._error: BaseException | None = None
        self._thread = threading.Thread(target=self._write_loop, daemon=True)
        self._thread.start()

    def _write_loop(self) -> None:
        while True:
            with self._cond:
                while not self._buf and not self._closing:
                    self._cond.wait()
                if not self._buf and self._closing:
                    self._closed = True
                    self._cond.notify_all()
                    return
                batch = list(self._buf)
                self._buf.clear()
                batch_count = len(batch)
                self._cond.notify_all()

            payload = "".join(batch)
            try:
                self._stream.write(payload.encode("utf-8") if self._is_binary else payload)
                flush_fn = getattr(self._stream, "flush", None)
                if callable(flush_fn):
                    flush_fn()
            except (BrokenPipeError, ConnectionResetError, OSError) as exc:
                with self._cond:
                    self._error = exc
                    self._closed = True
                    self._cond.notify_all()
                return
            except ValueError as exc:
                with self._cond:
                    self._error = BrokenPipeError(str(exc))
                    self._closed = True
                    self._cond.notify_all()
                return

            with self._cond:
                self._written_seq += batch_count
                self._cond.notify_all()

    def write(self, data: str | bytes) -> int:
        text = (
            data.decode("utf-8", "replace") if isinstance(data, (bytes, bytearray)) else str(data)
        )
        with self._cond:
            if self._error is not None:
                raise self._error
            if self._closed or self._closing:
                raise BrokenPipeError("stdout writer is closed")
            if len(self._buf) >= self._max_queue:
                deadline = time.monotonic() + 5.0
                while (
                    len(self._buf) >= self._max_queue
                    and not self._closed
                    and not self._closing
                    and self._error is None
                ):
                    rem = deadline - time.monotonic()
                    if rem <= 0:
                        raise BrokenPipeError("stdout writer queue full")
                    self._cond.wait(timeout=rem)
                if self._error is not None:
                    raise self._error
                if self._closed or self._closing:
                    raise BrokenPipeError("stdout writer is closed")
            self._buf.append(text)
            self._enqueued_seq += 1
            self._cond.notify_all()
        return len(text)

    def _wait_below_high_water(self, timeout: float = 5.0) -> None:
        deadline = time.monotonic() + max(0.1, float(timeout))
        with self._cond:
            while (
                len(self._buf) >= self._high_water
                and not self._closed
                and not self._closing
                and self._error is None
            ):
                rem = deadline - time.monotonic()
                if rem <= 0:
                    err = BrokenPipeError("stdout writer backpressure timeout")
                    self._error = err
                    self._closing = True
                    self._cond.notify_all()
                    raise err
                self._cond.wait(timeout=min(0.5, rem))

    async def drain(self) -> None:
        with self._cond:
            if self._error is not None:
                raise self._error
            need_wait = (
                len(self._buf) >= self._high_water
                and not self._closed
                and not self._closing
                and self._error is None
            )
        if need_wait:
            await asyncio.to_thread(self._wait_below_high_water, 5.0)
        with self._cond:
            if self._error is not None:
                raise self._error

    def flush(self, timeout: float = 5.0) -> None:
        with self._cond:
            if self._error is not None:
                raise self._error
            target_seq = self._enqueued_seq
            deadline = time.monotonic() + max(0.1, float(timeout))
            while self._written_seq < target_seq and not self._closed and self._error is None:
                rem = deadline - time.monotonic()
                if rem <= 0:
                    raise TimeoutError("stdout writer flush timed out")
                self._cond.wait(timeout=rem)
            if self._error is not None:
                raise self._error

    def close(self, timeout: float = 2.0) -> None:
        with self._cond:
            if self._closed:
                return
            self._closing = True
            self._cond.notify_all()
        self._thread.join(timeout=max(0.1, float(timeout)))


def _isolate_logging_to_stderr(original_stdout: TextIO | None = None) -> None:
    """将绑定到原标准输出的日志处理器改道至 ``sys.stderr``，确保 JSON/RPC 协议流零污染。"""
    targets = {sys.stdout}
    if original_stdout is not None:
        targets.add(original_stdout)
    seen_loggers: list[logging.Logger] = [logging.getLogger(), logging.getLogger("app")]
    for logger_obj in list(logging.Logger.manager.loggerDict.values()):
        if isinstance(logger_obj, logging.Logger) and logger_obj not in seen_loggers:
            seen_loggers.append(logger_obj)
    for log_obj in seen_loggers:
        for handler in log_obj.handlers:
            if isinstance(handler, logging.StreamHandler) and handler.stream in targets:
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
        self._bound_ui_emitter: tuple[str, Callable[[PendingRequest], Awaitable[None]]] | None = (
            None
        )
        if self.writer is not None:
            self._bind_ui_emitter(self.sdk.session.session_id)

    def _bind_ui_emitter(self, conversation_id: str) -> None:
        self._unbind_ui_emitter()
        cid = str(conversation_id or "").strip()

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

        self._bound_ui_emitter = (cid, _emit_ui_request)
        self.sdk.runtime.ui.register_emitter(cid, _emit_ui_request)

    def _unbind_ui_emitter(self) -> None:
        if self._bound_ui_emitter is None:
            return
        cid, fn = self._bound_ui_emitter
        self._bound_ui_emitter = None
        self.sdk.runtime.ui.unregister_emitter(cid, fn)

    async def _abort_and_wait_active_prompt(self, *, timeout_s: float = 5.0) -> None:
        task = self._active_prompt_task
        if task is None:
            return
        if not task.done():
            self.sdk.abort()
            try:
                await asyncio.wait_for(task, timeout=timeout_s)
            except (TimeoutError, asyncio.CancelledError):
                if not task.done():
                    task.cancel()
                    try:
                        await asyncio.wait_for(task, timeout=1.0)
                    except BaseException:
                        pass
            except Exception:
                pass
        self._active_prompt_task = None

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
                elif callable(flush_fn := getattr(self.writer, "flush", None)):
                    flush_fn()
            except (BrokenPipeError, ConnectionResetError, OSError):
                # 下游管道关闭时立即收敛，中止活跃提示并优雅退出服务端循环。
                self._shutdown_requested = True
                self.sdk.abort()

    async def send_response(self, req_id: Any, result: Any) -> dict[str, Any]:
        resp: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "result": result}
        await self._send_line(resp)
        return resp

    async def send_error(
        self, req_id: Any, code: int, message: str, data: Any = None
    ) -> dict[str, Any]:
        err: dict[str, Any] = {
            "code": int(code),
            "message": redact_secrets(str(message)),
        }
        if data is not None:
            err["data"] = redact_secrets(data) if isinstance(data, str) else data
        err_resp: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "error": err}
        await self._send_line(err_resp)
        return err_resp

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
            if is_notification:
                return None
            return await self.send_error(req_id, JSONRPC_INVALID_PARAMS, "params must be an object")

        async def _reply_error(code: int, message: str) -> dict[str, Any] | None:
            if is_notification:
                return None
            return await self.send_error(req_id, code, message)

        try:
            if method == "initialize":
                if self._active_prompt_task and not self._active_prompt_task.done():
                    return await _reply_error(
                        JSONRPC_CONFLICT,
                        "Cannot initialize while a prompt task is running",
                    )
                info = await self.sdk.initialize()
                result = {
                    "server": "codehive",
                    "protocolVersion": "2.0",
                    "capabilities": {
                        "streaming": True,
                        "tools": True,
                        "ui": True,
                        "extensions": bool(self.sdk.config.enable_extensions),
                        "codemode": bool(
                            self.sdk.config.enable_extensions
                            and self.sdk.config.enable_codemode
                            and getattr(settings, "codemode_enabled", False)
                        ),
                    },
                    **info,
                }
                if not is_notification:
                    return await self.send_response(req_id, result)
                return None

            if method == "tools/list":
                result = {"tools": self.sdk.list_tools()}
                if not is_notification:
                    return await self.send_response(req_id, result)
                return None

            if method == "extensions/reload":
                if self._active_prompt_task and not self._active_prompt_task.done():
                    return await _reply_error(
                        JSONRPC_CONFLICT,
                        "Cannot reload extensions while a prompt task is running",
                    )
                result = await self.sdk.reload_extensions()
                if not is_notification:
                    return await self.send_response(req_id, result)
                return None

            if method == "session/reset":
                await self._abort_and_wait_active_prompt(timeout_s=5.0)
                self._unbind_ui_emitter()
                await self.sdk.reset_session_async()
                if self.writer is not None:
                    self._bind_ui_emitter(self.sdk.session.session_id)
                result = {"ok": True, "session_id": self.sdk.session.session_id}
                if not is_notification:
                    return await self.send_response(req_id, result)
                return None

            if method == "ui/respond":
                request_id = params.get("request_id")
                if not isinstance(request_id, str) or not request_id.strip():
                    return await _reply_error(
                        JSONRPC_INVALID_PARAMS,
                        "params.request_id must be a non-empty string",
                    )
                raw_approved = params.get("approved")
                if raw_approved is not None and not isinstance(raw_approved, bool):
                    return await _reply_error(
                        JSONRPC_INVALID_PARAMS,
                        "params.approved must be a boolean or null",
                    )
                resolved = self.sdk.runtime.ui.resolve(
                    request_id.strip(),
                    approved=raw_approved,
                    answer=str(params.get("answer")) if params.get("answer") is not None else None,
                    scope=str(params.get("scope")) if params.get("scope") is not None else None,
                )
                result = {"ok": resolved}
                if not is_notification:
                    return await self.send_response(req_id, result)
                return None

            if method == "abort":
                self.sdk.abort()
                result = {"ok": True}
                if not is_notification:
                    return await self.send_response(req_id, result)
                return None

            if method == "shutdown":
                self._shutdown_requested = True
                if self._active_prompt_task and not self._active_prompt_task.done():
                    self.sdk.abort()
                result = {"ok": True}
                if not is_notification:
                    return await self.send_response(req_id, result)
                return None

            if method == "prompt":
                prompt_text = params.get("prompt")
                if not isinstance(prompt_text, str) or not prompt_text.strip():
                    return await _reply_error(
                        JSONRPC_INVALID_PARAMS,
                        "params.prompt must be a non-empty string",
                    )
                sys_override = params.get("system_prompt")
                if sys_override is not None:
                    if not isinstance(sys_override, str):
                        return await _reply_error(
                            JSONRPC_INVALID_PARAMS,
                            "params.system_prompt must be a string",
                        )
                    if not self.sdk.config.allow_system_prompt_override:
                        return await _reply_error(
                            JSONRPC_INVALID_PARAMS,
                            "params.system_prompt override is disabled by server policy",
                        )
                sys_str = sys_override

                if self._active_prompt_task and not self._active_prompt_task.done():
                    return await _reply_error(
                        JSONRPC_INTERNAL_ERROR,
                        "A prompt task is already running",
                    )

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

                # reader=None 为同步直调路径，执行期间无法并发接收 ui/respond，暂时解绑 emitter 确保快速失败
                had_emitter = self._bound_ui_emitter is not None
                if had_emitter:
                    self._unbind_ui_emitter()
                try:
                    res_dict = await _run_prompt_job()
                finally:
                    if had_emitter and self.writer is not None and not self._shutdown_requested:
                        self._bind_ui_emitter(self.sdk.session.session_id)
                return (
                    None
                    if is_notification
                    else {"jsonrpc": "2.0", "id": req_id, "result": res_dict}
                )

            return await _reply_error(JSONRPC_METHOD_NOT_FOUND, f"Method not found: {method}")
        except PermissionError as exc:
            return await _reply_error(JSONRPC_INVALID_PARAMS, str(exc))
        except Exception as exc:  # noqa: BLE001
            return await _reply_error(JSONRPC_INTERNAL_ERROR, f"{type(exc).__name__}: {exc}")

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
                    # 输入流到达 EOF 时立即触发中止并唤醒所有挂起交互请求
                    self._shutdown_requested = True
                    self.sdk.abort()
                    break
                line = (
                    raw.decode("utf-8", "replace")
                    if isinstance(raw, (bytes, bytearray))
                    else str(raw)
                )
                await self.handle_line(line)
        finally:
            await self._abort_and_wait_active_prompt(timeout_s=5.0)
            self._unbind_ui_emitter()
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

    proto_out: TextIO = sys.stdout
    stdout_redirected = False
    rpc_writer: _ThreadedStdoutWriter | None = None
    if args.mode == "jsonrpc" or args.output == "json":
        # 最早阶段保存协议输出流并将 sys.stdout 改道至 sys.stderr，防止 print()/configure_logging() 污染协议流
        proto_out = sys.stdout
        sys.stdout = sys.stderr
        stdout_redirected = True
        _isolate_logging_to_stderr(proto_out)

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
            if stdout_redirected:
                sys.stdout = proto_out
            return 2
        resolved_api_key = env_val

    enable_codemode = bool(args.enable_codemode and not args.no_codemode)

    sdk: CodeHiveSDK | None = None
    try:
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

        if args.mode == "jsonrpc":
            loop = asyncio.get_running_loop()
            reader = _ThreadedStdinReader(sys.stdin, loop=loop, max_line_bytes=MAX_RPC_LINE_BYTES)
            rpc_writer = _ThreadedStdoutWriter(proto_out)
            server = JsonRpcServer(sdk, reader=reader, writer=rpc_writer)
            return await server.serve()

        if args.prompt is None:
            parser.error("print 模式必须传入 -p/--print 或切换 --mode jsonrpc")

        prompt_text = sys.stdin.read() if args.prompt == "-" else str(args.prompt)
        return await run_print_mode(sdk, prompt_text, output_format=args.output, stdout=proto_out)
    finally:
        try:
            if sdk is not None:
                await sdk.aclose()
        finally:
            if rpc_writer is not None:
                rpc_writer.close()
            if stdout_redirected:
                sys.stdout = proto_out


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(_async_main(argv))


if __name__ == "__main__":
    raise SystemExit(main())
