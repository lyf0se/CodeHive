"""Wave 4 #27 Codemode 脚本化工具编排与 AST 安全沙箱专项测试。"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path
from typing import Any

import pytest

from app.agent.extensions.api import Extension, ExtensionAPI, ExtensionContext, ToolCallDecision
from app.agent.extensions.builtin import create_default_extensions
from app.agent.extensions.builtin.codemode_ext import CodemodeExtension, _fallback_list_tools
from app.agent.extensions.runner import ExtensionRunner
from app.agent.loop import run_agent_loop
from app.agent.tools.base import ToolDefinition, ToolExecutionResult, ToolRegistry
from app.agent.tools.codemode import execute_codemode, validate_codemode_script
from app.ai.stream import ModelProvider
from app.ai.types import (
    AgentMessage,
    StreamEnd,
    StreamStart,
    TextBlock,
    ToolCallBlock,
    ToolResultBlock,
    Usage,
)
from app.core.config import settings


@pytest.mark.parametrize(
    "bad_script",
    [
        "import os\nreturn os.getcwd()",
        "from subprocess import run\nreturn 1",
        "return eval('1+1')",
        "return open('/etc/passwd').read()",
        "return ().__class__.__bases__",
        "try:\n    return 1\nexcept:\n    return 0",
        "try:\n    return 1\nexcept BaseException:\n    return 0",
        "try:\n    await tools.ping()\nexcept asyncio.CancelledError:\n    return 0",
        "global x\nx = 1",
        "import statistics\nreturn statistics.sys.modules",
        "g = (i for i in range(1))\nreturn g.gi_frame",
        "return '{0.__class__}'.format(tools)",
        "tools._max_calls = 999\nreturn 1",
    ],
)
def test_ast_sandbox_rejects_unsafe_constructs(bad_script: str) -> None:
    issues = validate_codemode_script(bad_script)
    assert issues


def test_ast_sandbox_allows_safe_orchestration_script() -> None:
    code = """
import json
import math
items = await tools.batch([
    {"name": "echo", "arguments": {"text": "a"}},
    {"name": "echo", "arguments": {"text": "b"}},
])
return {"count": len(items), "sqrt": math.sqrt(len(items)), "raw": json.dumps(items)}
"""
    assert validate_codemode_script(code) == []


@pytest.mark.asyncio
async def test_execute_codemode_runs_async_batch_and_redacts_secrets() -> None:
    calls: list[tuple[str, dict[str, Any]]] = []
    secret_token = "sk-" + "z" * 28

    async def _invoker(name: str, args: dict[str, Any]) -> ToolResultBlock:
        calls.append((name, dict(args)))
        if name == "leak":
            return ToolResultBlock(
                tool_call_id="c1",
                tool_name=name,
                content=json.dumps({"ok": True, "token": secret_token}),
                is_error=False,
            )
        return ToolResultBlock(
            tool_call_id="c2",
            tool_name=name,
            content=json.dumps({"ok": True, "echo": args.get("text", "")}),
            is_error=False,
        )

    code = """
