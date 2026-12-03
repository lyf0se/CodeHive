"""上下文溢出恢复、append-only 剔除与可恢复 length 续跑测试。"""

from __future__ import annotations

from collections import deque
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from app.agent.agent import AgentRuntime
from app.agent.events import (
    AgentEndEvent,
    CompactionEvent,
    ErrorEvent,
    MessageEndEvent,
    RetryEvent,
    ToolExecutionEndEvent,
    ToolExecutionStartEvent,
)
from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.builtin.compaction_ext import CompactionExtension
from app.agent.extensions.runner import ExtensionRunner
from app.agent.loop import run_agent_loop
from app.agent.session.store import JsonlSessionStore
from app.agent.session.tree import SessionTree
from app.agent.tools.base import ToolRegistry
from app.ai.stream import (
    ModelProvider,
    context_input_tokens,
    is_context_overflow_error,
    is_recoverable_length,
    is_silent_context_overflow,
)
from app.ai.types import (
    AgentMessage,
    LLMMessage,
    StreamEnd,
    StreamError,
    StreamEvent,
    TextDelta,
    ThinkingDelta,
    ToolCallBlock,
    Usage,
)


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
        script = self._scripts.pop(0) if self._scripts else _end("done")
        for event in script:
            yield event


def _end(
    text: str = "",
    *,
    stop_reason: str = "stop",
    usage: Usage | None = None,
    tool_calls: list[ToolCallBlock] | None = None,
) -> list[StreamEvent]:
    message = AgentMessage.assistant(text=text, tool_calls=tool_calls)
    return [
        StreamEnd(
            message=message,
            usage=usage or Usage(input_tokens=10, output_tokens=5),
            stop_reason=stop_reason,
            model="mock",
        )
    ]


def _history(prefix: str = "pay") -> list[AgentMessage]:
    """构造足够多轮次的历史，保证强制压缩能选中有效切点。"""
    messages: list[AgentMessage] = [AgentMessage.user("修复支付模块并补全测试")]
    for index in range(5):
        path = f"{prefix}/mod_{index}.py"
        messages.append(
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id=f"history-{index}",
                        name="read_file",
                        arguments={"path": path},
                    )
                ]
            )
        )
        messages.append(
            AgentMessage.tool_result(
                tool_call_id=f"history-{index}",
                tool_name="read_file",
                content=f'{{"ok": true, "path": "{path}"}}',
            )
        )
    return messages


def _runtime_parts(
    tmp_path: Path,
) -> tuple[SessionTree, list[AgentMessage], ToolRegistry, ExtensionRunner, ExtensionContext]:
    session = SessionTree("overflow-test")
    messages = _history()
    for message in messages:
        session.append_message(message)
    registry = ToolRegistry()
    extensions = ExtensionRunner(registry, [CompactionExtension()])
    ctx = ExtensionContext(
        workspace_root=tmp_path,
        session=session,
        system_prompt="STATIC_SYSTEM",
        context_window_tokens=1000,
    )
    return session, messages, registry, extensions, ctx


