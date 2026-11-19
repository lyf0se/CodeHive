from __future__ import annotations

import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.agents.gateway import ToolCall, ToolLLMResult
from app.agents.subagents import run_task
from app.core.config import settings
from app.services.chat_service import (
    PreparedChat,
    _allowed_tool_names,
    _chat_tool_set,
    _run_tool_loop,
)


class FakeGateway:
    """第一轮请求 read_file，第二轮给出结论。"""

    def __init__(self, path: str) -> None:
        self.path = path
        self.calls = 0

    async def complete_with_tools(self, messages, tools, **kwargs) -> ToolLLMResult:
        self.calls += 1
        if self.calls == 1:
            return ToolLLMResult(
                content="",
                tool_calls=[
                    ToolCall(
                        id="call-1",
                        name="read_file",
                        arguments=json.dumps({"path": self.path}),
                    )
                ],
            )
        return ToolLLMResult(content="结论：文件只有一行。")

    async def complete(self, messages, **kwargs) -> SimpleNamespace:
        return SimpleNamespace(content="兜底结论")


@pytest.mark.asyncio
async def test_run_task_returns_subagent_conclusion(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("print('hi')\n", encoding="utf-8")

    result = await run_task(
        FakeGateway("app.py"),
        root=tmp_path,
        index_job_id=None,
        prompt="看看 app.py",
        description="读取文件",
    )

    assert result.ok
    assert result.content == "结论：文件只有一行。"
    assert result.rounds == 2
    assert result.steps == [{"tool": "read_file", "summary": "1-1 of 1"}]


@pytest.mark.asyncio
async def test_run_task_rejects_tools_outside_the_readonly_set(tmp_path: Path) -> None:
    class EscapingGateway(FakeGateway):
        async def complete_with_tools(self, messages, tools, **kwargs) -> ToolLLMResult:
            self.calls += 1
            if self.calls == 1:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(id="c1", name="remember", arguments=json.dumps({"text": "x"}))
                    ],
                )
            return ToolLLMResult(content="已忽略")

    result = await run_task(
        EscapingGateway("app.py"),
        root=tmp_path,
        index_job_id=None,
        prompt="记住",
    )

    assert result.ok
    assert result.steps[0]["tool"] == "remember"
    assert "not available" in result.steps[0]["summary"] or result.steps[0]["summary"] == "failed"


def test_allowed_tool_names_maps_claude_names() -> None:
    assert _allowed_tool_names([]) is None
    names = _allowed_tool_names(["Read", "Grep", "Task"])

    assert names == {"read_file", "grep", "run_subagent"}


@pytest.mark.asyncio
async def test_chat_tool_set_filters_by_skill_permissions(monkeypatch, tmp_path) -> None:
    from app.mcp import registry as mcp_registry

    async def no_mcp(root):
        return [], {}

    monkeypatch.setattr(mcp_registry, "chat_tools", no_mcp)

    tools, mapping = await _chat_tool_set(tmp_path, ["Read"])
    names = {schema["function"]["name"] for schema in tools}

    assert names == {"read_file", "ask_user", "todo_write"}
    assert mapping == {}

    full, _ = await _chat_tool_set(tmp_path, [])
    full_names = {schema["function"]["name"] for schema in full}

    assert {"search_code", "read_file", "list_dir", "run_subagent"} <= full_names


@pytest.mark.asyncio
async def test_chat_tool_set_hides_v2_memory_tools_when_disabled(
    monkeypatch, tmp_path
) -> None:
    from app.core.config import settings
    from app.mcp import registry as mcp_registry

    async def no_mcp(root):
        return [], {}

    monkeypatch.setattr(mcp_registry, "chat_tools", no_mcp)
    monkeypatch.setattr(settings, "memory_v2_enabled", False)

    tools, _ = await _chat_tool_set(tmp_path, [])
    names = {schema["function"]["name"] for schema in tools}

    assert "search_memory" not in names
    assert "get_memory" not in names
    assert "remember" in names


