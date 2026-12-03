"""审计 #4：命令工具实时流式输出（100ms 节流、事件顺序、abort 清理、SSE 映射）。"""

from __future__ import annotations

import asyncio
import sys
import time
from collections.abc import AsyncIterator, Sequence
from typing import Any

from app.ai.stream import ModelProvider
from app.ai.types import (
    AgentMessage,
    LLMMessage,
    StreamEnd,
    StreamEvent,
    StreamStart,
    ToolCallBlock,
    Usage,
)
from app.agent.events import ToolExecutionEndEvent, ToolExecutionUpdateEvent
from app.agent.loop import _ToolOutputRelay, run_agent_loop
from app.agent.sandbox.execution import ExecutionOrigin, ExecutionRequest, ExecutionService
from app.agent.sandbox.sandbox import OUTPUT_UPDATE_THROTTLE_S, _ThrottledOutputEmitter
from app.agent.tools.base import (
    ToolDefinition,
    ToolExecutionResult,
    ToolRegistry,
    get_active_output_sink,
)


def test_throttled_emitter_coalesces_and_flushes() -> None:
    """节流窗口内的块合并推送，flush 保证尾部不丢。"""
    received: list[tuple[str, str]] = []
    emitter = _ThrottledOutputEmitter(lambda stream, chunk: received.append((stream, chunk)))

    emitter.push("stdout", "a")
    emitter.push("stdout", "b")
    emitter.push("stderr", "e")
    assert received == []  # 窗口内尚未推送

    emitter.flush()
    assert received == [("stdout", "ab"), ("stderr", "e")]

    # 下一节流窗口开始后，新块触发推送（窗口内的多块仍合并）
    received.clear()
    time.sleep(OUTPUT_UPDATE_THROTTLE_S + 0.02)
    emitter.push("stdout", "x")  # 新窗口开始，立即推送
    emitter.push("stdout", "y")  # 同窗口内合并，等待 flush
    assert received == [("stdout", "x")]
    emitter.flush()
    assert received == [("stdout", "x"), ("stdout", "y")]


def test_throttled_emitter_close_drops_late_chunks() -> None:
    """abort 清理：close 后迟到输出不再推送。"""
    received: list[tuple[str, str]] = []
    emitter = _ThrottledOutputEmitter(lambda stream, chunk: received.append((stream, chunk)))
    emitter.push("stdout", "pending")
    emitter.close()
    emitter.flush()
    emitter.push("stdout", "late")
    assert received == []


async def test_relay_sink_drain_preserves_order_and_sequence() -> None:
    """并发 sink 的块按全局 sequence 单调顺序 drain。"""
    relay = _ToolOutputRelay()
    sink_a = relay.sink("call_a", "bash")
    sink_b = relay.sink("call_b", "run_tests")

    sink_a("stdout", "a1")
    sink_b("stderr", "b1")
    sink_a("stdout", "a2")
    await asyncio.sleep(0)  # 让 call_soon_threadsafe 回调落地

    events = relay.drain()
    assert [event.sequence for event in events] == [1, 2, 3]
    assert [(e.tool_call_id, e.partial_output, e.stream) for e in events] == [
        ("call_a", "a1", "stdout"),
        ("call_b", "b1", "stderr"),
        ("call_a", "a2", "stdout"),
    ]
    assert relay.drain() == []


async def test_execution_service_streams_output_chunks(tmp_path) -> None:
    """真实子进程 stdout/stderr 分块经 on_output 推送，且完整结果仍保留。"""
    received: list[tuple[str, str]] = []
    svc = ExecutionService(sandbox_mode="subprocess")
    req = ExecutionRequest(
        command=[
            sys.executable,
            "-c",
            "import sys; print('out1', flush=True); print('err1', file=sys.stderr, flush=True); print('out2', flush=True)",
        ],
        cwd=tmp_path,
        origin=ExecutionOrigin.COMMAND,
        timeout_s=10.0,
        on_output=lambda stream, chunk: received.append((stream, chunk)),
        shell=None,
    )
    res = await svc.execute(req)

    assert res.ok
    assert "out1" in res.stdout and "out2" in res.stdout
    assert "err1" in res.stderr
    all_chunks = "".join(chunk for _stream, chunk in received)
    assert "out1" in all_chunks and "err1" in all_chunks and "out2" in all_chunks
    assert {stream for stream, _chunk in received} == {"stdout", "stderr"}


