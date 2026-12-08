"""Codemode 脚本化工具编排运行时与隔离双进程沙箱（#27）。

采用“宿主 AST 静态门控 + 独立受限子进程（``python -I -S``）+ stdio JSON-RPC”架构：
1. 脚本绝不在宿主 FastAPI/Agent 进程内 ``exec()``，也不接触任何宿主标准库模块或上下文对象；
2. AST 静态校验拒绝双下划线/单下划线内部属性、帧内省（``gi_frame``/``cr_frame`` 等）、
   ``str.format``/``format_map`` 反射链、``CancelledError`` 捕获与非白名单导入；
3. 子进程运行在脱敏后的最小环境变量下，仅暴露受限纯计算门面（不含 ``asyncio.create_subprocess_*``、
   ``sys``、``codecs`` 等），所有工具调用必须回穿宿主守卫链并在入沙箱前完成 ``redact_secrets``；
4. 支持 ``abort_event`` 与硬墙钟超时即时 ``kill()`` 强杀，同步死循环或恶意 ``re`` 回溯不会阻塞主事件循环；
5. ``tools.batch()`` 限制最大批次数，且所有非只读工具强制串行执行，避免审批与状态竞态。
"""

from __future__ import annotations

import ast
import asyncio
import itertools
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from app.core.security import redact_secrets

MAX_SCRIPT_BYTES = 32 * 1024
MAX_AST_NODES = 1000
MAX_STDOUT_CHARS = 8000
MAX_RESULT_CHARS = 16000
MAX_WIRE_LINE_BYTES = 2 * 1024 * 1024
MAX_BATCH_CALLS = 50
DEFAULT_MAX_TOOL_CALLS = 25
DEFAULT_TIMEOUT_S = 30.0
MAX_TIMEOUT_S = 120.0

ALLOWED_IMPORTS: frozenset[str] = frozenset(
    {
        "json",
        "re",
        "math",
        "collections",
        "itertools",
        "functools",
        "statistics",
        "datetime",
        "asyncio",
    }
)

FORBIDDEN_NAMES: frozenset[str] = frozenset(
    {
        "eval",
        "exec",
        "compile",
        "open",
        "__import__",
        "getattr",
        "setattr",
        "delattr",
        "hasattr",
        "globals",
        "locals",
        "vars",
        "dir",
        "input",
        "breakpoint",
        "memoryview",
        "type",
        "object",
        "exit",
        "quit",
        "BaseException",
        "CancelledError",
        "KeyboardInterrupt",
        "SystemExit",
    }
)

FORBIDDEN_ATTRS: frozenset[str] = frozenset(
    {
        "gi_frame",
        "gi_code",
        "gi_yieldfrom",
        "cr_frame",
        "cr_code",
        "cr_await",
        "ag_frame",
        "ag_code",
        "ag_await",
        "f_back",
        "f_globals",
        "f_locals",
        "f_builtins",
        "f_code",
        "f_trace",
        "func_globals",
        "func_code",
        "mro",
        "tb_frame",
        "tb_next",
        "get_loop",
        "subprocess_exec",
        "subprocess_shell",
        "create_connection",
        "create_server",
        "create_datagram_endpoint",
        "create_unix_connection",
        "create_unix_server",
        "connect_read_pipe",
        "connect_write_pipe",
        "sock_connect",
        "sock_recv",
        "sock_sendall",
        "sock_accept",
        "getaddrinfo",
        "getnameinfo",
        "run_in_executor",
        "set_default_executor",
        "add_reader",
        "add_writer",
        "sendfile",
        "start_tls",
        "call_soon",
        "call_later",
        "call_at",
        "create_task",
        "create_future",
        "format",
        "format_map",
        "sys",
        "os",
        "subprocess",
        "codecs",
        "importlib",
        "builtins",
        "ctypes",
        "socket",
        "pathlib",
        "shutil",
        "tempfile",
    }
)


class CodemodeSecurityError(ValueError):
    """AST 校验或运行时安全边界拒绝执行。"""


class CodemodeLimitError(RuntimeError):
    """超出调用次数或嵌套限制。"""


def _wrap_script(code: str) -> str:
    indented = "\n".join(f"    {line}" if line else "" for line in code.splitlines())
    if not indented.strip():
        indented = "    return None"
    return f"async def __codemode_main__(tools, print):\n{indented}\n"


