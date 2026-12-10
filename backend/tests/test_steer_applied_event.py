"""运行中 steering 插话被吸收时触发 SteerAppliedEvent 与 SSE steer_applied 事件测试。"""

from __future__ import annotations

import asyncio
import uuid
from collections import deque
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.agent.bridge import chat_adapter
from app.agent.events import SteerAppliedEvent
from app.agent.loop import run_agent_loop
from app.agent.tools.base import ToolRegistry
from app.ai.stream import ModelProvider
from app.ai.types import (
    AgentMessage,
    LLMMessage,
    StreamEnd,
    StreamEvent,
    StreamStart,
    TextDelta,
    ToolCallBlock,
    Usage,
)
from app.services.chat.types import PreparedChat


class _SteerTriggerProvider(ModelProvider):
    """在首轮工具执行后（或首轮调用后）向 steering_queue 注入插话的替身模型。"""

    def __init__(self, steering_queue: deque[AgentMessage]) -> None:
        self._steering_queue = steering_queue
        self._step = 0
        self.seen_messages: list[list[LLMMessage]] = []

    async def stream(
        self,
        messages: Sequence[LLMMessage],
        *,
        system_prompt: str = "",
        tools: Any = None,
        tool_choice: str | None = "auto",
        temperature: float | None = 0.0,
        max_tokens: int | None = None,
        role: str | None = "chat",
        abort_event: asyncio.Event | None = None,
    ) -> AsyncIterator[StreamEvent]:
        self.seen_messages.append(list(messages))
        self._step += 1
        if self._step == 1:
            # 第一轮发起一个不依赖外部环境的简单只读工具调用（或者无工具直接让用户插话）
            msg = AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id="call-steer-1", name="echo_tool", arguments={"value": "step1"})
                ]
            )
            # 在返回第 1 轮结果前注入高优先级 steering 插话
            self._steering_queue.append(
                AgentMessage.user(
                    "改用 ego-browser 验证",
                    metadata={"delivery": "steer", "message_id": "steer-msg-1"},
                )
            )
        else:
            msg = AgentMessage.assistant(text="已收到插话，转向执行。")
        yield StreamStart(model="mock")
        if msg.text_content():
            yield TextDelta(delta=msg.text_content())
        yield StreamEnd(message=msg, usage=Usage(input_tokens=5, output_tokens=3), model="mock")


@pytest.mark.asyncio
async def test_run_agent_loop_emits_steer_applied_event() -> None:
    """工具批次完成后吸收 steering 插话并产出 SteerAppliedEvent。"""
    registry = ToolRegistry()

    async def _echo_exec(args: dict[str, Any]) -> dict[str, Any]:
        return {"ok": True, "value": args.get("value")}

    from app.agent.tools.base import ToolDefinition, ToolExecutionResult

    async def _tool_fn(_call_id: str, args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        res = await _echo_exec(args)
        return ToolExecutionResult.ok_json(res)

    registry.register(
        ToolDefinition(
            name="echo_tool",
            description="echo test",
            parameters={"type": "object", "properties": {"value": {"type": "string"}}},
            execute=_tool_fn,
            read_only=True,
        )
    )

    steering_queue: deque[AgentMessage] = deque()
    provider = _SteerTriggerProvider(steering_queue)

    events = [
        ev
        async for ev in run_agent_loop(
            messages=[AgentMessage.user("初始问题")],
            provider=provider,
            registry=registry,
            system_prompt="sys",
            steering_queue=steering_queue,
        )
    ]

    steer_events = [ev for ev in events if isinstance(ev, SteerAppliedEvent)]
    assert len(steer_events) == 1
    assert steer_events[0].message_ids == ("steer-msg-1",)
    assert steer_events[0].texts == ("改用 ego-browser 验证",)
    # 第二轮发给模型的消息已包含用户的插话转向文本
    assert any("改用 ego-browser 验证" in str(m.content) for m in provider.seen_messages[1])


@pytest.mark.asyncio
async def test_chat_adapter_streams_steer_applied_sse_and_step(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """chat_adapter 消费 SteerAppliedEvent 后向下游推送 steer_applied 与 user_steer 步骤。"""

    class _FakeSession:
        async def execute(self, _stmt: Any) -> Any:
            return SimpleNamespace(scalar_one_or_none=lambda: None)

        async def get(self, _model: Any, _pk: Any) -> Any:
            return None

        async def commit(self) -> None:
            return None

    @asynccontextmanager
    async def _fake_session_ctx():
        yield _FakeSession()

    monkeypatch.setattr(chat_adapter, "SessionLocal", lambda: _fake_session_ctx())

    async def _noop_norm(_s: Any, _j: Any, c: str, _r: Path) -> tuple[str, list[Any]]:
        return c, []

    async def _noop_verify(_s: Any, _j: Any, _c: str, _r: Path) -> Any:
        return SimpleNamespace(unverified=[])

    async def _fake_save(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(id=uuid.uuid4())

    async def _fake_changed(_p: Any) -> list[Any]:
        return []

    monkeypatch.setattr(chat_adapter, "normalize_citations", _noop_norm)
    monkeypatch.setattr(chat_adapter, "verify_references", _noop_verify)
    monkeypatch.setattr(chat_adapter, "_save_assistant_db", _fake_save)
    monkeypatch.setattr(chat_adapter, "_collect_changed_files_safe", _fake_changed)

    class _FakeRuntime:
        def __init__(self) -> None:
            self.registry = ToolRegistry()
            self.session = SimpleNamespace(last_message_entry=lambda **_kw: None)
            self.ui = SimpleNamespace(
                register_emitter=lambda *_a, **_kw: None,
                unregister_emitter=lambda *_a, **_kw: None,
            )

        async def prompt(self, **_kwargs: Any):
            yield SteerAppliedEvent(
                message_ids=("u-steer-9",),
                texts=("请优先检查渲染错误",),
            )
            msg = AgentMessage.assistant(text="收到，已改道检查。")
            from app.agent.events import MessageEndEvent, TurnStartEvent

            yield TurnStartEvent(turn_index=1)
            yield StreamEnd(message=msg, usage=Usage(input_tokens=3, output_tokens=4))
            yield MessageEndEvent(message=msg, usage=Usage(input_tokens=3, output_tokens=4))

    provider = SimpleNamespace(configured=True, config=SimpleNamespace(model="mock"))
    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
        injection_warnings=[],
        root=str(tmp_path),
        workspace_id=uuid.uuid4(),
        question="hi",
    )

    events = [
        ev
        async for ev in chat_adapter.stream_chat_events(
            prepared,
            provider=provider,  # type: ignore[arg-type]
            runtime=_FakeRuntime(),  # type: ignore[arg-type]
        )
    ]

    steer_sse = [payload for name, payload in events if name == "steer_applied"]
    assert steer_sse == [
        {"message_ids": ["u-steer-9"], "texts": ["请优先检查渲染错误"]}
    ]
    steer_steps = [
        payload
        for name, payload in events
        if name == "step" and payload.get("tool") == "user_steer"
    ]
    assert len(steer_steps) == 1
    assert "请优先检查渲染错误" in steer_steps[0]["text"]
