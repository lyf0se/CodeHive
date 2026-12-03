"""会话级可中断自动重试：分类、退避、循环行为与 SSE 映射测试。"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator, Sequence
from datetime import datetime, timedelta, timezone
from email.utils import format_datetime
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.agent.bridge import chat_adapter
from app.agent.events import (
    AgentEndEvent,
    AutoRetryEndEvent,
    AutoRetryStartEvent,
    ErrorEvent,
    MessageEndEvent,
    MessageUpdateEvent,
    RetryEvent,
)
from app.agent.extensions.api import Extension, ExtensionAPI, ExtensionContext
from app.agent.extensions.runner import ExtensionRunner
from app.agent.loop import _abortable_sleep, run_agent_loop
from app.agent.tools.base import ToolRegistry
from app.ai.http import parse_retry_after, parse_retry_after_s, retry_delay_seconds
from app.ai.stream import ModelProvider, is_retryable_provider_error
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


def _end_with_tool(tool_id: str) -> list[StreamEvent]:
    return [
        StreamEnd(
            message=AgentMessage.assistant(
                tool_calls=[ToolCallBlock(id=tool_id, name="noop", arguments={})]
            ),
            usage=Usage(input_tokens=10, output_tokens=5),
            stop_reason="tool_use",
            model="mock",
        )
    ]


def _end(text: str = "ok") -> list[StreamEvent]:
    return [
        StreamEnd(
            message=AgentMessage.assistant(text=text),
            usage=Usage(input_tokens=10, output_tokens=5),
            stop_reason="stop",
            model="mock",
        )
    ]


def _error(
    message: str,
    *,
    status_code: int | None = 429,
    retryable: bool = True,
    retry_after_s: float = 0.0,
) -> list[StreamEvent]:
    return [
        StreamError(
            error=message,
            retryable=retryable,
            status_code=status_code,
            retry_after_s=retry_after_s,
        )
    ]


def test_retry_classification_distinguishes_billing_and_throttle() -> None:
    assert is_retryable_provider_error("LLM HTTP 429: rate limit exceeded", 429) is True
    assert is_retryable_provider_error("service temporarily unavailable", 503) is True
    assert is_retryable_provider_error("connection reset by peer") is True
    assert is_retryable_provider_error("stream ended before completion") is True

    # 配额/账单耗尽即使状态码是 429 也不重试。
    assert is_retryable_provider_error("insufficient_quota", 429) is False
    assert is_retryable_provider_error("Monthly usage limit reached", 429) is False
    assert is_retryable_provider_error("billing hard limit reached", 429) is False
    assert is_retryable_provider_error("invalid request", 400) is False


def test_retry_after_parsing_supports_ms_seconds_date_and_cap() -> None:
    assert parse_retry_after_s(httpx.Response(429, headers={"Retry-After-Ms": "2500"})) == 2.5
    assert parse_retry_after_s(httpx.Response(429, headers={"Retry-After": "3"})) == 3.0
    assert parse_retry_after_s(httpx.Response(429, headers={"Retry-After": "120"})) == 60.0
    # 旧的 parse_retry_after 保持 5s 上限，不影响 gateway/embeddings 调用方。
    assert parse_retry_after(httpx.Response(429, headers={"Retry-After": "120"})) == 5.0

    future = format_datetime(datetime.now(timezone.utc) + timedelta(seconds=10), usegmt=True)
    dated = parse_retry_after_s(httpx.Response(429, headers={"Retry-After": future}))
    assert 8.0 <= dated <= 10.5


def test_retry_delay_jitter_and_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.ai.http.random.random", lambda: 0.0)
    assert retry_delay_seconds(1) == 0.5
    assert retry_delay_seconds(2) == 1.0
    # 指数退避单次最多 8s；Retry-After 提示受 60s 上限约束。
    assert retry_delay_seconds(10) == 8.0
    assert retry_delay_seconds(1, retry_after_s=2.5) == 2.5
    assert retry_delay_seconds(1, retry_after_s=300) == 60.0


@pytest.mark.asyncio
async def test_abortable_sleep_returns_immediately_when_already_aborted() -> None:
    abort_event = asyncio.Event()
    abort_event.set()

    started = time.perf_counter()
    assert await _abortable_sleep(30.0, abort_event) is True
    assert time.perf_counter() - started < 0.5


@pytest.mark.asyncio
async def test_abortable_sleep_interrupts_mid_wait() -> None:
    abort_event = asyncio.Event()

    async def _abort_later() -> None:
        await asyncio.sleep(0.05)
        abort_event.set()

    task = asyncio.create_task(_abort_later())
    started = time.perf_counter()
    assert await _abortable_sleep(30.0, abort_event) is True
    elapsed = time.perf_counter() - started
    await task
    assert elapsed < 1.0


@pytest.mark.asyncio
async def test_retryable_429_is_retried_with_events(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.agent.loop.retry_delay_seconds", lambda *args, **kwargs: 0.0)
    provider = _ScriptedProvider(
        [
            _error("LLM HTTP 429: rate limit exceeded", retry_after_s=2.5),
            _end("恢复成功"),
        ]
    )

    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("hi")],
            provider=provider,
            registry=ToolRegistry(),
        )
    ]

    assert len(provider.calls) == 2
    starts = [event for event in events if isinstance(event, AutoRetryStartEvent)]
    ends = [event for event in events if isinstance(event, AutoRetryEndEvent)]
    assert len(starts) == 1
    assert starts[0].attempt == 1 and starts[0].max_attempts == 2
    assert starts[0].reason.startswith("LLM HTTP 429")
    assert len(ends) == 1 and ends[0].status == "succeeded"
    assert not any(isinstance(event, ErrorEvent) for event in events)
    assert isinstance(events[-1], AgentEndEvent)


@pytest.mark.asyncio
async def test_billing_error_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.agent.loop.retry_delay_seconds", lambda *args, **kwargs: 0.0)
    provider = _ScriptedProvider(
        [
            _error("LLM HTTP 429: insufficient_quota"),
            _end("不应被调用"),
        ]
    )

    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("hi")],
            provider=provider,
            registry=ToolRegistry(),
        )
    ]

    assert len(provider.calls) == 1
    assert not any(isinstance(event, AutoRetryStartEvent) for event in events)
    errors = [event for event in events if isinstance(event, ErrorEvent)]
    assert errors and "insufficient_quota" in errors[-1].error


@pytest.mark.asyncio
async def test_mid_stream_drop_is_retried_at_turn_level(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.agent.loop.retry_delay_seconds", lambda *args, **kwargs: 0.0)
    provider = _ScriptedProvider(
        [
            [TextDelta(delta="半截正文")],  # 无 StreamEnd：模拟 mid-stream 断流
            _end("完整回答"),
        ]
    )

    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("hi")],
            provider=provider,
            registry=ToolRegistry(),
        )
    ]

    assert len(provider.calls) == 2
    starts = [event for event in events if isinstance(event, AutoRetryStartEvent)]
    ends = [event for event in events if isinstance(event, AutoRetryEndEvent)]
    assert len(starts) == 1
    assert "without completion event" in starts[0].reason
    assert len(ends) == 1 and ends[0].status == "succeeded"
    assert isinstance(events[-1], AgentEndEvent)


@pytest.mark.asyncio
async def test_abort_interrupts_retry_backoff(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.agent.loop.retry_delay_seconds", lambda *args, **kwargs: 30.0)
    abort_event = asyncio.Event()
    provider = _ScriptedProvider([_error("LLM HTTP 429: rate limit exceeded")])

    async def _abort_later() -> None:
        await asyncio.sleep(0.1)
        abort_event.set()

    task = asyncio.create_task(_abort_later())
    started = time.perf_counter()
    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("hi")],
            provider=provider,
            registry=ToolRegistry(),
            abort_event=abort_event,
        )
    ]
    elapsed = time.perf_counter() - started
    await task

    assert elapsed < 1.5
    assert len(provider.calls) == 1
    ends = [event for event in events if isinstance(event, AutoRetryEndEvent)]
    assert ends and ends[-1].status == "aborted"
    assert isinstance(events[-1], AgentEndEvent) and events[-1].aborted is True


@pytest.mark.asyncio
async def test_auto_retry_start_emitted_before_backoff_sleep_completes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P0-1：进入退避睡眠前就必须收到 AutoRetryStartEvent，而非睡完才收到。"""
    monkeypatch.setattr("app.agent.loop.retry_delay_seconds", lambda *args, **kwargs: 30.0)
    sleep_entered = asyncio.Event()
    release_sleep = asyncio.Event()

    async def _gated_sleep(_delay_s: float, _abort_event: asyncio.Event | None) -> bool:
        sleep_entered.set()
        await release_sleep.wait()
        return False

    monkeypatch.setattr("app.agent.loop._abortable_sleep", _gated_sleep)
    provider = _ScriptedProvider(
        [
            _error("LLM HTTP 429: rate limit exceeded"),
            _end("恢复成功"),
        ]
    )

    agen = run_agent_loop(
        messages=[AgentMessage.user("hi")],
        provider=provider,
        registry=ToolRegistry(),
    )
    received: list[Any] = []
    # 睡眠闸门未放行前必须已收到 Start；旧实现会一直阻塞在睡眠里，此处超时失败。
    while True:
        event = await asyncio.wait_for(agen.__anext__(), timeout=1.0)
        received.append(event)
        if isinstance(event, AutoRetryStartEvent):
            break

    starts = [event for event in received if isinstance(event, AutoRetryStartEvent)]
    assert starts[0].delay_s == 30.0

    next_event_task = asyncio.create_task(agen.__anext__())
    await asyncio.wait_for(sleep_entered.wait(), timeout=1.0)
    # 生成器已挂起在退避睡眠中，而 Start 已经先行送达消费方。
    assert next_event_task.done() is False
    release_sleep.set()
    received.append(await next_event_task)
    async for event in agen:
        received.append(event)

    end_statuses = [event.status for event in received if isinstance(event, AutoRetryEndEvent)]
    assert end_statuses == ["succeeded"]
    assert len(provider.calls) == 2
    start_index = next(
        index for index, event in enumerate(received) if isinstance(event, AutoRetryStartEvent)
    )
    end_index = next(
        index for index, event in enumerate(received) if isinstance(event, AutoRetryEndEvent)
    )
    assert start_index < end_index