_SAFE_EXCEPTION_NAMES: frozenset[str] = frozenset(
    {
        "Exception",
        "ValueError",
        "TypeError",
        "KeyError",
        "IndexError",
        "RuntimeError",
        "LookupError",
        "ArithmeticError",
        "ZeroDivisionError",
        "AttributeError",
        "AssertionError",
        "OSError",
        "TimeoutError",
        "StopIteration",
        "StopAsyncIteration",
        "UnicodeError",
        "OverflowError",
        "NotImplementedError",
    }
)


def _is_disallowed_exception_type(node: ast.expr | None) -> bool:
    if node is None:
        return True
    if isinstance(node, ast.Name):
        return node.id not in _SAFE_EXCEPTION_NAMES
    if isinstance(node, ast.Tuple):
        return not node.elts or any(_is_disallowed_exception_type(elt) for elt in node.elts)
    return True


def validate_codemode_script(code: str) -> list[str]:
    """对 Codemode 脚本做 AST 静态安全校验，返回违规描述列表（空表示通过）。"""
    raw = str(code or "")
    if not raw.strip():
        return ["脚本内容为空"]
    if len(raw.encode("utf-8")) > MAX_SCRIPT_BYTES:
        return [f"脚本超过最大长度限制（>{MAX_SCRIPT_BYTES} 字节）"]

    wrapped = _wrap_script(raw)
    try:
        tree = ast.parse(wrapped, mode="exec")
    except SyntaxError as exc:
        lineno = max(1, int(exc.lineno or 1) - 1)
        return [f"Python 语法错误（第 {lineno} 行）: {exc.msg}"]

    issues: list[str] = []
    node_count = 0
    for node in ast.walk(tree):
        node_count += 1
        if node_count > MAX_AST_NODES:
            issues.append(f"AST 节点数超过上限（>{MAX_AST_NODES}）")
            break

        if isinstance(node, ast.Import):
            for alias in node.names:
                top_mod = alias.name.split(".", 1)[0]
                if top_mod not in ALLOWED_IMPORTS or "." in alias.name:
                    issues.append(f"禁止导入非白名单模块: {alias.name}")
                if alias.asname and (
                    alias.asname.startswith("_")
                    or alias.asname in FORBIDDEN_NAMES
                    or alias.asname in FORBIDDEN_ATTRS
                ):
                    issues.append(f"禁止使用受限导入别名: {alias.asname}")
        elif isinstance(node, ast.ImportFrom):
            mod = (node.module or "").split(".", 1)[0]
            if (
                node.level > 0
                or not node.module
                or "." in node.module
                or mod not in ALLOWED_IMPORTS
            ):
                issues.append(f"禁止导入非白名单模块: {node.module or '.'}")
            for alias in node.names:
                if alias.name == "*":
                    issues.append("禁止使用通配符导入 (*)")
                elif (
                    alias.name.startswith("_")
                    or alias.name in FORBIDDEN_NAMES
                    or alias.name in FORBIDDEN_ATTRS
                ):
                    issues.append(f"禁止导入受限成员: {alias.name}")
                if alias.asname and (
                    alias.asname.startswith("_")
                    or alias.asname in FORBIDDEN_NAMES
                    or alias.asname in FORBIDDEN_ATTRS
                ):
                    issues.append(f"禁止使用受限导入别名: {alias.asname}")
        elif isinstance(node, ast.MatchClass):
            issues.append("禁止使用类模式匹配 (MatchClass)")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("_") or node.attr.endswith("__"):
                issues.append(f"禁止访问下划线内部属性: {node.attr}")
            elif node.attr in FORBIDDEN_ATTRS:
                issues.append(f"禁止访问受限属性: {node.attr}")
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES:
                issues.append(f"禁止使用受限内建标识符: {node.id}")
            elif node.id != "__codemode_main__" and (
                node.id.startswith("__") or node.id.endswith("__")
            ):
                issues.append(f"禁止使用双下划线标识符: {node.id}")
        elif isinstance(node, ast.ExceptHandler):
            if _is_disallowed_exception_type(node.type):
                issues.append("禁止捕获裸 except 或非白名单异常类型")
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            issues.append("禁止使用 global / nonlocal 声明")

    return issues


def _parse_tool_output(res: Any) -> Any:
    """将已脱敏的工具结果转换为脚本更易处理的 dict / str。"""
    raw_content = str(getattr(res, "content", "") or "")
    content = redact_secrets(raw_content)
    is_error = bool(getattr(res, "is_error", False))
    try:
        parsed = json.loads(content)
        if isinstance(parsed, dict):
            if "ok" not in parsed:
                parsed = {**parsed, "ok": not is_error}
            return parsed
        return {"ok": not is_error, "data": parsed}
    except (json.JSONDecodeError, TypeError):
        return {"ok": not is_error, "content": content, "is_error": is_error}