def test_overflow_error_classification_covers_provider_messages() -> None:
    messages = [
        "LLM HTTP 400: prompt is too long: 213462 tokens > 200000 maximum",
        'LLM HTTP 413: {"error":{"type":"request_too_large"}}',
        "Your input exceeds the context window of this model",
        "Requested token count exceeds the model's maximum context length of 131072 tokens",
        "Input length (265330) exceeds model's maximum context length (262144).",
        "The input token count (1196265) exceeds the maximum number of tokens allowed (1048575)",
        "prompt too long; exceeded max context length by 3 tokens",
    ]
    for message in messages:
        assert is_context_overflow_error(message) is True, message

    # HTTP 413 无论 body 文案都视为请求体超限；限流错误不能误判为溢出。
    assert is_context_overflow_error("upstream error", 413) is True
    assert (
        is_context_overflow_error(
            "ThrottlingException: Too many tokens, please wait before trying again."
        )
        is False
    )
    assert is_context_overflow_error("429 too many requests") is False
    assert is_context_overflow_error("429 too many tokens, please retry") is False
    assert is_context_overflow_error("Too many tokens per minute, please retry") is False
    # 限流 / 服务端故障状态码即便带超窗文案也不能触发上下文恢复。
    assert is_context_overflow_error("prompt is too long", 429) is False
    assert is_context_overflow_error("context window exceeded", 503) is False
    # token 数量中的 429 是数字而非 HTTP 状态，仍应识别为超窗。
    assert (
        is_context_overflow_error(
            "prompt has 429 tokens, but the configured context size is 100", 400
        )
        is True
    )
    assert (
        is_context_overflow_error(
            "Input length (429 tokens) exceeds model's maximum context length (100).",
            400,
        )
        is True
    )
    # "429 input tokens" 这种非紧邻形态同样不能误判为限流。
    assert is_context_overflow_error("429 input tokens are allowed", 400) is False
    assert is_context_overflow_error("LLM HTTP 429: rate limit exceeded") is False
    # P2-4：exceeds the limit 必须带 token/上下文语境，工具数量上限不得误判为超窗。
    assert is_context_overflow_error("exceeds the limit of 128 tools") is False
    assert is_context_overflow_error("prompt exceeds the limit of 8192 tokens") is True
    # 兜底：部分供应商只返回裸数字，仍应识别为上下文超窗。
    assert is_context_overflow_error("Request exceeds the limit of 131072") is True
    assert is_context_overflow_error("Input exceeds the limit of 1,048,576") is True
    # 但裸数字兜底不得把工具/图片等非上下文限额误判为超窗。
    assert is_context_overflow_error("exceeds the limit of 1000 tools") is False
    assert is_context_overflow_error("exceeds the limit of 2048 images") is False
    # 带 LLM HTTP 前缀的空 body 状态码规则必须能命中（旧正则为死规则）。
    assert is_context_overflow_error("LLM HTTP 400: 400 (no body)", 400) is True
    assert is_context_overflow_error("413 status code (no body)") is True


def test_silent_overflow_and_length_recovery_helpers() -> None:
    # stream.py 归一化后三种协议的 Usage 口径一致：input 只含未命中缓存的输入，
    # 总上下文输入恒为 input_tokens + cache_read_tokens + cache_write_tokens。
    assert is_silent_context_overflow(Usage(input_tokens=120), 100, "openai") is True
    assert (
        is_silent_context_overflow(Usage(input_tokens=80, cache_read_tokens=30), 100, "openai")
        is True
    )
    assert (
        is_silent_context_overflow(Usage(input_tokens=80, cache_read_tokens=30), 100, "anthropic")
        is True
    )
    # cache_write_tokens 同样占用上下文窗口，且不再因协议不同被漏算。
    assert (
        is_silent_context_overflow(
            Usage(
                input_tokens=50,
                cache_read_tokens=20,
                cache_write_tokens=40,
            ),
            100,
            "anthropic",
        )
        is True
    )
    assert (
        is_silent_context_overflow(
            Usage(
                input_tokens=50,
                cache_read_tokens=20,
                cache_write_tokens=40,
            ),
            100,
            "openai",
        )
        is True
    )
    # 回归：OpenAI/Responses 高缓存命中时不得低估真实窗口占用。
    cached_usage = Usage(input_tokens=10_000, cache_read_tokens=195_000)
    assert context_input_tokens(cached_usage, "openai") == 205_000
    assert context_input_tokens(cached_usage, "responses") == 205_000
    assert context_input_tokens(cached_usage, "anthropic") == 205_000
    assert is_silent_context_overflow(cached_usage, 200_000, "openai") is True
    assert is_recoverable_length("length", 10) is True
    assert is_recoverable_length("max_tokens", 10) is True
    assert is_recoverable_length("stop", 10) is False
    # P2-4：零输出的 length 截断没有可恢复内容，压缩重试只会空转。
    assert is_recoverable_length("length", 0) is False
    assert is_recoverable_length("max_tokens", 0) is False
    # 显式输出上限：达到上限的 length 不再做压缩恢复。
    assert is_recoverable_length("length", 10, 10) is False
    assert is_recoverable_length("length", 9, 10) is True
    assert is_recoverable_length("length", 10, 0) is True


