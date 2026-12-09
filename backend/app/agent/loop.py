"""极简双层代理循环（外层 follow_up + 内层 tool_calls & steering）。

内核职责严格收敛于：
1. 驱动 ``transform_context -> convert_to_llm -> ModelProvider.stream``；
2. 调度工具批次（连续只读工具并发，写/命令工具串行屏障）；
3. 处理 ``steering`` 运行中打断与 ``follow_up`` 排队续轮；
4. 实时产出强类型 ``AgentEvent``，不包含任何具体领域业务规则或特判。
"""

from __future__ import annotations

import asyncio
import contextvars
import inspect
import json
import threading
import time
import logging
import uuid
from collections import deque
from collections.abc import AsyncIterator, Callable, Sequence
from dataclasses import dataclass
from typing import Any

from app.ai.http import retry_delay_seconds
from app.ai.runtime import current as current_ai_config
from app.ai.stream import (
    ModelProvider,
    is_context_overflow_error,
    is_length_stop,
    is_recoverable_length,
    is_retryable_provider_error,
    is_silent_context_overflow,
)
from app.core.config import settings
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
from app.agent.queue_mode import (
    QueueMode,
    TurnConfig,
    TurnDecision,
    drain_queue,
    finish_turn,
    normalize_mode,
)
from app.agent.tools.base import (
    _ACTIVE_TOOL_CALL_ID,
    ToolDefinition,
    ToolExecutionResult,
    ToolRegistry,
)
from app.agent.tools.schema_validation import (
    ValidationIssue,
    format_validation_errors,
)

from .events import (
    AgentEndEvent,
    AgentEvent,
    AgentStartEvent,
    AutoRetryEndEvent,
    AutoRetryStartEvent,
    CompactionEvent,
    ErrorEvent,
    MessageEndEvent,
    MessageStartEvent,
    MessageUpdateEvent,
    RetryEvent,
    ToolExecutionEndEvent,
    ToolExecutionStartEvent,
    ToolExecutionUpdateEvent,
    ToolsAddedEvent,
    ToolsRemovedEvent,
    TurnEndEvent,
    TurnStartEvent,
)
from .pipeline import (
    ToolDeclarationTracker,
    collect_tool_declarations,
    convert_to_llm,
    has_custom_capabilities_for,
    resolve_provider_capabilities,
    resolve_provider_route,
    transform_context,
)
from app.skills.prompts import compose_system_prompt

logger = logging.getLogger(__name__)

# 当前协程正在执行的工具输出回调（ContextVar 隔离并发只读批次）。
_ACTIVE_OUTPUT_SINK: contextvars.ContextVar[Callable[[str, str], None] | None] = (
    contextvars.ContextVar("active_output_sink", default=None)
)
_CTX_STATE_MISSING = object()


def _effective_allowed_tools(
    registry: ToolRegistry,
    allowed_tools: Sequence[str] | None,
) -> tuple[str, ...] | None:
    """规范化生效工具白名单；当允许集合含未激活延迟工具时自动纳入 ``tool_search`` 防死锁。"""
    if not allowed_tools:
        return None
    items = list(dict.fromkeys(str(name).strip() for name in allowed_tools if str(name).strip()))
    if not items:
        return None
    if (
        registry.get("tool_search") is not None
        and registry.deferred_names(items)
        and "tool_search" not in items
    ):
        items.append("tool_search")
    return tuple(items)


@dataclass(frozen=True, slots=True)
class _ToolOutputChunk:
    """工具执行线程推送到循环层的单块实时输出。"""

    tool_call_id: str
    tool_name: str
    stream: str
    chunk: str
    sequence: int


class _ToolOutputRelay:
    """把工作线程的工具输出回调桥接为循环层可消费的增量事件。

    ``sink()`` 传给工具执行层（线程安全，不阻塞）；``drain()`` 由主循环在等待
    工具任务期间反复调用，按到达顺序取出已产生的块并转成 ``ToolExecutionUpdateEvent``。
    """

    def __init__(self) -> None:
        self._queue: asyncio.Queue[_ToolOutputChunk] = asyncio.Queue()
        self._signal = asyncio.Event()
        self._loop = asyncio.get_running_loop()
        self._sequence = 0
        self._sequence_lock = threading.Lock()
        self._closed = False

    def _enqueue(self, item: _ToolOutputChunk) -> None:
        """在循环线程内先入队再置信号，避免两个回调乱序导致 wait 空转。"""
        self._queue.put_nowait(item)
        self._signal.set()

    def sink(self, tool_call_id: str, tool_name: str) -> Callable[[str, str], None]:
        """生成绑定单个工具调用的输出回调（供 ExecutionRequest.on_output 使用）。"""

        def _on_output(stream: str, chunk: str) -> None:
            if self._closed or not chunk:
                return
            with self._sequence_lock:
                self._sequence += 1
                sequence = self._sequence
            item = _ToolOutputChunk(
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                stream=stream,
                chunk=chunk,
                sequence=sequence,
            )
            try:
                self._loop.call_soon_threadsafe(self._enqueue, item)
            except RuntimeError:
                # W2-P1-1：运行结束/取消后事件循环可能已关闭，工作线程的晚到输出
                # 不得再抛 RuntimeError 上抛，直接标记关闭并丢弃后续块。
                self._closed = True

        return _on_output

    def drain(self) -> list[ToolExecutionUpdateEvent]:
        """取出当前已到达的所有块，按 sequence 升序生成更新事件。"""
        chunks: list[_ToolOutputChunk] = []
        while True:
            try:
                chunks.append(self._queue.get_nowait())
            except asyncio.QueueEmpty:
                break
        if not chunks:
            return []
        self._signal.clear()
        chunks.sort(key=lambda item: item.sequence)
        return [
            ToolExecutionUpdateEvent(
                tool_call_id=item.tool_call_id,
                tool_name=item.tool_name,
                partial_output=item.chunk,
                sequence=item.sequence,
                stream=item.stream,
            )
            for item in chunks
        ]

    async def wait_for_chunk(self) -> None:
        """阻塞直到至少有一块输出到达，供主循环与工具任务竞速。"""
        if self._closed or not self._queue.empty():
            return
        self._signal.clear()
        await self._signal.wait()

    def close(self) -> None:
        self._closed = True


_DEFAULT_READ_CONCURRENCY = 6
# 自动重试预算按“连续失败链”计算：一次成功响应后清零，因此同一 turn 内
# 多个相互独立的瞬态失败各自享有最多 2 次重试，而非整个 turn 共享 2 次。
_MAX_AUTO_RETRIES = 2
_FORCE_ANSWER_REMINDER = (
    "工具调用轮次已达上限。请停止调用任何工具，直接基于已有结果给出最终完整答复。"
)


async def _abortable_sleep(delay_s: float, abort_event: asyncio.Event | None) -> bool:
    """可中断退避等待；返回 True 表示等待期间收到 abort。"""
    if delay_s <= 0:
        return bool(abort_event is not None and abort_event.is_set())
    if abort_event is None:
        await asyncio.sleep(delay_s)
        return False
    if abort_event.is_set():
        return True
    sleep_task = asyncio.create_task(asyncio.sleep(delay_s))
    abort_task = asyncio.create_task(abort_event.wait())
    try:
        done, _pending = await asyncio.wait(
            {sleep_task, abort_task}, return_when=asyncio.FIRST_COMPLETED
        )
    finally:
        for task in (sleep_task, abort_task):
            if not task.done():
                task.cancel()
        await asyncio.gather(sleep_task, abort_task, return_exceptions=True)
    return abort_task in done and abort_event.is_set()