class _NamedToolCallable:
    def __init__(self, proxy: CodemodeToolsProxy, name: str) -> None:
        self._proxy = proxy
        self._name = name

    async def __call__(self, **kwargs: Any) -> Any:
        return await self._proxy.call(self._name, **kwargs)


class CodemodeToolsProxy:
    """宿主侧直调工具门面（供单元测试或内部批处理计数与限额复用）。"""

    def __init__(
        self,
        *,
        invoker: Callable[[str, dict[str, Any]], Awaitable[Any]],
        available_tools: Callable[[], list[dict[str, Any]]] | None = None,
        is_read_only: Callable[[str], bool] | None = None,
        max_calls: int = DEFAULT_MAX_TOOL_CALLS,
    ) -> None:
        self._invoker = invoker
        self._available_tools = available_tools
        self._is_read_only = is_read_only
        self._max_calls = max(1, int(max_calls))
        self._write_lock = asyncio.Lock()
        self._read_sem = asyncio.Semaphore(8)
        self.calls_count = 0
        self.errors_count = 0
        self.tools_used: list[str] = []

    def list(self) -> list[dict[str, Any]]:
        if self._available_tools is None:
            return []
        items = self._available_tools()
        return [item for item in items if item.get("name") != "run_codemode"]

    async def call(self, name: str, /, **kwargs: Any) -> Any:
        tool_name = str(name or "").strip()
        if not tool_name:
            raise ValueError("tool name must not be empty")
        if tool_name == "run_codemode":
            raise CodemodeSecurityError("禁止在 Codemode 脚本内递归调用 run_codemode")
        if self.calls_count >= self._max_calls:
            raise CodemodeLimitError(f"超出 Codemode 单次最大工具调用次数上限（{self._max_calls}）")
        self.calls_count += 1
        if tool_name not in self.tools_used:
            self.tools_used.append(tool_name)

        ro = bool(self._is_read_only(tool_name)) if self._is_read_only is not None else False
        if ro:
            async with self._read_sem:
                res = await self._invoker(tool_name, dict(kwargs))
        else:
            # 非只读/未知工具强制串行，防止审批交互或检查点并发竞态。
            async with self._write_lock:
                res = await self._invoker(tool_name, dict(kwargs))
        if bool(getattr(res, "is_error", False)):
            self.errors_count += 1
        return _parse_tool_output(res)

    async def batch(
        self,
        calls: Iterable[Mapping[str, Any]],
        *,
        max_concurrency: int = 4,
    ) -> list[Any]:
        batch_cap = min(MAX_BATCH_CALLS, max(1, self._max_calls))
        spec_list = list(itertools.islice(calls, batch_cap + 1))
        if len(spec_list) > batch_cap:
            raise CodemodeLimitError(f"单次 batch 调用条数超过上限（{batch_cap}）")

        sem = asyncio.Semaphore(max(1, min(int(max_concurrency), 8)))

        async def _one(spec: Mapping[str, Any]) -> Any:
            if not isinstance(spec, Mapping):
                raise ValueError("batch 中的每一项必须为包含 name/arguments 的字典")
            name = str(spec.get("name") or spec.get("tool") or "").strip()
            raw_args = spec.get("arguments")
            if raw_args is None:
                raw_args = spec.get("args")
            args = dict(raw_args) if isinstance(raw_args, Mapping) else {}
            async with sem:
                return await self.call(name, **args)

        return list(await asyncio.gather(*(_one(item) for item in spec_list)))

    def __getattr__(self, name: str) -> Any:
        if name.startswith("_"):
            raise AttributeError(name)
        return _NamedToolCallable(self, name)


def _truncate_text(text: str, limit: int) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    return text[:limit] + f"\n... [truncated {len(text) - limit} chars]", True


def _build_sandbox_env() -> dict[str, str]:
    """构建脱敏的最小子进程环境变量，绝不透传宿主机 API Key 或密钥。"""
    env: dict[str, str] = {
        "PYTHONNOUSERSITE": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONUTF8": "1",
        "PYTHONIOENCODING": "utf-8",
    }
    py_dir = str(Path(sys.executable).resolve().parent)
    if py_dir:
        env["PATH"] = py_dir
    if os.name == "nt":
        for key in ("SYSTEMROOT", "WINDIR", "COMSPEC"):
            val = os.environ.get(key)
            if val:
                env[key] = val
    return env