async def test_abort_stops_streaming_and_cleans_up(tmp_path) -> None:
    """abort 后进程被杀，输出回调不再推送新块。"""
    received: list[tuple[str, str]] = []
    abort = asyncio.Event()
    svc = ExecutionService(sandbox_mode="subprocess")
    req = ExecutionRequest(
        command=[
            sys.executable,
            "-c",
            "import time; print('before', flush=True); time.sleep(30); print('after', flush=True)",
        ],
        cwd=tmp_path,
        origin=ExecutionOrigin.COMMAND,
        timeout_s=30.0,
        abort_event=abort,
        on_output=lambda stream, chunk: received.append((stream, chunk)),
        shell=None,
    )
    task = asyncio.create_task(svc.execute(req))
    await asyncio.sleep(0.4)
    abort.set()
    res = await asyncio.wait_for(task, timeout=5.0)

    assert res.ok is False
    before_abort = len(received)
    await asyncio.sleep(0.2)
    assert len(received) == before_abort
    assert "after" not in "".join(chunk for _stream, chunk in received)


class _ScriptedProvider(ModelProvider):
    """两轮脚本：先发起工具调用，再返回最终答复。"""

    def __init__(self) -> None:
        self._turns = [
            AgentMessage.assistant(
                tool_calls=[ToolCallBlock(id="t1", name="bash", arguments={"command": "echo hi"})]
            ),
            AgentMessage.assistant(text="完成"),
        ]

    async def stream(
        self,
        messages: Sequence[LLMMessage],
        *,
        system_prompt: str = "",
        tools: Sequence[dict[str, Any]] | None = None,
        tool_choice: str = "auto",
        temperature: float | None = 0.0,
        max_tokens: int | None = None,
        role: str = "chat",
        abort_event: asyncio.Event | None = None,
    ) -> AsyncIterator[StreamEvent]:
        msg = self._turns.pop(0) if self._turns else AgentMessage.assistant(text="done")
        yield StreamStart(model="mock")
        if msg.text_content():
            from app.ai.types import TextDelta

            yield TextDelta(delta=msg.text_content())
        yield StreamEnd(message=msg, usage=Usage(input_tokens=10, output_tokens=5), model="mock")


async def test_loop_emits_update_events_before_tool_end() -> None:
    """命令工具执行期间实时产出 update，且严格位于 ToolExecutionEndEvent 之前。"""

    async def _bash_exec(args: dict[str, Any], ctx: Any) -> ToolExecutionResult:
        sink = get_active_output_sink()
        assert sink is not None
        sink("stdout", "chunk-1")
        sink("stderr", "chunk-2")
        return ToolExecutionResult.ok_json({"ok": True, "returncode": 0})

    registry = ToolRegistry(
        [ToolDefinition("bash", "run", {"type": "object"}, _bash_exec, read_only=False)]
    )
    events = [
        event
        async for event in run_agent_loop(
            messages=[AgentMessage.user("跑一下")],
            provider=_ScriptedProvider(),
            registry=registry,
            system_prompt="SYS",
        )
    ]

    updates = [e for e in events if isinstance(e, ToolExecutionUpdateEvent)]
    end_idx = next(i for i, e in enumerate(events) if isinstance(e, ToolExecutionEndEvent))
    assert [e.partial_output for e in updates] == ["chunk-1", "chunk-2"]
    assert [e.sequence for e in updates] == [1, 2]
    assert updates[0].stream == "stdout" and updates[1].stream == "stderr"
    assert all(events.index(e) < end_idx for e in updates)


def test_sse_tool_update_contract_fields() -> None:
    """SSE tool_update 字段契约（供前端消费）：id/name/output/sequence/stream。"""
    import inspect

    from app.agent.bridge import chat_adapter

    source = inspect.getsource(chat_adapter.stream_chat_events)
    # 确认事件确实被映射为 SSE 事件，而不是仅停留在内部事件层。
    assert '"tool_update"' in source
    for field in ("tool_call_id", "tool_name", "partial_output", "sequence", "stream"):
        assert field in source

    event = ToolExecutionUpdateEvent(
        tool_call_id="call_1",
        tool_name="bash",
        partial_output="hello",
        sequence=3,
        stream="stderr",
    )
    assert event.kind == "tool_execution_update"
    assert (event.tool_call_id, event.tool_name, event.partial_output) == (
        "call_1",
        "bash",
        "hello",
    )
