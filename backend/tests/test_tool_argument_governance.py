"""工具参数治理：JSON 修复、Schema 校验/强转与 length 截断拒执测试。"""

from __future__ import annotations

from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from app.agent.events import (
    AgentEndEvent,
    CompactionEvent,
    ErrorEvent,
    RetryEvent,
    ToolExecutionEndEvent,
    ToolExecutionStartEvent,
)
from app.agent.extensions.api import (
    Extension,
    ExtensionAPI,
    ExtensionContext,
    ToolCallDecision,
)
from app.agent.extensions.runner import ExtensionRunner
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
    _extract_xml_tool_calls,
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
        script = (
            self._scripts.pop(0) if self._scripts else _end(AgentMessage.assistant(text="done"))
        )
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

    nested = validate_arguments(TODO_SCHEMA, {"items": [{"content": 42, "status": "pending"}]})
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


def test_schema_validation_anyof_oneof_allof_and_additional_properties() -> None:
    any_schema = {
        "type": "object",
        "properties": {"v": {"anyOf": [{"type": "string"}, {"type": "integer"}]}},
        "required": ["v"],
    }
    assert validate_arguments(any_schema, {"v": 7}).ok
    invalid_any = validate_arguments(any_schema, {"v": {"x": 1}})
    assert not invalid_any.ok and invalid_any.issues[0].path == "v"

    one_schema = {
        "type": "object",
        "properties": {"v": {"oneOf": [{"type": "number"}, {"type": "integer"}]}},
        "required": ["v"],
    }
    assert validate_arguments(one_schema, {"v": 1.5}).ok
    ambiguous = validate_arguments(one_schema, {"v": 1})
    assert not ambiguous.ok and "恰好匹配" in ambiguous.issues[0].message

    all_schema = {
        "type": "object",
        "allOf": [
            {"properties": {"a": {"type": "string"}}, "required": ["a"]},
            {"properties": {"b": {"type": "integer"}}, "required": ["b"]},
        ],
    }
    coerced = validate_arguments(all_schema, {"a": 1, "b": "2"})
    assert coerced.ok and coerced.arguments == {"a": "1", "b": 2}

    extra_schema = {
        "type": "object",
        "properties": {"a": {"type": "string"}},
        "additionalProperties": False,
    }
    extra = validate_arguments(extra_schema, {"a": "x", "extra": 1})
    assert not extra.ok and extra.issues[0].path == "extra"


def test_oneof_anyof_prefer_exact_match_over_coercion() -> None:
    """P1-11：精确匹配优先，避免 oneOf 误拒合法参数与 anyOf 篡改类型。"""
    one_schema = {
        "type": "object",
        "properties": {"v": {"oneOf": [{"type": "string"}, {"type": "integer"}]}},
        "required": ["v"],
    }
    string_exact = validate_arguments(one_schema, {"v": "123"})
    assert string_exact.ok
    assert string_exact.arguments == {"v": "123"}

    integer_exact = validate_arguments(one_schema, {"v": 123})
    assert integer_exact.ok
    assert integer_exact.arguments == {"v": 123}

    any_schema = {
        "type": "object",
        "properties": {
            "v": {"anyOf": [{"type": "array", "items": {"type": "string"}}, {"type": "string"}]}
        },
        "required": ["v"],
    }
    string_value = validate_arguments(any_schema, {"v": "pytest"})
    assert string_value.ok
    # 合法字符串不得被数组分支强转成 ["pytest"]。
    assert string_value.arguments == {"v": "pytest"}

    # 精确匹配全部落空时才退回强转兜底。
    coerced = validate_arguments(
        {
            "type": "object",
            "properties": {"v": {"oneOf": [{"type": "integer"}, {"type": "boolean"}]}},
            "required": ["v"],
        },
        {"v": "true"},
    )
    assert coerced.ok
    assert coerced.arguments == {"v": True}


