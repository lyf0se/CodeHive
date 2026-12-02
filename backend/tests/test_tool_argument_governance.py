"""工具参数治理：JSON 修复、Schema 校验/强转与 length 截断拒执测试。"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from app.agent.events import (
    AgentEndEvent,
    CompactionEvent,
    RetryEvent,
    ToolExecutionEndEvent,
    ToolExecutionStartEvent,
)
from app.agent.loop import run_agent_loop
from app.agent.session.store import JsonlSessionStore
from app.agent.tools.base import ToolDefinition, ToolExecutionResult, ToolRegistry
from app.agent.tools.schema_validation import (
    compile_schema,
    format_validation_errors,
    validate_arguments,
)
from app.ai.stream import (
    ModelProvider,
    parse_tool_call_arguments,
    repair_json_text,
)
from app.ai.types import (
    AgentMessage,
    LLMMessage,
    StreamEnd,
    StreamEvent,
    ToolCallBlock,
    Usage,
)
from app.core.config import settings

READ_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "path": {"type": "string"},
        "start_line": {"type": "integer"},
        "end_line": {"type": "integer"},
        "replace_all": {"type": "boolean"},
    },
    "required": ["path"],
}

TODO_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "items": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "content": {"type": "string"},
                    "status": {
                        "type": "string",
                        "enum": ["pending", "in_progress", "completed"],
                    },
                },
                "required": ["content"],
            },
        }
    },
    "required": ["items"],
}


class _ScriptedProvider(ModelProvider):
    """按脚本逐次产出流事件的测试提供方。"""

    def __init__(self, scripts: list[list[StreamEvent]]) -> None:
        self._scripts = list(scripts)
        self.calls: list[list[LLMMessage]] = []

    async def stream(
        self,
        messages: Sequence[LLMMessage],
        **_kwargs: Any,
    ) -> AsyncIterator[StreamEvent]:
        self.calls.append(list(messages))
        script = self._scripts.pop(0) if self._scripts else _end(AgentMessage.assistant(text="done"))
        for event in script:
            yield event


def _end(
    message: AgentMessage,
    *,
    stop_reason: str = "stop",
    usage: Usage | None = None,
) -> list[StreamEvent]:
    return [
        StreamEnd(
            message=message,
            usage=usage or Usage(input_tokens=10, output_tokens=5),
            stop_reason=stop_reason,
            model="mock",
        )
    ]


def _registry(executed: list[dict[str, Any]]) -> ToolRegistry:
    async def _execute(args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        executed.append(args)
        return ToolExecutionResult.ok_json({"ok": True, "received": args})

    return ToolRegistry(
        [ToolDefinition("read_file", "读取文件", READ_SCHEMA, _execute, read_only=True)]
    )


def test_parse_tool_arguments_repairs_string_literals() -> None:
    raw = '{"path": "a\nb.py", "note": "c\\qd"}'
    arguments, error = parse_tool_call_arguments(raw)

    assert error == ""
    assert arguments["path"] == "a\nb.py"
    assert arguments["note"] == "c\\qd"
    assert "\\n" in repair_json_text(raw)


def test_parse_tool_arguments_reports_unrecoverable_input() -> None:
    arguments, error = parse_tool_call_arguments('{"path": "a.py"')
    assert arguments == {}
    assert "Received arguments" in error
    assert "path" in error

    arguments, error = parse_tool_call_arguments("[1, 2]")
    assert arguments == {}
    assert "JSON object" in error

    assert parse_tool_call_arguments("") == ({}, "")


def test_schema_validation_coerces_scalars_and_drops_optional_null() -> None:
    result = validate_arguments(
        READ_SCHEMA,
        {"path": 123, "start_line": "10", "replace_all": "true", "end_line": None},
    )

    assert result.ok
    assert result.arguments == {"path": "123", "start_line": 10, "replace_all": True}


def test_schema_validation_wraps_single_value_and_nested_items() -> None:
    array_schema = {
        "type": "object",
        "properties": {
            "paths": {"type": "array", "items": {"type": "string"}},
        },
        "required": ["paths"],
    }
    wrapped = validate_arguments(array_schema, {"paths": 42})
    assert wrapped.ok
    assert wrapped.arguments == {"paths": ["42"]}

    nested = validate_arguments(
        TODO_SCHEMA, {"items": [{"content": 42, "status": "pending"}]}
    )
    assert nested.ok
    assert nested.arguments == {"items": [{"content": "42", "status": "pending"}]}


def test_schema_validation_reports_field_paths() -> None:
    missing = validate_arguments(READ_SCHEMA, {"start_line": "abc"})
    paths = {issue.path for issue in missing.issues}
    assert "path" in paths
    assert "start_line" in paths

    nested = validate_arguments(TODO_SCHEMA, {"items": [{"status": "pending"}]})
    assert [issue.path for issue in nested.issues] == ["items.0.content"]

    message = format_validation_errors("read_file", missing.issues, {"start_line": "abc"})
    assert 'Validation failed for tool "read_file"' in message
    assert "start_line" in message
    assert "Received arguments" in message


def test_schema_compilation_is_cached() -> None:
    assert compile_schema(READ_SCHEMA) is compile_schema(READ_SCHEMA)


@pytest.mark.asyncio
async def test_loop_rejects_arguments_error_without_executing() -> None:
    executed: list[dict[str, Any]] = []
    registry = _registry(executed)
    failed_call = ToolCallBlock(
        id="c1",
        name="read_file",
        arguments={},
        raw_arguments='{"path": ',
        arguments_error='Expecting value (line 1 column 10)\n\nReceived arguments:\n{"path": ',
    )
    provider = _ScriptedProvider(
        [
            _end(AgentMessage.assistant(tool_calls=[failed_call])),
            _end(AgentMessage.assistant(text="已获取错误并继续")),
        ]
    )

    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("读一下文件")],
            provider=provider,
            registry=registry,
        )
    ]

    assert executed == []
    ends = [event for event in events if isinstance(event, ToolExecutionEndEvent)]
    assert len(ends) == 1
    assert ends[0].result.is_error is True
    assert "Invalid arguments" in ends[0].result.content
    assert "Received arguments" in ends[0].result.content
    assert isinstance(events[-1], AgentEndEvent)


@pytest.mark.asyncio
async def test_loop_blocks_schema_validation_errors_and_feeds_back() -> None:
    executed: list[dict[str, Any]] = []
    registry = _registry(executed)
    invalid_call = ToolCallBlock(
        id="c2",
        name="read_file",
        arguments={"path": {"nested": 1}},
    )
    provider = _ScriptedProvider(
        [
            _end(AgentMessage.assistant(tool_calls=[invalid_call])),
            _end(AgentMessage.assistant(text="收到字段错误")),
        ]
    )

    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("读一下文件")],
            provider=provider,
            registry=registry,
        )
    ]

    assert executed == []
    ends = [event for event in events if isinstance(event, ToolExecutionEndEvent)]
    assert len(ends) == 1
    result = ends[0].result
    assert result.is_error is True
    assert "Validation failed for tool" in result.content
    assert "path" in result.content
    assert result.details["validation_errors"][0]["path"] == "path"
    # 错误作为 tool 消息进入下一轮请求，模型可据此自纠。
    tool_messages = [message for message in provider.calls[1] if message.role == "tool"]
    assert any("Validation failed" in message.content for message in tool_messages)


@pytest.mark.asyncio
async def test_loop_executes_with_coerced_arguments() -> None:
    executed: list[dict[str, Any]] = []
    registry = _registry(executed)
    call = ToolCallBlock(
        id="c3",
        name="read_file",
        arguments={"path": 123, "start_line": "7", "replace_all": "false"},
    )
    provider = _ScriptedProvider(
        [
            _end(AgentMessage.assistant(tool_calls=[call])),
            _end(AgentMessage.assistant(text="完成")),
        ]
    )

    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("读一下文件")],
            provider=provider,
            registry=registry,
        )
    ]

    assert executed == [{"path": "123", "start_line": 7, "replace_all": False}]
    ends = [event for event in events if isinstance(event, ToolExecutionEndEvent)]
    assert len(ends) == 1 and ends[0].result.is_error is False


@pytest.mark.asyncio
async def test_length_truncated_tool_calls_are_never_executed() -> None:
    executed: list[dict[str, Any]] = []
    registry = _registry(executed)
    first = ToolCallBlock(
        id="t1",
        name="read_file",
        arguments={"path": "a.py"},
        raw_arguments='{"path": "a.py"',
        arguments_error="Expecting ',' delimiter",
    )
    second = ToolCallBlock(
        id="t2",
        name="read_file",
        arguments={"path": "b.py"},
        raw_arguments='{"path": "b.py"',
        arguments_error="Expecting ',' delimiter",
    )
    provider = _ScriptedProvider(
        [
            _end(AgentMessage.assistant(tool_calls=[first]), stop_reason="length"),
            _end(AgentMessage.assistant(tool_calls=[second]), stop_reason="length"),
            _end(AgentMessage.assistant(text="已重新完成")),
        ]
    )

    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("读文件")],
            provider=provider,
            registry=registry,
        )
    ]

    assert executed == []
    starts = [event for event in events if isinstance(event, ToolExecutionStartEvent)]
    ends = [event for event in events if isinstance(event, ToolExecutionEndEvent)]
    assert len(starts) == 1 and len(ends) == 1
    assert ends[0].result.is_error is True
    assert "输出被截断，未执行" in ends[0].result.content
    assert len(provider.calls) == 3
    # 第二次截断的 assistant 与错误结果保持配对进入下一轮，供模型重新发起调用。
    tool_messages = [message for message in provider.calls[2] if message.role == "tool"]
    assert any("输出被截断" in message.content for message in tool_messages)
    assert isinstance(events[-1], AgentEndEvent)


@pytest.mark.asyncio
async def test_explicit_max_tokens_length_skips_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(settings, "llm_max_tokens", 5)
    executed: list[dict[str, Any]] = []
    registry = _registry(executed)
    call = ToolCallBlock(
        id="maxed-call",
        name="read_file",
        arguments={"path": "a.py"},
    )
    provider = _ScriptedProvider(
        [
            _end(
                AgentMessage.assistant(tool_calls=[call]),
                stop_reason="length",
                usage=Usage(input_tokens=10, output_tokens=5),
            ),
            _end(AgentMessage.assistant(text="已完成")),
        ]
    )

    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("读文件")],
            provider=provider,
            registry=registry,
        )
    ]

    # 输出已达显式 max_tokens：不触发压缩恢复，但仍拒绝执行残缺调用。
    assert len(provider.calls) == 2
    assert executed == []
    assert not any(isinstance(event, (CompactionEvent, RetryEvent)) for event in events)
    ends = [event for event in events if isinstance(event, ToolExecutionEndEvent)]
    assert len(ends) == 1
    assert ends[0].result.is_error is True
    assert "输出被截断，未执行" in ends[0].result.content


def test_arguments_error_survives_jsonl_session_roundtrip(tmp_path: Path) -> None:
    path = tmp_path / "args.jsonl"
    store = JsonlSessionStore(path, session_id="args")
    store.append_message(
        AgentMessage.assistant(
            tool_calls=[
                ToolCallBlock(
                    id="c1",
                    name="read_file",
                    arguments={},
                    raw_arguments='{"path": ',
                    arguments_error="Expecting value",
                )
            ]
        )
    )

    reopened = JsonlSessionStore(path, session_id="args")
    call = reopened.tree.build_messages()[0].tool_calls()[0]
    assert call.arguments_error == "Expecting value"
    assert call.raw_arguments == '{"path": '
