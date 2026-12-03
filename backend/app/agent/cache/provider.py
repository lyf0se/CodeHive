"""带 Prompt Cache 生命周期管理的 Provider 透明包装。

包装后的 ``stream`` 与原 Provider 行为一致，但会：

1. 在真实请求期间持有会话级请求锁，与预热重放互斥；
2. 真实请求成功后记录 prompt 画像（供缓存失配归因）；
3. 依据模型 TTL / 定价 / 重放安全性，安排一次 ``maxTokens:1`` 的缓存预热。

``AgentRuntime`` 会在运行开始/结束时调用 ``notify_run_started`` /
``notify_run_settled``，让调度器在“运行中”与“空闲”两种续用概率之间切换。
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import AsyncIterator, Sequence
from typing import Any

from app.ai.capabilities import (
    ModelCapabilities,
    prompt_cache_retention_for_request,
    prompt_cache_ttl_seconds,
)
from app.ai.stream import ModelProvider
from app.ai.types import LLMMessage, StreamEnd, StreamError, StreamEvent, Usage

from .policy import is_cache_warming_replayable
from .stats import usage_prompt_tokens
from .warmer import SessionCacheManager, WarmRequest, get_cache_manager

LOGGER = logging.getLogger(__name__)

# 长缓存（1h）的启用条件：请求侧确实写入了 1h 缓存断点（审计 #18）。
# CodeHive 目前尚未发送 ttl="1h"，因此预热固定按 short TTL 调度。
_LONG_CACHE_WRITTEN = False


class CacheWarmingProvider(ModelProvider):
    """会话 Provider 的缓存预热 / 归因包装层。"""

    def __init__(
        self,
        inner: ModelProvider,
        *,
        conversation_id: str,
        manager: SessionCacheManager | None = None,
    ) -> None:
        self._inner = inner
        self.conversation_id = str(conversation_id or "")
        self._manager = manager or get_cache_manager(self.conversation_id)

    # ------------------------------------------------------------------
    # 透明代理
    # ------------------------------------------------------------------
    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)

    @property
    def configured(self) -> bool:
        return bool(getattr(self._inner, "configured", True))

    @property
    def config(self) -> Any:
        return getattr(self._inner, "config", None)

    def context_window(self, role: str | None = None) -> int:
        getter = getattr(self._inner, "context_window", None)
        if callable(getter):
            return int(getter(role))
        return super().context_window(role)

    def max_output_tokens(self, role: str | None = None) -> int:
        getter = getattr(self._inner, "max_output_tokens", None)
        if callable(getter):
            return int(getter(role))
        return super().max_output_tokens(role)

    def capabilities_for(self, role: str | None = None) -> ModelCapabilities:
        getter = getattr(self._inner, "capabilities_for", None)
        if callable(getter):
            return getter(role)
        return ModelCapabilities(
            context_window=self.context_window(role),
            max_output_tokens=self.max_output_tokens(role),
            supports_prompt_cache=False,
            is_reasoning_model=False,
            supports_parallel_tool_calls=True,
        )

    def model_for(self, role: str | None = None) -> str:
        getter = getattr(self._inner, "model_for", None)
        if callable(getter):
            return str(getter(role))
        cfg = self.config
        return str(getattr(cfg, "llm_model", "") or "")

    # ------------------------------------------------------------------
    # 运行生命周期
    # ------------------------------------------------------------------
    def notify_run_started(self) -> None:
        if self._manager is not None:
            self._manager.begin_run()

    def notify_run_settled(self) -> None:
        if self._manager is not None:
            self._manager.end_run()

    # ------------------------------------------------------------------
    # 流式请求
    # ------------------------------------------------------------------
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
        abort_event: Any | None = None,
        thinking_level: str | None = None,
    ) -> AsyncIterator[StreamEvent]:
        manager = self._manager
        if manager is None:
            async for event in self._call_inner(
                messages,
                system_prompt=system_prompt,
                tools=tools,
                tool_choice=tool_choice,
                temperature=temperature,
                max_tokens=max_tokens,
                role=role,
                abort_event=abort_event,
                thinking_level=thinking_level,
            ):
                yield event
            return

        manager.begin_real_request()
        captured_usage: Usage | None = None
        captured_stop = "stop"
        try:
            async with manager.request_lock:
                async for event in self._call_inner(
                    messages,
                    system_prompt=system_prompt,
                    tools=tools,
                    tool_choice=tool_choice,
                    temperature=temperature,
                    max_tokens=max_tokens,
                    role=role,
                    abort_event=abort_event,
                    thinking_level=thinking_level,
                ):
                    if isinstance(event, StreamEnd):
                        captured_usage = event.usage
                        captured_stop = event.stop_reason or "stop"
                    elif isinstance(event, StreamError):
                        captured_stop = "error"
                    yield event
        finally:
            if captured_usage is not None and captured_stop not in {"error", "aborted"}:
                # 缓存归因/预热是旁路能力，任何异常都不能影响已完成的真实请求。
                try:
                    self._record_request(
                        messages=messages,
                        system_prompt=system_prompt,
                        tools=tools,
                        tool_choice=tool_choice,
                        temperature=temperature,
                        role=role,
                        thinking_level=thinking_level,
                        usage=captured_usage,
                    )
                except Exception:  # noqa: BLE001 - 旁路能力尽力而为
                    LOGGER.debug("Prompt Cache 记录请求失败", exc_info=True)

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------
    def _call_inner(self, messages: Sequence[LLMMessage], **kwargs: Any) -> AsyncIterator:
        return self._inner.stream(messages, **self._accepted_kwargs(kwargs))

    def _accepted_kwargs(self, kwargs: dict[str, Any]) -> dict[str, Any]:
        """兼容仅实现旧签名/精简签名的测试 Provider。"""
        try:
            params = inspect.signature(self._inner.stream).parameters
        except (TypeError, ValueError):
            return kwargs
        if any(p.kind is inspect.Parameter.VAR_KEYWORD for p in params.values()):
            return kwargs
        return {key: value for key, value in kwargs.items() if key in params}

    def _record_request(
        self,
        *,
        messages: Sequence[LLMMessage],
        system_prompt: str,
        tools: Sequence[dict[str, Any]] | None,
        tool_choice: str | None,
        temperature: float | None,
        role: str | None,
        thinking_level: str | None,
        usage: Usage,
    ) -> None:
        manager = self._manager
        if manager is None:
            return
        try:
            capabilities = self.capabilities_for(role)
        except Exception:  # noqa: BLE001 - 能力画像缺失时按“不可预热”处理
            capabilities = None
        config = self.config
        protocol = str(getattr(config, "llm_protocol", "") or "")
        effective_thinking = thinking_level
        if effective_thinking is None:
            effective_thinking = str(getattr(config, "llm_thinking_level", "") or "") or None
        retention = prompt_cache_retention_for_request(
            capabilities, long_cache_written=_LONG_CACHE_WRITTEN
        )
        ttl_s = prompt_cache_ttl_seconds(capabilities, retention)
        replayable = bool(
            capabilities is not None
            and is_cache_warming_replayable(capabilities, protocol, effective_thinking)
        )
        provider = str(getattr(config, "llm_provider", "") or "")
        model = ""
        try:
            model = self.model_for(role)
        except Exception:  # noqa: BLE001 - 模型名缺失不影响归因
            model = ""
        request = WarmRequest(
            messages=tuple(messages),
            system_prompt=system_prompt,
            tools=tuple(tools) if tools else None,
            tool_choice=tool_choice,
            temperature=temperature,
            role=role or "chat",
            thinking_level=thinking_level,
            prompt_tokens=usage_prompt_tokens(usage),
            pricing=getattr(capabilities, "pricing", None),
            ttl_s=float(ttl_s) if ttl_s is not None else None,
            model_key=f"{provider}/{model}".strip("/"),
            replayable=replayable,
            created_at=0.0,
            replay=self._replay,
        )
        manager.record_request(request, usage)

    async def _replay(self, warm: WarmRequest, abort_event: Any) -> AsyncIterator[StreamEvent]:
        """以 ``maxTokens:1`` 重放真实请求，刷新服务端缓存生命周期。

        预热请求只刷新缓存不产出正文，显式关闭思考模式避免浪费推理额度；
        思考预算在 ``build_wire_request`` 中依赖 ``config.llm_thinking_level``，
        因此这里直接传 ``thinking_level="off"`` 覆盖配置档位。
        """
        async for event in self._call_inner(
            warm.messages,
            system_prompt=warm.system_prompt,
            tools=list(warm.tools) if warm.tools else None,
            tool_choice=warm.tool_choice,
            temperature=warm.temperature,
            max_tokens=1,
            role=warm.role,
            abort_event=abort_event,
            thinking_level="off",
        ):
            yield event