@pytest.mark.asyncio
async def test_overflow_error_omits_failed_attempt_and_retries_once(tmp_path: Path) -> None:
    session, messages, registry, extensions, ctx = _runtime_parts(tmp_path)
    provider = _ScriptedProvider(
        [
            [
                StreamError(
                    error=("LLM HTTP 400: prompt is too long: 213462 tokens > 200000 maximum"),
                    status_code=400,
                )
            ],
            _end("恢复后的完整回答"),
        ]
    )

    events = [
        event
        async for event in run_agent_loop(
            messages=messages,
            provider=provider,
            registry=registry,
            extensions=extensions,
            ctx=ctx,
            on_append_message=session.append_message,
            on_context_edit=lambda target, replacement: session.append_context_edit(
                target_message_id=target, replacement=replacement
            ),
        )
    ]

    assert len(provider.calls) == 2
    compactions = [event for event in events if isinstance(event, CompactionEvent)]
    assert [event.status for event in compactions] == ["start", "end"]
    assert compactions[-1].applied is True
    retries = [event for event in events if isinstance(event, RetryEvent)]
    assert len(retries) == 1 and retries[0].reason == "overflow"
    assert isinstance(events[-1], AgentEndEvent) and events[-1].aborted is False

    # append-only：失败 assistant 原文保留，但 context_edit 将其从模型投影剔除。
    edits = [entry for entry in session.entries if entry.kind == "context_edit"]
    assert len(edits) == 1 and edits[0].payload["replacement"] is None
    target_id = edits[0].payload["target_message_id"]
    raw_entries = [
        entry
        for entry in session.entries
        if entry.kind == "message" and entry.payload["message"]["id"] == target_id
    ]
    assert raw_entries
    assert "prompt is too long" in raw_entries[0].payload["message"]["metadata"]["error"]
    assert any(entry.kind == "compaction" for entry in session.entries)
    assert all(message.id != target_id for message in session.build_messages())


@pytest.mark.asyncio
async def test_length_truncation_omits_partial_attempt_and_retries(tmp_path: Path) -> None:
    session, messages, registry, extensions, ctx = _runtime_parts(tmp_path)
    partial = AgentMessage.assistant(
        text="TRUNCATED_ATTEMPT",
        tool_calls=[
            ToolCallBlock(id="truncated-call", name="read_file", arguments={"path": "x.py"})
        ],
    )
    provider = _ScriptedProvider(
        [
            [
                TextDelta(delta="TRUNCATED_ATTEMPT"),
                StreamEnd(
                    message=partial,
                    usage=Usage(input_tokens=10, output_tokens=3),
                    stop_reason="length",
                    model="mock",
                ),
            ],
            _end("完整回答"),
        ]
    )

    events = [
        event
        async for event in run_agent_loop(
            messages=messages,
            provider=provider,
            registry=registry,
            extensions=extensions,
            ctx=ctx,
            on_append_message=session.append_message,
            on_context_edit=lambda target, replacement: session.append_context_edit(
                target_message_id=target, replacement=replacement
            ),
        )
    ]

    assert len(provider.calls) == 2
    # 被截断的工具调用绝不执行。
    assert not any(isinstance(event, ToolExecutionStartEvent) for event in events)
    retries = [event for event in events if isinstance(event, RetryEvent)]
    assert len(retries) == 1 and retries[0].reason == "length"
    assert isinstance(events[-1], AgentEndEvent) and events[-1].aborted is False

    retry_request_text = "\n".join(
        message.content for message in provider.calls[1] if message.role in {"user", "assistant"}
    )
    assert "TRUNCATED_ATTEMPT" not in retry_request_text
    retry_call_ids = {call.id for message in provider.calls[1] for call in message.tool_calls}
    assert "truncated-call" not in retry_call_ids

    edits = [entry for entry in session.entries if entry.kind == "context_edit"]
    assert len(edits) == 1
    target_id = edits[0].payload["target_message_id"]
    rebuilt = session.build_messages()
    assert all(message.id != target_id for message in rebuilt)
    assert "TRUNCATED_ATTEMPT" not in "\n".join(m.text_content() for m in rebuilt)


