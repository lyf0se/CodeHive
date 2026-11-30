"""M4 内置扩展单元测试：Memory / PlanTodo / Subagent / MCPSkills。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from app.agent.agent import AgentRuntime
from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.builtin import (
    MCPSkillsExtension,
    MemoryExtension,
    PlanTodoExtension,
)
from app.agent.extensions.builtin.subagent_ext import run_subagent_task
from app.agent.extensions.runner import ExtensionRunner
from app.agent.extensions.ui_bridge import UIBridge
from app.agent.tools.base import ToolRegistry
from app.agent.tools.core_tools import register_core_tools
from app.ai.stream import ModelProvider
from app.ai.types import (
    AgentMessage,
    LLMMessage,
    StreamEnd,
    StreamEvent,
    StreamStart,
    TextDelta,
    ToolCallBlock,
    ToolResultBlock,
    Usage,
)
from app.core.config import settings


class _MockProvider(ModelProvider):
    def __init__(self, turns: list[AgentMessage]) -> None:
        self._turns = list(turns)
        self.seen_system_prompts: list[str] = []

    async def stream(
        self,
        messages: Sequence[LLMMessage],
        *,
        system_prompt: str = "",
        tools: Sequence[dict[str, Any]] | None = None,
        tool_choice: str | None = "auto",
        temperature: float | None = 0.0,
        max_tokens: int | None = None,
        role: str | None = "chat",
        abort_event: asyncio.Event | None = None,
    ) -> AsyncIterator[StreamEvent]:
        self.seen_system_prompts.append(system_prompt)
        msg = self._turns.pop(0) if self._turns else AgentMessage.assistant(text="完成")
        yield StreamStart(model="mock")
        if msg.text_content():
            yield TextDelta(delta=msg.text_content())
        yield StreamEnd(message=msg, usage=Usage(input_tokens=10, output_tokens=5), model="mock")


@pytest.mark.asyncio
async def test_memory_extension_core_injection_and_scope_guard(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "memory_v2_enabled", False)
    reg = register_core_tools(ToolRegistry())
    ExtensionRunner(reg, [MemoryExtension()])

    # remember 写项目 memory.md 且拒绝 global scope
    ctx = ExtensionContext(workspace_root=tmp_path, conversation_id="conv-mem")
    ok_res = await reg.get("remember").execute(  # type: ignore[union-attr]
        {"text": "统一采用中文文档", "scope": "project"}, ctx
    )
    assert json.loads(ok_res.content)["ok"] is True
    assert "统一采用中文文档" in (tmp_path / ".codehive" / "memory.md").read_text(encoding="utf-8")

    bad_res = await reg.get("remember").execute(  # type: ignore[union-attr]
        {"text": "全局规则", "scope": "global"}, ctx
    )
    assert bad_res.is_error is True

    # before_agent_start 把 Core memory 追加到静态系统前缀末尾
    provider = _MockProvider([AgentMessage.assistant(text="收到")])
    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=provider,
        extensions=[MemoryExtension()],
        system_prompt="STATIC_SYS",
        conversation_id="conv-mem-2",
    )
    _ = [ev async for ev in runtime.prompt("你好", approval_mode="auto")]
    assert provider.seen_system_prompts[0].startswith("STATIC_SYS")
    assert "统一采用中文文档" in provider.seen_system_prompts[0]


@pytest.mark.asyncio
async def test_plan_todo_extension_todo_ask_and_plan_guard(tmp_path: Path) -> None:
    emitted: list[tuple[str, dict[str, Any]]] = []
    bridge = UIBridge()
    reg = register_core_tools(ToolRegistry())
    runner = ExtensionRunner(reg, [PlanTodoExtension()])

    ctx = ExtensionContext(
        workspace_root=tmp_path,
        conversation_id="conv-plan",
        plan_mode=True,
        ui=bridge,
        emit_event=lambda name, payload: emitted.append((name, payload)),
    )

    # plan_mode 拦截 write_file 与 remember
    blocked = await runner.emit_tool_call(
        ToolCallBlock(id="w1", name="write_file", arguments={"path": "a.py", "content": "1"}),
        ctx,
    )
    assert blocked.block is True

    # todo_write 过滤空项并推送实时事件
    todo_res = await reg.get("todo_write").execute(  # type: ignore[union-attr]
        {
            "items": [
                {"content": "第一步调研"},
                {"content": "  "},
                {"content": "第二步验证", "status": "completed"},
            ]
        },
        ctx,
    )
    assert json.loads(todo_res.content)["count"] == 2
    assert emitted == [
        (
            "todo",
            {
                "items": [
                    {"content": "第一步调研", "status": "pending"},
                    {"content": "第二步验证", "status": "completed"},
                ]
            },
        )
    ]

    # ask_user 挂起并等待回答
    async def _answer_soon() -> None:
        while not bridge.list_pending("conv-plan"):
            await asyncio.sleep(0.01)
        req_id = bridge.list_pending("conv-plan")[0]["id"]
        bridge.resolve(req_id, answer="PostgreSQL")

    task = asyncio.create_task(_answer_soon())
    ask_res = await reg.get("ask_user").execute(  # type: ignore[union-attr]
        {"question": "选哪种数据库？", "options": ["PostgreSQL", "SQLite"]},
        ctx,
    )
    await task
    assert json.loads(ask_res.content)["answer"] == "PostgreSQL"


@pytest.mark.asyncio
async def test_subagent_extension_isolation_and_metrics(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("VALUE = 42\n", encoding="utf-8")
    provider = _MockProvider(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id="s1", name="read_file", arguments={"path": "app.py"}),
                    # 尝试越权调用 write_file -> 被只读注册表拦截
                    ToolCallBlock(
                        id="s2",
                        name="write_file",
                        arguments={"path": "evil.py", "content": "bad"},
                    ),
                ]
            ),
            AgentMessage.assistant(text="app.py 中 VALUE 为 42"),
        ]
    )
    res = await run_subagent_task(
        task="查看 app.py 的 VALUE",
        workspace_root=tmp_path,
        provider=provider,
        agent_type="locator",
    )
    assert res["ok"] is True
    assert res["agent_type"] == "locator"
    assert "42" in res["summary"]
    assert "write_file" in res["rejected_tools"]
    assert not (tmp_path / "evil.py").exists()


@pytest.mark.asyncio
async def test_mcp_skills_extension_hooks_and_skills(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "workspace_exec_config", "allow")
    monkeypatch.setattr(settings, "hooks_enabled", True)

    skill_dir = tmp_path / ".codehive" / "skills" / "demo-skill"
    skill_dir.mkdir(parents=True)
    (skill_dir / "SKILL.md").write_text(
        "---\nname: demo-skill\ndescription: 示例技能\n---\n步骤说明\n",
        encoding="utf-8",
    )

    reg = register_core_tools(ToolRegistry())
    runner = ExtensionRunner(reg, [MCPSkillsExtension()])
    ctx = ExtensionContext(workspace_root=tmp_path, conversation_id="conv-hooks")

    skills_res = await reg.get("list_skills").execute({}, ctx)  # type: ignore[union-attr]
    skills_data = json.loads(skills_res.content)
    assert any(s["name"] == "demo-skill" for s in skills_data["skills"])

    # 挂载 mock hooks 验证 pre_tool 拦截与 post_tool 附注
    from app.agent.extensions import hooks

    monkeypatch.setattr(hooks, "has_hooks", lambda _root: True)

    async def _fake_pre(_root: Path, tool: str, _args: str) -> Any:
        if tool == "bash":
            return hooks.HookOutcome(allowed=False, reason="blocked by company policy")
        return hooks.HookOutcome(allowed=True)

    async def _fake_post(_root: Path, _tool: str, _args: str, _out: Any) -> Any:
        return hooks.HookOutcome(allowed=True, notes=["已审计记录"])

    monkeypatch.setattr(hooks, "pre_tool", _fake_pre)
    monkeypatch.setattr(hooks, "post_tool", _fake_post)

    dec = await runner.emit_tool_call(
        ToolCallBlock(id="h1", name="bash", arguments={"command": "ls"}), ctx
    )
    assert dec.block is True and "company policy" in dec.reason

    patched = await runner.emit_tool_result(
        ToolCallBlock(id="h2", name="read_file", arguments={"path": "a.py"}),
        ToolResultBlock(tool_call_id="h2", tool_name="read_file", content='{"ok": true}'),
        ctx,
    )
    assert "已审计记录" in patched.content
