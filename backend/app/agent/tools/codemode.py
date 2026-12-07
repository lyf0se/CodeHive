"""Codemode 脚本化工具编排运行时与 AST 沙箱（#27）。

允许模型在一个受控的异步 Python 沙箱中编写编排脚本（支持 ``await tools.<name>(...)``、
``await tools.call(...)`` 与 ``await tools.batch(...)`` 并发批量调用），把中间聚合、过滤与
多步骤循环留在沙箱内完成，只把精炼后的最终结果和统计信息回传模型上下文。

安全防线：
1. AST 静态校验：白名单模块导入、禁用双下划线属性访问、禁用 ``eval/exec/open/getattr`` 等危险内建；
2. 嵌套工具调用严禁绕过平台守卫：所有 ``tools.*`` 调用均经 ``_execute_single_tool`` 管线
   （Schema 校验 → 扩展守卫/审批 → 工具执行 → 结果钩子与密钥脱敏）；
3. 禁止递归调用 ``run_codemode`` 自身；限制调用步数上限、总字节与超时时间。
"""

from __future__ import annotations

import ast
import asyncio
import collections
import datetime
import functools
import io
import itertools
import json
import math
import re
import statistics
import time
from collections.abc import Awaitable, Callable, Iterable, Mapping
from typing import Any

from app.core.security import redact_secrets

MAX_SCRIPT_BYTES = 32 * 1024
MAX_AST_NODES = 1000
MAX_STDOUT_CHARS = 8000
MAX_RESULT_CHARS = 16000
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

_ALLOWED_MODULE_OBJS: dict[str, Any] = {
    "json": json,
    "re": re,
    "math": math,
    "collections": collections,
    "itertools": itertools,
    "functools": functools,
    "statistics": statistics,
    "datetime": datetime,
    "asyncio": asyncio,
}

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
                if top_mod not in ALLOWED_IMPORTS:
                    issues.append(f"禁止导入非白名单模块: {alias.name}")
        elif isinstance(node, ast.ImportFrom):
            mod = (node.module or "").split(".", 1)[0]
            if node.level > 0 or mod not in ALLOWED_IMPORTS:
                issues.append(f"禁止导入非白名单模块: {node.module or '.'}")
        elif isinstance(node, ast.Attribute):
            if node.attr.startswith("__") or node.attr.endswith("__"):
                issues.append(f"禁止访问双下划线属性: {node.attr}")
        elif isinstance(node, ast.Name):
            if node.id in FORBIDDEN_NAMES:
                issues.append(f"禁止使用受限内建标识符: {node.id}")
            elif (
                node.id != "__codemode_main__"
                and (node.id.startswith("__") or node.id.endswith("__"))
            ):
                issues.append(f"禁止使用双下划线标识符: {node.id}")
        elif isinstance(node, ast.ExceptHandler):
            if node.type is None:
                issues.append("禁止使用裸 except:（防止吞掉取消/超时信号）")
            elif isinstance(node.type, ast.Name) and node.type.id == "BaseException":
                issues.append("禁止捕获 BaseException")
        elif isinstance(node, (ast.Global, ast.Nonlocal)):
            issues.append("禁止使用 global / nonlocal 声明")

    return issues


def _safe_import(
    name: str,
    globals_: Any = None,
    locals_: Any = None,
    fromlist: tuple[str, ...] = (),
    level: int = 0,
) -> Any:
    if level != 0:
        raise CodemodeSecurityError("禁止相对导入")
    top = str(name or "").split(".", 1)[0]
    if top not in ALLOWED_IMPORTS:
        raise CodemodeSecurityError(f"禁止导入非白名单模块: {name}")
    return _ALLOWED_MODULE_OBJS[top]


def _safe_builtins() -> dict[str, Any]:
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
        "KeyError": KeyError,
        "RuntimeError": RuntimeError,
        "TypeError": TypeError,
        "IndexError": IndexError,
        "ZeroDivisionError": ZeroDivisionError,
        "True": True,
        "False": False,
        "None": None,
    }