@pytest.mark.asyncio
async def test_recoverable_length_retry_skips_message_end_for_discarded_attempt(
    tmp_path: Path,
) -> None:
    """P1-4：被压缩重试丢弃的失败尝试不结算 MessageEnd，避免 think/note 残留落库。"""
    session, messages, registry, extensions, ctx = _runtime_parts(tmp_path)
    partial = AgentMessage.assistant(
        text="DISCARDED_TEXT",
        thinking="DISCARDED_THINKING",
        tool_calls=[
            ToolCallBlock(id="truncated-call", name="read_file", arguments={"path": "x.py"})
        ],
    )
    provider = _ScriptedProvider(
        [
            [
                ThinkingDelta(delta="DISCARDED_THINKING"),
                TextDelta(delta="DISCARDED_TEXT"),
                StreamEnd(
                    message=partial,
                    usage=Usage(input_tokens=10, output_tokens=3),
                    stop_reason="length",
                    model="mock",
                ),
            ],
            _end("完整回答"),
        ]
    )

    events = [
        event
        async for event in run_agent_loop(
            messages=messages,
            provider=provider,
            registry=registry,
            extensions=extensions,
            ctx=ctx,
            on_append_message=session.append_message,
            on_context_edit=lambda target, replacement: session.append_context_edit(
                target_message_id=target, replacement=replacement
            ),
        )
    ]

    assert len(provider.calls) == 2
    # 失败尝试不再产生 MessageEndEvent；唯一的结算事件属于重试后的成功轮，
    # 且必须发生在 RetryEvent 之后，桥接层因此不会为失败尝试落 think/note 步骤。
    message_ends = [event for event in events if isinstance(event, MessageEndEvent)]
    assert len(message_ends) == 1
    assert message_ends[0].message.text_content() == "完整回答"
    retry_index = next(index for index, event in enumerate(events) if isinstance(event, RetryEvent))
    end_index = next(
        index for index, event in enumerate(events) if isinstance(event, MessageEndEvent)
    )
    assert retry_index < end_index

    # append-only 原文保留，但通过 context_edit 移出模型投影。
    edits = [entry for entry in session.entries if entry.kind == "context_edit"]
    assert len(edits) == 1
    target_id = edits[0].payload["target_message_id"]
    assert all(message.id != target_id for message in session.build_messages())


@pytest.mark.asyncio
async def test_second_length_failure_fails_calls_without_executing(tmp_path: Path) -> None:
    session, messages, registry, extensions, ctx = _runtime_parts(tmp_path)

    def _truncated() -> list[StreamEvent]:
        return _end(
            "部分输出",
            stop_reason="length",
            usage=Usage(input_tokens=10, output_tokens=2),
            tool_calls=[
                ToolCallBlock(id="still-truncated", name="read_file", arguments={"path": "y.py"})
            ],
        )

    provider = _ScriptedProvider([_truncated(), _truncated(), _end("已重新完成")])
    events = [
        event
        async for event in run_agent_loop(
            messages=messages,
            provider=provider,
            registry=registry,
            extensions=extensions,
            ctx=ctx,
            on_append_message=session.append_message,
            on_context_edit=lambda target, replacement: session.append_context_edit(
                target_message_id=target, replacement=replacement
            ),
        )
    ]

    assert len(provider.calls) == 3
    starts = [event for event in events if isinstance(event, ToolExecutionStartEvent)]
    ends = [event for event in events if isinstance(event, ToolExecutionEndEvent)]
    assert len(starts) == 1 and len(ends) == 1
    assert ends[0].result.is_error is True
    assert "输出被截断，未执行" in ends[0].result.content
    assert isinstance(events[-1], AgentEndEvent) and events[-1].aborted is False
    # 第一次失败尝试被 context_edit 省略；第二次保留 assistant 以配对错误结果。
    assert len([entry for entry in session.entries if entry.kind == "context_edit"]) == 1
    tool_messages = [message for message in provider.calls[2] if message.role == "tool"]
    assert any("输出被截断" in message.content for message in tool_messages)


@pytest.mark.asyncio
async def test_second_length_on_last_round_reports_error(tmp_path: Path) -> None:
    session, messages, registry, extensions, ctx = _runtime_parts(tmp_path)

    def _truncated(call_id: str) -> list[StreamEvent]:
        return _end(
            "半截输出",
            stop_reason="length",
            usage=Usage(input_tokens=10, output_tokens=2),
            tool_calls=[ToolCallBlock(id=call_id, name="read_file", arguments={"path": "a.py"})],
        )

    provider = _ScriptedProvider([_truncated("l1"), _truncated("l2"), _end("不应调用")])
    events = [
        event
        async for event in run_agent_loop(
            messages=messages,
            provider=provider,
            registry=registry,
            extensions=extensions,
            ctx=ctx,
            max_rounds=2,
            on_append_message=session.append_message,
            on_context_edit=lambda target, replacement: session.append_context_edit(
                target_message_id=target, replacement=replacement
            ),
        )
    ]

    assert len(provider.calls) == 2
    ends = [event for event in events if isinstance(event, ToolExecutionEndEvent)]
    assert len(ends) == 1
    assert ends[0].result.is_error is True
    assert "输出被截断，未执行" in ends[0].result.content
    errors = [event for event in events if isinstance(event, ErrorEvent)]
    assert errors and "最大工具轮次" in errors[-1].error
    assert isinstance(events[-1], AgentEndEvent) and events[-1].aborted is False


