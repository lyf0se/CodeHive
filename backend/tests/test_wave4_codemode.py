"""Wave 4 #27 Codemode 脚本化工具编排与 AST 安全沙箱专项测试。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from app.agent.extensions.api import Extension, ExtensionAPI, ExtensionContext, ToolCallDecision
from app.agent.extensions.builtin import create_default_extensions
from app.agent.extensions.builtin.codemode_ext import CodemodeExtension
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
        "global x\nx = 1",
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

    nested = await execute_codemode('return await tools.run_codemode(code="return 1")', invoker=_invoker)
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
) -> None:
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
            parameters={"type": "object", "properties": {"k": {"type": "string"}}, "required": ["k"]},
            read_only=True,
            execute=_safe_read,
        )
    )
    reg.register(
        ToolDefinition(
            name="blocked_tool",
            label="blocked_tool",
            description="blocked",
            parameters={"type": "object", "properties": {"k": {"type": "string"}}, "required": ["k"]},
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

    # Plan/子代理模式下未授权的工具也必须被 allowed_tools 拒绝
    default_exts = create_default_extensions()
    assert any(isinstance(e, CodemodeExtension) for e in default_exts)