def test_tool_summary_reports_content_size() -> None:
    from app.agents.chat_tools import tool_summary

    assert tool_summary({"ok": True, "content": "abc"}) == "3 chars"
    assert tool_summary({"ok": False, "error": "boom"}) == "boom"


@pytest.mark.asyncio
async def test_tool_loop_forces_a_final_answer_after_max_rounds(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")

    class LoopingGateway:
        def __init__(self) -> None:
            self.rounds = 0

        async def complete_with_tools(self, messages, tools, tool_choice="auto", **kwargs):
            if tool_choice == "none":
                return ToolLLMResult(content="最终回答")
            self.rounds += 1
            return ToolLLMResult(
                content="",
                tool_calls=[
                    ToolCall(
                        id=f"c{self.rounds}",
                        name="list_dir",
                        arguments=json.dumps({"path": "."}),
                    )
                ],
            )

    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[{"role": "user", "content": "?"}],
        injection_warnings=[],
        root=str(tmp_path),
    )
    tools = [
        {
            "type": "function",
            "function": {"name": "list_dir", "parameters": {"type": "object"}},
        }
    ]

    events = [
        event
        async for event in _run_tool_loop(
            LoopingGateway(), prepared.messages, tools, {}, prepared, []
        )
    ]

    assert prepared.tool_answer == "最终回答"
    assert [payload["status"] for name, payload in events if name == "step"].count(
        "done"
    ) == settings.agent_max_tool_rounds


@pytest.mark.asyncio
async def test_tool_loop_keeps_content_when_model_answers_without_tools(
    tmp_path: Path,
) -> None:
    class AnsweringGateway:
        async def complete_with_tools(self, messages, tools, **kwargs):
            return ToolLLMResult(content="直接回答")

    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[{"role": "user", "content": "?"}],
        injection_warnings=[],
        root=str(tmp_path),
    )

    _ = [
        event
        async for event in _run_tool_loop(
            AnsweringGateway(), prepared.messages, [], {}, prepared, []
        )
    ]

    assert prepared.tool_answer == "直接回答"


@pytest.mark.asyncio
async def test_tool_loop_dispatches_subagent_calls(tmp_path: Path, monkeypatch) -> None:
    from app.agents import subagents as subagent_module

    async def fake_run_task(gateway, **kwargs):
        return subagent_module.SubagentResult(
            ok=True,
            description=kwargs.get("description", ""),
            content="子代理结论",
            rounds=2,
            steps=[{"tool": "read_file", "summary": "1-1 of 1"}],
        )

    monkeypatch.setattr(subagent_module, "run_task", fake_run_task)

    class SubagentGateway:
        def __init__(self) -> None:
            self.rounds = 0

        async def complete_with_tools(self, messages, tools, tool_choice="auto", **kwargs):
            self.rounds += 1
            if self.rounds == 1:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="sub-1",
                            name="run_subagent",
                            arguments=json.dumps(
                                {"description": "核对模块", "prompt": "各自负责什么"}
                            ),
                        )
                    ],
                )
            return ToolLLMResult(content="汇总完成")

    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[{"role": "user", "content": "?"}],
        injection_warnings=[],
        root=str(tmp_path),
    )

    events = [
        event
        async for event in _run_tool_loop(
            SubagentGateway(),
            prepared.messages,
            [{"type": "function", "function": {"name": "run_subagent"}}],
            {},
            prepared,
            [],
        )
    ]

    statuses = [payload["status"] for name, payload in events if name == "step"]
    assert "error" not in statuses
    assert prepared.tool_answer == "汇总完成"


@pytest.mark.asyncio
async def test_run_task_supports_agent_types_and_metrics(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("print('hi')\n", encoding="utf-8")

    result = await run_task(
        FakeGateway("app.py"),
        root=tmp_path,
        index_job_id=None,
        prompt="定位 app.py 中的打印语句",
        description="定位代码",
        agent_type="locator",
    )

    assert result.ok
    assert result.agent_type == "locator"
    output = result.as_tool_output()
    assert output["agent_type"] == "locator"
    assert "metrics" in output
    assert "compression_ratio" in output["metrics"]