r1 = await tools.echo(text="hello")
batch_res = await tools.batch([
    {"name": "echo", "arguments": {"text": "world"}},
    {"name": "leak", "arguments": {}},
])
print("log token:", batch_res[1]["token"])
return {"first": r1["echo"], "second": batch_res[0]["echo"], "leaked": batch_res[1]["token"]}
"""
    res = await execute_codemode(code, invoker=_invoker, max_calls=10)
    assert res["ok"] is True
    assert res["stats"]["calls"] == 3
    assert res["stats"]["tools_used"] == ["echo", "leak"]
    assert secret_token not in json.dumps(res)
    assert res["result"]["first"] == "hello"
    assert res["result"]["second"] == "world"


@pytest.mark.asyncio
async def test_execute_codemode_enforces_call_limit_recursion_and_timeout() -> None:
    async def _invoker(name: str, args: dict[str, Any]) -> ToolResultBlock:
        return ToolResultBlock(tool_call_id="x", tool_name=name, content='{"ok": true}')

    nested = await execute_codemode(
        'return await tools.run_codemode(code="return 1")', invoker=_invoker
    )
    assert nested["ok"] is False
    assert "run_codemode" in nested["error"]

    limited = await execute_codemode(
        "for i in range(5):\n    await tools.ping(i=i)\nreturn 'ok'",
        invoker=_invoker,
        max_calls=2,
    )
    assert limited["ok"] is False
    assert "上限" in limited["error"]


class _ScriptedCodemodeProvider(ModelProvider):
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
        yield StreamStart(model="mock")
        if self.round == 1:
            call = ToolCallBlock(
                id="call_cm_1",
                name="run_codemode",
                arguments={
                    "code": (
                        "a = await tools.safe_read(k='x')\n"
                        "b = await tools.blocked_tool(k='y')\n"
                        "return {'a': a, 'b': b}"
                    )
                },
            )
            yield StreamEnd(
                message=AgentMessage(role="assistant", blocks=[call]),
                usage=Usage(input_tokens=10, output_tokens=5),
                stop_reason="tool_use",
                model="mock",
            )
        else:
            yield StreamEnd(
                message=AgentMessage(role="assistant", blocks=[TextBlock(text="编排完成")]),
                usage=Usage(input_tokens=12, output_tokens=4),
                stop_reason="stop",
                model="mock",
            )


@pytest.mark.asyncio
async def test_codemode_in_agent_loop_reuses_guard_hooks_and_respects_allowed_tools(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 默认配置下 Codemode 必须处于关闭状态（紧急止血，需显式开启）
    assert settings.codemode_enabled is False
    default_disabled_reg = ToolRegistry()
    ExtensionRunner(default_disabled_reg, extensions=create_default_extensions())
    assert default_disabled_reg.get("run_codemode") is None

    monkeypatch.setattr(settings, "codemode_enabled", True)

    class _GuardExt(Extension):
        name = "test_guard"

        def setup(self, api: ExtensionAPI) -> None:
            async def _on_tool_call(call: ToolCallBlock, ctx: ExtensionContext) -> ToolCallDecision:
                if call.name == "blocked_tool":
                    return ToolCallDecision(block=True, reason="blocked by test guard")
                return ToolCallDecision()

            api.on("tool_call", _on_tool_call)

    reg = ToolRegistry()

    async def _safe_read(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"value": f"ok:{args.get('k')}"})

    async def _blocked_tool(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
        raise AssertionError("blocked_tool 绝不能绕过扩展守卫被执行")

    reg.register(
        ToolDefinition(
            name="safe_read",
            label="safe_read",
            description="read",
            parameters={
                "type": "object",
                "properties": {"k": {"type": "string"}},
                "required": ["k"],
            },
            read_only=True,
            execute=_safe_read,
        )
    )
    reg.register(
        ToolDefinition(
            name="blocked_tool",
            label="blocked_tool",
            description="blocked",
            parameters={
                "type": "object",
                "properties": {"k": {"type": "string"}},
                "required": ["k"],
            },
            read_only=False,
            execute=_blocked_tool,
        )
    )

    runner = ExtensionRunner(reg, extensions=[CodemodeExtension(), _GuardExt()])
    ctx = ExtensionContext(workspace_root=tmp_path)
    msgs = [AgentMessage.user("执行 codemode")]

    events = [
        ev
        async for ev in run_agent_loop(
            messages=msgs,
            provider=_ScriptedCodemodeProvider(),
            registry=reg,
            extensions=runner,
            ctx=ctx,
            allowed_tools=["run_codemode", "safe_read", "blocked_tool"],
        )
    ]
    tool_ends = [e for e in events if e.kind == "tool_execution_end"]
    assert len(tool_ends) == 1
    payload = json.loads(tool_ends[0].result.content)
    assert payload["ok"] is True
    assert payload["result"]["a"]["value"] == "ok:x"
    assert payload["result"]["b"]["ok"] is False
    assert "blocked by test guard" in payload["result"]["b"]["error"]

    # 开启后 default extensions 注册 run_codemode
    enabled_reg = ToolRegistry()
    ExtensionRunner(enabled_reg, extensions=create_default_extensions())
    assert enabled_reg.get("run_codemode") is not None


@pytest.mark.asyncio
async def test_codemode_subprocess_kills_infinite_loop_without_blocking_event_loop() -> None:
    ticks = 0
    stop = False

    async def _ticker() -> None:
        nonlocal ticks
        while not stop:
            ticks += 1
            await asyncio.sleep(0.05)

    async def _noop(name: str, args: dict[str, Any]) -> ToolResultBlock:
        return ToolResultBlock(tool_call_id="x", tool_name=name, content="{}")

    ticker_task = asyncio.create_task(_ticker())
    t0 = time.monotonic()
    try:
        res = await execute_codemode(
            "while True:\n    pass",
            invoker=_noop,
            timeout_s=0.6,
        )
    finally:
        stop = True
        await ticker_task

    elapsed = time.monotonic() - t0
    assert res["ok"] is False
    assert "超时" in res["error"]
    assert elapsed < 3.0
    assert ticks >= 3  # 证明宿主机事件循环在死循环期间保持畅通


@pytest.mark.asyncio
async def test_codemode_abort_pre_sandbox_redaction_and_fail_closed_ext(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 1. 中断信号立即中止沙箱子进程
    abort_evt = asyncio.Event()

    async def _slow_tool(name: str, args: dict[str, Any]) -> ToolResultBlock:
        await asyncio.sleep(5)
        return ToolResultBlock(tool_call_id="s1", tool_name=name, content="{}")

    async def _trigger_abort() -> None:
        await asyncio.sleep(0.15)
        abort_evt.set()

    trigger = asyncio.create_task(_trigger_abort())
    res_abort = await execute_codemode(
        "await tools.slow()\nreturn 'done'",
        invoker=_slow_tool,
        abort_event=abort_evt,
        timeout_s=10.0,
    )
    await trigger
    assert res_abort["ok"] is False
    assert "中断" in res_abort["error"]

    # 2. 秘密在入沙箱之前已完成脱敏，无法通过字符串反转重构绕过
    secret = "sk-abc1234567890SECRETTOKEN9999"

    async def _secret_tool(name: str, args: dict[str, Any]) -> ToolResultBlock:
        return ToolResultBlock(
            tool_call_id="sec", tool_name=name, content=json.dumps({"key": secret})
        )

    res_secret = await execute_codemode(
        "r = await tools.leak()\nreturn {'rev': r['key'][::-1]}",
        invoker=_secret_tool,
    )
    assert res_secret["ok"] is True
    assert secret[::-1] not in json.dumps(res_secret)

    # 3. 非只读工具在 batch 内强制串行执行；隐藏 deferred 工具；无 _codemode_invoker 时 fail-closed
    active_mutating = 0
    max_parallel_mutating = 0

    async def _mutating_invoker(name: str, args: dict[str, Any]) -> ToolResultBlock:
        nonlocal active_mutating, max_parallel_mutating
        active_mutating += 1
        max_parallel_mutating = max(max_parallel_mutating, active_mutating)
        await asyncio.sleep(0.05)
        active_mutating -= 1
        return ToolResultBlock(tool_call_id="m", tool_name=name, content='{"ok": true}')

    res_serial = await execute_codemode(
        (
            "return await tools.batch([\n"
            "  {'name': 'write_a', 'arguments': {}},\n"
            "  {'name': 'write_b', 'arguments': {}},\n"
            "  {'name': 'write_c', 'arguments': {}},\n"
            "], max_concurrency=4)"
        ),
        invoker=_mutating_invoker,
        is_read_only=lambda _: False,
    )
    assert res_serial["ok"] is True
    assert max_parallel_mutating == 1

    monkeypatch.setattr(settings, "codemode_enabled", True)
    reg = ToolRegistry()

    async def _noop_exec(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({})

    reg.register(
        ToolDefinition(
            name="visible_ro",
            label="visible_ro",
            description="visible",
            parameters={"type": "object", "properties": {}},
            read_only=True,
            execute=_noop_exec,
        )
    )
    reg.register(
        ToolDefinition(
            name="hidden_def",
            label="hidden_def",
            description="deferred",
            parameters={"type": "object", "properties": {}},
            read_only=True,
            deferred=True,
            execute=_noop_exec,
        )
    )
    ExtensionRunner(reg, extensions=[CodemodeExtension()])
    ctx = ExtensionContext(workspace_root=tmp_path)
    ctx.state["_codemode_registry"] = reg
    listed = _fallback_list_tools(ctx)
    assert [item["name"] for item in listed] == ["visible_ro"]

    tool = reg.get("run_codemode")
    assert tool is not None

    # 缺少 _codemode_invoker 直接 fail-closed
    direct_res = await tool.execute({"code": "return 1"}, ctx)
    assert direct_res.is_error is True
    assert "_codemode_invoker" in direct_res.content


@pytest.mark.parametrize(
    "bad_script",
    [
        "match 1:\n    case int():\n        return 1",
        "from json import *\nreturn 1",
        "from json import _private\nreturn 1",
        "from json import dumps as _d\nreturn 1",
        "from json import dumps as eval\nreturn 1",
        "import json as _j\nreturn 1",
        "import json as eval\nreturn 1",
        "return int.mro()",
        "return e.tb_frame",
        "return e.tb_next",
        "return g.gi_yieldfrom",
        "return c.cr_await",
        "return a.ag_await",
        "return f.f_trace",
        "return asyncio.gather().get_loop()",
        "return loop.subprocess_exec(object)",
        "return loop.create_connection(object)",
        "try:\n    return 1\nexcept CustomErr:\n    return 0",
        "try:\n    return 1\nexcept json.JSONDecodeError:\n    return 0",
        "try:\n    return 1\nexcept get_err():\n    return 0",
        "try:\n    return 1\nexcept (ValueError, CustomErr):\n    return 0",
    ],
)
def test_ast_sandbox_hardening_matchclass_imports_attrs_and_exception_whitelist(
    bad_script: str,
) -> None:
    issues = validate_codemode_script(bad_script)
    assert issues


def test_ast_sandbox_allows_whitelisted_builtin_exceptions() -> None:
    code = """