@pytest.mark.asyncio
async def test_auto_retry_abort_during_backoff_emits_end_after_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P0-1：退避期间中断时，必须在 Start 之后即时收到 status="aborted" 的 End。"""
    monkeypatch.setattr("app.agent.loop.retry_delay_seconds", lambda *args, **kwargs: 30.0)
    abort_event = asyncio.Event()
    sleep_entered = asyncio.Event()

    async def _interruptible_sleep(_delay_s: float, event: asyncio.Event | None) -> bool:
        assert event is not None
        sleep_entered.set()
        await event.wait()
        return True

    monkeypatch.setattr("app.agent.loop._abortable_sleep", _interruptible_sleep)
    provider = _ScriptedProvider([_error("LLM HTTP 429: rate limit exceeded")])

    agen = run_agent_loop(
        messages=[AgentMessage.user("hi")],
        provider=provider,
        registry=ToolRegistry(),
        abort_event=abort_event,
    )
    received: list[Any] = []
    while True:
        event = await asyncio.wait_for(agen.__anext__(), timeout=1.0)
        received.append(event)
        if isinstance(event, AutoRetryStartEvent):
            break

    next_event_task = asyncio.create_task(agen.__anext__())
    await asyncio.wait_for(sleep_entered.wait(), timeout=1.0)
    abort_event.set()
    received.append(await asyncio.wait_for(next_event_task, timeout=1.0))
    async for event in agen:
        received.append(event)

    start_index = next(
        index for index, event in enumerate(received) if isinstance(event, AutoRetryStartEvent)
    )
    aborted_ends = [
        (index, event)
        for index, event in enumerate(received)
        if isinstance(event, AutoRetryEndEvent) and event.status == "aborted"
    ]
    assert aborted_ends, "退避被中断后必须收到 AutoRetryEndEvent(status='aborted')"
    aborted_index, aborted_event = aborted_ends[0]
    assert start_index < aborted_index
    assert aborted_event.attempt == 1
    assert len(provider.calls) == 1
    assert isinstance(received[-1], AgentEndEvent) and received[-1].aborted is True


@pytest.mark.asyncio
async def test_auto_retry_lifecycle_order_on_consecutive_failures(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """连续失败链顺序：Start(1) -> End(1, failed) -> Start(2) -> End(2, succeeded)。"""
    monkeypatch.setattr("app.agent.loop.retry_delay_seconds", lambda *args, **kwargs: 0.0)
    provider = _ScriptedProvider(
        [
            _error("LLM HTTP 429: rate limit exceeded"),
            _error("LLM HTTP 429: rate limit exceeded"),
            _end("恢复成功"),
        ]
    )

    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("hi")],
            provider=provider,
            registry=ToolRegistry(),
        )
    ]

    lifecycle: list[tuple[Any, ...]] = []
    for event in events:
        if isinstance(event, AutoRetryStartEvent):
            lifecycle.append(("start", event.attempt))
        elif isinstance(event, AutoRetryEndEvent):
            lifecycle.append(("end", event.attempt, event.status))
    assert lifecycle == [
        ("start", 1),
        ("end", 1, "failed"),
        ("start", 2),
        ("end", 2, "succeeded"),
    ]
    assert len(provider.calls) == 3


@pytest.mark.asyncio
async def test_retry_budget_exhaustion_reports_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.agent.loop.retry_delay_seconds", lambda *args, **kwargs: 0.0)
    provider = _ScriptedProvider(
        [
            _error("LLM HTTP 429: rate limit exceeded"),
            _error("LLM HTTP 429: rate limit exceeded"),
            _error("LLM HTTP 429: rate limit exceeded"),
            _end("不应被调用"),
        ]
    )

    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("hi")],
            provider=provider,
            registry=ToolRegistry(),
        )
    ]

    assert len(provider.calls) == 3
    starts = [event for event in events if isinstance(event, AutoRetryStartEvent)]
    ends = [event for event in events if isinstance(event, AutoRetryEndEvent)]
    assert [event.attempt for event in starts] == [1, 2]
    assert [event.status for event in ends] == ["failed", "failed"]
    errors = [event for event in events if isinstance(event, ErrorEvent)]
    assert errors
    assert isinstance(events[-1], AgentEndEvent) and events[-1].aborted is False


@pytest.mark.asyncio
async def test_auto_retry_on_last_round_reports_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.agent.loop.retry_delay_seconds", lambda *args, **kwargs: 0.0)
    provider = _ScriptedProvider(
        [
            _error("LLM HTTP 429: rate limit exceeded"),
            _end("不应被调用"),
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
    assert not any(isinstance(event, AutoRetryStartEvent) for event in events)
    errors = [event for event in events if isinstance(event, ErrorEvent)]
    assert errors and "最大工具轮次" in errors[-1].error
    assert isinstance(events[-1], AgentEndEvent)


class _FakeUIBridge:
    def set_emitter(self, _emitter: Any) -> None:
        return None

    def register_emitter(self, _conversation_id: str, _emitter: Any) -> None:
        return None

    def unregister_emitter(self, _conversation_id: str, _emitter: Any) -> None:
        return None


class _FakeSession:
    def last_message_entry(self, **_kwargs: Any) -> None:
        return None


class _FakeRuntime:
    def __init__(self, events: list[Any], root: Any) -> None:
        self._events = events
        self.workspace_root = root
        self.registry = ToolRegistry()
        self.ui = _FakeUIBridge()
        self.session = _FakeSession()

    async def prompt(self, **_kwargs: Any) -> AsyncIterator[Any]:
        for event in self._events:
            yield event


async def _run_chat_sse(
    runtime: Any,
    tmp_path: Any,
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
        conversation_id="conv-1",
        citations=[],
        injection_warnings=[],
        skill=None,
        compacted=False,
        direct_answer="",
        messages=[{"role": "user", "content": "hi"}],
        hits=[],
        workspace_id=None,
        root=None,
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
            prepared,
            runtime=runtime,
            provider=provider,
        )
    ]


async def _collect_chat_sse(
    events: list[Any],
    tmp_path: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> list[tuple[str, dict[str, Any]]]:
    return await _run_chat_sse(_FakeRuntime(events, tmp_path), tmp_path, monkeypatch)


@pytest.mark.asyncio
async def test_auto_retry_events_are_mapped_to_sse(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    emitted = await _collect_chat_sse(
        [
            AutoRetryStartEvent(
                attempt=1,
                max_attempts=2,
                delay_s=0.5,
                reason="LLM HTTP 429",
            ),
            AutoRetryEndEvent(attempt=1, status="succeeded"),
            MessageEndEvent(
                message=AgentMessage.assistant(text="ok"),
                usage=Usage(),
                stop_reason="stop",
            ),
        ],
        tmp_path,
        monkeypatch,
    )

    names = [name for name, _payload in emitted]
    assert "auto_retry_start" in names
    assert "auto_retry_end" in names
    start_payload = next(payload for name, payload in emitted if name == "auto_retry_start")
    assert start_payload["attempt"] == 1
    assert start_payload["max_attempts"] == 2
    end_payload = next(payload for name, payload in emitted if name == "auto_retry_end")
    assert end_payload["status"] == "succeeded"


@pytest.mark.asyncio
async def test_auto_retry_start_clears_failed_tool_round_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    failed_tool_text = "AUTO_RETRY_FAILED_TOOL_TEXT"
    emitted = await _collect_chat_sse(
        [
            MessageEndEvent(
                message=AgentMessage.assistant(
                    text=failed_tool_text,
                    tool_calls=[
                        ToolCallBlock(id="c1", name="read_file", arguments={"path": "a.py"})
                    ],
                ),
                usage=Usage(),
                stop_reason="tool_use",
            ),
            AutoRetryStartEvent(
                attempt=1,
                max_attempts=2,
                delay_s=0.0,
                reason="LLM HTTP 429",
            ),
            MessageEndEvent(
                message=AgentMessage.assistant(),
                usage=Usage(),
                stop_reason="stop",
            ),
        ],
        tmp_path,
        monkeypatch,
    )

    done = next(payload for name, payload in emitted if name == "done")
    assert failed_tool_text not in done["content"]


@pytest.mark.asyncio
async def test_auto_retry_budget_resets_after_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """预算采用“连续失败链”语义：成功流后清零，独立失败各自从 1 开始。"""
    monkeypatch.setattr("app.agent.loop.retry_delay_seconds", lambda *args, **kwargs: 0.0)
    provider = _ScriptedProvider(
        [
            _error("LLM HTTP 429: rate limit exceeded"),
            _end_with_tool("c1"),
            _error("LLM HTTP 429: rate limit exceeded"),
            _end("done"),
        ]
    )

    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("hi")],
            provider=provider,
            registry=ToolRegistry(),
        )
    ]

    assert len(provider.calls) == 4
    starts = [event for event in events if isinstance(event, AutoRetryStartEvent)]
    ends = [event for event in events if isinstance(event, AutoRetryEndEvent)]
    assert [event.attempt for event in starts] == [1, 1]
    assert [event.status for event in ends] == ["succeeded", "succeeded"]
    assert isinstance(events[-1], AgentEndEvent)


@pytest.mark.asyncio
async def test_retry_event_clears_failed_tool_round_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    failed_tool_text = "FAILED_TOOL_ROUND_TEXT"
    emitted = await _collect_chat_sse(
        [
            MessageEndEvent(
                message=AgentMessage.assistant(
                    text=failed_tool_text,
                    tool_calls=[
                        ToolCallBlock(id="c1", name="read_file", arguments={"path": "a.py"})
                    ],
                ),
                usage=Usage(),
                stop_reason="tool_use",
            ),
            RetryEvent(reason="length", attempt=1),
            MessageEndEvent(
                message=AgentMessage.assistant(),
                usage=Usage(),
                stop_reason="stop",
            ),
        ],
        tmp_path,
        monkeypatch,
    )

    done = next(payload for name, payload in emitted if name == "done")
    # 失败尝试的工具轮过渡文本不能通过 last_tool_round_text 回填到最终回答。
    assert failed_tool_text not in done["content"]


class _TurnEndProbe(Extension):
    name = "turn_end_probe"

    def __init__(self) -> None:
        self.calls = 0

    def setup(self, api: ExtensionAPI) -> None:
        async def _on_turn_end(_messages: Any, _ctx: Any) -> None:
            self.calls += 1

        api.on("turn_end", _on_turn_end)


@pytest.mark.asyncio
async def test_retryable_last_round_calls_turn_end_hook(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """P2-2：提前退出路径（重试预算用完）也必须触发 turn_end 扩展钩子。"""
    monkeypatch.setattr("app.agent.loop.retry_delay_seconds", lambda *args, **kwargs: 0.0)
    probe = _TurnEndProbe()
    registry = ToolRegistry()
    provider = _ScriptedProvider([_error("LLM HTTP 429: rate limit exceeded")])

    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("hi")],
            provider=provider,
            registry=registry,
            extensions=ExtensionRunner(registry, [probe]),
            ctx=ExtensionContext(workspace_root=tmp_path),
            max_rounds=1,
        )
    ]

    assert probe.calls == 1
    assert isinstance(events[-1], AgentEndEvent) and events[-1].aborted is False


class _AbortAfterDeltaProvider(ModelProvider):
    """产出半截正文后立即触发中断，模拟 mid-stream 断流瞬间用户停止。"""

    def __init__(self, abort_event: asyncio.Event) -> None:
        self.abort_event = abort_event
        self.calls = 0

    async def stream(self, _messages: Sequence[LLMMessage], **_kwargs: Any) -> AsyncIterator[Any]:
        self.calls += 1
        yield TextDelta(delta="半截正文")
        self.abort_event.set()


class _AbortBeforeErrorEndProvider(ModelProvider):
    """返回 finish_reason=error 的同时用户已中断。"""

    def __init__(self, abort_event: asyncio.Event) -> None:
        self.abort_event = abort_event
        self.calls = 0

    async def stream(self, _messages: Sequence[LLMMessage], **_kwargs: Any) -> AsyncIterator[Any]:
        self.calls += 1
        self.abort_event.set()
        yield StreamEnd(
            message=AgentMessage.assistant(text="失败"),
            usage=Usage(),
            stop_reason="error",
            model="mock",
        )


@pytest.mark.asyncio
async def test_mid_stream_drop_prefers_abort_over_auto_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-2：断流瞬间已中断时不得再发起自动重试。"""
    monkeypatch.setattr("app.agent.loop.retry_delay_seconds", lambda *args, **kwargs: 0.0)
    abort_event = asyncio.Event()
    provider = _AbortAfterDeltaProvider(abort_event)

    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("hi")],
            provider=provider,
            registry=ToolRegistry(),
            abort_event=abort_event,
        )
    ]

    assert provider.calls == 1
    assert not any(isinstance(event, AutoRetryStartEvent) for event in events)
    assert isinstance(events[-1], AgentEndEvent) and events[-1].aborted is True