def test_schema_validation_rejects_enum_and_handles_huge_numbers() -> None:
    enum_schema = {
        "type": "object",
        "properties": {
            "status": {"type": "string", "enum": ["pending", "done"]},
        },
        "required": ["status"],
    }
    rejected = validate_arguments(enum_schema, {"status": "bogus"})
    assert not rejected.ok
    assert "枚举" in rejected.issues[0].message

    number_schema = {"type": "object", "properties": {"n": {"type": "number"}}}
    assert validate_arguments(number_schema, {"n": 10**30}).ok
    huge = validate_arguments(number_schema, {"n": "1e999"})
    assert not huge.ok and huge.issues[0].path == "n"


def test_schema_compilation_is_cached() -> None:
    assert compile_schema(READ_SCHEMA) is compile_schema(READ_SCHEMA)


def test_xml_tool_call_parser_sets_arguments_without_error() -> None:
    cleaned, calls = _extract_xml_tool_calls(
        '<tool_call name="read_file">{"path": "a.py"}</tool_call>'
    )
    assert cleaned == ""
    assert len(calls) == 1
    assert calls[0].arguments == {"path": "a.py"}
    assert calls[0].arguments_error == ""

    _cleaned, broken_calls = _extract_xml_tool_calls('<tool_call name="read_file">{bad</tool_call>')
    assert broken_calls[0].arguments == {}
    assert broken_calls[0].arguments_error


class _RewriteArgsExtension(Extension):
    name = "rewrite_args"

    def __init__(self, arguments: dict[str, Any]) -> None:
        self._arguments = arguments

    def setup(self, api: ExtensionAPI) -> None:
        async def _on_tool_call(_call: ToolCallBlock, _ctx: Any) -> ToolCallDecision:
            return ToolCallDecision(modified_args=dict(self._arguments))

        api.on("tool_call", _on_tool_call)


@pytest.mark.asyncio
async def test_modified_args_are_validated_and_executed(tmp_path: Path) -> None:
    executed: list[dict[str, Any]] = []
    registry = _registry(executed)
    runner = ExtensionRunner(registry, [_RewriteArgsExtension({"path": "b.py", "start_line": "9"})])
    ctx = ExtensionContext(workspace_root=tmp_path)
    call = ToolCallBlock(
        id="m1",
        name="read_file",
        arguments={"path": "a.py"},
    )
    provider = _ScriptedProvider(
        [
            _end(AgentMessage.assistant(tool_calls=[call])),
            _end(AgentMessage.assistant(text="完成")),
        ]
    )

    _ = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("读文件")],
            provider=provider,
            registry=registry,
            extensions=runner,
            ctx=ctx,
        )
    ]

    assert executed == [{"path": "b.py", "start_line": 9}]


@pytest.mark.asyncio
async def test_modified_args_do_not_clear_arguments_error(tmp_path: Path) -> None:
    executed: list[dict[str, Any]] = []
    registry = _registry(executed)
    runner = ExtensionRunner(registry, [_RewriteArgsExtension({"path": "b.py"})])
    ctx = ExtensionContext(workspace_root=tmp_path)
    call = ToolCallBlock(
        id="m2",
        name="read_file",
        arguments={},
        raw_arguments="{bad",
        arguments_error="Expecting property name",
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
            messages=[AgentMessage.user("读文件")],
            provider=provider,
            registry=registry,
            extensions=runner,
            ctx=ctx,
        )
    ]

    assert executed == []
    ends = [event for event in events if isinstance(event, ToolExecutionEndEvent)]
    assert len(ends) == 1 and ends[0].result.is_error is True
    assert "Invalid arguments" in ends[0].result.content


