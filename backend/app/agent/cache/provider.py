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
    clamp_thinking_level,
    normalize_thinking_level,
    prompt_cache_retention_for_request,
    prompt_cache_ttl_seconds,
)
from app.ai.http import resolve_anthropic_cache_ttl
from app.ai.stream import ModelProvider
from app.ai.types import LLMMessage, StreamEnd, StreamError, StreamEvent, Usage

from .policy import is_cache_warming_replayable
from .stats import usage_prompt_tokens
from .warmer import SessionCacheManager, WarmRequest, get_cache_manager

LOGGER = logging.getLogger(__name__)


def _long_cache_active(config: Any, capabilities: ModelCapabilities | None) -> bool:
    """统一保留档位是否真正生效（审计 #11/#18、R4-P0-4）。

    仅当用户显式选择 ``long`` 保留档、模型确实声明了 1h TTL、目标为
    Anthropic 官方端点时，真实请求与预热重放才会下发 ``ttl="1h"`` 缓存断点；
    第三方兼容代理没有官方 beta 支持，必须同步退回 ``short`` 排程，避免预热
    请求发到不支持 1h 缓存的端点而持续失败。
    """
    retention = str(getattr(config, "llm_cache_retention", "short") or "short").strip().lower()
    protocol = str(getattr(config, "llm_protocol", "") or "").strip().lower()
    # 只有 Anthropic Messages 协议会真正发送 ttl="1h" 的缓存断点；OpenAI /
    # Responses 等协议即使目录声明了 long TTL，也不能按 54 分钟排程。
    return (
        retention == "long"
        and protocol in {"anthropic", "claude"}
        and capabilities is not None
        and capabilities.supports_prompt_cache
        and resolve_anthropic_cache_ttl(
            retention=retention,
            base_url=getattr(config, "llm_base_url", ""),
            prompt_cache_ttl_long_s=capabilities.prompt_cache_ttl_long_s,
        )
        == "1h"
    )


def _warm_thinking_alignable(capabilities: ModelCapabilities, thinking_level: str | None) -> bool:
    """预热能否在不抬档、不改变缓存键的前提下对齐真实请求的思考配置。

    - 非推理模型：预热可安全发送 ``off``；
    - 关闭思考：仅当模型确实允许 ``off``（``clamp_thinking_level`` 不会抬档，
      非推理模型天然满足）时才可重放。强制推理模型的真实请求会被 clamp 到
      最低推理档，而预热走 ``max_tokens=1`` 分支仍会强制发送 ``off``，
      导致档位/缓存键与真实请求不一致，部分上游还会直接拒绝 ``off``；
    - 自适应思考：必须透传真实档位（``disabled`` 与 ``adaptive`` 的缓存键不同）；
    - 强制推理且无法关闭思考：无法对齐，直接跳过预热。
    """
    level = normalize_thinking_level(thinking_level)
    if not capabilities.is_reasoning_model:
        return True
    if level == "off":
        return clamp_thinking_level(capabilities, "off") == "off"
    if capabilities.supports_adaptive_thinking:
        return True
    return clamp_thinking_level(capabilities, "off") == "off"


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
            capabilities,
            long_cache_written=_long_cache_active(config, capabilities),
        )
        ttl_s = prompt_cache_ttl_seconds(capabilities, retention)
        replayable = bool(
            capabilities is not None
            and is_cache_warming_replayable(capabilities, protocol, effective_thinking)
            and _warm_thinking_alignable(capabilities, effective_thinking)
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
            cache_retention=retention,
            service_tier=usage.service_tier,
            model_key=f"{provider}/{model}".strip("/"),
            replayable=replayable,
            created_at=0.0,
            replay=self._replay,
        )
        manager.record_request(request, usage)

    def _warm_thinking_level(self, warm: WarmRequest) -> str:
        """选择与真实请求缓存键一致、且不会被抬档的预热思考档位。

        真实请求关闭思考（或非推理模型）时继续用 ``off`` 省推理额度；
        自适应思考必须透传真实档位，否则上游收到 ``disabled`` 会与 ``adaptive``
        的真实请求产生不同缓存键；强制推理模型无法关闭时透传真实档位而非被
        ``clamp_thinking_level`` 抬到最低档（此类请求在记录阶段已不可重放）。
        """
        raw = warm.thinking_level
        if raw is None:
            raw = getattr(self.config, "llm_thinking_level", "") or None
        level = normalize_thinking_level(raw)
        try:
            capabilities = self.capabilities_for(warm.role)
        except Exception:  # noqa: BLE001 - 能力画像缺失时按无推理处理
            capabilities = None
        if level == "off" or capabilities is None or not capabilities.is_reasoning_model:
            return "off"
        if capabilities.supports_adaptive_thinking:
            return level
        if clamp_thinking_level(capabilities, "off") == "off":
            return "off"
        return level

    async def _replay(self, warm: WarmRequest, abort_event: Any) -> AsyncIterator[StreamEvent]:
        """以 ``maxTokens:1`` 重放真实请求，刷新服务端缓存生命周期。

        预热请求只刷新缓存不产出正文，但思考档位必须与真实请求对齐：普通请求
        发送 ``off`` 避免浪费推理额度；自适应思考透传真实档位；强制推理模型
        若无法关闭思考，则在记录阶段已被判定为不可重放而不会走到这里。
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
            thinking_level=self._warm_thinking_level(warm),
        ):
            yield event
