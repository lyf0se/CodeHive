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
import sys
from collections.abc import Mapping, Sequence
from typing import Any, TextIO

from app.sdk import CodeHiveSDK, SDKConfig, serialize_ndjson_event

JSONRPC_PARSE_ERROR = -32700
JSONRPC_INVALID_REQUEST = -32600
JSONRPC_METHOD_NOT_FOUND = -32601
JSONRPC_INVALID_PARAMS = -32602
JSONRPC_INTERNAL_ERROR = -32603


class JsonRpcServer:
    """按行通信的无头 JSON-RPC 2.0 服务端（支持流式事件通知与任务中止）。"""

    def __init__(
        self,
        sdk: CodeHiveSDK,
        *,
        reader: asyncio.StreamReader | None = None,
        writer: Any | None = None,
    ) -> None:
        self.sdk = sdk
        self.reader = reader
        self.writer = writer
        self._write_lock = asyncio.Lock()
        self._shutdown_requested = False
        self._active_prompt_task: asyncio.Task[None] | None = None

    async def _send_line(self, payload: dict[str, Any]) -> None:
        if self.writer is None:
            return
        line = json.dumps(payload, ensure_ascii=False) + "\n"
        async with self._write_lock:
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

    async def send_response(self, req_id: Any, result: Any) -> None:
        await self._send_line({"jsonrpc": "2.0", "id": req_id, "result": result})

    async def send_error(self, req_id: Any, code: int, message: str, data: Any = None) -> None:
        err: dict[str, Any] = {"code": int(code), "message": str(message)}
        if data is not None:
            err["data"] = data
        await self._send_line({"jsonrpc": "2.0", "id": req_id, "error": err})

    async def send_notification(self, method: str, params: dict[str, Any]) -> None:
        await self._send_line({"jsonrpc": "2.0", "method": method, "params": params})

    async def handle_line(self, raw_line: str) -> dict[str, Any] | None:
        """处理单条 JSON-RPC 请求行；用于标准循环及直接单元测试。"""
        stripped = (raw_line or "").strip()
        if not stripped:
            return None
        try:
            req = json.loads(stripped)
        except json.JSONDecodeError as exc:
            err_resp = {
                "jsonrpc": "2.0",
                "id": None,
                "error": {"code": JSONRPC_PARSE_ERROR, "message": f"Parse error: {exc.msg}"},
            }
            await self._send_line(err_resp)
            return err_resp

        if not isinstance(req, Mapping) or req.get("jsonrpc") != "2.0" or not isinstance(req.get("method"), str):
            req_id = req.get("id") if isinstance(req, Mapping) else None
            err_resp = {
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": JSONRPC_INVALID_REQUEST, "message": "Invalid JSON-RPC 2.0 Request"},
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
                        "extensions": bool(self.sdk.config.enable_extensions),
                        "codemode": bool(self.sdk.config.enable_codemode),
                    },
                    **info,
                }
                if not is_notification:
                    await self.send_response(req_id, result)
                return {"jsonrpc": "2.0", "id": req_id, "result": result}

            if method == "tools/list":
                result = {"tools": self.sdk.list_tools()}
                if not is_notification:
                    await self.send_response(req_id, result)
                return {"jsonrpc": "2.0", "id": req_id, "result": result}

            if method == "extensions/reload":
                result = await self.sdk.reload_extensions()
                if not is_notification:
                    await self.send_response(req_id, result)
                return {"jsonrpc": "2.0", "id": req_id, "result": result}

            if method == "session/reset":
                self.sdk.reset_session()
                result = {"ok": True, "session_id": self.sdk.session.session_id}
                if not is_notification:
                    await self.send_response(req_id, result)
                return {"jsonrpc": "2.0", "id": req_id, "result": result}

            if method == "abort":
                self.sdk.abort()
                result = {"ok": True}
                if not is_notification:
                    await self.send_response(req_id, result)
                return {"jsonrpc": "2.0", "id": req_id, "result": result}

            if method == "shutdown":
                self._shutdown_requested = True
                if self._active_prompt_task and not self._active_prompt_task.done():
                    self.sdk.abort()
                result = {"ok": True}
                if not is_notification:
                    await self.send_response(req_id, result)
                return {"jsonrpc": "2.0", "id": req_id, "result": result}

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
                sys_str = str(sys_override) if isinstance(sys_override, str) else None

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
                    usage: dict[str, int] = {"input_tokens": 0, "output_tokens": 0}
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
                            errors.append(str(ev.get("error") or ""))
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
                        "error": "; ".join(errors),
                        "aborted": aborted,
                    }
                    if not is_notification:
                        await self.send_response(req_id, res_dict)
                    return res_dict

                if self.reader is not None:
                    # 在完整流循环中异步派发 prompt 任务，允许客户端在运行期间发送 abort / shutdown。
                    async def _task_wrapper() -> None:
                        try:
                            await _run_prompt_job()
                        except Exception as exc:  # noqa: BLE001
                            if not is_notification:
                                await self.send_error(req_id, JSONRPC_INTERNAL_ERROR, str(exc))

                    self._active_prompt_task = asyncio.create_task(_task_wrapper())
                    return None

                res_dict = await _run_prompt_job()
                return {"jsonrpc": "2.0", "id": req_id, "result": res_dict}

            if not is_notification:
                await self.send_error(req_id, JSONRPC_METHOD_NOT_FOUND, f"Method not found: {method}")
            return None
        except Exception as exc:  # noqa: BLE001
            if not is_notification:
                await self.send_error(req_id, JSONRPC_INTERNAL_ERROR, f"{type(exc).__name__}: {exc}")
            return None

    async def serve(self) -> int:
        """循环读取输入流直到 EOF 或收到 shutdown 请求。"""
        if self.reader is None:
            return 0
        while not self._shutdown_requested:
            raw = await self.reader.readline()
            if not raw:
                break
            line = raw.decode("utf-8", "replace") if isinstance(raw, (bytes, bytearray)) else str(raw)
            await self.handle_line(line)
        if self._active_prompt_task and not self._active_prompt_task.done():
            await self._active_prompt_task
        return 0


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.cli",
        description="CodeHive 无头命令行与 JSON-RPC 2.0 代理运行时",
    )
    parser.add_argument("-p", "--print", dest="prompt", default=None, help="无头单次执行提示词（传 '-' 从标准输入读取）")
    parser.add_argument("--mode", choices=("print", "jsonrpc"), default="print", help="运行模式：print | jsonrpc")
    parser.add_argument("--output", choices=("text", "json"), default="text", help="print 模式输出格式：text | json（NDJSON）")
    parser.add_argument("--workspace", default=".", help="目标工作区根目录")
    parser.add_argument("--provider", default="openai", help="模型供应商 ID")
    parser.add_argument("--protocol", default="openai", help="线协议（openai|responses|anthropic|gemini|vertex|bedrock|azure）")
    parser.add_argument("--model", default="gpt-4o-mini", help="模型 ID")
    parser.add_argument("--base-url", default="", help="上游接口基础 URL")
    parser.add_argument("--api-key", default="", help="API Key（建议优先通过环境变量传入）")
    parser.add_argument("--approval-mode", choices=("ask", "auto", "full"), default="auto", help="工具审批策略")
    parser.add_argument("--max-turns", type=int, default=16, help="最大工具轮次上限")
    parser.add_argument("--no-extensions", action="store_true", help="禁用默认扩展加载")
    parser.add_argument("--no-codemode", action="store_true", help="禁用 Codemode 脚本编排工具")
    return parser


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
            out.write(serialize_ndjson_event(ev) + "\n")
            out.flush()
            if ev.get("type") == "error":
                had_error = True
            elif ev.get("type") == "done" and ev.get("aborted"):
                aborted = True
        return 1 if (had_error or aborted) else 0

    result = await sdk.run_prompt(prompt)
    if result.text:
        out.write(result.text.rstrip("\n") + "\n")
        out.flush()
    if not result.ok:
        msg = result.error or ("Aborted" if result.aborted else "Execution failed")
        err.write(msg + "\n")
        err.flush()
        return 1
    return 0