@pytest.mark.asyncio
async def test_provider_error_prefers_abort_over_auto_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-2：finish_reason=error 与中断同时发生时按中断收口。"""
    monkeypatch.setattr("app.agent.loop.retry_delay_seconds", lambda *args, **kwargs: 0.0)
    abort_event = asyncio.Event()
    provider = _AbortBeforeErrorEndProvider(abort_event)

    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("hi")],
            provider=provider,
            registry=ToolRegistry(),
            abort_event=abort_event,
        )
    ]

    assert provider.calls == 1
    assert not any(isinstance(event, AutoRetryStartEvent) for event in events)
    assert isinstance(events[-1], AgentEndEvent) and events[-1].aborted is True


def test_billing_balance_patterns_and_plain_rate_limit() -> None:
    """P2-4：补齐余额类不可重试文案，同时避免 billing 单词误杀普通限流。"""
    assert is_retryable_provider_error("Your credit balance is too low", 429) is False
    assert is_retryable_provider_error("insufficient balance", 429) is False
    assert (
        is_retryable_provider_error(
            "LLM HTTP 429: rate limit exceeded while charging billing account", 429
        )
        is True
    )


@pytest.mark.asyncio
async def test_auto_retry_start_resets_thinking_timer(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    """P2-6：退避等待时长不得计入重试后的思考耗时。"""

    class _TimedRuntime(_FakeRuntime):
        async def prompt(self, **_kwargs: Any) -> AsyncIterator[Any]:
            yield MessageUpdateEvent(stream_event=ThinkingDelta(delta="旧思考"))
            await asyncio.sleep(0.12)
            yield AutoRetryStartEvent(attempt=1, max_attempts=2, delay_s=0.0, reason="429")
            yield MessageUpdateEvent(stream_event=ThinkingDelta(delta="新思考"))
            yield MessageEndEvent(
                message=AgentMessage.assistant(text="完成"),
                usage=Usage(),
                stop_reason="stop",
            )

    emitted = await _run_chat_sse(_TimedRuntime([], tmp_path), tmp_path, monkeypatch)
    think_steps = [
        payload
        for name, payload in emitted
        if name == "step" and payload.get("kind") == "reasoning"
    ]
    assert think_steps
    assert think_steps[-1]["text"] == "新思考"
    assert think_steps[-1]["duration_s"] < 0.06


@pytest.mark.asyncio
async def test_run_chat_once_discards_failed_attempt_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """P2-6：非流式兜底同样要在 retry / auto_retry_start 时清空失败尝试正文。"""

    async def _fake_stream(
        _prepared: Any, *, provider: Any = None
    ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
        yield "delta", {"text": "半截正文"}
        yield "retry", {"reason": "length", "attempt": 1}
        yield "delta", {"text": "完整回答"}
        yield "auto_retry_start", {"attempt": 1}
        yield "delta", {"text": "最终回答"}

    monkeypatch.setattr(chat_adapter, "stream_chat_events", _fake_stream)
    prepared = SimpleNamespace(conversation_id="conv-once", citations=[], index_job_id=None)

    done = await chat_adapter.run_chat_once(prepared)

    assert done["content"] == "最终回答"