@pytest.mark.asyncio
async def test_overflow_recovery_on_last_round_reports_error() -> None:
    provider = _ScriptedProvider(
        [
            [
                StreamError(
                    error="prompt is too long: 999999 tokens > 200000 maximum",
                    status_code=400,
                )
            ]
        ]
    )
    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("hi")],
            provider=provider,
            registry=ToolRegistry(),
            max_rounds=1,
        )
    ]

    assert len(provider.calls) == 1
    errors = [event for event in events if isinstance(event, ErrorEvent)]
    assert errors and "最大工具轮次" in errors[-1].error
    assert not any(isinstance(event, (CompactionEvent, RetryEvent)) for event in events)
    assert isinstance(events[-1], AgentEndEvent)


@pytest.mark.asyncio
async def test_length_recovery_on_last_round_fails_calls_explicitly() -> None:
    provider = _ScriptedProvider(
        [
            _end(
                "半截输出",
                stop_reason="length",
                usage=Usage(input_tokens=10, output_tokens=2),
                tool_calls=[
                    ToolCallBlock(id="late-call", name="read_file", arguments={"path": "a.py"})
                ],
            )
        ]
    )
    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("hi")],
            provider=provider,
            registry=ToolRegistry(),
            max_rounds=1,
        )
    ]

    assert len(provider.calls) == 1
    ends = [event for event in events if isinstance(event, ToolExecutionEndEvent)]
    assert len(ends) == 1
    assert ends[0].result.is_error is True
    assert "输出被截断，未执行" in ends[0].result.content
    errors = [event for event in events if isinstance(event, ErrorEvent)]
    assert errors and "最大工具轮次" in errors[-1].error
    assert not any(isinstance(event, (CompactionEvent, RetryEvent)) for event in events)


@pytest.mark.asyncio
async def test_silent_usage_overflow_recovers_after_compaction(tmp_path: Path) -> None:
    session, messages, registry, extensions, ctx = _runtime_parts(tmp_path)
    provider = _ScriptedProvider(
        [
            _end(
                "OVERFLOW_RESPONSE",
                usage=Usage(input_tokens=5000, output_tokens=5),
            ),
            _end("静默超窗恢复成功"),
        ]
    )

    events = [
        event
        async for event in run_agent_loop(
            messages=messages,
            provider=provider,
            registry=registry,
            extensions=extensions,
            ctx=ctx,
            on_append_message=session.append_message,
            on_context_edit=lambda target, replacement: session.append_context_edit(
                target_message_id=target, replacement=replacement
            ),
        )
    ]

    assert len(provider.calls) == 2
    retries = [event for event in events if isinstance(event, RetryEvent)]
    assert len(retries) == 1 and retries[0].reason == "overflow"
    retry_request_text = "\n".join(
        message.content for message in provider.calls[1] if message.role in {"user", "assistant"}
    )
    assert "OVERFLOW_RESPONSE" not in retry_request_text
    assert isinstance(events[-1], AgentEndEvent) and events[-1].aborted is False