def _kill_process_tree(proc: asyncio.subprocess.Process) -> None:
    """尽最大努力立刻强杀沙箱子进程及其整个进程组/进程树。"""
    if proc.returncode is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=2,
                check=False,
            )
        except Exception:
            pass
    else:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            return
        except Exception:
            pass
    if proc.returncode is None:
        try:
            proc.kill()
        except ProcessLookupError:
            return
        except Exception:
            pass


# 独立沙箱子进程引导代码：严格只注入安全门面与 stdio JSON-RPC 代理，
# 不向脚本命名空间或函数 __globals__ 暴露原始 os/sys/asyncio/subprocess 等宿主机模块。
_WORKER_BOOTSTRAP = r"""
def _bootstrap():
    import asyncio as _asyncio
    import collections as _collections
    import datetime as _datetime
    import functools as _functools
    import io as _io
    import itertools as _itertools
    import json as _json
    import math as _math
    import os as _os
    import re as _re
    import statistics as _statistics
    import sys as _sys
    import threading as _threading
    from types import SimpleNamespace as _NS

    try:
        import resource as _resource
        _soft, _hard = _resource.getrlimit(_resource.RLIMIT_AS)
        _cap = 512 * 1024 * 1024
        if _soft == _resource.RLIM_INFINITY or _soft > _cap:
            _resource.setrlimit(_resource.RLIMIT_AS, (_cap, _hard))
    except Exception:
        pass

    _RPC_IN = _sys.stdin.buffer
    _RPC_OUT = _os.fdopen(_os.dup(1), "w", encoding="utf-8", buffering=1)
    _OUT_LOCK = _threading.Lock()
    _SINK = _io.StringIO()
    _sys.stdout = _SINK
    _sys.stderr = _SINK

    _compile = compile
    _exec = exec
    _type = type
    _asyncio_run = _asyncio.run
    _asyncio_gather = _asyncio.gather
    _asyncio_Semaphore = _asyncio.Semaphore
    _json_loads = _json.loads
    _json_dumps = _json.dumps
    _islice = _itertools.islice
    _Thread = _threading.Thread

    def _rpc_send(payload):
        line = _json_dumps(payload, ensure_ascii=False, default=str)
        with _OUT_LOCK:
            _RPC_OUT.write(line + "\n")
            _RPC_OUT.flush()

    def _build_safe_modules():
        # 封装 gather 为纯协程函数，避免返回绑定真实运行循环的 Future（防止 .get_loop() 逃逸）。
        async def _safe_gather(*aws, return_exceptions=False):
            return await _asyncio_gather(*aws, return_exceptions=return_exceptions)

        _safe_asyncio = _NS(
            gather=_safe_gather,
            sleep=_asyncio.sleep,
            wait_for=_asyncio.wait_for,
            Lock=_asyncio.Lock,
            Semaphore=_asyncio.Semaphore,
            Event=_asyncio.Event,
            Queue=_asyncio.Queue,
        )
        _safe_json = _NS(
            loads=_json.loads,
            dumps=_json.dumps,
            JSONDecodeError=_json.JSONDecodeError,
        )
        _safe_re = _NS(
            compile=_re.compile,
            match=_re.match,
            search=_re.search,
            fullmatch=_re.fullmatch,
            findall=_re.findall,
            finditer=_re.finditer,
            sub=_re.sub,
            subn=_re.subn,
            split=_re.split,
            escape=_re.escape,
            IGNORECASE=_re.IGNORECASE,
            MULTILINE=_re.MULTILINE,
            DOTALL=_re.DOTALL,
        )
        _safe_math = _NS(**{k: getattr(_math, k) for k in dir(_math) if not k.startswith("_")})
        _safe_collections = _NS(
            Counter=_collections.Counter,
            defaultdict=_collections.defaultdict,
            deque=_collections.deque,
            OrderedDict=_collections.OrderedDict,
        )
        _safe_itertools = _NS(
            chain=_itertools.chain,
            islice=_itertools.islice,
            groupby=_itertools.groupby,
            product=_itertools.product,
            combinations=_itertools.combinations,
            permutations=_itertools.permutations,
            zip_longest=_itertools.zip_longest,
            batched=getattr(_itertools, "batched", None),
        )
        _safe_functools = _NS(
            partial=_functools.partial,
            reduce=_functools.reduce,
            cmp_to_key=_functools.cmp_to_key,
        )
        _safe_statistics = _NS(
            mean=_statistics.mean,
            median=_statistics.median,
            mode=_statistics.mode,
            stdev=_statistics.stdev,
            variance=_statistics.variance,
        )
        _safe_datetime = _NS(
            date=_datetime.date,
            time=_datetime.time,
            datetime=_datetime.datetime,
            timedelta=_datetime.timedelta,
            timezone=_datetime.timezone,
        )
        return {
            "json": _safe_json,
            "re": _safe_re,
            "math": _safe_math,
            "collections": _safe_collections,
            "itertools": _safe_itertools,
            "functools": _safe_functools,
            "statistics": _safe_statistics,
            "datetime": _safe_datetime,
            "asyncio": _safe_asyncio,
        }

    _SAFE_MODS = _build_safe_modules()

    def _safe_import(name, globals_=None, locals_=None, fromlist=(), level=0):
        if level != 0:
            raise ValueError("禁止相对导入")
        top = str(name or "").split(".", 1)[0]
        if top not in _SAFE_MODS or "." in str(name or ""):
            raise ValueError(f"禁止导入非白名单模块: {name}")
        return _SAFE_MODS[top]

    def _make_builtins():
        return {
            "__import__": _safe_import,
            "len": len,
            "range": range,
            "enumerate": enumerate,
            "zip": zip,
            "map": map,
            "filter": filter,
            "sorted": sorted,
            "reversed": reversed,
            "min": min,
            "max": max,
            "sum": sum,
            "abs": abs,
            "round": round,
            "any": any,
            "all": all,
            "bool": bool,
            "int": int,
            "float": float,
            "str": str,
            "list": list,
            "dict": dict,
            "set": set,
            "tuple": tuple,
            "isinstance": isinstance,
            "Exception": Exception,
            "ValueError": ValueError,
            "TypeError": TypeError,
            "KeyError": KeyError,
            "IndexError": IndexError,
            "RuntimeError": RuntimeError,
            "LookupError": LookupError,
            "ArithmeticError": ArithmeticError,
            "ZeroDivisionError": ZeroDivisionError,
            "AttributeError": AttributeError,
            "AssertionError": AssertionError,
            "OSError": OSError,
            "TimeoutError": TimeoutError,
            "StopIteration": StopIteration,
            "StopAsyncIteration": StopAsyncIteration,
            "UnicodeError": UnicodeError,
            "OverflowError": OverflowError,
            "NotImplementedError": NotImplementedError,
            "True": True,
            "False": False,
            "None": None,
        }

    class _RemoteToolsProxy:
        def __init__(self, loop, tool_list, max_calls, batch_cap):
            self._loop = loop
            self._tools = list(tool_list)
            self._max_calls = max_calls
            self._batch_cap = batch_cap
            self._calls = 0
            self._req_seq = 0
            self._pending = {}

        def _resolve(self, req_id, msg):
            fut = self._pending.pop(req_id, None)
            if fut is not None and not fut.done():
                if msg.get("exc_type") == "limit":
                    fut.set_exception(RuntimeError(msg.get("error") or "超出调用上限"))
                elif msg.get("exc_type") == "security":
                    fut.set_exception(ValueError(msg.get("error") or "安全策略拒绝"))
                elif msg.get("exc_type") == "error":
                    fut.set_exception(RuntimeError(msg.get("error") or "工具调用失败"))
                else:
                    fut.set_result(msg.get("value"))

        def list(self):
            return [dict(item) for item in self._tools if item.get("name") != "run_codemode"]

        async def call(self, name, /, **kwargs):
            tool_name = str(name or "").strip()
            if not tool_name:
                raise ValueError("tool name must not be empty")
            if tool_name == "run_codemode":
                raise ValueError("禁止在 Codemode 脚本内递归调用 run_codemode")
            if self._calls >= self._max_calls:
                raise RuntimeError(f"超出 Codemode 单次最大工具调用次数上限（{self._max_calls}）")
            self._calls += 1
            self._req_seq += 1
            req_id = self._req_seq
            fut = self._loop.create_future()
            self._pending[req_id] = fut
            _rpc_send({"type": "tool_call", "id": req_id, "name": tool_name, "arguments": dict(kwargs)})
            return await fut

        async def batch(self, calls, *, max_concurrency=4):
            spec_list = list(_islice(calls, self._batch_cap + 1))
            if len(spec_list) > self._batch_cap:
                raise RuntimeError(f"单次 batch 调用条数超过上限（{self._batch_cap}）")
            sem = _asyncio_Semaphore(max(1, min(int(max_concurrency), 8)))
            async def _one(spec):
                if not isinstance(spec, dict):
                    raise ValueError("batch 中的每一项必须为包含 name/arguments 的字典")
                name = str(spec.get("name") or spec.get("tool") or "").strip()
                raw_args = spec.get("arguments")
                if raw_args is None:
                    raw_args = spec.get("args")
                args = dict(raw_args) if isinstance(raw_args, dict) else {}
                async with sem:
                    return await self.call(name, **args)
            return list(await _asyncio_gather(*(_one(item) for item in spec_list)))

        def __getattr__(self, name):
            if name.startswith("_"):
                raise AttributeError(name)
            proxy = self
            async def _fn(**kwargs):
                return await proxy.call(name, **kwargs)
            return _fn

    async def _run():
        init_raw = _RPC_IN.readline()
        if not init_raw:
            return
        init = _json_loads(init_raw.decode("utf-8"))
        if not isinstance(init, dict):
            return
        code = init["code"]
        tools_meta = init.get("tools") or []
        max_calls = int(init.get("max_calls") or 25)
        batch_cap = int(init.get("batch_cap") or 25)
        max_stdout = int(init.get("max_stdout_chars") or 8000)

        loop = _asyncio.get_running_loop()
        proxy = _RemoteToolsProxy(loop, tools_meta, max_calls, batch_cap)

        def _reader():
            while True:
                raw = _RPC_IN.readline()
                if not raw:
                    break
                try:
                    msg = _json_loads(raw.decode("utf-8"))
                except Exception:
                    continue
                if not isinstance(msg, dict):
                    continue
                if msg.get("type") == "tool_result":
                    req_id = msg.get("id")
                    loop.call_soon_threadsafe(proxy._resolve, req_id, msg)

        _t = _Thread(target=_reader, daemon=True)
        _t.start()

        stdout_parts = []
        stdout_len = 0
        stdout_truncated = False

        def _safe_print(*args, sep=" ", end="\n"):
            nonlocal stdout_len, stdout_truncated
            if stdout_truncated:
                return
            piece = str(sep).join(str(a) for a in args) + str(end)
            remain = max_stdout - stdout_len
            if remain <= 0:
                stdout_truncated = True
                return
            if len(piece) > remain:
                stdout_parts.append(piece[:remain])
                stdout_len += remain
                stdout_truncated = True
            else:
                stdout_parts.append(piece)
                stdout_len += len(piece)

        ns = {"__builtins__": _make_builtins()}
        compiled = _compile(code, "<codemode>", "exec")
        _exec(compiled, ns, ns)
        entry = ns["__codemode_main__"]
        ok = True
        err = ""
        result = None
        try:
            result = await entry(proxy, _safe_print)
        except Exception as exc:
            ok = False
            err = f"{_type(exc).__name__}: {exc}"

        stdout_str = "".join(stdout_parts)
        if stdout_truncated:
            stdout_str += "\n... [stdout truncated]"
        _rpc_send({
            "type": "done",
            "ok": ok,
            "error": err,
            "result": result,
            "stdout": stdout_str,
            "stdout_truncated": stdout_truncated,
        })

    # 在执行任何脚本代码前清空模块全局命名空间，阻断通过函数 __globals__ 接触真实模块。
    _g = globals()
    for _k in list(_g):
        if _k not in ("__name__", "__package__"):
            _g.pop(_k, None)
    _g["__builtins__"] = _make_builtins()

    _asyncio_run(_run())

_bootstrap()
"""


