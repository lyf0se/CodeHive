"""核心双层循环与消息转换管道测试。"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import AsyncIterator, Sequence
from typing import Any

import pytest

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
from app.agent.events import (
    AgentEndEvent,
    ToolExecutionEndEvent,
    TurnEndEvent,
)
from app.agent.loop import run_agent_loop
from app.agent.pipeline import convert_to_llm
from app.agent.tools.base import ToolDefinition, ToolExecutionResult, ToolRegistry


class _ScriptedProvider(ModelProvider):
    def __init__(self, turns: list[AgentMessage]) -> None:
        self._turns = list(turns)
        self.calls: list[list[LLMMessage]] = []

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
        self.calls.append(list(messages))
        msg = self._turns.pop(0) if self._turns else AgentMessage.assistant(text="done")
        yield StreamStart(model="mock")
        txt = msg.text_content()
        if txt:
            yield TextDelta(delta=txt)
        yield StreamEnd(message=msg, usage=Usage(input_tokens=10, output_tokens=5), model="mock")


def test_convert_to_llm_filters_custom_and_repairs_tool_pairs() -> None:
    msgs = [
        AgentMessage.user("问题 1"),
        AgentMessage.custom("ui_only", "内部UI状态", model_visible=False),
        AgentMessage.assistant(
            tool_calls=[
                ToolCallBlock(id="c1", name="read_file", arguments={"path": "a.py"}),
                ToolCallBlock(id="c2", name="read_file", arguments={"path": "b.py"}),
            ]
        ),
        # 故意缺少 c2 的结果，并且后面夹带一条孤立 tool_result
        AgentMessage.tool_result(tool_call_id="c1", tool_name="read_file", content="ok"),
        AgentMessage.tool_result(tool_call_id="orphan", tool_name="bash", content="ignore"),
        AgentMessage.reminder("继续核查", source="guard"),
    ]
    # 故意先让孤立 result 在非 tool_result 之后出现，验证孤立 result 被忽略
    msgs.insert(4, AgentMessage.assistant(text="中间回答"))

    llm_msgs = convert_to_llm(msgs)
    roles = [m.role for m in llm_msgs]
    assert "custom" not in roles
    # 孤立 tool_result 被移除，且缺失的 c2 被自动补齐
    tool_ids = [m.tool_call_id for m in llm_msgs if m.role == "tool"]
    assert tool_ids == ["c1", "c2"]
    c2_msg = [m for m in llm_msgs if m.tool_call_id == "c2"][0]
    assert c2_msg.is_error is True
    # 提醒作为 user 消息保留，不破坏 system 前缀
    assert llm_msgs[-1].role == "user"
    assert "<system-reminder>" in llm_msgs[-1].content


@pytest.mark.asyncio
async def test_parallel_read_tools_and_write_barrier() -> None:
    order: list[str] = []

    async def _slow_read(args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        order.append(f"start:{args['id']}")
        await asyncio.sleep(0.08)
        order.append(f"end:{args['id']}")
        return ToolExecutionResult(content=f"read-{args['id']}")

    async def _write(args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        order.append(f"write:{args['id']}")
        return ToolExecutionResult(content="written")

    registry = ToolRegistry(
        [
            ToolDefinition("read_x", "r", {"type": "object"}, _slow_read, read_only=True),
            ToolDefinition("write_x", "w", {"type": "object"}, _write, read_only=False),
        ]
    )
    provider = _ScriptedProvider(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id="1", name="read_x", arguments={"id": "r1"}),
                    ToolCallBlock(id="2", name="read_x", arguments={"id": "r2"}),
                    ToolCallBlock(id="3", name="read_x", arguments={"id": "r3"}),
                    ToolCallBlock(id="4", name="write_x", arguments={"id": "w1"}),
                ]
            ),
            AgentMessage.assistant(text="全部完成"),
        ]
    )

    t0 = time.perf_counter()
    events = [
        ev
        async for ev in run_agent_loop(
            messages=[AgentMessage.user("run")],
            provider=provider,
            registry=registry,
        )
    ]
    elapsed = time.perf_counter() - t0

    # 3 个 0.08s 的只读工具并发执行，总耗时应远小于串行 0.24s，且写工具在全部只读结束后才启动
    assert elapsed < 0.20
    write_idx = order.index("write:w1")
    assert all(order.index(f"end:r{i}") < write_idx for i in (1, 2, 3))
    assert any(isinstance(e, AgentEndEvent) and not e.aborted for e in events)


def test_tool_output_relay_swallows_runtime_error_after_loop_closed() -> None:
    """W2-P1-1：事件循环关闭后工作线程的晚到输出不得抛 RuntimeError。"""
    from app.agent.loop import _ToolOutputRelay

    loop = asyncio.new_event_loop()

    async def _make_relay() -> _ToolOutputRelay:
        return _ToolOutputRelay()

    relay = loop.run_until_complete(_make_relay())
    loop.close()

    sink = relay.sink("call_1", "bash")
    # 已关闭事件循环上的 call_soon_threadsafe 会抛 RuntimeError，这里必须被吞掉。
    sink("stdout", "late chunk")
    assert relay._closed is True


@pytest.mark.asyncio
async def test_steering_interrupts_remaining_tool_batches_and_follow_up_continues() -> None:
    steering: deque[AgentMessage] = deque()
    follow_up: deque[AgentMessage] = deque()
    executed: list[str] = []

    async def _first_write(args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        executed.append("w1")
        steering.append(AgentMessage.user("先停下，改用方案 B"))
        return ToolExecutionResult(content="w1 ok")

    async def _second_write(args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        executed.append("w2")
        return ToolExecutionResult(content="w2 ok")

    registry = ToolRegistry(
        [
            ToolDefinition("write_one", "w1", {"type": "object"}, _first_write, read_only=False),
            ToolDefinition("write_two", "w2", {"type": "object"}, _second_write, read_only=False),
        ]
    )
    provider = _ScriptedProvider(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id="c1", name="write_one", arguments={}),
                    ToolCallBlock(id="c2", name="write_two", arguments={}),
                ]
            ),
            AgentMessage.assistant(text="收到转向，已按方案 B 完成"),
            AgentMessage.assistant(text="已处理后续排队任务"),
        ]
    )
    follow_up.append(AgentMessage.user("补充跑个检查"))

    events = [
        ev
        async for ev in run_agent_loop(
            messages=[AgentMessage.user("start")],
            provider=provider,
            registry=registry,
            steering_queue=steering,
            follow_up_queue=follow_up,
        )
    ]

    assert executed == ["w1"]
    skipped_ends = [
        e for e in events if isinstance(e, ToolExecutionEndEvent) and e.tool_call.id == "c2"
    ]
    assert len(skipped_ends) == 1
    assert skipped_ends[0].result.is_error is True
    assert "steering" in skipped_ends[0].result.content
    # 外层 follow_up 触发了第 2 个 Turn
    turn_ends = [e for e in events if isinstance(e, TurnEndEvent)]
    assert [t.turn_index for t in turn_ends] == [1, 2]