@pytest.mark.asyncio
async def test_force_compaction_applied_does_not_write_back_next_mask_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1-5：强制压缩成功后，下一轮 cooldown/mask 副本不得覆写主消息列表。"""
    _session, messages, registry, extensions, ctx = _runtime_parts(tmp_path)
    marker = "MASK_COPY_MARKER"

    async def _fake_transform(
        messages_arg: list[AgentMessage], _extensions: Any, ctx_arg: ExtensionContext
    ) -> list[AgentMessage]:
        if ctx_arg.state.get("force_compaction"):
            ctx_arg.state["last_compaction"] = {
                "applied": True,
                "tokens_before": 100,
                "tokens_after": 50,
            }
            ctx_arg.state["compacted_this_round"] = True
            return [AgentMessage.user("COMPACTED_HANDOFF"), *messages_arg[-2:]]
        # 模拟冷却期 / masked_only：仅返回本次请求用的 mask 副本。
        return [AgentMessage.user(marker), *messages_arg[-2:]]

    monkeypatch.setattr("app.agent.loop.transform_context", _fake_transform)
    provider = _ScriptedProvider(
        [
            [
                StreamError(
                    error="LLM HTTP 400: prompt is too long: 999999 tokens > 200000 maximum",
                    status_code=400,
                )
            ],
            _end("恢复成功"),
        ]
    )

    events = [
        event
        async for event in run_agent_loop(
            messages=messages,
            provider=provider,
            registry=registry,
            extensions=extensions,
            ctx=ctx,
        )
    ]

    assert len(provider.calls) == 2
    assert any(isinstance(event, CompactionEvent) for event in events)
    main_text = "\n".join(message.text_content() for message in messages)
    assert marker not in main_text
    assert "COMPACTED_HANDOFF" in main_text


@pytest.mark.asyncio
async def test_force_compaction_not_applied_keeps_main_messages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1-5：no_cut_point 等 applied=False 的强制压缩绝不覆写主消息列表。"""
    _session, messages, registry, extensions, ctx = _runtime_parts(tmp_path)
    marker = "MASKED_FOR_THIS_REQUEST"

    async def _fake_transform(
        messages_arg: list[AgentMessage], _extensions: Any, ctx_arg: ExtensionContext
    ) -> list[AgentMessage]:
        if ctx_arg.state.get("force_compaction"):
            ctx_arg.state["last_compaction"] = {
                "applied": False,
                "reason": "no_cut_point",
            }
            return [AgentMessage.user(marker), *messages_arg[-2:]]
        return list(messages_arg)

    monkeypatch.setattr("app.agent.loop.transform_context", _fake_transform)
    provider = _ScriptedProvider(
        [
            [
                StreamError(
                    error="LLM HTTP 400: prompt is too long: 999999 tokens > 200000 maximum",
                    status_code=400,
                )
            ],
            _end("恢复成功"),
        ]
    )

    events = [
        event
        async for event in run_agent_loop(
            messages=messages,
            provider=provider,
            registry=registry,
            extensions=extensions,
            ctx=ctx,
        )
    ]

    assert len(provider.calls) == 2
    compactions = [event for event in events if isinstance(event, CompactionEvent)]
    assert compactions and compactions[-1].applied is False
    main_text = "\n".join(message.text_content() for message in messages)
    assert marker not in main_text
    # 原始历史（含首条用户目标）必须完整保留，不能被单次 mask 副本替换。
    assert "修复支付模块并补全测试" in main_text


@pytest.mark.asyncio
async def test_agent_runtime_persists_context_edit_to_jsonl(tmp_path: Path) -> None:
    path = tmp_path / "sessions" / "conv.jsonl"
    store = JsonlSessionStore(path, session_id="conv")
    provider = _ScriptedProvider(
        [
            [StreamError(error="prompt is too long: 999999 tokens > 200000 maximum")],
            _end("恢复后的回答"),
        ]
    )
    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=provider,
        session_store=store,
        extensions=[CompactionExtension()],
        system_prompt="STATIC_SYSTEM",
        conversation_id="conv",
    )

    events = [
        event
        async for event in runtime.prompt(
            initial_messages=_history(),
            persist_user_to_session=False,
        )
    ]

    assert len(provider.calls) == 2
    assert any(isinstance(event, RetryEvent) for event in events)
    reopened = JsonlSessionStore(path, session_id="conv")
    edits = [entry for entry in reopened.tree.entries if entry.kind == "context_edit"]
    assert len(edits) == 1
    target_id = edits[0].payload["target_message_id"]
    assert target_id not in {message.id for message in reopened.tree.build_messages()}
    # B1：强制压缩锚点（含 file_ops）必须通过 JsonlSessionStore 真正落盘。
    compactions = [entry for entry in reopened.tree.entries if entry.kind == "compaction"]
    assert len(compactions) == 1
    assert compactions[0].payload["first_kept_entry_id"]
    assert "pay/mod_0.py" in compactions[0].payload["file_ops"]["read"]
    # 失败尝试的原文（含错误信息）仍在 JSONL 中，只是被 context_edit 省略。
    assert "prompt is too long" in path.read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_compaction_file_ops_survive_runtime_restart(tmp_path: Path) -> None:
    """ctx.state 跨请求丢失后，仍能通过已落盘的压缩锚点继承 file_ops。"""
    path = tmp_path / "sessions" / "restart.jsonl"

    store1 = JsonlSessionStore(path, session_id="restart")
    provider1 = _ScriptedProvider(
        [
            [StreamError(error="prompt is too long: 999999 tokens > 200000 maximum")],
            _end("第一轮恢复完成"),
        ]
    )
    runtime1 = AgentRuntime(
        workspace_root=tmp_path,
        provider=provider1,
        session_store=store1,
        extensions=[CompactionExtension()],
        system_prompt="STATIC_SYSTEM",
        conversation_id="restart",
    )
    _ = [
        event
        async for event in runtime1.prompt(
            initial_messages=_history("pay"),
            persist_user_to_session=False,
        )
    ]

    reopened1 = JsonlSessionStore(path, session_id="restart")
    first_compaction = next(entry for entry in reopened1.tree.entries if entry.kind == "compaction")
    assert "pay/mod_0.py" in first_compaction.payload["file_ops"]["read"]

    # 第二个运行时使用全新 ExtensionContext（state 为空），仅靠 JSONL 恢复的锚点继承台账。
    store2 = JsonlSessionStore(path, session_id="restart")
    provider2 = _ScriptedProvider(
        [
            [StreamError(error="prompt is too long: 999999 tokens > 200000 maximum")],
            _end("第二轮恢复完成"),
        ]
    )
    runtime2 = AgentRuntime(
        workspace_root=tmp_path,
        provider=provider2,
        session_store=store2,
        extensions=[CompactionExtension()],
        system_prompt="STATIC_SYSTEM",
        conversation_id="restart",
    )
    _ = [
        event
        async for event in runtime2.prompt(
            initial_messages=_history("next"),
            persist_user_to_session=False,
        )
    ]

    reopened2 = JsonlSessionStore(path, session_id="restart")
    compactions = [entry for entry in reopened2.tree.entries if entry.kind == "compaction"]
    assert len(compactions) == 2
    merged_read = compactions[-1].payload["file_ops"]["read"]
    assert "pay/mod_0.py" in merged_read
    assert "next/mod_0.py" in merged_read


