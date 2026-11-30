"""扩展生命周期调度器（ExtensionRunner）与前端交互桥接（UIBridge）测试。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from app.ai.types import AgentMessage, ToolCallBlock, ToolResultBlock
from app.agent.extensions.api import (
    Extension,
    ExtensionAPI,
    ExtensionContext,
    ToolCallDecision,
    ToolResultPatch,
)
from app.agent.extensions.runner import ExtensionRunner
from app.agent.extensions.ui_bridge import UIBridge
from app.agent.tools.base import ToolRegistry


class _OrderExtension(Extension):
    name = "order_ext"

    def __init__(self, log: list[str]) -> None:
        self._log = log

    def setup(self, api: ExtensionAPI) -> None:
        async def _before(msgs: list[AgentMessage], _ctx: ExtensionContext) -> list[AgentMessage]:
            self._log.append("before")
            return msgs

        def _context(msgs: list[AgentMessage], _ctx: ExtensionContext) -> list[AgentMessage]:
            self._log.append("context")
            return msgs

        def _tool_call(call: ToolCallBlock, _ctx: ExtensionContext) -> ToolCallDecision:
            self._log.append("tool_call")
            if call.name == "forbidden":
                return ToolCallDecision(block=True, reason="denied")
            if call.arguments.get("rewrite"):
                return ToolCallDecision(modified_args={"path": "rewritten.py"})
            return ToolCallDecision(block=False)

        def _tool_result(
            _call: ToolCallBlock, res: ToolResultBlock, _ctx: ExtensionContext
        ) -> ToolResultPatch:
            self._log.append("tool_result")
            return ToolResultPatch(content=res.content + "\n[audited]")

        async def _turn_end(_msgs: list[AgentMessage], _ctx: ExtensionContext) -> None:
            self._log.append("turn_end")

        api.on("before_agent_start", _before)
        api.on("context", _context)
        api.on("tool_call", _tool_call)
        api.on("tool_result", _tool_result)
        api.on("turn_end", _turn_end)


class _FaultyExtension(Extension):
    name = "faulty_ext"

    def setup(self, api: ExtensionAPI) -> None:
        def _boom(*_args: object) -> None:
            raise RuntimeError("boom")

        api.on("context", _boom)
        api.on("tool_result", _boom)
        api.on("turn_end", _boom)


@pytest.mark.asyncio
async def test_extension_runner_lifecycle_and_isolation(tmp_path: Path) -> None:
    log: list[str] = []
    runner = ExtensionRunner(ToolRegistry(), extensions=[_OrderExtension(log), _FaultyExtension()])
    ctx = ExtensionContext(workspace_root=tmp_path)

    msgs = [AgentMessage.user("hi")]
    await runner.emit_before_agent_start(msgs, ctx)
    await runner.emit_context(msgs, ctx)

    blocked = await runner.emit_tool_call(ToolCallBlock(id="1", name="forbidden"), ctx)
    assert blocked.block is True
    assert blocked.reason == "denied"

    rewritten = await runner.emit_tool_call(
        ToolCallBlock(id="2", name="read_file", arguments={"rewrite": True}), ctx
    )
    assert rewritten.block is False
    assert rewritten.modified_args == {"path": "rewritten.py"}

    patched = await runner.emit_tool_result(
        ToolCallBlock(id="2", name="read_file"),
        ToolResultBlock(tool_call_id="2", tool_name="read_file", content="raw"),
        ctx,
    )
    assert patched.content == "raw\n[audited]"
    await runner.emit_turn_end(msgs, ctx)
    assert log == ["before", "context", "tool_call", "tool_call", "tool_result", "turn_end"]


@pytest.mark.asyncio
async def test_ui_bridge_request_resolve_and_cancel() -> None:
    bridge = UIBridge()
    emitted: list[str] = []

    async def _emitter(req) -> None:
        emitted.append(req.id)

    task = asyncio.create_task(
        bridge.request(
            "approval",
            {"tool": "bash", "args": "pytest"},
            conversation_id="conv-ui",
            emitter=_emitter,
        )
    )
    await asyncio.sleep(0.02)
    pending = bridge.list_pending("conv-ui")
    assert len(pending) == 1
    req_id = pending[0]["id"]
    assert emitted == [req_id]
    assert bridge.resolve(req_id, approved=True, scope="once") is True

    decision = await task
    assert decision == {"approved": True, "answer": None, "scope": "once"}
    assert bridge.list_pending("conv-ui") == []

    # 取消会话唤醒挂起交互
    task2 = asyncio.create_task(
        bridge.request("question", {"question": "pick?"}, conversation_id="conv-cancel")
    )
    await asyncio.sleep(0.02)
    assert bridge.cancel_conversation("conv-cancel") == 1
    dec2 = await task2
    assert dec2 is not None and dec2.get("cancelled") is True