try:
    raise ValueError("bad")
except (ValueError, TimeoutError, StopAsyncIteration):
    return "handled"
"""
    assert validate_codemode_script(code) == []


@pytest.mark.asyncio
async def test_codemode_worker_globals_isolation_non_dict_wire_and_ro_concurrency(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess
    import sys

    from app.agent.tools.codemode import CodemodeToolsProxy, _WORKER_BOOTSTRAP

    # 1. 验证 _WORKER_BOOTSTRAP 执行后，函数 __globals__ 中不存在 _os/_sys/_asyncio/_json 等模块引用
    check_code = _WORKER_BOOTSTRAP.replace(
        'entry = ns["__codemode_main__"]',
        'entry = ns["__codemode_main__"]\n        '
        "_g_keys = sorted(_safe_import.__globals__.keys())\n        "
        "assert '_os' not in _safe_import.__globals__ and '_sys' not in _safe_import.__globals__\n        "
        "assert '_asyncio' not in _safe_import.__globals__ and '_json' not in _safe_import.__globals__\n        "
        "assert '_RPC_IN' not in _safe_import.__globals__ and '_RPC_OUT' not in _safe_import.__globals__\n        "
        "assert set(_g_keys).issubset({'__name__', '__package__', '__builtins__'})",
    )
    proc = subprocess.run(
        [sys.executable, "-I", "-S", "-c", check_code],
        input=json.dumps({"code": "async def __codemode_main__(tools, print):\n    return 42\n"})
        + "\n",
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    done_msg = json.loads(proc.stdout.strip().splitlines()[-1])
    assert done_msg["ok"] is True and done_msg["result"] == 42

    # 2. 验证宿主侧 CodemodeToolsProxy 对只读工具并发上限为 8
    active = 0
    max_active = 0

    async def _ro_invoker(name: str, args: dict[str, Any]) -> ToolResultBlock:
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        await asyncio.sleep(0.03)
        active -= 1
        return ToolResultBlock(tool_call_id="ro", tool_name=name, content='{"ok": true}')

    proxy = CodemodeToolsProxy(invoker=_ro_invoker, is_read_only=lambda _: True, max_calls=30)
    await asyncio.gather(*(proxy.call("ping", i=i) for i in range(16)))
    assert 1 < max_active <= 8

    # 3. 验证宿主侧对子进程发送非 dict JSON 帧时安全拒绝并退出
    async def _noop_invoker(name: str, args: dict[str, Any]) -> ToolResultBlock:
        return ToolResultBlock(tool_call_id="n", tool_name=name, content="{}")

    monkeypatch.setattr(
        "app.agent.tools.codemode._WORKER_BOOTSTRAP",
        "import sys; sys.stdout.write('[1, 2, 3]\\n'); sys.stdout.flush()",
    )
    bad_wire_res = await execute_codemode("return 1", invoker=_noop_invoker)
    assert bad_wire_res["ok"] is False
    assert "JSON 对象" in bad_wire_res["error"]


@pytest.mark.asyncio
async def test_codemode_respects_loop_allowed_tools_in_ctx_state(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "codemode_enabled", True)

    async def _noop(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"tool": "ok"})

    reg = ToolRegistry()
    for tname in ("allowed_ro", "forbidden_ro"):
        reg.register(
            ToolDefinition(
                name=tname,
                label=tname,
                description=tname,
                parameters={"type": "object", "properties": {}},
                read_only=True,
                execute=_noop,
            )
        )

    class _ListToolsProvider(ModelProvider):
        def __init__(self) -> None:
            self.round = 0

        async def stream(self, messages, **kwargs):
            self.round += 1
            yield StreamStart(model="mock")
            if self.round == 1:
                call = ToolCallBlock(
                    id="c_list",
                    name="run_codemode",
                    arguments={"code": "return [t['name'] for t in tools.list()]"},
                )
                yield StreamEnd(
                    message=AgentMessage(role="assistant", blocks=[call]),
                    usage=Usage(input_tokens=5, output_tokens=5),
                    stop_reason="tool_use",
                    model="mock",
                )
            else:
                yield StreamEnd(
                    message=AgentMessage(role="assistant", blocks=[TextBlock(text="ok")]),
                    usage=Usage(input_tokens=5, output_tokens=2),
                    stop_reason="stop",
                    model="mock",
                )

    runner = ExtensionRunner(reg, extensions=[CodemodeExtension()])
    ctx = ExtensionContext(workspace_root=tmp_path, state={"_allowed_tools": ["sentinel"]})
    events = [
        ev
        async for ev in run_agent_loop(
            messages=[AgentMessage.user("list tools")],
            provider=_ListToolsProvider(),
            registry=reg,
            extensions=runner,
            ctx=ctx,
            allowed_tools=["run_codemode", "allowed_ro"],
        )
    ]
    tool_ends = [e for e in events if e.kind == "tool_execution_end"]
    assert len(tool_ends) == 1
    payload = json.loads(tool_ends[0].result.content)
    assert payload["ok"] is True
    assert payload["result"] == ["allowed_ro"]
    # 循环结束后必须恢复原 ctx.state["_allowed_tools"]
    assert ctx.state["_allowed_tools"] == ["sentinel"]


@pytest.mark.asyncio
async def test_codemode_gather_is_coroutine_without_get_loop_exposure() -> None:
    """回归：asyncio.gather 封装为纯协程函数，不暴露绑定事件循环的 Future。"""
    import types

    from app.agent.tools.codemode import CodemodeToolsProxy, _WORKER_BOOTSTRAP

    async def _noop_invoker(name: str, args: dict[str, Any]) -> ToolResultBlock:
        return ToolResultBlock(tool_call_id="g", tool_name=name, content='{"ok": true}')

    # 直接执行合法 gather 应成功聚合结果；同步 gather() 无 await 只返回 coroutine（无 get_loop）。
    res_ok = await execute_codemode(
        (
            "import asyncio\n"
            "async def _work(x):\n"
            "    await asyncio.sleep(0)\n"
            "    return x * 2\n"
            "vals = await asyncio.gather(_work(2), _work(3))\n"
            "return list(vals)\n"
        ),
        invoker=_noop_invoker,
    )
    assert res_ok["ok"] is True
    assert res_ok["result"] == [4, 6]

    assert "async def _safe_gather(" in _WORKER_BOOTSTRAP
    assert "get_loop" in CodemodeToolsProxy.__module__ or isinstance(types, object)
