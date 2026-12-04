"""工具自描述、系统提示工具段落与工具集增量声明测试（审计 #30）。"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.agent.bridge import chat_adapter
from app.agent.events import TurnStartEvent
from app.agent.pipeline import (
    ToolDeclarationTracker,
    collect_tool_declarations,
)
from app.agent.tools.base import ToolDefinition, ToolExecutionResult, ToolRegistry
from app.skills.prompts import (
    TOOL_PROMPT_HEADER,
    build_tool_prompt_section,
    compose_system_prompt,
)

_COMMON_TOOLS = ("read_file", "write_file", "edit_file", "bash", "grep", "glob", "apply_patch")


async def _noop_execute(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
    return ToolExecutionResult.ok_json({"ok": True})


def _tool(name: str, description: str = "") -> ToolDefinition:
    return ToolDefinition(
        name=name,
        description=description or f"{name} 工具",
        parameters={"type": "object", "properties": {}},
        execute=_noop_execute,
    )


def _registry(*names: str) -> ToolRegistry:
    return ToolRegistry([_tool(name) for name in names])


def test_common_tools_have_default_prompt_metadata() -> None:
    """常用工具即使注册点未显式填写，也应回退到默认 snippet/guidelines。"""
    registry = _registry(*_COMMON_TOOLS)
    for name in _COMMON_TOOLS:
        tool = registry.get(name)
        assert tool is not None
        assert tool.prompt_snippet.strip(), f"{name} 缺少 prompt_snippet"
        assert tool.prompt_guidelines, f"{name} 缺少 prompt_guidelines"


def test_unknown_tool_falls_back_to_first_description_line() -> None:
    """未知工具（MCP 等）没有默认目录时，摘要退回首行 description。"""
    tool = _tool("mcp__demo", "自定义外部工具说明\n第二行不应进入摘要")
    assert tool.prompt_snippet == ""
    declarations = collect_tool_declarations(ToolRegistry([tool]))
    assert declarations[0].snippet == "自定义外部工具说明"


def test_prompt_section_only_contains_effective_tools() -> None:
    """allowed_tools 过滤后，系统提示不得宣传被过滤掉的工具。"""
    registry = _registry("read_file", "bash", "grep")
    section = build_tool_prompt_section(registry, ["read_file", "bash"])

    assert section.startswith(TOOL_PROMPT_HEADER)
    assert "`read_file`" in section
    assert "`bash`" in section
    assert "`grep`" not in section
    # snippet 与 guideline 均应出现，且不含完整参数 Schema。
    assert "读取工作区文件内容" in section
    assert "修改文件前先读取真实内容" in section
    assert '"properties"' not in section


def test_empty_allowed_tools_means_unrestricted() -> None:
    registry = _registry("read_file", "bash")
    assert collect_tool_declarations(registry, None) == collect_tool_declarations(registry, [])
    assert len(collect_tool_declarations(registry, [])) == 2


def test_prompt_section_is_reproducible_and_stably_sorted() -> None:
    """同一工具集无论注册顺序如何，提示文本完全一致（缓存友好）。"""
    forward = _registry("read_file", "bash", "grep")
    reverse = _registry("grep", "bash", "read_file")

    first = build_tool_prompt_section(forward, None)
    second = build_tool_prompt_section(forward, None)
    third = build_tool_prompt_section(reverse, None)

    assert first == second == third
    assert first.index("`bash`") < first.index("`grep`") < first.index("`read_file`")


def test_compose_system_prompt_appends_section_without_duplication() -> None:
    registry = _registry("read_file", "bash")
    base = "基础系统提示"
    composed = compose_system_prompt(base, registry, None)

    assert composed.startswith(base)
    assert TOOL_PROMPT_HEADER in composed
    # 再次组装应先剥离旧工具段落，不得重复拼接。
    recomposed = compose_system_prompt(composed, registry, None)
    assert recomposed == composed


def test_tracker_reports_no_change_for_same_toolset() -> None:
    registry = _registry("read_file", "bash")
    tracker = ToolDeclarationTracker()

    initial = tracker.update(collect_tool_declarations(registry, None), reason="run_start")
    assert initial.initialized is True
    assert initial.changed is False
    assert tracker.version == 1

    same = tracker.update(collect_tool_declarations(registry, None), reason="turn_start:2")
    assert same.changed is False
    assert same.added == () and same.removed == ()
    assert tracker.version == 1
    assert chat_adapter._tool_declaration_sse(same, tracker.version) == []


def test_tracker_reports_added_and_removed_in_stable_order() -> None:
    registry = _registry("read_file", "bash", "grep", "glob")
    tracker = ToolDeclarationTracker()
    tracker.update(collect_tool_declarations(registry, ["read_file", "bash"]), reason="run_start")

    delta = tracker.update(
        collect_tool_declarations(registry, ["glob", "grep", "bash"]),
        reason="turn_start:2",
    )

    assert [item.name for item in delta.added] == ["glob", "grep"]
    assert [item.name for item in delta.removed] == ["read_file"]
    assert tracker.version == 2

    events = chat_adapter._tool_declaration_sse(delta, tracker.version)
    assert [name for name, _payload in events] == ["tools_added", "tools_removed"]

    added_payload = events[0][1]
    removed_payload = events[1][1]
    assert added_payload["reason"] == "turn_start:2"
    assert added_payload["version"] == 2
    assert [item["name"] for item in added_payload["tools"]] == ["glob", "grep"]
    assert all(item["snippet"] for item in added_payload["tools"])
    assert [item["name"] for item in removed_payload["tools"]] == ["read_file"]
    assert removed_payload["version"] == 2


def test_tool_declaration_meta_records_version_and_names() -> None:
    registry = _registry("read_file", "bash")
    tracker = ToolDeclarationTracker()
    tracker.update(collect_tool_declarations(registry, None), reason="run_start")

    assert chat_adapter._tool_declaration_meta(tracker) == {
        "version": 1,
        "tools": ["bash", "read_file"],
    }


class _FakeUIBridge:
    def register_emitter(self, _conversation_id: str, _emitter: Any) -> None:
        return None

    def unregister_emitter(self, _conversation_id: str, _emitter: Any) -> None:
        return None


class _FakeSession:
    def last_message_entry(self, **_kwargs: Any) -> None:
        return None


class _MutatingRuntime:
    """在 Turn 之间增减工具，用于验证桥接层的 tools_added/tools_removed SSE。"""

    def __init__(self, root: Path) -> None:
        self.workspace_root = root
        self.registry = _registry("read_file")
        self.system_prompt = "BASE"
        self.ui = _FakeUIBridge()
        self.session = _FakeSession()

    async def prompt(self, **_kwargs: Any) -> AsyncIterator[Any]:
        yield TurnStartEvent(turn_index=1)
        # 让消费端先处理完上一轮，确保每次工具集变化对应一个独立的 Turn。
        await asyncio.sleep(0)
        self.registry.register(_tool("extra_tool"))
        yield TurnStartEvent(turn_index=2)
        await asyncio.sleep(0)
        self.registry.unregister("read_file")
        yield TurnStartEvent(turn_index=3)
        await asyncio.sleep(0)


async def _collect_sse(
    runtime: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[str, dict[str, Any]]]:
    async def _load_mcp(_root: Any, _registry: Any) -> dict[str, Any]:
        return {}

    class _FakeSessionContext:
        async def __aenter__(self) -> Any:
            return object()

        async def __aexit__(self, *_args: Any) -> bool:
            return False

    async def _save_assistant(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(id="msg-1")

    monkeypatch.setattr(chat_adapter, "load_mcp_tools_into_registry", _load_mcp)
    monkeypatch.setattr(chat_adapter, "SessionLocal", lambda: _FakeSessionContext())
    monkeypatch.setattr(chat_adapter, "_save_assistant_db", _save_assistant)

    prepared = SimpleNamespace(
        conversation_id="conv-decl",
        citations=[],
        injection_warnings=[],
        skill=None,
        compacted=False,
        direct_answer="",
        messages=[{"role": "user", "content": "hi"}],
        hits=[],
        workspace_id=None,
        root=str(tmp_path),
        changes_before=None,
        context_stats={},
        initial_todos=[],
        approval_mode="ask",
        plan_mode=False,
        require_isolation=False,
        workspace_root=str(tmp_path),
        allowed_tools=[],
        index_job_id=None,
        thinking_level=None,
    )
    provider = SimpleNamespace(configured=True)
    return [
        (event, payload)
        async for event, payload in chat_adapter.stream_chat_events(
            prepared, runtime=runtime, provider=provider
        )
    ]


@pytest.mark.asyncio
async def test_bridge_emits_tool_events_only_when_toolset_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runtime = _MutatingRuntime(tmp_path)
    events = await _collect_sse(runtime, tmp_path, monkeypatch)
    names = [name for name, _payload in events]

    # 首次 Turn 与基线一致：不得发 tools_added/tools_removed。
    assert names.count("tools_added") == 1
    assert names.count("tools_removed") == 1
    added = next(payload for name, payload in events if name == "tools_added")
    removed = next(payload for name, payload in events if name == "tools_removed")
    assert [item["name"] for item in added["tools"]] == ["extra_tool"]
    assert added["version"] == 2
    assert [item["name"] for item in removed["tools"]] == ["read_file"]
    assert removed["version"] == 3

    meta = next(payload for name, payload in events if name == "meta")
    assert meta["tool_declaration"] == {"version": 1, "tools": ["read_file"]}


def test_event_contract_is_serializable() -> None:
    """事件契约字段保持 name/snippet/reason/version，便于前端后续消费。"""
    from app.agent.events import ToolsAddedEvent, ToolsRemovedEvent

    added = ToolsAddedEvent(
        tools=({"name": "bash", "snippet": "执行命令"},),
        reason="turn_start:2",
        version=2,
    )
    removed = ToolsRemovedEvent(tools=(), reason="turn_start:2", version=2)
    assert added.kind == "tools_added"
    assert removed.kind == "tools_removed"
    assert chat_adapter._tool_event_payload(added) == {
        "tools": [{"name": "bash", "snippet": "执行命令"}],
        "reason": "turn_start:2",
        "version": 2,
    }


def test_allowed_tools_sequence_type_is_accepted() -> None:
    """allowed_tools 支持任意序列（元组/列表），与运行时入参保持一致。"""
    registry = _registry("read_file", "bash", "grep")
    as_tuple: Sequence[str] = ("read_file",)
    assert [item.name for item in collect_tool_declarations(registry, as_tuple)] == ["read_file"]