def _desired_max_output_tokens(
    provider: ModelProvider,
    *,
    model: str = "",
    caps: Any | None = None,
) -> int:
    """估计本次请求的期望输出上限，与 provider 按本轮路由模型实际发送的 max_tokens 对齐。

    优先使用支持 ``model`` 参数的 provider 解析结果；否则基于本轮路由模型的能力画像
    （``capabilities_for(..., model=routed_model)``）与运行时配置计算，避免动态路由切到
    异构模型时沿用主模型的输出上限导致长度截断判定失准。
    """
    getter = getattr(provider, "max_output_tokens", None)
    if callable(getter):
        try:
            params = inspect.signature(getter).parameters
            accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        except (TypeError, ValueError):
            params = {}
            accepts_kwargs = False
        if model and ("model" in params or accepts_kwargs):
            try:
                value = int(getter("chat", model=model) or 0)
            except Exception:
                value = 0
            if value > 0:
                return value
        elif caps is None:
            try:
                value = int(getter("chat") or 0)
            except Exception:
                value = 0
            if value > 0:
                return value

    try:
        cfg = getattr(provider, "config", None) or current_ai_config()
        configured = int(getattr(cfg, "llm_max_tokens", 0) or 0)
        output_cap = int(getattr(cfg, "llm_max_output_tokens", 0) or 0)
    except Exception:
        configured = int(getattr(settings, "llm_max_tokens", 0) or 0)
        output_cap = 0

    resolved_caps = caps
    if resolved_caps is None:
        resolved_caps = resolve_provider_capabilities(provider, role="chat", model=model)
    capability = (
        int(getattr(resolved_caps, "max_output_tokens", 0) or 0) if resolved_caps is not None else 0
    )
    if capability <= 0 and callable(getter):
        try:
            fallback_val = int(getter("chat") or 0)
            if fallback_val > 0:
                return fallback_val
        except Exception:
            pass
    resolved = max(configured, capability)
    primary_model = str(getattr(cfg, "llm_model", "") or "").strip() if "cfg" in locals() else ""
    if output_cap > 0 and (not model or model == primary_model):
        resolved = min(resolved, output_cap)
    return max(0, resolved)