async def execute_codemode(
    code: str,
    *,
    invoker: Callable[[str, dict[str, Any]], Awaitable[Any]],
    available_tools: Callable[[], list[dict[str, Any]]] | None = None,
    is_read_only: Callable[[str], bool] | None = None,
    abort_event: asyncio.Event | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    max_calls: int = DEFAULT_MAX_TOOL_CALLS,
    max_output_chars: int = MAX_RESULT_CHARS,
) -> dict[str, Any]:
    """在独立隔离子进程沙箱中执行 Codemode 脚本并受控桥接工具调用。"""
    started = time.perf_counter()
    issues = validate_codemode_script(code)
    if issues:
        return {
            "ok": False,
            "error": "; ".join(issues),
            "issues": issues,
            "result": None,
            "stdout": "",
            "stats": {
                "calls": 0,
                "errors": 0,
                "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                "tools_used": [],
            },
        }

    eff_timeout = max(0.2, min(float(timeout_s or DEFAULT_TIMEOUT_S), MAX_TIMEOUT_S))
    eff_max_calls = max(1, int(max_calls or DEFAULT_MAX_TOOL_CALLS))
    batch_cap = min(MAX_BATCH_CALLS, eff_max_calls)

    if abort_event is not None and abort_event.is_set():
        return {
            "ok": False,
            "error": "Codemode 执行已取消",
            "result": None,
            "stdout": "",
            "truncated": False,
            "stats": {
                "calls": 0,
                "errors": 0,
                "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                "tools_used": [],
            },
        }

    raw_tools = available_tools() if available_tools is not None else []
    filtered_tools = [dict(t) for t in raw_tools if t.get("name") != "run_codemode"]

    spawn_kwargs: dict[str, Any] = {}
    if os.name == "nt":
        spawn_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        spawn_kwargs["start_new_session"] = True

    proc = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-S",
        "-c",
        _WORKER_BOOTSTRAP,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        env=_build_sandbox_env(),
        limit=MAX_WIRE_LINE_BYTES,
        **spawn_kwargs,
    )
    assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None

    init_line = json.dumps(
        {
            "code": _wrap_script(code),
            "tools": filtered_tools,
            "max_calls": eff_max_calls,
            "batch_cap": batch_cap,
            "max_stdout_chars": MAX_STDOUT_CHARS,
        },
        ensure_ascii=False,
    )
    proc.stdin.write((init_line + "\n").encode("utf-8"))
    await proc.stdin.drain()

    calls_count = 0
    errors_count = 0
    tools_used: list[str] = []
    write_lock = asyncio.Lock()
    read_sem = asyncio.Semaphore(8)
    stdin_write_lock = asyncio.Lock()
    child_tasks: set[asyncio.Task[None]] = set()

    async def _send_rpc(payload: dict[str, Any]) -> None:
        if proc.stdin is None or proc.stdin.is_closing() or proc.returncode is not None:
            return
        line = (json.dumps(payload, ensure_ascii=False, default=str) + "\n").encode("utf-8")
        async with stdin_write_lock:
            try:
                proc.stdin.write(line)
                await proc.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, ProcessLookupError):
                pass

    async def _handle_tool_call(req_id: Any, tool_name: str, args: dict[str, Any]) -> None:
        nonlocal calls_count, errors_count
        if not tool_name:
            await _send_rpc(
                {
                    "type": "tool_result",
                    "id": req_id,
                    "exc_type": "security",
                    "error": "tool name must not be empty",
                }
            )
            return
        if tool_name == "run_codemode":
            await _send_rpc(
                {
                    "type": "tool_result",
                    "id": req_id,
                    "exc_type": "security",
                    "error": "禁止在 Codemode 脚本内递归调用 run_codemode",
                }
            )
            return
        if calls_count >= eff_max_calls:
            await _send_rpc(
                {
                    "type": "tool_result",
                    "id": req_id,
                    "exc_type": "limit",
                    "error": f"超出 Codemode 单次最大工具调用次数上限（{eff_max_calls}）",
                }
            )
            return
        calls_count += 1
        if tool_name not in tools_used:
            tools_used.append(tool_name)

        try:
            ro = bool(is_read_only(tool_name)) if is_read_only is not None else False
            if ro:
                async with read_sem:
                    res = await invoker(tool_name, args)
            else:
                # 所有非只读/未知工具在宿主侧同样加锁串行，防止审批或写状态并发竞争。
                async with write_lock:
                    res = await invoker(tool_name, args)
            if bool(getattr(res, "is_error", False)):
                errors_count += 1
            parsed = _parse_tool_output(res)
            await _send_rpc({"type": "tool_result", "id": req_id, "value": parsed})
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            errors_count += 1
            await _send_rpc(
                {
                    "type": "tool_result",
                    "id": req_id,
                    "exc_type": "error",
                    "error": redact_secrets(f"{type(exc).__name__}: {exc}"),
                }
            )

    raw_result: Any = None
    stdout_text = ""
    stdout_truncated = False
    error_msg = ""
    ok = True
    deadline = time.monotonic() + eff_timeout

    async def _abort_waiter() -> None:
        if abort_event is None:
            await asyncio.sleep(eff_timeout + 60.0)
            return
        await abort_event.wait()

    abort_task: asyncio.Task[None] | None = None
    try:
        if abort_event is not None:
            abort_task = asyncio.create_task(_abort_waiter())

        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError()
            read_task = asyncio.create_task(proc.stdout.readline())
            wait_set: set[asyncio.Task[Any]] = {read_task}
            if abort_task is not None and not abort_task.done():
                wait_set.add(abort_task)

            done, _ = await asyncio.wait(
                wait_set, timeout=remaining, return_when=asyncio.FIRST_COMPLETED
            )
            if not done:
                read_task.cancel()
                raise TimeoutError()
            if abort_task is not None and abort_task in done:
                read_task.cancel()
                ok = False
                error_msg = "Codemode 执行已被中断"
                _kill_process_tree(proc)
                break

            try:
                raw_line = read_task.result()
            except ValueError:
                ok = False
                error_msg = "Codemode 沙箱输出帧超过单行长度上限"
                _kill_process_tree(proc)
                break

            if not raw_line:
                try:
                    raw_err = await asyncio.wait_for(proc.stderr.read(65536), timeout=2.0)
                    stderr_tail = raw_err.decode("utf-8", errors="replace").strip()
                except TimeoutError:
                    stderr_tail = ""
                ok = False
                error_msg = stderr_tail or "Codemode 沙箱进程意外退出"
                _kill_process_tree(proc)
                break

            try:
                msg = json.loads(raw_line.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                ok = False
                error_msg = f"Codemode 沙箱协议解析失败: {exc}"
                _kill_process_tree(proc)
                break

            if not isinstance(msg, dict):
                ok = False
                error_msg = "Codemode 沙箱协议帧必须为 JSON 对象"
                _kill_process_tree(proc)
                break

            msg_type = msg.get("type")
            if msg_type == "tool_call":
                req_id = msg.get("id")
                t_name = str(msg.get("name") or "").strip()
                t_args = msg.get("arguments")
                args_dict = dict(t_args) if isinstance(t_args, Mapping) else {}
                task = asyncio.create_task(_handle_tool_call(req_id, t_name, args_dict))
                child_tasks.add(task)
                task.add_done_callback(child_tasks.discard)
                continue
            if msg_type == "done":
                ok = bool(msg.get("ok", True))
                error_msg = str(msg.get("error") or "")
                raw_result = msg.get("result")
                stdout_text = str(msg.get("stdout") or "")
                stdout_truncated = bool(msg.get("stdout_truncated", False))
                break
    except TimeoutError:
        ok = False
        error_msg = f"Codemode 脚本执行超时（>{eff_timeout:g}s）"
        _kill_process_tree(proc)
    except asyncio.CancelledError:
        _kill_process_tree(proc)
        raise
    finally:
        if abort_task is not None and not abort_task.done():
            abort_task.cancel()
        for t in list(child_tasks):
            if not t.done():
                t.cancel()
        if child_tasks:
            await asyncio.gather(*child_tasks, return_exceptions=True)
        try:
            if proc.stdin and not proc.stdin.is_closing():
                proc.stdin.close()
        except Exception:
            pass
        if proc.returncode is None:
            try:
                await asyncio.wait_for(proc.wait(), timeout=0.5)
            except TimeoutError:
                _kill_process_tree(proc)
                try:
                    await asyncio.wait_for(proc.wait(), timeout=2.0)
                except Exception:
                    pass
            except Exception:
                _kill_process_tree(proc)

    stdout_final, extra_clip = _truncate_text(redact_secrets(stdout_text), MAX_STDOUT_CHARS)
    stdout_truncated = stdout_truncated or extra_clip

    serialized_result: Any = raw_result
    result_truncated = False
    try:
        dumped = json.dumps(raw_result, ensure_ascii=False, default=str)
        redacted_dumped = redact_secrets(dumped)
        if len(redacted_dumped) > max_output_chars:
            clipped, result_truncated = _truncate_text(redacted_dumped, max_output_chars)
            serialized_result = clipped
        else:
            serialized_result = json.loads(redacted_dumped)
    except Exception:
        clipped, result_truncated = _truncate_text(
            redact_secrets(str(raw_result)), max_output_chars
        )
        serialized_result = clipped

    return {
        "ok": ok,
        "result": serialized_result,
        "stdout": stdout_final,
        "error": redact_secrets(error_msg) if error_msg else "",
        "truncated": bool(stdout_truncated or result_truncated),
        "stats": {
            "calls": calls_count,
            "errors": errors_count,
            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            "tools_used": tools_used,
        },
    }
