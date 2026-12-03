from __future__ import annotations

import asyncio
from collections import deque

from app.agent.queue_mode import (
    TurnConfig,
    TurnDecision,
    drain_queue,
    finish_turn,
    normalize_mode,
    prepare_next_turn,
)
from app.ai.types import AgentMessage


def test_normalize_mode() -> None:
    assert normalize_mode("one-at-a-time") == "one-at-a-time"
    assert normalize_mode("ALL") == "all"
    assert normalize_mode("") == "all"
    assert normalize_mode("invalid", default="one-at-a-time") == "one-at-a-time"


def test_drain_queue_one_at_a_time() -> None:
    queue = deque(
        [
            AgentMessage.user("1"),
            AgentMessage.user("2"),
            AgentMessage.user("3"),
        ]
    )

    first = drain_queue(queue, "one-at-a-time")
    assert [m.text_content() for m in first] == ["1"]
    assert [m.text_content() for m in queue] == ["2", "3"]

    second = drain_queue(queue, "one-at-a-time")
    assert [m.text_content() for m in second] == ["2"]
    assert len(queue) == 1


def test_drain_queue_all() -> None:
    queue = deque([AgentMessage.user("1"), AgentMessage.user("2")])

    items = drain_queue(queue, "all")

    assert [m.text_content() for m in items] == ["1", "2"]
    assert not queue


def test_prepare_next_turn_overrides() -> None:
    current = TurnConfig(provider="p1", model="m1", thinking_level="low")

    updated = prepare_next_turn(
        current,
        updates={"model": "m2", "thinking_level": "high", "context_window_tokens": 32000},
    )

    assert updated.model == "m2"
    assert updated.thinking_level == "high"
    assert updated.context_window_tokens == 32000
    assert current.model == "m1"  # 原配置不可变


def test_prepare_next_turn_from_payload_object() -> None:
    class Payload:
        profile_id = "p2"
        provider = "openai"
        model = "gpt-x"
        thinking_level = "medium"

    updated = prepare_next_turn(TurnConfig(), runtime_overrides=Payload())

    assert updated.provider == "openai"
    assert updated.model == "gpt-x"
    assert updated.thinking_level == "medium"
    assert updated.metadata["profile_id"] == "p2"


def test_finish_turn_decisions() -> None:
    assert finish_turn(follow_ups=[]).action == "end"
    assert finish_turn(follow_ups=[AgentMessage.user("继续")]).action == "continue"
    assert finish_turn(aborted=True, follow_ups=[AgentMessage.user("继续")]).action == "end"
    assert (
        finish_turn(decision=TurnDecision(action="end"), follow_ups=[AgentMessage.user("x")]).action
        == "end"
    )


async def test_loop_one_at_a_time_follow_up_only_consumes_first() -> None:
    """逐条模式：两个 follow_up 分两轮消费，第二轮由队列剩余项触发。"""
    from app.agent.loop import run_agent_loop
    from app.agent.tools.base import ToolRegistry
    from app.ai.stream import ModelProvider, StreamEnd
    from app.ai.types import LLMMessage, Usage
    from app.agent.events import TurnEndEvent

    class FakeProvider(ModelProvider):
        def __init__(self) -> None:
            self.llm_messages: list[list[LLMMessage]] = []

        async def stream(self, messages, **kwargs):
            self.llm_messages.append(list(messages))
            yield StreamEnd(
                message=AgentMessage.assistant(text="done"),
                usage=Usage(),
                stop_reason="stop",
            )

    provider = FakeProvider()
    follow_up: deque[AgentMessage] = deque(
        [AgentMessage.user("first"), AgentMessage.user("second")]
    )
    events = []
    async for ev in run_agent_loop(
        messages=[AgentMessage.user("initial")],
        provider=provider,
        registry=ToolRegistry(),
        follow_up_queue=follow_up,
        follow_up_mode="one-at-a-time",
    ):
        events.append(ev)

    turn_ends = [e for e in events if isinstance(e, TurnEndEvent)]
    # 首轮（初始消息）+ 逐条消费 first / second 共 3 轮，第 3 轮结束后队列为空。
    assert [t.turn_index for t in turn_ends] == [1, 2, 3]
    assert not follow_up
    assert len(provider.llm_messages) == 3