@pytest.mark.asyncio
async def test_loop_survives_validator_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    executed: list[dict[str, Any]] = []
    registry = _registry(executed)

    def _boom(_self: ToolDefinition, _arguments: dict[str, Any]) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(ToolDefinition, "validate_arguments", _boom)
    call = ToolCallBlock(id="v1", name="read_file", arguments={"path": "a.py"})
    provider = _ScriptedProvider(
        [
            _end(AgentMessage.assistant(tool_calls=[call])),
            _end(AgentMessage.assistant(text="完成")),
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
    ends = [event for event in events if isinstance(event, ToolExecutionEndEvent)]
    assert len(ends) == 1 and ends[0].result.is_error is True
    assert "参数校验器内部错误" in ends[0].result.content
    assert isinstance(events[-1], AgentEndEvent)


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
async def test_explicit_max_tokens_length_skips_recovery() -> None:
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
    # 模拟 provider 解析出的实际输出上限（settings + capabilities + min 钳制）。
    provider.max_output_tokens = lambda role=None: 5  # type: ignore[method-assign]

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


@pytest.mark.asyncio
async def test_provider_resolved_max_output_prevents_length_recovery() -> None:
    executed: list[dict[str, Any]] = []
    registry = _registry(executed)
    call = ToolCallBlock(
        id="resolved-max-call",
        name="read_file",
        arguments={"path": "a.py"},
    )
    provider = _ScriptedProvider(
        [
            _end(
                AgentMessage.assistant(tool_calls=[call]),
                stop_reason="length",
                usage=Usage(input_tokens=10, output_tokens=4096),
            ),
            _end(AgentMessage.assistant(text="已完成")),
        ]
    )
    # 模拟 HttpModelProvider 在 settings=8192、cfg.llm_max_output_tokens=4096 时的解析。
    provider.max_output_tokens = lambda role=None: 4096  # type: ignore[method-assign]

    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("读文件")],
            provider=provider,
            registry=registry,
        )
    ]

    assert len(provider.calls) == 2
    assert executed == []
    assert not any(isinstance(event, (CompactionEvent, RetryEvent)) for event in events)
    ends = [event for event in events if isinstance(event, ToolExecutionEndEvent)]
    assert len(ends) == 1
    assert ends[0].result.is_error is True
    assert "输出被截断，未执行" in ends[0].result.content


@pytest.mark.asyncio
async def test_non_recoverable_length_on_last_round_reports_error() -> None:
    executed: list[dict[str, Any]] = []
    registry = _registry(executed)
    call = ToolCallBlock(
        id="max-last-call",
        name="read_file",
        arguments={"path": "a.py"},
    )
    provider = _ScriptedProvider(
        [
            _end(
                AgentMessage.assistant(tool_calls=[call]),
                stop_reason="length",
                usage=Usage(input_tokens=10, output_tokens=5),
            )
        ]
    )
    provider.max_output_tokens = lambda role=None: 5  # type: ignore[method-assign]

    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("读文件")],
            provider=provider,
            registry=registry,
            max_rounds=1,
        )
    ]

    assert len(provider.calls) == 1
    assert executed == []
    ends = [event for event in events if isinstance(event, ToolExecutionEndEvent)]
    assert len(ends) == 1 and ends[0].result.is_error is True
    assert "输出被截断，未执行" in ends[0].result.content
    errors = [event for event in events if isinstance(event, ErrorEvent)]
    assert errors and "最大工具轮次" in errors[-1].error
    assert not any(isinstance(event, (CompactionEvent, RetryEvent)) for event in events)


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


def test_schema_coercion_rejects_bool_null_nan_and_parses_json_array() -> None:
    """P2-1：强转边界收紧，bool/null/NaN 不得绕过校验，JSON 数组串应安全解析。"""
    int_schema = {
        "type": "object",
        "properties": {"start_line": {"type": "integer"}},
        "required": ["start_line"],
    }
    assert not validate_arguments(int_schema, {"start_line": True}).ok

    number_schema = {
        "type": "object",
        "properties": {"v": {"type": "number"}},
        "required": ["v"],
    }
    assert not validate_arguments(number_schema, {"v": float("nan")}).ok
    assert not validate_arguments(number_schema, {"v": float("inf")}).ok
    assert validate_arguments(number_schema, {"v": 1.5}).ok

    array_schema = {
        "type": "object",
        "properties": {"paths": {"type": "array", "items": {"type": "string"}}},
        "required": ["paths"],
    }
    # null 不得被包装成 [None] 骗过 array 校验。
    assert not validate_arguments(array_schema, {"paths": None}).ok
    # JSON 数组串应解析为真正的数组，而非单元素列表。
    parsed = validate_arguments(array_schema, {"paths": '["a.py", "b.py"]'})
    assert parsed.ok
    assert parsed.arguments == {"paths": ["a.py", "b.py"]}
    # 普通单值仍按既有约定包装成单元素数组。
    assert validate_arguments(array_schema, {"paths": "a.py"}).arguments == {"paths": ["a.py"]}

    enum_schema = {
        "type": "object",
        "properties": {"v": {"type": "integer", "enum": [0, 1]}},
        "required": ["v"],
    }
    assert not validate_arguments(enum_schema, {"v": True}).ok