def _compaction_end_event(ctx: ExtensionContext, *, reason: str) -> CompactionEvent:
    """从扩展记录的 ``last_compaction`` 构造压缩结束事件并消费该状态。

    结束事件构造完成后必须清掉 ``last_compaction``，避免下一次未触发压缩的
    transform_context 读到残留状态、把上一次的压缩结果错报为本次结果（S1-R3）。
    """
    info = dict(ctx.state.pop("last_compaction", None) or {})
    return CompactionEvent(
        status="end",
        reason=reason,
        applied=bool(info.get("applied")),
        tokens_before=int(info.get("tokens_before") or 0),
        tokens_after=int(info.get("tokens_after") or 0),
        detail=str(info.get("reason") or ""),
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


def _validate_tool_arguments(
    tool_def: ToolDefinition,
    arguments: dict[str, Any],
) -> tuple[list[ValidationIssue], dict[str, Any]]:
    """执行工具 Schema 参数校验；校验器自身异常转为可读字段错误。"""
    try:
        validation = tool_def.validate_arguments(dict(arguments))
        return list(validation.issues), dict(validation.arguments)
    except Exception as exc:
        return (
            [
                ValidationIssue(
                    path="root",
                    message=f"参数校验器内部错误：{type(exc).__name__}: {exc}",
                )
            ],
            dict(arguments),
        )


def _tool_error_result(call: ToolCallBlock, failure: ToolExecutionResult) -> ToolResultBlock:
    """把 ``ToolExecutionResult`` 错误载荷转为配对的 tool_result。"""
    return ToolResultBlock(
        tool_call_id=call.id,
        tool_name=call.name,
        content=failure.content,
        is_error=True,
        details=dict(failure.details),
    )


def _validation_failure_result(
    call: ToolCallBlock,
    issues: list[ValidationIssue],
) -> ToolResultBlock:
    """构造带字段路径的 Schema 校验失败结果。"""
    return _tool_error_result(
        call,
        ToolExecutionResult.error_json(
            format_validation_errors(call.name, issues, call.arguments),
            details={"validation_errors": [issue.to_dict() for issue in issues]},
        ),
    )


async def _execute_single_tool(
    call: ToolCallBlock,
    *,
    registry: ToolRegistry,
    extensions: ExtensionRunner | None,
    ctx: ExtensionContext | None,
    allowed_tools: Sequence[str] | None = None,
    output_sink: Callable[[str, str], None] | None = None,
) -> tuple[ToolResultBlock, float]:
    started = time.perf_counter()
    active_call = call
    token = _ACTIVE_TOOL_CALL_ID.set(call.id)
    sink_token = _ACTIVE_OUTPUT_SINK.set(output_sink)

    try:
        result: ToolResultBlock
        tool_def = registry.get(call.name)
        allowed_set = set(allowed_tools) if allowed_tools else None
        if tool_def is None:
            result = ToolResultBlock(
                tool_call_id=call.id,
                tool_name=call.name,
                content=json.dumps(
                    {"ok": False, "error": f"unknown tool: {call.name}"},
                    ensure_ascii=False,
                ),
                is_error=True,
            )
        elif allowed_set is not None and call.name not in allowed_set:
            result = ToolResultBlock(
                tool_call_id=call.id,
                tool_name=call.name,
                content=json.dumps(
                    {"ok": False, "error": f"tool not allowed in current scope: {call.name}"},
                    ensure_ascii=False,
                ),
                is_error=True,
            )
        elif registry.is_deferred(call.name):
            result = ToolResultBlock(
                tool_call_id=call.id,
                tool_name=call.name,
                content=json.dumps(
                    {
                        "ok": False,
                        "error": f"deferred tool not activated: {call.name}; call tool_search first",
                    },
                    ensure_ascii=False,
                ),
                is_error=True,
            )
        elif call.arguments_error:
            # 最终 JSON 解析失败：绝不按空参数执行，把可读错误回传模型自纠。
            result = _tool_error_result(
                call,
                ToolExecutionResult.error_json(
                    f'Invalid arguments for tool "{call.name}": {call.arguments_error}',
                    details={"arguments_error": True},
                ),
            )
        else:
            # 静态参数校验前置于人工审批：参数必然失败的调用绝不先弹审批卡，
            # 也不创建写前 checkpoint，直接把可读错误回传模型自纠。
            issues, _coerced = _validate_tool_arguments(tool_def, call.arguments)
            if issues:
                result = _validation_failure_result(call, issues)
            else:
                active_call = call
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
                        # 扩展改写参数不视为修复 JSON 解析错误：显式保留 arguments_error，
                        # 原始参数损坏时仍拒绝执行（应由模型重新发起完整调用）。
                        active_call = ToolCallBlock(
                            id=call.id,
                            name=call.name,
                            arguments=dict(decision.modified_args),
                            raw_arguments=call.raw_arguments,
                            arguments_error=call.arguments_error,
                        )
                # 审批/扩展可能改写参数：对最终参数重新校验后再执行。
                issues, coerced_args = _validate_tool_arguments(tool_def, active_call.arguments)
                if issues:
                    result = _validation_failure_result(active_call, issues)
                else:
                    try:
                        exec_res = await tool_def.execute(coerced_args, ctx)
                        result = ToolResultBlock(
                            tool_call_id=active_call.id,
                            tool_name=active_call.name,
                            content=exec_res.content,
                            is_error=exec_res.is_error,
                            details=dict(exec_res.details),
                            images=tuple(getattr(exec_res, "images", ()) or ()),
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
        _ACTIVE_OUTPUT_SINK.reset(sink_token)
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


async def _execute_tool_batch(
    calls: Sequence[ToolCallBlock],
    *,
    is_ro_batch: bool,
    registry: ToolRegistry,
    extensions: ExtensionRunner | None,
    ctx: ExtensionContext | None,
    allowed_tools: Sequence[str] | None = None,
    relay: _ToolOutputRelay,
    read_sem: asyncio.Semaphore,
) -> list[tuple[ToolResultBlock, float]]:
    """执行一个工具批次；连续只读调用并发，其余串行。每个调用绑定独立输出 sink。"""

    async def _bounded_exec(item: ToolCallBlock) -> tuple[ToolResultBlock, float]:
        async with read_sem:
            return await _execute_single_tool(
                item,
                registry=registry,
                extensions=extensions,
                ctx=ctx,
                allowed_tools=allowed_tools,
                output_sink=relay.sink(item.id, item.name),
            )

    if is_ro_batch and len(calls) > 1:
        return list(await asyncio.gather(*(_bounded_exec(call) for call in calls)))
    results: list[tuple[ToolResultBlock, float]] = []
    for call in calls:
        results.append(await _bounded_exec(call))
    return results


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
    reason: str | None = None,
    session_id: str = "",
    round_index: int = 0,
):
    """兼容仅实现旧签名的测试提供方，按签名透传路由原因与轮次上下文。"""
    kwargs: dict[str, Any] = {
        "system_prompt": system_prompt,
        "tools": tools,
        "tool_choice": tool_choice,
        "abort_event": abort_event,
    }
    try:
        params = inspect.signature(provider.stream).parameters
        accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):
        params = {}
        accepts_kwargs = False
    # 审计 #28：仅向支持新契约（显式参数或 **kwargs）的 provider 透传路由上下文。
    for name, value in (
        ("reason", reason),
        ("session_id", session_id),
        ("round_index", round_index),
    ):
        if name in params or accepts_kwargs:
            kwargs[name] = value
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
    on_context_edit: Callable[[str, str | None], None] | None = None,
    session_id: str = "",
    thinking_level: str | None = None,
    target_provider: str = "",
    target_model: str = "",
    target_protocol: str = "openai",
    supports_vision: bool = True,
    steering_mode: QueueMode | str = "all",
    follow_up_mode: QueueMode | str = "all",
    prepare_next_turn: Callable[[TurnConfig], TurnConfig | None] | None = None,
    finish_turn_hook: Callable[[TurnDecision], TurnDecision | None] | None = None,
    on_turn_config: Callable[[TurnConfig], Any] | None = None,
) -> AsyncIterator[AgentEvent]:
    """执行完整双层代理循环，实时产出生生命周期事件。

    上下文溢出或可恢复的长度截断只允许触发一次恢复：先把失败尝试以
    ``context_edit`` 从模型投影中剔除（原文仍留在会话历史），再强制压缩并重试。
    """
    total_usage = Usage()
    turn_index = 0
    # 审计 #28：当前轮次默认按“用户新消息”路由；工具续跑/自动重试/压缩恢复会覆写。
    route_reason = "user"
    pending_trigger_messages: list[AgentMessage] = []
    read_sem = asyncio.Semaphore(_DEFAULT_READ_CONCURRENCY)

    def _current_allowed() -> tuple[str, ...] | None:
        return _effective_allowed_tools(registry, allowed_tools)

    eff_allowed = _current_allowed()
    tool_schemas = registry.schemas(eff_allowed)
    _last_tool_decls = collect_tool_declarations(registry, eff_allowed)
    tool_tracker = ToolDeclarationTracker()
    tool_tracker.update(_last_tool_decls, reason="loop_start")
    _last_routed_model = target_model
    active_system_prompt = (
        ctx.system_prompt if (ctx is not None and ctx.system_prompt) else system_prompt
    )
    _overflow_recovery_attempted = False
    auto_retry_attempt = 0
    pending_auto_retry: int | None = None
    last_auto_retry_outcome = "exhausted"
    _steer_mode = normalize_mode(steering_mode)
    _follow_mode = normalize_mode(follow_up_mode)
    # 轮间热切配置：由 prepare_next_turn / finish_turn 钩子驱动，默认锁定入参值。
    _turn_config = TurnConfig(
        provider=target_provider,
        model=target_model,
        thinking_level=thinking_level,
        context_window_tokens=None,
    )

    def _provider_capabilities(model: str = "") -> Any | None:
        """读取 Provider 指定模型或默认角色的能力画像；未实现定制画像或异常时返回 None。"""
        if not has_custom_capabilities_for(provider):
            return None
        try:
            return resolve_provider_capabilities(provider, role="chat", model=model)
        except Exception:
            logger.warning("provider capabilities_for failed during turn switch", exc_info=True)
            return None

    def _provider_context_window(model: str = "", caps: Any | None = None) -> int | None:
        """读取 Provider 当前/路由模型的上下文窗口；无法解析时返回 None。"""
        resolved_caps = (
            caps if caps is not None else (_provider_capabilities(model) if model else None)
        )
        cap_window = int(getattr(resolved_caps, "context_window", 0) or 0) if resolved_caps else 0
        if cap_window > 0:
            return cap_window
        cw_fn = getattr(provider, "context_window", None)
        if not callable(cw_fn):
            return None
        try:
            params = inspect.signature(cw_fn).parameters
            accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        except (TypeError, ValueError):
            params = {}
            accepts_kwargs = False
        if model and ("model" in params or accepts_kwargs):
            try:
                value = int(cw_fn("chat", model=model) or 0)
                if value > 0:
                    return value
            except Exception:
                pass
        for call in (lambda: cw_fn("chat"), lambda: cw_fn()):
            try:
                value = int(call() or 0)
            except TypeError:
                continue
            except Exception:
                return None
            if value > 0:
                return value
        return None

    def _sync_dynamic_tools() -> list[AgentEvent]:
        """每轮重算生效工具 Schema；工具集变化时刷新提示、重置缓存并产出 SSE 增量事件。"""
        nonlocal tool_schemas, active_system_prompt, _last_tool_decls
        eff_now = _current_allowed()
        tool_schemas = registry.schemas(eff_now)
        current_decls = collect_tool_declarations(registry, eff_now)
        dyn_reason = (
            str(ctx.state.pop("tools_changed_reason", "") or "")
            if (ctx is not None and isinstance(getattr(ctx, "state", None), dict))
            else ""
        ) or "dynamic_tool_change"
        delta = tool_tracker.update(current_decls, reason=dyn_reason)
        if not delta.changed:
            return []
        _last_tool_decls = current_decls
        base_for_prompt = active_system_prompt or (
            ctx.system_prompt if (ctx is not None and ctx.system_prompt) else system_prompt
        )
        updated_prompt = compose_system_prompt(base_for_prompt, registry, eff_now)
        active_system_prompt = updated_prompt
        if ctx is not None:
            ctx.system_prompt = updated_prompt
            ctx.state["_allowed_tools"] = list(eff_now) if eff_now is not None else None
        if session_id:
            try:
                from app.agent.cache import get_cache_manager

                cache_manager = get_cache_manager(session_id, create=False)
                if cache_manager is not None:
                    cache_manager.note_context_reset()
            except Exception:
                logger.debug("note_context_reset on dynamic tool change failed", exc_info=True)
        delta_events: list[AgentEvent] = []
        if delta.removed:
            delta_events.append(
                ToolsRemovedEvent(
                    tools=tuple(item.event_payload() for item in delta.removed),
                    reason=delta.reason,
                    version=tool_tracker.version,
                )
            )
        if delta.added:
            delta_events.append(
                ToolsAddedEvent(
                    tools=tuple(item.event_payload() for item in delta.added),
                    reason=delta.reason,
                    version=tool_tracker.version,
                )
            )
        return delta_events

    def _prepare_round_model_context(
        reason: str,
        round_idx_val: int,
    ) -> tuple[str, str, str, bool, int]:
        """在 convert_to_llm 前预解析本轮路由模型，刷新模型身份、视觉能力、窗口与输出上限。"""
        nonlocal _last_routed_model
        routed_model, route_meta = resolve_provider_route(
            provider,
            role="chat",
            reason=reason,
            session_id=session_id,
            round_index=round_idx_val,
            fallback_model=target_model,
        )
        round_model = routed_model or target_model
        caps = _provider_capabilities(model=round_model)
        round_provider = (
            str(
                route_meta.get("provider")
                or route_meta.get("target_provider")
                or getattr(caps, "provider", "")
                or target_provider
            ).strip()
            or target_provider
        )
        round_protocol = (
            str(
                route_meta.get("protocol")
                or route_meta.get("target_protocol")
                or getattr(caps, "protocol", "")
                or target_protocol
            ).strip()
            or "openai"
        )
        round_supports_vision = (
            bool(getattr(caps, "supports_vision", supports_vision))
            if caps is not None
            else supports_vision
        )
        if ctx is not None:
            if caps is not None or "supports_vision" not in ctx.state:
                ctx.state["supports_vision"] = round_supports_vision
            if round_model:
                ctx.state["routed_model"] = round_model

        route_changed = bool(round_model and round_model != _last_routed_model)
        if route_changed:
            _last_routed_model = round_model

        # 仅在路由模型发生实际切换、或上下文窗口尚未初始化时刷新 ctx.context_window_tokens，
        # 避免未实现动态路由的简单测试替身（继承 ModelProvider 默认 128k）覆盖调用方显式窗口。
        if ctx is not None and (route_changed or not int(ctx.context_window_tokens or 0)):
            if _turn_config.context_window_tokens is not None and round_model == target_model:
                round_window = _turn_config.context_window_tokens
            else:
                round_window = _provider_context_window(model=round_model, caps=caps)
            if round_window is not None and int(round_window) > 0:
                ctx.context_window_tokens = max(1000, int(round_window))

        round_max_output = _desired_max_output_tokens(provider, model=round_model, caps=caps)
        return (
            round_model,
            round_provider,
            round_protocol,
            round_supports_vision,
            round_max_output,
        )

    def _refresh_turn_runtime() -> None:
        """轮间热切后同步刷新当前轮循环局部变量与扩展上下文（W2-P1-3）。

        ``convert_to_llm`` 的跨模型签名剥离、``_call_provider_stream`` 的思考档位、
        工具读图的视觉能力以及溢出判定依赖的上下文窗口都读取这些局部变量；
        若只更新 ``on_turn_config`` 而不回写，热切在这些消费点会全部失效。
        """
        nonlocal target_provider, target_model, thinking_level, supports_vision
        if _turn_config.provider:
            target_provider = _turn_config.provider
        if _turn_config.model:
            target_model = _turn_config.model
        if _turn_config.thinking_level is not None:
            thinking_level = _turn_config.thinking_level

        caps = _provider_capabilities()
        if caps is not None:
            supports_vision = bool(getattr(caps, "supports_vision", supports_vision))
        if ctx is not None:
            # read_file 等工具执行期读取该标记决定是否返回图片块。
            ctx.state["supports_vision"] = supports_vision

        window = _turn_config.context_window_tokens
        if window is None:
            window = _provider_context_window()
        if window is not None and int(window) > 0 and ctx is not None:
            ctx.context_window_tokens = max(1000, int(window))

    def _drain_steer() -> list[AgentMessage]:
        return drain_queue(steering_queue, _steer_mode)

    def _drain_follow() -> list[AgentMessage]:
        return drain_queue(follow_up_queue, _follow_mode)

    def _record_msg(msg: AgentMessage) -> None:
        messages.append(msg)
        if on_append_message is not None:
            on_append_message(msg)

    def _append_context_edit(target_message_id: str, replacement: str | None = None) -> None:
        """追加 append-only 上下文编辑；无回调时退回内存会话树。"""
        if on_context_edit is not None:
            on_context_edit(target_message_id, replacement)
        elif ctx is not None and ctx.session is not None:
            ctx.session.append_context_edit(
                target_message_id=target_message_id, replacement=replacement
            )

    def _omit_failed_attempt(failed: AgentMessage) -> None:
        """从模型投影中省略失败 assistant，并同步省略其配对的 tool_result。"""
        failed.model_visible = False
        _append_context_edit(failed.id)
        call_ids = {call.id for call in failed.tool_calls() if call.id}
        if not call_ids:
            return
        for message in messages:
            if message is failed or message.role != "tool_result":
                continue
            if any(result.tool_call_id in call_ids for result in message.tool_results()):
                message.model_visible = False
                _append_context_edit(message.id)

    async def _force_compaction() -> dict[str, Any]:
        """通过 context 扩展链执行强制压缩，仅真实压缩时才写回主消息列表。

        cooldown / ``masked_only`` / ``no_cut_point`` 等路径返回的只是本次请求
        用的 mask 副本（``applied=False``），绝不能覆写主 ``messages``，否则
        折叠文本会被永久折叠进会话并污染后续轮次。只有扩展明确报告
        ``applied=True`` 且本轮置位 ``compacted_this_round`` 时才写回，并同时
        清掉该标记，避免下一轮误把 mask 副本当成已压缩结果写回。
        """
        if ctx is None or extensions is None:
            return {"applied": False, "reason": "no_extension"}
        ctx.state.pop("last_compaction", None)
        ctx.state["force_compaction"] = True
        try:
            compacted = await transform_context(messages, extensions, ctx)
        finally:
            ctx.state.pop("force_compaction", None)
        info = dict(ctx.state.pop("last_compaction", {}) or {})
        compacted_this_round = bool(ctx.state.pop("compacted_this_round", False))
        if bool(info.get("applied")) and compacted_this_round:
            messages[:] = compacted
        return info

    def _resolve_pending_auto_retry(status: str, error: str = "") -> list[AgentEvent]:
        """结束当前挂起的自动重试生命周期，返回待发送事件。"""
        nonlocal pending_auto_retry, auto_retry_attempt
        if pending_auto_retry is None:
            return []
        event = AutoRetryEndEvent(attempt=pending_auto_retry, status=status, error=error)
        pending_auto_retry = None
        if status == "succeeded":
            auto_retry_attempt = 0
        return [event]

    async def _schedule_auto_retry(
        reason: str, retry_after_s: float = 0.0
    ) -> AsyncIterator[AgentEvent]:
        """计划一次可中断自动重试，按生命周期顺序即时产出事件。

        事件顺序契约（退避期间前端不再盲区）：
        1. 若上一次重试仍挂起，先产出 ``AutoRetryEndEvent(status="failed")`` 结算它；
        2. 预算未耗尽时立即产出 ``AutoRetryStartEvent`` 并登记 ``pending_auto_retry``，
           **随后**才进入可中断退避睡眠，保证 SSE 在等待前就推送重试提示与倒计时；
        3. 睡眠期间被中断时即时产出 ``AutoRetryEndEvent(status="aborted")``。

        结果写入外层 ``last_auto_retry_outcome``：``retrying``（退避完成，等待
        下一轮请求）、``aborted``（等待期间用户停止）、``exhausted``（预算耗尽）。
        """
        nonlocal auto_retry_attempt, pending_auto_retry, last_auto_retry_outcome
        last_auto_retry_outcome = "exhausted"
        if pending_auto_retry is not None:
            # 上一次重试也失败了：先结算它的生命周期，再决定是否继续。
            yield AutoRetryEndEvent(attempt=pending_auto_retry, status="failed", error=reason)
            pending_auto_retry = None
        if auto_retry_attempt >= _MAX_AUTO_RETRIES:
            return
        auto_retry_attempt += 1
        delay_s = retry_delay_seconds(auto_retry_attempt, retry_after_s)
        pending_auto_retry = auto_retry_attempt
        yield AutoRetryStartEvent(
            attempt=auto_retry_attempt,
            max_attempts=_MAX_AUTO_RETRIES,
            delay_s=delay_s,
            reason=reason,
        )
        if await _abortable_sleep(delay_s, abort_event):
            pending_auto_retry = None
            yield AutoRetryEndEvent(attempt=auto_retry_attempt, status="aborted")
            last_auto_retry_outcome = "aborted"
            return
        last_auto_retry_outcome = "retrying"

    async def _fail_truncated_calls(
        calls: Sequence[ToolCallBlock],
    ) -> AsyncIterator[AgentEvent]:
        """对 length 截断的工具调用逐个回传 is_error，绝不执行任何工具。"""
        for call in calls:
            yield ToolExecutionStartEvent(tool_call=call)
            failure = ToolExecutionResult.error_json(
                f"输出被截断，未执行：工具 {call.name} 因 length 截断未执行，"
                "参数可能不完整，请重新发起完整调用。",
                details={"truncated": True},
            )
            result_msg = AgentMessage.tool_result(
                tool_call_id=call.id,
                tool_name=call.name,
                content=failure.content,
                is_error=True,
                details=dict(failure.details),
            )
            _record_msg(result_msg)
            turn_messages.append(result_msg)
            yield ToolExecutionEndEvent(
                tool_call=call,
                result=result_msg.tool_results()[0],
                duration_s=0.0,
            )

    desired_max_output = _desired_max_output_tokens(provider)

    saved_ctx_state: dict[str, Any] = {}
    if ctx is not None:
        nested_loop = "_tool_registry" in ctx.state
        _state_keys = (
            (
                "_tool_registry",
                "_codemode_registry",
                "_codemode_invoker",
                "_allowed_tools",
                "routed_model",
                "supports_vision",
            )
            if nested_loop
            else (
                "_tool_registry",
                "_codemode_registry",
                "_codemode_invoker",
                "_allowed_tools",
            )
        )
        for _state_key in _state_keys:
            saved_ctx_state[_state_key] = ctx.state.get(_state_key, _CTX_STATE_MISSING)
        if not ctx.system_prompt:
            ctx.system_prompt = system_prompt
        if ctx.queue_steer is None and steering_queue is not None:
            ctx.queue_steer = steering_queue.append
        if ctx.queue_follow_up is None and follow_up_queue is not None:
            ctx.queue_follow_up = follow_up_queue.append
        ctx.state["_tool_registry"] = registry
        ctx.state["_codemode_registry"] = registry
        ctx.state["_allowed_tools"] = list(eff_allowed) if eff_allowed is not None else None

        async def _codemode_invoker(tool_name: str, tool_args: dict[str, Any]) -> ToolResultBlock:
            if tool_name == "run_codemode":
                return ToolResultBlock(
                    tool_call_id=f"cm_{uuid.uuid4().hex[:8]}",
                    tool_name=tool_name,
                    content=json.dumps(
                        {"ok": False, "error": "nested run_codemode is forbidden"},
                        ensure_ascii=False,
                    ),
                    is_error=True,
                )
            eff_scope = _current_allowed()
            nested_call = ToolCallBlock(
                id=f"cm_{uuid.uuid4().hex[:8]}",
                name=tool_name,
                arguments=dict(tool_args or {}),
            )
            nested_res, _dur = await _execute_single_tool(
                nested_call,
                registry=registry,
                extensions=extensions,
                ctx=ctx,
                allowed_tools=eff_scope,
                output_sink=None,
            )
            return nested_res

        ctx.state["_codemode_invoker"] = _codemode_invoker

    yield AgentStartEvent(session_id=session_id)

    try:
        while True:
            if abort_event is not None and abort_event.is_set():
                for event in _resolve_pending_auto_retry("aborted"):
                    yield event
                yield AgentEndEvent(total_usage=total_usage, aborted=True)
                return

            turn_index += 1
            turn_usage = Usage()
            turn_messages: list[AgentMessage] = []
            # 新 Turn 由用户消息（或 follow-up）触发，恢复主模型路由。
            route_reason = "user"
            # 溢出 / length 恢复预算按 Turn 重置：follow_up 新 Turn 不应继承上一轮已用尽的恢复机会。
            _overflow_recovery_attempted = False
            # prepareNextTurn：每个 Turn 开始前解析热切配置（模型 / 思考级别 / 上下文）。
            hot_switched = False
            if turn_index > 1 and prepare_next_turn is not None:
                try:
                    updated = prepare_next_turn(_turn_config)
                    if updated is not None:
                        hot_switched = updated != _turn_config
                        _turn_config = updated
                except Exception:
                    logger.warning("prepare_next_turn hook failed", exc_info=True)
            if on_turn_config is not None:
                try:
                    on_turn_config(_turn_config)
                except Exception:
                    logger.warning("on_turn_config hook failed", exc_info=True)
            if hot_switched:
                # W2-P1-3：配置应用完成后立即回写本轮实际消费的局部变量与上下文。
                _refresh_turn_runtime()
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
            for tool_ev in _sync_dynamic_tools():
                yield tool_ev
            rounds_limit = max(1, int(max_rounds))

            for round_idx in range(1, rounds_limit + 1):
                if abort_event is not None and abort_event.is_set():
                    for event in _resolve_pending_auto_retry("aborted"):
                        yield event
                    if extensions is not None and ctx is not None:
                        await extensions.emit_turn_end(turn_messages, ctx)
                    yield TurnEndEvent(
                        turn_index=turn_index, usage=turn_usage, messages=turn_messages
                    )
                    yield AgentEndEvent(total_usage=total_usage, aborted=True)
                    return

                # 每轮开始前先吸纳暂存的 steering 插话
                steered = _drain_steer()
                for steer_msg in steered:
                    _record_msg(steer_msg)
                    turn_messages.append(steer_msg)
                if steered:
                    route_reason = "user"

                # 每轮重算动态工具 Schema 与提示，并在转换消息前预解析本轮动态路由模型。
                for tool_ev in _sync_dynamic_tools():
                    yield tool_ev
                (
                    round_model,
                    round_provider,
                    round_protocol,
                    round_supports_vision,
                    desired_max_output,
                ) = _prepare_round_model_context(route_reason, turn_index)

                ctx_messages = await transform_context(messages, extensions, ctx)
                # 75% 压缩触发后必须把压缩后的序列写回主消息列表，防止后续每轮循环反复重触发。
                if ctx is not None and ctx.state.pop("compacted_this_round", False):
                    messages[:] = ctx_messages
                    # 常规水位压缩同样推送生命周期事件，前端才能展示压缩提示条。
                    yield CompactionEvent(status="start", reason="high_watermark")
                    yield _compaction_end_event(ctx, reason="high_watermark")
                llm_messages = convert_to_llm(
                    ctx_messages,
                    target_provider=round_provider,
                    target_model=round_model,
                    target_protocol=round_protocol,
                    supports_vision=round_supports_vision,
                )

                placeholder = AgentMessage.assistant()
                yield MessageStartEvent(message=placeholder)

                stream_end: StreamEnd | None = None
                stream_err: StreamError | None = None
                llm_started_at_ms = int(time.time() * 1000)
                llm_first_token_at_ms: int | None = None

                async for ev in _call_provider_stream(
                    provider,
                    llm_messages,
                    system_prompt=active_system_prompt,
                    tools=tool_schemas or None,
                    tool_choice="auto" if tool_schemas else None,
                    abort_event=abort_event,
                    thinking_level=thinking_level,
                    reason=route_reason,
                    session_id=session_id,
                    round_index=turn_index,
                ):
                    if isinstance(ev, (ThinkingDelta, TextDelta)):
                        if llm_first_token_at_ms is None:
                            llm_first_token_at_ms = int(time.time() * 1000)
                        yield MessageUpdateEvent(stream_event=ev)
                    elif isinstance(ev, StreamEnd):
                        stream_end = ev
                    elif isinstance(ev, StreamError):
                        stream_err = ev

                if stream_err is not None:
                    # 用户中断优先于任何恢复/重试逻辑：先收口挂起的自动重试生命周期。
                    if abort_event is not None and abort_event.is_set():
                        for event in _resolve_pending_auto_retry("aborted"):
                            yield event
                        if extensions is not None and ctx is not None:
                            await extensions.emit_turn_end(turn_messages, ctx)
                        yield TurnEndEvent(
                            turn_index=turn_index, usage=turn_usage, messages=turn_messages
                        )
                        yield AgentEndEvent(total_usage=total_usage, aborted=True)
                        return
                    overflow_error = is_context_overflow_error(
                        stream_err.error, stream_err.status_code
                    )
                    if overflow_error and not _overflow_recovery_attempted:
                        if round_idx >= rounds_limit:
                            # 没有剩余轮次可重试：明确报错，避免只发压缩事件却不再请求模型。
                            # 同 P2-4 已知限制（max_rounds=1 的恢复重试延后），详见下方
                            # “可恢复 length 截断或静默超窗”分支的延后说明。
                            for event in _resolve_pending_auto_retry("failed", stream_err.error):
                                yield event
                            yield ErrorEvent(
                                error=(
                                    "上下文溢出需要压缩后重试，但已达到最大工具轮次"
                                    f"（max_rounds={rounds_limit}），无法继续。"
                                ),
                                details={
                                    "status_code": stream_err.status_code,
                                    "overflow_recovery": True,
                                    "max_rounds": rounds_limit,
                                },
                            )
                            if extensions is not None and ctx is not None:
                                await extensions.emit_turn_end(turn_messages, ctx)
                            yield TurnEndEvent(
                                turn_index=turn_index,
                                usage=turn_usage,
                                messages=turn_messages,
                            )
                            yield AgentEndEvent(total_usage=total_usage, aborted=False)
                            return
                        # 溢出错误发生在响应开始前：记录失败尝试（append-only 原文保留），
                        # 从模型投影中剔除，再强制压缩并重试一次。
                        _overflow_recovery_attempted = True
                        failed = AgentMessage.assistant(
                            metadata={
                                "provider": round_provider,
                                "model": round_model,
                                "stop_reason": "error",
                                "error": stream_err.error,
                            }
                        )
                        _record_msg(failed)
                        turn_messages.append(failed)
                        _omit_failed_attempt(failed)
                        yield CompactionEvent(status="start", reason="overflow")
                        info = await _force_compaction()
                        yield CompactionEvent(
                            status="end",
                            reason="overflow",
                            applied=bool(info.get("applied")),
                            tokens_before=int(info.get("tokens_before") or 0),
                            tokens_after=int(info.get("tokens_after") or 0),
                            detail=str(info.get("reason") or ""),
                        )
                        yield RetryEvent(reason="overflow", attempt=1)
                        route_reason = "compaction"
                        continue
                    # 溢出恢复优先；其余限流/断流错误走会话级自动重试，
                    # 避免与压缩恢复重复触发。
                    retryable_error = (
                        not overflow_error
                        and stream_err.retryable
                        and is_retryable_provider_error(stream_err.error, stream_err.status_code)
                    )
                    if retryable_error:
                        if round_idx >= rounds_limit:
                            # 最后一轮无法真正发起下一次请求：明确报错而不是空转。
                            for event in _resolve_pending_auto_retry("failed", stream_err.error):
                                yield event
                            yield ErrorEvent(
                                error=(
                                    f"{stream_err.error}（已达到最大工具轮次 "
                                    f"max_rounds={rounds_limit}，无法自动重试）"
                                ),
                                details={
                                    "status_code": stream_err.status_code,
                                    "max_rounds": rounds_limit,
                                },
                            )
                            if extensions is not None and ctx is not None:
                                await extensions.emit_turn_end(turn_messages, ctx)
                            yield TurnEndEvent(
                                turn_index=turn_index,
                                usage=turn_usage,
                                messages=turn_messages,
                            )
                            yield AgentEndEvent(total_usage=total_usage, aborted=False)
                            return
                        async for retry_event in _schedule_auto_retry(
                            stream_err.error, stream_err.retry_after_s
                        ):
                            yield retry_event
                        if last_auto_retry_outcome == "aborted":
                            if extensions is not None and ctx is not None:
                                await extensions.emit_turn_end(turn_messages, ctx)
                            yield TurnEndEvent(
                                turn_index=turn_index,
                                usage=turn_usage,
                                messages=turn_messages,
                            )
                            yield AgentEndEvent(total_usage=total_usage, aborted=True)
                            return
                        if last_auto_retry_outcome == "retrying":
                            route_reason = "retry"
                            continue
                    terminal_status = "aborted" if stream_err.error == "aborted" else "failed"
                    for event in _resolve_pending_auto_retry(terminal_status, stream_err.error):
                        yield event
                    yield ErrorEvent(
                        error=stream_err.error,
                        details={
                            "status_code": stream_err.status_code,
                            "overflow_recovery": overflow_error,
                            "retryable": retryable_error,
                        },
                    )
                    if extensions is not None and ctx is not None:
                        await extensions.emit_turn_end(turn_messages, ctx)
                    yield TurnEndEvent(
                        turn_index=turn_index, usage=turn_usage, messages=turn_messages
                    )
                    yield AgentEndEvent(total_usage=total_usage, aborted=False)
                    return

                if stream_end is None:
                    stream_drop_reason = "model stream ended without completion event"
                    # 用户中断优先于断流自动重试：避免中断瞬间再发一轮无意义重试。
                    if abort_event is not None and abort_event.is_set():
                        for event in _resolve_pending_auto_retry("aborted"):
                            yield event
                        if extensions is not None and ctx is not None:
                            await extensions.emit_turn_end(turn_messages, ctx)
                        yield TurnEndEvent(
                            turn_index=turn_index, usage=turn_usage, messages=turn_messages
                        )
                        yield AgentEndEvent(total_usage=total_usage, aborted=True)
                        return
                    if round_idx >= rounds_limit:
                        for event in _resolve_pending_auto_retry("failed", stream_drop_reason):
                            yield event
                        yield ErrorEvent(
                            error=(
                                f"{stream_drop_reason}（已达到最大工具轮次 "
                                f"max_rounds={rounds_limit}，无法自动重试）"
                            ),
                            details={"max_rounds": rounds_limit},
                        )
                        if extensions is not None and ctx is not None:
                            await extensions.emit_turn_end(turn_messages, ctx)
                        yield TurnEndEvent(
                            turn_index=turn_index,
                            usage=turn_usage,
                            messages=turn_messages,
                        )
                        yield AgentEndEvent(total_usage=total_usage, aborted=False)
                        return
                    async for retry_event in _schedule_auto_retry(stream_drop_reason):
                        yield retry_event
                    if last_auto_retry_outcome == "aborted":
                        if extensions is not None and ctx is not None:
                            await extensions.emit_turn_end(turn_messages, ctx)
                        yield TurnEndEvent(
                            turn_index=turn_index,
                            usage=turn_usage,
                            messages=turn_messages,
                        )
                        yield AgentEndEvent(total_usage=total_usage, aborted=True)
                        return
                    if last_auto_retry_outcome == "retrying":
                        route_reason = "retry"
                        continue
                    for event in _resolve_pending_auto_retry("failed", stream_drop_reason):
                        yield event
                    yield ErrorEvent(error=stream_drop_reason)
                    if extensions is not None and ctx is not None:
                        await extensions.emit_turn_end(turn_messages, ctx)
                    yield TurnEndEvent(
                        turn_index=turn_index, usage=turn_usage, messages=turn_messages
                    )
                    yield AgentEndEvent(total_usage=total_usage, aborted=False)
                    return

                assistant_msg = stream_end.message
                completed_at_ms = int(time.time() * 1000)
                asst_meta = dict(assistant_msg.metadata or {})
                asst_meta.setdefault("provider", round_provider)
                asst_meta.setdefault("model", round_model)
                asst_meta.setdefault("started_at_ms", llm_started_at_ms)
                asst_meta.setdefault("completed_at_ms", completed_at_ms)
                asst_meta.setdefault("duration_ms", max(0, completed_at_ms - llm_started_at_ms))
                if llm_first_token_at_ms is not None:
                    asst_meta.setdefault("first_token_at_ms", llm_first_token_at_ms)
                    asst_meta.setdefault(
                        "ttft_ms", max(0, llm_first_token_at_ms - llm_started_at_ms)
                    )
                    asst_meta.setdefault(
                        "decoding_ms", max(0, completed_at_ms - llm_first_token_at_ms)
                    )
                if any(
                    (
                        stream_end.usage.input_tokens,
                        stream_end.usage.output_tokens,
                        stream_end.usage.cache_read_tokens,
                        stream_end.usage.cache_write_tokens,
                    )
                ):
                    asst_meta.setdefault(
                        "usage",
                        {
                            "input_tokens": stream_end.usage.input_tokens,
                            "output_tokens": stream_end.usage.output_tokens,
                            "cache_read_tokens": stream_end.usage.cache_read_tokens,
                            "cache_write_tokens": stream_end.usage.cache_write_tokens,
                        },
                    )
                assistant_msg.metadata = asst_meta
                turn_usage = turn_usage + stream_end.usage
                total_usage = total_usage + stream_end.usage

                if stream_end.stop_reason == "error":
                    provider_error_reason = "provider finish_reason: error"
                    # 用户中断优先于 provider error 自动重试。
                    if abort_event is not None and abort_event.is_set():
                        for event in _resolve_pending_auto_retry("aborted"):
                            yield event
                        if extensions is not None and ctx is not None:
                            await extensions.emit_turn_end(turn_messages, ctx)
                        yield TurnEndEvent(
                            turn_index=turn_index, usage=turn_usage, messages=turn_messages
                        )
                        yield AgentEndEvent(total_usage=total_usage, aborted=True)
                        return
                    if round_idx >= rounds_limit:
                        for event in _resolve_pending_auto_retry("failed", provider_error_reason):
                            yield event
                        yield ErrorEvent(
                            error=(
                                f"{provider_error_reason}（已达到最大工具轮次 "
                                f"max_rounds={rounds_limit}，无法自动重试）"
                            ),
                            details={
                                "stop_reason": "error",
                                "max_rounds": rounds_limit,
                            },
                        )
                        if extensions is not None and ctx is not None:
                            await extensions.emit_turn_end(turn_messages, ctx)
                        yield TurnEndEvent(
                            turn_index=turn_index,
                            usage=turn_usage,
                            messages=turn_messages,
                        )
                        yield AgentEndEvent(total_usage=total_usage, aborted=False)
                        return
                    async for retry_event in _schedule_auto_retry(provider_error_reason):
                        yield retry_event
                    if last_auto_retry_outcome == "aborted":
                        if extensions is not None and ctx is not None:
                            await extensions.emit_turn_end(turn_messages, ctx)
                        yield TurnEndEvent(
                            turn_index=turn_index,
                            usage=turn_usage,
                            messages=turn_messages,
                        )
                        yield AgentEndEvent(total_usage=total_usage, aborted=True)
                        return
                    if last_auto_retry_outcome == "retrying":
                        route_reason = "retry"
                        continue
                    for event in _resolve_pending_auto_retry("failed", provider_error_reason):
                        yield event
                    yield ErrorEvent(
                        error=provider_error_reason,
                        details={"stop_reason": "error"},
                    )
                    if extensions is not None and ctx is not None:
                        await extensions.emit_turn_end(turn_messages, ctx)
                    yield TurnEndEvent(
                        turn_index=turn_index, usage=turn_usage, messages=turn_messages
                    )
                    yield AgentEndEvent(total_usage=total_usage, aborted=False)
                    return

                # 请求返回：成功则结算自动重试并重置预算，被用户中止则标记 aborted。
                if stream_end.stop_reason == "aborted":
                    for event in _resolve_pending_auto_retry("aborted"):
                        yield event
                else:
                    for event in _resolve_pending_auto_retry("succeeded"):
                        yield event

                # 可恢复 length 截断或“静默超窗”：本次响应不可继续使用，
                # 统一按失败尝试处理（省略 + 强制压缩 + 单次重试）。
                recovery_reason = ""
                if is_recoverable_length(
                    stream_end.stop_reason,
                    stream_end.usage.output_tokens,
                    desired_max_output,
                ):
                    recovery_reason = "length"
                elif (
                    stream_end.stop_reason != "aborted"
                    and not (abort_event is not None and abort_event.is_set())
                    and ctx is not None
                    and is_silent_context_overflow(
                        stream_end.usage,
                        int(ctx.context_window_tokens or 0),
                        round_protocol,
                    )
                ):
                    # S1-R5：中断态必须先排除，否则中断瞬间伴随超窗 usage 会
                    # 误触发 _force_compaction + CompactionEvent + RetryEvent。
                    recovery_reason = "overflow"
                if recovery_reason:
                    _record_msg(assistant_msg)
                    turn_messages.append(assistant_msg)
                    # 先判定本次尝试的归属：将被 _omit_failed_attempt 丢弃的失败
                    # 尝试绝不发 MessageEndEvent，否则桥接层会把它的 think-N /
                    # note-N 以 done 状态结算并随重试后的回答一起落库。
                    if _overflow_recovery_attempted:
                        truncated_calls = assistant_msg.tool_calls()
                        if recovery_reason == "length" and truncated_calls:
                            # 该尝试被保留（残缺调用逐个回传 is_error），正常结算。
                            yield MessageEndEvent(
                                message=assistant_msg,
                                usage=stream_end.usage,
                                stop_reason=stream_end.stop_reason,
                            )
                            # 恢复次数已用尽：绝不执行残缺调用，改为逐个回传
                            # is_error 结果并继续循环，让模型重新发起完整调用。
                            async for event in _fail_truncated_calls(truncated_calls):
                                yield event
                            if round_idx >= rounds_limit:
                                yield ErrorEvent(
                                    error=(
                                        "工具调用因 length 截断未执行，但已达到最大工具轮次"
                                        f"（max_rounds={rounds_limit}），无法继续自纠。"
                                    ),
                                    details={
                                        "stop_reason": stream_end.stop_reason,
                                        "max_rounds": rounds_limit,
                                    },
                                )
                                if extensions is not None and ctx is not None:
                                    await extensions.emit_turn_end(turn_messages, ctx)
                                yield TurnEndEvent(
                                    turn_index=turn_index,
                                    usage=turn_usage,
                                    messages=turn_messages,
                                )
                                yield AgentEndEvent(total_usage=total_usage, aborted=False)
                                return
                            route_reason = "tool_continuation"
                            continue
                        # 非 length（静默超窗）二次失败：省略失败尝试并报错结束。
                        _omit_failed_attempt(assistant_msg)
                        message_text = (
                            "模型输出在压缩重试后仍被截断，已停止以避免执行不完整的工具调用。"
                            if recovery_reason == "length"
                            else "上下文溢出在压缩重试后仍然存在，请减少上下文或切换更大窗口的模型。"
                        )
                        yield ErrorEvent(
                            error=message_text,
                            details={
                                "stop_reason": stream_end.stop_reason,
                                "recovery_reason": recovery_reason,
                            },
                        )
                        if extensions is not None and ctx is not None:
                            await extensions.emit_turn_end(turn_messages, ctx)
                        yield TurnEndEvent(
                            turn_index=turn_index, usage=turn_usage, messages=turn_messages
                        )
                        yield AgentEndEvent(total_usage=total_usage, aborted=False)
                        return
                    if round_idx >= rounds_limit:
                        # 最后一轮无法真正发起重试：明确报错，避免空转的压缩/重试事件。
                        #
                        # 已知限制（P2-4，经 tech-lead 同意延后）：max_rounds=1 等最后
                        # 一轮触发可恢复 length / 静默超窗时，现有语义是直接报错收口、
                        # 不再压缩重试（由 test_overflow_recovery_on_last_round_reports_error
                        # 与 test_length_recovery_on_last_round_fails_calls_explicitly 固化）。
                        # 当前“最后一轮明确报错”是安全兜底：绝不执行残缺工具调用、也不
                        # 只发压缩事件却不再请求模型。恢复重试的重构（让恢复不占用普通
                        # 轮次）需改写整个轮次循环及相关提前退出路径，风险高于收益，
                        # 故保留现状并在此记录。
                        retry_calls = assistant_msg.tool_calls()
                        if recovery_reason == "length" and retry_calls:
                            # 该尝试被保留（残缺调用逐个回传 is_error），正常结算。
                            yield MessageEndEvent(
                                message=assistant_msg,
                                usage=stream_end.usage,
                                stop_reason=stream_end.stop_reason,
                            )
                            async for event in _fail_truncated_calls(retry_calls):
                                yield event
                        else:
                            _omit_failed_attempt(assistant_msg)
                        yield ErrorEvent(
                            error=(
                                "上下文恢复需要重试，但已达到最大工具轮次"
                                f"（max_rounds={rounds_limit}），无法继续。"
                            ),
                            details={
                                "stop_reason": stream_end.stop_reason,
                                "recovery_reason": recovery_reason,
                                "max_rounds": rounds_limit,
                            },
                        )
                        if extensions is not None and ctx is not None:
                            await extensions.emit_turn_end(turn_messages, ctx)
                        yield TurnEndEvent(
                            turn_index=turn_index,
                            usage=turn_usage,
                            messages=turn_messages,
                        )
                        yield AgentEndEvent(total_usage=total_usage, aborted=False)
                        return
                    _overflow_recovery_attempted = True
                    _omit_failed_attempt(assistant_msg)
                    yield CompactionEvent(status="start", reason=recovery_reason)
                    info = await _force_compaction()
                    yield CompactionEvent(
                        status="end",
                        reason=recovery_reason,
                        applied=bool(info.get("applied")),
                        tokens_before=int(info.get("tokens_before") or 0),
                        tokens_after=int(info.get("tokens_after") or 0),
                        detail=str(info.get("reason") or ""),
                    )
                    yield RetryEvent(reason=recovery_reason, attempt=1)
                    route_reason = "compaction"
                    continue

                _record_msg(assistant_msg)
                turn_messages.append(assistant_msg)
                yield MessageEndEvent(
                    message=assistant_msg,
                    usage=stream_end.usage,
                    stop_reason=stream_end.stop_reason,
                )

                calls = assistant_msg.tool_calls()

                if stream_end.stop_reason == "aborted" or (
                    abort_event is not None and abort_event.is_set()
                ):
                    if extensions is not None and ctx is not None:
                        await extensions.emit_turn_end(turn_messages, ctx)
                    yield TurnEndEvent(
                        turn_index=turn_index, usage=turn_usage, messages=turn_messages
                    )
                    yield AgentEndEvent(total_usage=total_usage, aborted=True)
                    return

                if is_length_stop(stream_end.stop_reason) and calls:
                    # 输出已达到配置上限（不可恢复的 length）：不做压缩重试，
                    # 但也绝不执行残缺工具调用，逐个回传错误后按正常循环继续。
                    async for event in _fail_truncated_calls(calls):
                        yield event
                    if round_idx >= rounds_limit:
                        yield ErrorEvent(
                            error=(
                                "输出达到 max_tokens 被截断，残缺工具调用未执行；"
                                f"已达到最大工具轮次（max_rounds={rounds_limit}），无法继续。"
                            ),
                            details={
                                "stop_reason": stream_end.stop_reason,
                                "max_rounds": rounds_limit,
                            },
                        )
                        if extensions is not None and ctx is not None:
                            await extensions.emit_turn_end(turn_messages, ctx)
                        yield TurnEndEvent(
                            turn_index=turn_index,
                            usage=turn_usage,
                            messages=turn_messages,
                        )
                        yield AgentEndEvent(total_usage=total_usage, aborted=False)
                        return
                    route_reason = "tool_continuation"
                    continue

                if not calls:
                    # 模型未发起工具调用时，先检查是否有新到达的 steering 插话
                    steered = _drain_steer()
                    if steered:
                        for steer_msg in steered:
                            _record_msg(steer_msg)
                            turn_messages.append(steer_msg)
                        if round_idx < rounds_limit:
                            route_reason = "user"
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

                    # bash / run_tests 等命令工具的执行期增量输出经 relay 实时推送为
                    # ToolExecutionUpdateEvent；并发批次用 ContextVar 隔离各调用的 sink。
                    relay = _ToolOutputRelay()
                    batch_task = asyncio.create_task(
                        _execute_tool_batch(
                            batch_calls,
                            is_ro_batch=is_ro_batch,
                            registry=registry,
                            extensions=extensions,
                            ctx=ctx,
                            allowed_tools=_current_allowed(),
                            relay=relay,
                            read_sem=read_sem,
                        )
                    )
                    try:
                        while not batch_task.done():
                            wait_task = asyncio.create_task(relay.wait_for_chunk())
                            try:
                                await asyncio.wait(
                                    {batch_task, wait_task},
                                    return_when=asyncio.FIRST_COMPLETED,
                                )
                            finally:
                                if not wait_task.done():
                                    wait_task.cancel()
                            for update in relay.drain():
                                yield update
                        # 工具已结束，排空剩余增量，保证顺序在 ToolExecutionEndEvent 之前。
                        for update in relay.drain():
                            yield update
                        outcomes = batch_task.result()
                    finally:
                        relay.close()
                        if not batch_task.done():
                            batch_task.cancel()

                    for c, (res, duration_s) in zip(batch_calls, outcomes, strict=True):
                        tr_completed_ms = int(time.time() * 1000)
                        tr_dur_ms = max(0, int(round(duration_s * 1000)))
                        tr_details = dict(res.details or {})
                        tr_details.setdefault("duration_s", round(duration_s, 3))
                        tr_details.setdefault("completed_at_ms", tr_completed_ms)
                        tr_details.setdefault(
                            "started_at_ms", max(0, tr_completed_ms - tr_dur_ms)
                        )
                        tr_msg = AgentMessage.tool_result(
                            tool_call_id=res.tool_call_id,
                            tool_name=res.tool_name,
                            content=res.content,
                            is_error=res.is_error,
                            details=tr_details,
                            # W2-P0-1：必须把工具产出的多模态图片一并写回会话，
                            # 否则 read_file 等工具的图片在模型与 SessionTree 两处同时丢失。
                            images=res.images,
                        )
                        _record_msg(tr_msg)
                        turn_messages.append(tr_msg)
                        yield ToolExecutionEndEvent(tool_call=c, result=res, duration_s=duration_s)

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
                        route_reason = "user"
                        continue
                    # W2-P2-3：末轮无法再开新一轮消费 steering，必须一次性排空队列，
                    # 否则 one-at-a-time 下第 2 条及之后的插话会永久滞留、被静默丢弃。
                    for steer_msg in drain_queue(steering_queue, "all"):
                        _record_msg(steer_msg)
                        turn_messages.append(steer_msg)
                    route_reason = "user"
                else:
                    # 正常工具批次完成后，无论进入下一轮还是末轮强汇总，显式设为 tool_continuation，
                    # 防止前序 retry / compaction / user 路由原因泄漏到后续工具续跑。
                    if calls:
                        route_reason = "tool_continuation"
                    elif round_idx == rounds_limit:
                        route_reason = "user"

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
                        nudge_msg = AgentMessage.reminder(
                            _FORCE_ANSWER_REMINDER, source="max_rounds"
                        )
                        _record_msg(nudge_msg)
                        turn_messages.append(nudge_msg)
                    for tool_ev in _sync_dynamic_tools():
                        yield tool_ev
                    (
                        round_model,
                        round_provider,
                        round_protocol,
                        round_supports_vision,
                        desired_max_output,
                    ) = _prepare_round_model_context(route_reason, turn_index)
                    ctx_messages = await transform_context(messages, extensions, ctx)
                    if ctx is not None and ctx.state.pop("compacted_this_round", False):
                        messages[:] = ctx_messages
                        yield CompactionEvent(status="start", reason="high_watermark")
                        yield _compaction_end_event(ctx, reason="high_watermark")
                    llm_messages = convert_to_llm(
                        ctx_messages,
                        target_provider=round_provider,
                        target_model=round_model,
                        target_protocol=round_protocol,
                        supports_vision=round_supports_vision,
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
                        reason=route_reason,
                        session_id=session_id,
                        round_index=turn_index,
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
                        # S1-R5：中断优先于断流错误——中断瞬间末轮强汇总断流时
                        # 必须以 aborted=True 收口，不得误发 ErrorEvent 与
                        # AgentEndEvent(aborted=False)。
                        if abort_event is not None and abort_event.is_set():
                            if extensions is not None and ctx is not None:
                                await extensions.emit_turn_end(turn_messages, ctx)
                            yield TurnEndEvent(
                                turn_index=turn_index, usage=turn_usage, messages=turn_messages
                            )
                            yield AgentEndEvent(total_usage=total_usage, aborted=True)
                            return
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

            # 外层循环：finishTurn 决定 end/continue；默认按 follow_up 队列是否为空判断。
            next_follow_ups = _drain_follow()
            decision = finish_turn(follow_ups=next_follow_ups)
            if finish_turn_hook is not None:
                try:
                    hook_decision = finish_turn_hook(decision)
                    if hook_decision is not None:
                        decision = hook_decision
                except Exception:
                    logger.warning("finish_turn hook failed", exc_info=True)
            if decision.action == "end" or not next_follow_ups:
                break
            for item in next_follow_ups:
                _record_msg(item)
            pending_trigger_messages = list(next_follow_ups)

        yield AgentEndEvent(total_usage=total_usage, aborted=False)
    except asyncio.CancelledError:
        for event in _resolve_pending_auto_retry("aborted"):
            yield event
        yield AgentEndEvent(total_usage=total_usage, aborted=True)
        raise
    finally:
        if ctx is not None:
            for _state_key, _prev_val in saved_ctx_state.items():
                if _prev_val is _CTX_STATE_MISSING:
                    ctx.state.pop(_state_key, None)
                else:
                    ctx.state[_state_key] = _prev_val