async def test_loop_all_mode_consumes_all_follow_ups_in_one_turn() -> None:
    """批量模式：两个 follow_up 在同一轮被一并消费。"""
    from app.agent.events import TurnEndEvent
    from app.agent.loop import run_agent_loop
    from app.agent.tools.base import ToolRegistry
    from app.ai.stream import ModelProvider, StreamEnd
    from app.ai.types import LLMMessage, Usage

    class FakeProvider(ModelProvider):
        def __init__(self) -> None:
            self.llm_messages: list[list[LLMMessage]] = []

        async def stream(self, messages, **kwargs):
            self.llm_messages.append(list(messages))
            yield StreamEnd(
                message=AgentMessage.assistant(text="done"),
                usage=Usage(),
                stop_reason="stop",
            )

    provider = FakeProvider()
    follow_up = deque([AgentMessage.user("first"), AgentMessage.user("second")])
    events = []
    async for ev in run_agent_loop(
        messages=[AgentMessage.user("initial")],
        provider=provider,
        registry=ToolRegistry(),
        follow_up_queue=follow_up,
        follow_up_mode="all",
    ):
        events.append(ev)

    turn_ends = [e for e in events if isinstance(e, TurnEndEvent)]
    assert [t.turn_index for t in turn_ends] == [1, 2]
    assert len(provider.llm_messages) == 2


async def test_loop_turn_config_hot_switch_between_turns() -> None:
    """prepare_next_turn / on_turn_config 在轮间切换模型与思考级别。"""
    from app.agent.events import TurnEndEvent
    from app.agent.loop import run_agent_loop
    from app.agent.tools.base import ToolRegistry
    from app.ai.stream import ModelProvider, StreamEnd
    from app.ai.types import Usage

    seen_configs: list[TurnConfig] = []

    class FakeProvider(ModelProvider):
        async def stream(self, messages, **kwargs):
            yield StreamEnd(
                message=AgentMessage.assistant(text="ok"),
                usage=Usage(),
                stop_reason="stop",
            )

    def prepare(config: TurnConfig) -> TurnConfig:
        if config.model == "m1":
            return prepare_next_turn(config, updates={"model": "m2", "thinking_level": "high"})
        return config

    follow_up = deque([AgentMessage.user("change model")])
    events = []
    async for ev in run_agent_loop(
        messages=[AgentMessage.user("initial")],
        provider=FakeProvider(),
        registry=ToolRegistry(),
        target_model="m1",
        thinking_level="low",
        follow_up_queue=follow_up,
        prepare_next_turn=prepare,
        on_turn_config=seen_configs.append,
    ):
        events.append(ev)

    assert [c.model for c in seen_configs] == ["m1", "m2"]
    assert [c.thinking_level for c in seen_configs] == ["low", "high"]
    assert len([e for e in events if isinstance(e, TurnEndEvent)]) == 2


async def test_abort_prevents_follow_up_continue() -> None:
    """abort 后即使有 follow_up 排队也不得开启新 Turn。"""
    from app.agent.events import AgentEndEvent, TurnEndEvent
    from app.agent.loop import run_agent_loop
    from app.agent.tools.base import ToolRegistry
    from app.ai.stream import ModelProvider, StreamEnd
    from app.ai.types import Usage

    abort_event = asyncio.Event()
    abort_event.set()

    class FakeProvider(ModelProvider):
        async def stream(self, messages, **kwargs):
            yield StreamEnd(
                message=AgentMessage.assistant(text="never"),
                usage=Usage(),
                stop_reason="stop",
            )

    events = []
    async for ev in run_agent_loop(
        messages=[AgentMessage.user("initial")],
        provider=FakeProvider(),
        registry=ToolRegistry(),
        follow_up_queue=deque([AgentMessage.user("queued")]),
        abort_event=abort_event,
    ):
        events.append(ev)

    assert len([e for e in events if isinstance(e, TurnEndEvent)]) == 0
    assert any(isinstance(e, AgentEndEvent) and e.aborted for e in events)