def _parse_tool_output(res: Any) -> Any:
    """将工具结果转换为脚本更易处理的 dict / str。"""
    content = str(getattr(res, "content", "") or "")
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
    """向沙箱脚本暴露的受控工具编排门面。"""

    def __init__(
        self,
        *,
        invoker: Callable[[str, dict[str, Any]], Awaitable[Any]],
        available_tools: Callable[[], list[dict[str, Any]]] | None = None,
        max_calls: int = DEFAULT_MAX_TOOL_CALLS,
    ) -> None:
        self._invoker = invoker
        self._available_tools = available_tools
        self._max_calls = max(1, int(max_calls))
        self.calls_count = 0
        self.errors_count = 0
        self.tools_used: list[str] = []

    def list(self) -> list[dict[str, Any]]:
        """返回当前会话可编排的工具列表（隐藏 run_codemode 自身防递归）。"""
        if self._available_tools is None:
            return []
        items = self._available_tools()
        return [item for item in items if item.get("name") != "run_codemode"]

    async def call(self, name: str, /, **kwargs: Any) -> Any:
        """按标准管线调用单个工具。"""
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
        """受限并发批量调用工具：每项形如 ``{"name": "read_file", "arguments": {...}}``。"""
        spec_list = list(calls)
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


async def execute_codemode(
    code: str,
    *,
    invoker: Callable[[str, dict[str, Any]], Awaitable[Any]],
    available_tools: Callable[[], list[dict[str, Any]]] | None = None,
    timeout_s: float = DEFAULT_TIMEOUT_S,
    max_calls: int = DEFAULT_MAX_TOOL_CALLS,
    max_output_chars: int = MAX_RESULT_CHARS,
) -> dict[str, Any]:
    """校验并执行 Codemode 异步编排脚本，返回结构化结果与统计信息。"""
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

    proxy = CodemodeToolsProxy(
        invoker=invoker,
        available_tools=available_tools,
        max_calls=max_calls,
    )
    stdout_buf = io.StringIO()

    def _safe_print(*args: Any, sep: str = " ", end: str = "\n") -> None:
        text = sep.join(str(a) for a in args) + end
        if stdout_buf.tell() < MAX_STDOUT_CHARS * 2:
            stdout_buf.write(text)

    compiled = compile(_wrap_script(code), "<codemode>", "exec")
    ns: dict[str, Any] = {"__builtins__": _safe_builtins()}
    exec(compiled, ns, ns)
    entry_fn = ns["__codemode_main__"]

    eff_timeout = max(1.0, min(float(timeout_s or DEFAULT_TIMEOUT_S), MAX_TIMEOUT_S))
    raw_result: Any = None
    error_msg = ""
    ok = True

    try:
        raw_result = await asyncio.wait_for(entry_fn(proxy, _safe_print), timeout=eff_timeout)
    except TimeoutError:
        ok = False
        error_msg = f"Codemode 脚本执行超时（>{eff_timeout:g}s）"
    except asyncio.CancelledError:
        raise
    except Exception as exc:
        ok = False
        error_msg = f"{type(exc).__name__}: {exc}"

    stdout_text, stdout_truncated = _truncate_text(
        redact_secrets(stdout_buf.getvalue()),
        MAX_STDOUT_CHARS,
    )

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
        clipped, result_truncated = _truncate_text(redact_secrets(str(raw_result)), max_output_chars)
        serialized_result = clipped

    return {
        "ok": ok,
        "result": serialized_result,
        "stdout": stdout_text,
        "error": redact_secrets(error_msg) if error_msg else "",
        "truncated": bool(stdout_truncated or result_truncated),
        "stats": {
            "calls": proxy.calls_count,
            "errors": proxy.errors_count,
            "duration_ms": round((time.perf_counter() - started) * 1000, 2),
            "tools_used": proxy.tools_used,
        },
    }