def test_context_edit_omission_is_append_only_and_persisted(tmp_path: Path) -> None:
    path = tmp_path / "edits.jsonl"
    store = JsonlSessionStore(path, session_id="edits")
    user = AgentMessage.user("原始问题")
    failed = AgentMessage.assistant(text="FAILED_ATTEMPT")
    final = AgentMessage.assistant(text="最终回答")
    for message in (user, failed, final):
        store.append_message(message)
    store.append_context_edit(target_message_id=failed.id)

    assert [m.text_content() for m in store.tree.build_messages()] == ["原始问题", "最终回答"]
    # 原文仍完整保留在 JSONL 会话历史中。
    assert "FAILED_ATTEMPT" in path.read_text(encoding="utf-8")

    reopened = JsonlSessionStore(path, session_id="edits")
    assert [m.text_content() for m in reopened.tree.build_messages()] == ["原始问题", "最终回答"]

    # 后追加的 replacement 覆盖先前的省略编辑。
    reopened.append_context_edit(target_message_id=failed.id, replacement="已替换的失败记录")
    assert [m.text_content() for m in reopened.tree.build_messages()] == [
        "原始问题",
        "已替换的失败记录",
        "最终回答",
    ]


@pytest.mark.asyncio
async def test_overflow_recovery_budget_resets_per_follow_up_turn(tmp_path: Path) -> None:
    """P2-4：溢出恢复机会按 Turn 重置，follow_up 后的新 Turn 不继承已用尽状态。"""
    _session, messages, registry, extensions, ctx = _runtime_parts(tmp_path)
    overflow = [
        StreamError(
            error="LLM HTTP 400: prompt is too long: 999999 tokens > 200000 maximum",
            status_code=400,
        )
    ]
    provider = _ScriptedProvider([overflow, _end("第一轮完成"), overflow, _end("第二轮完成")])
    follow_ups: deque[AgentMessage] = deque([AgentMessage.user("继续处理")])

    events = [
        event
        async for event in run_agent_loop(
            messages=messages,
            provider=provider,
            registry=registry,
            extensions=extensions,
            ctx=ctx,
            follow_up_queue=follow_ups,
        )
    ]

    assert len(provider.calls) == 4
    retries = [event for event in events if isinstance(event, RetryEvent)]
    assert len(retries) == 2
    assert not any(isinstance(event, ErrorEvent) for event in events)
    assert isinstance(events[-1], AgentEndEvent) and events[-1].aborted is False


