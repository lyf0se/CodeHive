"""审计 #4：命令工具实时流式输出（100ms 节流、事件顺序、abort 清理、SSE 映射）。"""

from __future__ import annotations

import asyncio
import sys
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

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


# ---------------------------------------------------------------------------
# W2-P1-1：脱敏、单块/单工具累计上限、SessionRun.events 与订阅者队列上限
# ---------------------------------------------------------------------------


def test_emitter_redacts_secret_before_push() -> None:
    """推送前必须脱敏：命令打印的凭据不得经 SSE 明文外泄。"""
    secret = "sk-" + "A" * 30
    received: list[tuple[str, str]] = []
    emitter = _ThrottledOutputEmitter(
        lambda stream, chunk: received.append((stream, chunk)), throttle_s=0
    )
    emitter.push("stdout", f"token={secret}\n")
    emitter.flush()

    text = "".join(chunk for _stream, chunk in received)
    assert secret not in text
    assert "[REDACTED]" in text


def test_emitter_caps_single_block_and_total_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """单块与单工具累计推送字节都必须有上限，超限后折叠为尾窗。"""
    import app.agent.sandbox.sandbox as sandbox_module

    monkeypatch.setattr(sandbox_module, "TOOL_UPDATE_BLOCK_MAX_BYTES", 1000)
    monkeypatch.setattr(sandbox_module, "TOOL_UPDATE_STREAM_MAX_BYTES", 2500)
    monkeypatch.setattr(sandbox_module, "TOOL_UPDATE_TAIL_WINDOW_BYTES", 500)

    received: list[tuple[str, str]] = []
    emitter = _ThrottledOutputEmitter(
        lambda stream, chunk: received.append((stream, chunk)), throttle_s=0
    )
    emitter.push("stdout", "A" * 5000)  # 单块即超上限
    for _ in range(50):
        emitter.push("stdout", "B" * 200)
    emitter.flush()

    assert all(len(chunk) <= 1000 for _stream, chunk in received)
    total = sum(len(chunk.encode("utf-8")) for _stream, chunk in received)
    assert total <= 2500
    assert any("已折叠" in chunk for _stream, chunk in received)


@pytest.mark.asyncio
async def test_session_run_folds_tool_update_events(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """SessionRun.events 中的 tool_update 超出条目/字节上限时只保留最近尾窗。"""
    from app.agent.bridge import session_runner as bridge_runner
    from app.services.chat.session_runner import clear_runs, get_or_start_run
    from app.services.chat.types import PreparedChat

    clear_runs()
    monkeypatch.setattr(bridge_runner, "TOOL_UPDATE_EVENT_MAX_COUNT", 5)
    monkeypatch.setattr(bridge_runner, "TOOL_UPDATE_EVENT_MAX_BYTES", 10_000)

    async def mock_stream(prepared: PreparedChat, *, runtime: Any = None):
        yield "meta", {"conversation_id": str(prepared.conversation_id)}
        for index in range(50):
            yield (
                "tool_update",
                {
                    "tool_call_id": "call_1",
                    "tool_name": "bash",
                    "partial_output": f"chunk-{index}",
                    "sequence": index,
                    "stream": "stdout",
                },
            )
        yield "done", {"message_id": "m1"}

    monkeypatch.setattr(bridge_runner, "stream_chat_events", mock_stream)

    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[],
        injection_warnings=[],
        root=str(tmp_path),
    )
    run = await get_or_start_run(prepared)
    await run.task

    updates = [item for item in run.events if item[1] == "tool_update"]
    assert len(updates) == 5
    assert [item[2]["partial_output"] for item in updates] == [
        f"chunk-{index}" for index in range(45, 50)
    ]
    assert run.tool_update_count == 5
    assert any(item[1] == "done" for item in run.events)
    # 非 tool_update 事件不受折叠影响。
    assert run.events[0][1] == "meta"
    clear_runs()


@pytest.mark.asyncio
async def test_deliver_drops_tool_update_but_keeps_critical_event() -> None:
    """订阅者队列满时丢弃实时增量，但关键事件通过淘汰旧帧保证送达。"""
    from app.agent.bridge.session_runner import _deliver

    queue: asyncio.Queue[Any] = asyncio.Queue(maxsize=1)
    queue.put_nowait((1, "delta", {"text": "hi"}))
    _deliver({queue}, (2, "tool_update", {"partial_output": "x"}))
    assert queue.qsize() == 1

    _deliver({queue}, (3, "done", {"message_id": "m1"}))
    assert queue.qsize() == 1
    assert queue.get_nowait()[1] == "done"


def test_chat_adapter_bounds_and_redacts_tool_update() -> None:
    """SSE 映射层兜底脱敏与单块截断，任何来源的增量都不会明文/超大入流。"""
    from app.agent.bridge.chat_adapter import (
        TOOL_UPDATE_PARTIAL_MAX_CHARS,
        _bounded_tool_update_text,
    )

    secret = "sk-" + "B" * 30
    redacted = _bounded_tool_update_text(f"token={secret}")
    assert secret not in redacted
    assert "[REDACTED]" in redacted

    large = _bounded_tool_update_text("X" * (TOOL_UPDATE_PARTIAL_MAX_CHARS + 500))
    assert len(large) == TOOL_UPDATE_PARTIAL_MAX_CHARS
    assert large.endswith("XXXX")
