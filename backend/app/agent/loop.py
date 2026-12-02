"""极简双层代理循环（外层 follow_up + 内层 tool_calls & steering）。

内核职责严格收敛于：
1. 驱动 ``transform_context -> convert_to_llm -> ModelProvider.stream``；
2. 调度工具批次（连续只读工具并发，写/命令工具串行屏障）；
3. 处理 ``steering`` 运行中打断与 ``follow_up`` 排队续轮；
4. 实时产出强类型 ``AgentEvent``，不包含任何具体领域业务规则或特判。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import time
from collections import deque
from collections.abc import AsyncIterator, Callable, Sequence
from typing import Any

from app.ai.stream import ModelProvider
from app.ai.types import (
    AgentMessage,
    LLMMessage,
    StreamEnd,
    StreamError,
    TextDelta,
    ThinkingDelta,
    ToolCallBlock,
    ToolResultBlock,
    Usage,
)
from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.runner import ExtensionRunner
from app.agent.tools.base import _ACTIVE_TOOL_CALL_ID, ToolRegistry

from .events import (
    AgentEndEvent,
    AgentEvent,
    AgentStartEvent,
    ErrorEvent,
    MessageEndEvent,
    MessageStartEvent,
    MessageUpdateEvent,
    ToolExecutionEndEvent,
    ToolExecutionStartEvent,
    TurnEndEvent,
    TurnStartEvent,
)
from .pipeline import convert_to_llm, transform_context

_DEFAULT_READ_CONCURRENCY = 6
_FORCE_ANSWER_REMINDER = (
    "工具调用轮次已达上限。请停止调用任何工具，直接基于已有结果给出最终完整答复。"
)


def _partition_tool_batches(
    calls: Sequence[ToolCallBlock], registry: ToolRegistry
) -> list[tuple[bool, list[ToolCallBlock]]]:
    """把同一轮的工具调用划分为连续只读并发批与单个写/状态串行批。"""
    batches: list[tuple[bool, list[ToolCallBlock]]] = []
    for call in calls:
        is_ro = registry.is_read_only(call.name)
        if is_ro and batches and batches[-1][0]:
            batches[-1][1].append(call)
        else:
            batches.append((is_ro, [call]))
    return batches


async def _execute_single_tool(
    call: ToolCallBlock,
    *,
    registry: ToolRegistry,
    extensions: ExtensionRunner | None,
    ctx: ExtensionContext | None,
) -> tuple[ToolResultBlock, float]:
    started = time.perf_counter()
    active_call = call
    token = _ACTIVE_TOOL_CALL_ID.set(call.id)

    try:
        if extensions is not None and ctx is not None:
            decision = await extensions.emit_tool_call(call, ctx)
            if decision.block:
                blocked = ToolResultBlock(
                    tool_call_id=call.id,
                    tool_name=call.name,
                    content=json.dumps(
                        {"ok": False, "error": decision.reason or "blocked by guard"},
                        ensure_ascii=False,
                    ),
                    is_error=True,
                    details={"blocked": True, "reason": decision.reason},
                )
                return blocked, time.perf_counter() - started
            if decision.modified_args is not None:
                active_call = ToolCallBlock(
                    id=call.id,
                    name=call.name,
                    arguments=dict(decision.modified_args),
                    raw_arguments=call.raw_arguments,
                )

        tool_def = registry.get(active_call.name)
        if tool_def is None:
            result = ToolResultBlock(
                tool_call_id=active_call.id,
                tool_name=active_call.name,
                content=json.dumps(
                    {"ok": False, "error": f"unknown tool: {active_call.name}"},
                    ensure_ascii=False,
                ),
                is_error=True,
            )
        else:
            try:
                exec_res = await tool_def.execute(dict(active_call.arguments), ctx)
                result = ToolResultBlock(
                    tool_call_id=active_call.id,
                    tool_name=active_call.name,
                    content=exec_res.content,
                    is_error=exec_res.is_error,
                    details=dict(exec_res.details),
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                result = ToolResultBlock(
                    tool_call_id=active_call.id,
                    tool_name=active_call.name,
                    content=json.dumps(
                        {"ok": False, "error": f"{type(exc).__name__}: {exc}"},
                        ensure_ascii=False,
                    ),
                    is_error=True,
                )

        if extensions is not None and ctx is not None:
            result = await extensions.emit_tool_result(active_call, result, ctx)

        return result, time.perf_counter() - started
    finally:
        _ACTIVE_TOOL_CALL_ID.reset(token)
        if ctx is not None:
            approved_val = ctx.state.get("approved_dangerous_once")
            if isinstance(approved_val, set):
                approved_val.discard(f"{call.id}:{call.name}")
                approved_val.discard(call.name)
                if not approved_val:
                    ctx.state.pop("approved_dangerous_once", None)
            elif approved_val in {f"{call.id}:{call.name}", call.name}:
                ctx.state.pop("approved_dangerous_once", None)


def _drain_queue(queue: deque[AgentMessage] | None) -> list[AgentMessage]:
    if not queue:
        return []
    items: list[AgentMessage] = []
    while queue:
        items.append(queue.popleft())
    return items


def _call_provider_stream(
    provider: ModelProvider,
    llm_messages: Sequence[LLMMessage],
    *,
    system_prompt: str,
    tools: list[dict[str, Any]] | None,
    tool_choice: str | None,
    abort_event: asyncio.Event | None,
    thinking_level: str | None,
):
    """兼容仅实现旧签名的测试提供方，按签名支持透传 thinking_level。"""
    kwargs: dict[str, Any] = {
        "system_prompt": system_prompt,
        "tools": tools,
        "tool_choice": tool_choice,
        "abort_event": abort_event,
    }
    if thinking_level is not None:
        try:
            params = inspect.signature(provider.stream).parameters
            if "thinking_level" in params or any(
                p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values()
            ):
                kwargs["thinking_level"] = thinking_level
        except (TypeError, ValueError):
            pass
    return provider.stream(llm_messages, **kwargs)


async def run_agent_loop(
    *,
    messages: list[AgentMessage],
    provider: ModelProvider,
    registry: ToolRegistry,
    system_prompt: str = "",
    extensions: ExtensionRunner | None = None,
    ctx: ExtensionContext | None = None,
    steering_queue: deque[AgentMessage] | None = None,
    follow_up_queue: deque[AgentMessage] | None = None,
    abort_event: asyncio.Event | None = None,
    max_rounds: int = 35,
    allowed_tools: Sequence[str] | None = None,
    on_append_message: Callable[[AgentMessage], None] | None = None,
    session_id: str = "",
    thinking_level: str | None = None,
    target_provider: str = "",
    target_model: str = "",
    target_protocol: str = "openai",
    supports_vision: bool = True,
) -> AsyncIterator[AgentEvent]:
    """执行完整双层代理循环，实时产出生生命周期事件。"""
    total_usage = Usage()
    turn_index = 0
    pending_trigger_messages: list[AgentMessage] = []
    read_sem = asyncio.Semaphore(_DEFAULT_READ_CONCURRENCY)
    tool_schemas = registry.schemas(allowed_tools)

    def _record_msg(msg: AgentMessage) -> None:
        messages.append(msg)
        if on_append_message is not None:
            on_append_message(msg)

    if ctx is not None:
        if not ctx.system_prompt:
            ctx.system_prompt = system_prompt
        if ctx.queue_steer is None and steering_queue is not None:
            ctx.queue_steer = steering_queue.append
        if ctx.queue_follow_up is None and follow_up_queue is not None:
            ctx.queue_follow_up = follow_up_queue.append

    yield AgentStartEvent(session_id=session_id)

    try:
        while True:
            if abort_event is not None and abort_event.is_set():
                yield AgentEndEvent(total_usage=total_usage, aborted=True)
                return

            turn_index += 1
            turn_usage = Usage()
            turn_messages: list[AgentMessage] = []
            yield TurnStartEvent(
                turn_index=turn_index,
                trigger_messages=tuple(pending_trigger_messages),
            )
            pending_trigger_messages = []

            if extensions is not None and ctx is not None:
                transformed_start = await extensions.emit_before_agent_start(messages, ctx)
                if transformed_start != messages:
                    messages[:] = transformed_start

            active_system_prompt = (
                ctx.system_prompt if (ctx is not None and ctx.system_prompt) else system_prompt
            )
            rounds_limit = max(1, int(max_rounds))

            for round_idx in range(1, rounds_limit + 1):
                if abort_event is not None and abort_event.is_set():
                    if extensions is not None and ctx is not None:
                        await extensions.emit_turn_end(turn_messages, ctx)
                    yield TurnEndEvent(
                        turn_index=turn_index, usage=turn_usage, messages=turn_messages
                    )
                    yield AgentEndEvent(total_usage=total_usage, aborted=True)
                    return

                # 每轮开始前先吸纳暂存的 steering 插话
                for steer_msg in _drain_queue(steering_queue):
                    _record_msg(steer_msg)
                    turn_messages.append(steer_msg)

                ctx_messages = await transform_context(messages, extensions, ctx)
                # 75% 压缩触发后必须把压缩后的序列写回主消息列表，防止后续每轮循环反复重触发。
                if ctx is not None and ctx.state.pop("compacted_this_round", False):
                    messages[:] = ctx_messages
                llm_messages = convert_to_llm(
                    ctx_messages,
                    target_provider=target_provider,
                    target_model=target_model,
                    target_protocol=target_protocol,
                    supports_vision=supports_vision,
                )

                placeholder = AgentMessage.assistant()
                yield MessageStartEvent(message=placeholder)

                stream_end: StreamEnd | None = None
                stream_err: StreamError | None = None

                async for ev in _call_provider_stream(
                    provider,
                    llm_messages,
                    system_prompt=active_system_prompt,
                    tools=tool_schemas or None,
                    tool_choice="auto" if tool_schemas else None,
                    abort_event=abort_event,
                    thinking_level=thinking_level,
                ):
                    if isinstance(ev, (ThinkingDelta, TextDelta)):
                        yield MessageUpdateEvent(stream_event=ev)
                    elif isinstance(ev, StreamEnd):
                        stream_end = ev
                    elif isinstance(ev, StreamError):
                        stream_err = ev

                if stream_err is not None:
                    if abort_event is not None and abort_event.is_set():
                        if extensions is not None and ctx is not None:
                            await extensions.emit_turn_end(turn_messages, ctx)
                        yield TurnEndEvent(
                            turn_index=turn_index, usage=turn_usage, messages=turn_messages
                        )
                        yield AgentEndEvent(total_usage=total_usage, aborted=True)
                        return
                    yield ErrorEvent(
                        error=stream_err.error,
                        details={"status_code": stream_err.status_code},
                    )
                    if extensions is not None and ctx is not None:
                        await extensions.emit_turn_end(turn_messages, ctx)
                    yield TurnEndEvent(
                        turn_index=turn_index, usage=turn_usage, messages=turn_messages
                    )
                    yield AgentEndEvent(total_usage=total_usage, aborted=False)
                    return

                if stream_end is None:
                    yield ErrorEvent(error="model stream ended without completion event")
                    if extensions is not None and ctx is not None:
                        await extensions.emit_turn_end(turn_messages, ctx)
                    yield TurnEndEvent(
                        turn_index=turn_index, usage=turn_usage, messages=turn_messages
                    )
                    yield AgentEndEvent(total_usage=total_usage, aborted=False)
                    return

                assistant_msg = stream_end.message
                turn_usage = turn_usage + stream_end.usage
                total_usage = total_usage + stream_end.usage
                _record_msg(assistant_msg)
                turn_messages.append(assistant_msg)
                yield MessageEndEvent(
                    message=assistant_msg,
                    usage=stream_end.usage,
                    stop_reason=stream_end.stop_reason,
                )

                calls = assistant_msg.tool_calls()

                if (
                    stream_end.stop_reason == "aborted"
                    or (abort_event is not None and abort_event.is_set())
                ):
                    if extensions is not None and ctx is not None:
                        await extensions.emit_turn_end(turn_messages, ctx)
                    yield TurnEndEvent(
                        turn_index=turn_index, usage=turn_usage, messages=turn_messages
                    )
                    yield AgentEndEvent(total_usage=total_usage, aborted=True)
                    return

                if not calls:
                    # 模型未发起工具调用时，先检查是否有新到达的 steering 插话
                    steered = _drain_queue(steering_queue)
                    if steered:
                        for steer_msg in steered:
                            _record_msg(steer_msg)
                            turn_messages.append(steer_msg)
                        if round_idx < rounds_limit:
                            continue
                        # 末轮收到 steering 时落入末轮无工具响应分支继续作答，避免吞掉插话。
                    else:
                        break

                # 执行工具批次：连续只读段并发，写/执行工具串行屏障
                batches = _partition_tool_batches(calls, registry)
                interrupted_by_steer = False

                for batch_idx, (is_ro_batch, batch_calls) in enumerate(batches):
                    if abort_event is not None and abort_event.is_set():
                        if extensions is not None and ctx is not None:
                            await extensions.emit_turn_end(turn_messages, ctx)
                        yield TurnEndEvent(
                            turn_index=turn_index, usage=turn_usage, messages=turn_messages
                        )
                        yield AgentEndEvent(total_usage=total_usage, aborted=True)
                        return

                    for c in batch_calls:
                        yield ToolExecutionStartEvent(tool_call=c)

                    if is_ro_batch and len(batch_calls) > 1:
                        async def _bounded_exec(
                            item: ToolCallBlock,
                        ) -> tuple[ToolResultBlock, float]:
                            async with read_sem:
                                return await _execute_single_tool(
                                    item,
                                    registry=registry,
                                    extensions=extensions,
                                    ctx=ctx,
                                )

                        outcomes = await asyncio.gather(*(_bounded_exec(c) for c in batch_calls))
                    else:
                        outcomes = []
                        for c in batch_calls:
                            outcomes.append(
                                await _execute_single_tool(
                                    c,
                                    registry=registry,
                                    extensions=extensions,
                                    ctx=ctx,
                                )
                            )

                    for c, (res, duration_s) in zip(batch_calls, outcomes, strict=True):
                        tr_msg = AgentMessage.tool_result(
                            tool_call_id=res.tool_call_id,
                            tool_name=res.tool_name,
                            content=res.content,
                            is_error=res.is_error,
                            details=res.details,
                        )
                        _record_msg(tr_msg)
                        turn_messages.append(tr_msg)
                        yield ToolExecutionEndEvent(
                            tool_call=c, result=res, duration_s=duration_s
                        )

                    # 每批之后检查中途 steering 插话：命中时跳过后续未执行工具并补齐配对结果
                    if steering_queue:
                        for skipped_batch in batches[batch_idx + 1 :]:
                            for skipped_call in skipped_batch[1]:
                                yield ToolExecutionStartEvent(tool_call=skipped_call)
                                skipped_res = ToolResultBlock(
                                    tool_call_id=skipped_call.id,
                                    tool_name=skipped_call.name,
                                    content='{"ok": false, "error": "skipped due to user steering message"}',
                                    is_error=True,
                                    details={"skipped": True},
                                )
                                skipped_msg = AgentMessage.tool_result(
                                    tool_call_id=skipped_call.id,
                                    tool_name=skipped_call.name,
                                    content=skipped_res.content,
                                    is_error=True,
                                    details={"skipped": True},
                                )
                                _record_msg(skipped_msg)
                                turn_messages.append(skipped_msg)
                                yield ToolExecutionEndEvent(
                                    tool_call=skipped_call,
                                    result=skipped_res,
                                    duration_s=0.0,
                                )
                        interrupted_by_steer = True
                        break

                if interrupted_by_steer:
                    if round_idx < rounds_limit:
                        continue
                    for steer_msg in _drain_queue(steering_queue):
                        _record_msg(steer_msg)
                        turn_messages.append(steer_msg)

                # 到达最大轮次且仍以工具调用结束（或末轮刚收到 steering）：用 tool_choice="none" 强制汇总最终答复
                if round_idx == rounds_limit:
                    if abort_event is not None and abort_event.is_set():
                        if extensions is not None and ctx is not None:
                            await extensions.emit_turn_end(turn_messages, ctx)
                        yield TurnEndEvent(
                            turn_index=turn_index, usage=turn_usage, messages=turn_messages
                        )
                        yield AgentEndEvent(total_usage=total_usage, aborted=True)
                        return
                    if calls:
                        nudge_msg = AgentMessage.reminder(_FORCE_ANSWER_REMINDER, source="max_rounds")
                        _record_msg(nudge_msg)
                        turn_messages.append(nudge_msg)
                    ctx_messages = await transform_context(messages, extensions, ctx)
                    if ctx is not None and ctx.state.pop("compacted_this_round", False):
                        messages[:] = ctx_messages
                    llm_messages = convert_to_llm(
                        ctx_messages,
                        target_provider=target_provider,
                        target_model=target_model,
                        target_protocol=target_protocol,
                        supports_vision=supports_vision,
                    )
                    yield MessageStartEvent(message=AgentMessage.assistant())
                    force_end: StreamEnd | None = None
                    force_err: StreamError | None = None
                    async for ev in _call_provider_stream(
                        provider,
                        llm_messages,
                        system_prompt=active_system_prompt,
                        tools=tool_schemas or None,
                        tool_choice="none",
                        abort_event=abort_event,
                        thinking_level=thinking_level,
                    ):
                        if isinstance(ev, (ThinkingDelta, TextDelta)):
                            yield MessageUpdateEvent(stream_event=ev)
                        elif isinstance(ev, StreamEnd):
                            force_end = ev
                        elif isinstance(ev, StreamError):
                            force_err = ev
                    if force_err is not None:
                        if abort_event is not None and abort_event.is_set():
                            if extensions is not None and ctx is not None:
                                await extensions.emit_turn_end(turn_messages, ctx)
                            yield TurnEndEvent(
                                turn_index=turn_index, usage=turn_usage, messages=turn_messages
                            )
                            yield AgentEndEvent(total_usage=total_usage, aborted=True)
                            return
                        yield ErrorEvent(
                            error=force_err.error,
                            details={"status_code": force_err.status_code},
                        )
                        if extensions is not None and ctx is not None:
                            await extensions.emit_turn_end(turn_messages, ctx)
                        yield TurnEndEvent(
                            turn_index=turn_index, usage=turn_usage, messages=turn_messages
                        )
                        yield AgentEndEvent(total_usage=total_usage, aborted=False)
                        return
                    if force_end is None:
                        yield ErrorEvent(error="model stream ended without completion event")
                        if extensions is not None and ctx is not None:
                            await extensions.emit_turn_end(turn_messages, ctx)
                        yield TurnEndEvent(
                            turn_index=turn_index, usage=turn_usage, messages=turn_messages
                        )
                        yield AgentEndEvent(total_usage=total_usage, aborted=False)
                        return
                    turn_usage = turn_usage + force_end.usage
                    total_usage = total_usage + force_end.usage
                    _record_msg(force_end.message)
                    turn_messages.append(force_end.message)
                    yield MessageEndEvent(
                        message=force_end.message,
                        usage=force_end.usage,
                        stop_reason=force_end.stop_reason,
                    )
                    if force_end.stop_reason == "aborted" or (
                        abort_event is not None and abort_event.is_set()
                    ):
                        if extensions is not None and ctx is not None:
                            await extensions.emit_turn_end(turn_messages, ctx)
                        yield TurnEndEvent(
                            turn_index=turn_index, usage=turn_usage, messages=turn_messages
                        )
                        yield AgentEndEvent(total_usage=total_usage, aborted=True)
                        return

            if extensions is not None and ctx is not None:
                await extensions.emit_turn_end(turn_messages, ctx)
            yield TurnEndEvent(turn_index=turn_index, usage=turn_usage, messages=turn_messages)

            # 外层循环：若无 follow_up 排队消息，整个会话运行结束
            next_follow_ups = _drain_queue(follow_up_queue)
            if not next_follow_ups:
                break
            for item in next_follow_ups:
                _record_msg(item)
            pending_trigger_messages = list(next_follow_ups)

        yield AgentEndEvent(total_usage=total_usage, aborted=False)
    except asyncio.CancelledError:
        yield AgentEndEvent(total_usage=total_usage, aborted=True)
        raise