@pytest.mark.asyncio
async def test_regular_high_watermark_compaction_emits_events(tmp_path: Path) -> None:
    """P2-5：常规 75% 水位压缩也必须推送 CompactionEvent 生命周期。"""
    session = SessionTree("auto-compact")
    messages: list[AgentMessage] = [AgentMessage.user("重构支付链路")]
    session.append_message(messages[0])
    for index in range(6):
        assistant = AgentMessage.assistant(
            tool_calls=[
                ToolCallBlock(
                    id=f"auto-{index}",
                    name="read_file",
                    arguments={"path": f"pay/mod_{index}.py"},
                )
            ]
        )
        result = AgentMessage.tool_result(
            tool_call_id=f"auto-{index}",
            tool_name="read_file",
            content="Z" * 2000,
        )
        messages.extend([assistant, result])
        session.append_message(assistant)
        session.append_message(result)

    registry = ToolRegistry()
    extensions = ExtensionRunner(registry, [CompactionExtension()])
    ctx = ExtensionContext(
        workspace_root=tmp_path,
        session=session,
        system_prompt="STATIC",
        context_window_tokens=1000,
    )
    provider = _ScriptedProvider([_end("完成")])

    events = [
        event
        async for event in run_agent_loop(
            messages=messages,
            provider=provider,
            registry=registry,
            extensions=extensions,
            ctx=ctx,
        )
    ]

    compactions = [event for event in events if isinstance(event, CompactionEvent)]
    assert [event.status for event in compactions] == ["start", "end"]
    # S1-R3：实际触发高水位压缩时 reason 必须是 high_watermark 而非写反的
    # below_high_watermark（后者表示未达到水位、未触发压缩）。
    assert compactions[0].reason == "high_watermark"
    assert compactions[-1].reason == "high_watermark"
    assert compactions[-1].applied is True
    # 结束事件必须消费 last_compaction，不留残留污染下一次 transform_context。
    assert "last_compaction" not in ctx.state


class _AbortInForcedSummaryProvider(ModelProvider):
    """首轮返回工具调用，末轮强汇总时中断且不产出 StreamEnd。"""

    def __init__(self, abort_event: Any) -> None:
        self.abort_event = abort_event
        self.calls = 0

    async def stream(
        self, _messages: Sequence[LLMMessage], **_kwargs: Any
    ) -> AsyncIterator[StreamEvent]:
        self.calls += 1
        if self.calls == 1:
            for event in _end(
                "调用工具",
                tool_calls=[
                    ToolCallBlock(id="abort-sum", name="read_file", arguments={"path": "a.py"})
                ],
            ):
                yield event
            return
        # 末轮 tool_choice=none 的强制汇总：中断后断流，无 completion event。
        self.abort_event.set()
        yield TextDelta(delta="半截汇总")


@pytest.mark.asyncio
async def test_forced_summary_drop_prefers_abort_over_error() -> None:
    """S1-R5-1：末轮强汇总断流且已中断时必须以 aborted 收口。"""
    import asyncio

    abort_event = asyncio.Event()
    provider = _AbortInForcedSummaryProvider(abort_event)
    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("hi")],
            provider=provider,
            registry=ToolRegistry(),
            max_rounds=1,
            abort_event=abort_event,
        )
    ]

    assert provider.calls == 2
    assert not any(isinstance(event, ErrorEvent) for event in events)
    assert isinstance(events[-1], AgentEndEvent)
    assert events[-1].aborted is True


class _AbortWithOverflowUsageProvider(ModelProvider):
    """流式返回正常 stop 但 usage 超窗，同时在产出 StreamEnd 前触发中断。"""

    def __init__(self, abort_event: Any) -> None:
        self.abort_event = abort_event
        self.calls = 0

    async def stream(
        self, _messages: Sequence[LLMMessage], **_kwargs: Any
    ) -> AsyncIterator[StreamEvent]:
        self.calls += 1
        self.abort_event.set()
        for event in _end(
            "中断时的超窗响应",
            usage=Usage(input_tokens=2000, output_tokens=5),
        ):
            yield event


@pytest.mark.asyncio
async def test_silent_overflow_check_excludes_aborted_state(tmp_path: Path) -> None:
    """S1-R5-2：中断瞬间伴随超窗 usage 不得误触发压缩与重试事件。"""
    import asyncio

    abort_event = asyncio.Event()
    provider = _AbortWithOverflowUsageProvider(abort_event)
    _session, messages, registry, extensions, ctx = _runtime_parts(tmp_path)
    # 确保 ctx 窗口远小于 usage，若未排除中断态必走静默超窗恢复分支。
    assert int(ctx.context_window_tokens or 0) <= 1000

    events = [
        event
        async for event in run_agent_loop(
            messages=messages,
            provider=provider,
            registry=registry,
            extensions=extensions,
            ctx=ctx,
            abort_event=abort_event,
        )
    ]

    assert provider.calls == 1
    assert not any(isinstance(event, (CompactionEvent, RetryEvent)) for event in events)
    assert isinstance(events[-1], AgentEndEvent)
    assert events[-1].aborted is True