async def _async_main(argv: Sequence[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(list(argv) if argv is not None else None)

    sdk = CodeHiveSDK(
        SDKConfig(
            workspace_path=args.workspace,
            provider=args.provider,
            protocol=args.protocol,
            model=args.model,
            base_url=args.base_url,
            api_key=args.api_key,
            approval_mode=args.approval_mode,
            max_turns=args.max_turns,
            enable_extensions=not args.no_extensions,
            enable_codemode=not args.no_codemode,
        )
    )

    if args.mode == "jsonrpc":
        loop = asyncio.get_running_loop()
        reader = asyncio.StreamReader()
        protocol = asyncio.StreamReaderProtocol(reader)
        await loop.connect_read_pipe(lambda: protocol, sys.stdin)
        server = JsonRpcServer(sdk, reader=reader, writer=sys.stdout)
        return await server.serve()

    if args.prompt is None:
        parser.error("print 模式必须传入 -p/--print 或切换 --mode jsonrpc")

    prompt_text = sys.stdin.read() if args.prompt == "-" else str(args.prompt)
    return await run_print_mode(sdk, prompt_text, output_format=args.output)


def main(argv: Sequence[str] | None = None) -> int:
    return asyncio.run(_async_main(argv))


if __name__ == "__main__":
    raise SystemExit(main())