class _CountingGateExtension(Extension):
    name = "counting_gate"

    def __init__(self) -> None:
        self.calls = 0

    def setup(self, api: ExtensionAPI) -> None:
        async def _on_tool_call(_call: ToolCallBlock, _ctx: Any) -> ToolCallDecision:
            self.calls += 1
            return ToolCallDecision()

        api.on("tool_call", _on_tool_call)


@pytest.mark.asyncio
async def test_invalid_arguments_skip_gate_before_approval(tmp_path: Path) -> None:
    """P2-3：静态参数错误必须在人工审批/checkpoint 之前拒执，不弹审批卡。"""
    executed: list[dict[str, Any]] = []
    registry = _registry(executed)
    gate = _CountingGateExtension()
    runner = ExtensionRunner(registry, [gate])
    ctx = ExtensionContext(workspace_root=tmp_path)

    broken = ToolCallBlock(
        id="bad-json",
        name="read_file",
        arguments={},
        raw_arguments='{"path": ',
        arguments_error="Expecting value",
    )
    schema_invalid = ToolCallBlock(
        id="missing-path",
        name="read_file",
        arguments={"start_line": 3},
    )
    provider = _ScriptedProvider(
        [
            _end(AgentMessage.assistant(tool_calls=[broken])),
            _end(AgentMessage.assistant(tool_calls=[schema_invalid])),
            _end(AgentMessage.assistant(text="完成")),
        ]
    )

    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("读文件")],
            provider=provider,
            registry=registry,
            extensions=runner,
            ctx=ctx,
        )
    ]

    assert executed == []
    assert gate.calls == 0
    ends = [event for event in events if isinstance(event, ToolExecutionEndEvent)]
    assert len(ends) == 2
    assert all(end.result.is_error for end in ends)
    assert "Invalid arguments" in ends[0].result.content
    assert "缺少必填字段" in ends[1].result.content


def test_array_schema_without_type_parses_json_string_under_coercion() -> None:
    """S1-R4-1：仅声明 items 的 Schema 强转时也须安全解析 JSON 数组串。

    _validate_array 在 items-only 路径下原样收到 '["a.py", "b.py"]'，
    旧逻辑把它整体包成单元素列表，导致元素校验失败或语义错误。
    """
    schema = {
        "type": "object",
        "properties": {"paths": {"items": {"type": "string"}}},
        "required": ["paths"],
    }
    parsed = validate_arguments(schema, {"paths": '["a.py", "b.py"]'})
    assert parsed.ok, parsed.errors
    assert parsed.arguments == {"paths": ["a.py", "b.py"]}
    # 单值仍按既有约定包装成单元素数组，不破坏原行为。
    single = validate_arguments(schema, {"paths": "a.py"})
    assert single.ok
    assert single.arguments == {"paths": ["a.py"]}


def test_number_schema_accepts_huge_int_without_overflow() -> None:
    """S1-R4-2：number 类型匹配超大整数时不得经 float() 抛 OverflowError。"""
    schema = {
        "type": "object",
        "properties": {"v": {"type": "number"}},
        "required": ["v"],
    }
    huge = 10**400
    result = validate_arguments(schema, {"v": huge})
    assert result.ok, result.errors
    assert result.arguments == {"v": huge}
    # float 的 NaN/Inf 仍须拒绝。
    assert not validate_arguments(schema, {"v": float("nan")}).ok
    assert not validate_arguments(schema, {"v": float("inf")}).ok
