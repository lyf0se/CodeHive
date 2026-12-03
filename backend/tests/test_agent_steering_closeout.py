"""W2-P2-3：末轮 steering 收口回归（one-at-a-time 不得滞留插话）。"""

from __future__ import annotations

from collections import deque

from app.agent.events import TurnEndEvent
from app.agent.loop import run_agent_loop
from app.agent.tools.base import ToolDefinition, ToolExecutionResult, ToolRegistry
from app.ai.stream import ModelProvider, StreamEnd
from app.ai.types import AgentMessage, ToolCallBlock, Usage


async def test_loop_last_round_steering_one_at_a_time_drains_remaining() -> None:
    """末轮 interrupted_by_steer 且 one-at-a-time 时必须排空剩余插话。"""
    steering: deque[AgentMessage] = deque()
    executed: list[str] = []

    async def _first_write(_args, _ctx) -> ToolExecutionResult:
        executed.append("w1")
        # 工具执行期间连续到达两条插话，模拟用户快速连发。
        steering.append(AgentMessage.user("插话一"))
        steering.append(AgentMessage.user("插话二"))
        return ToolExecutionResult(content="w1 ok")

    async def _second_write(_args, _ctx) -> ToolExecutionResult:
        executed.append("w2")
        return ToolExecutionResult(content="w2 ok")

    registry = ToolRegistry(
        [
            ToolDefinition("write_one", "w1", {"type": "object"}, _first_write, read_only=False),
            ToolDefinition("write_two", "w2", {"type": "object"}, _second_write, read_only=False),
        ]
    )

    class FakeProvider(ModelProvider):
        def __init__(self) -> None:
            self.calls: list[list[object]] = []
            self.tool_choices: list[str | None] = []

        async def stream(self, messages, *, tool_choice: str | None = "auto", **kwargs):
            self.calls.append(list(messages))
            self.tool_choices.append(tool_choice)
            if len(self.calls) == 1:
                msg = AgentMessage.assistant(
                    tool_calls=[
                        ToolCallBlock(id="c1", name="write_one", arguments={}),
                        ToolCallBlock(id="c2", name="write_two", arguments={}),
                    ]
                )
            else:
                msg = AgentMessage.assistant(text="汇总完成")
            yield StreamEnd(message=msg, usage=Usage(), stop_reason="stop")

    provider = FakeProvider()
    events = []
    async for ev in run_agent_loop(
        messages=[AgentMessage.user("start")],
        provider=provider,
        registry=registry,
        steering_queue=steering,
        steering_mode="one-at-a-time",
        max_rounds=1,
    ):
        events.append(ev)

    # 第二条写工具因 steering 被跳过，末轮不再有新轮次消费剩余插话。
    assert executed == ["w1"]
    assert not steering  # 两条均已排空，绝不滞留
    assert provider.tool_choices[-1] == "none"  # 末轮强制汇总
    force_texts = [m.content for m in provider.calls[-1] if m.role == "user"]
    assert any("插话一" in t for t in force_texts)
    assert any("插话二" in t for t in force_texts)
    assert len([e for e in events if isinstance(e, TurnEndEvent)]) == 1
