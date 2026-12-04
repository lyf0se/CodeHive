"""Prompt Cache 生命周期管理（审计 #26）单元测试。

覆盖：模型目录 TTL 元数据、90% 调度与安全余量、预期节省门槛、
maxTokens:1 重放、取消/互斥，以及缓存失配归因的噪声下限与成本换算。
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator
from typing import Any

import pytest

from app.agent.cache import (
    CacheWarmingPolicy,
    CacheWarmingProvider,
    PreviousRequest,
    SessionCacheManager,
    WarmRequest,
    cache_stats_for,
    close_cache_manager,
    detect_cache_miss,
    estimate_usage_cost,
    evaluate_cache_warming,
    get_cache_manager,
    is_cache_warming_replayable,
    next_previous_request,
    reset_cache_managers,
)
from app.agent.cache.warmer import MAX_CONSECUTIVE_WARM_FAILURES
from app.ai.capabilities import (
    ModelCapabilities,
    ModelPricing,
    prompt_cache_retention_for_request,
    prompt_cache_ttl_seconds,
    resolve_capabilities,
)
from app.ai.catalog import get_llm_provider
from app.ai.model_directory import _parse_live_model_items, clear_live_models_cache
from app.ai.runtime import AIConfig
from app.ai.stream import HttpModelProvider, ModelProvider, build_wire_request
from app.ai.types import AgentMessage, LLMMessage, StreamEnd, StreamError, StreamEvent, Usage

PRICING = ModelPricing(
    input_per_token=1e-5,
    output_per_token=1e-5,
    cache_read_per_token=1e-7,
    cache_write_per_token=1.25e-5,
)


@pytest.fixture(autouse=True)
def _isolate_cache_managers():
    reset_cache_managers()
    yield
    reset_cache_managers()


def _config(
    provider: str = "anthropic",
    model: str = "claude-sonnet-4-5",
    protocol: str = "anthropic",
    *,
    retention: str = "short",
    base_url: str = "https://api.example.com/v1",
) -> AIConfig:
    return AIConfig(
        llm_provider=provider,
        llm_base_url=base_url,
        llm_api_key="test-key",
        llm_model=model,
        llm_protocol=protocol,
        llm_temperature=0.1,
        llm_max_tokens=4096,
        embedding_provider="hash",
        embedding_base_url="",
        embedding_model="hash-1024",
        embedding_api_key="",
        embedding_dim=1024,
        llm_cache_retention=retention,
    )


def _warm_request(replay, *, ttl_s: float | None = 0.1, prompt_tokens: int = 50_000) -> WarmRequest:
    return WarmRequest(
        messages=(),
        replay=replay,
        ttl_s=ttl_s,
        prompt_tokens=prompt_tokens,
        pricing=PRICING,
        model_key="anthropic/claude-sonnet-4-5",
        replayable=True,
    )


class ReplayRecorder:
    """记录重放次数，并返回一份成功的用量。"""

    def __init__(self) -> None:
        self.calls: list[WarmRequest] = []

    async def __call__(
        self, warm: WarmRequest, abort_event: asyncio.Event
    ) -> AsyncIterator[StreamEvent]:
        self.calls.append(warm)
        yield StreamEnd(
            message=AgentMessage.assistant(text="ok"),
            usage=Usage(input_tokens=0, output_tokens=1, cache_read_tokens=warm.prompt_tokens),
            stop_reason="stop",
            model="fake",
        )


# ----------------------------------------------------------------------
# 模型目录 TTL 元数据
# ----------------------------------------------------------------------
def test_anthropic_preset_exposes_short_and_long_ttl() -> None:
    preset = get_llm_provider("anthropic")
    assert preset is not None
    model = next(m for m in preset.models if m.id == "claude-sonnet-4-5")
    assert model.prompt_cache_ttl_short_s == 300
    assert model.prompt_cache_ttl_long_s == 3600

    caps = resolve_capabilities(
        "claude-sonnet-4-5",
        provider="anthropic",
        protocol="anthropic",
        catalog_prompt_cache_ttl_short_s=model.prompt_cache_ttl_short_s,
        catalog_prompt_cache_ttl_long_s=model.prompt_cache_ttl_long_s,
    )
    assert prompt_cache_ttl_seconds(caps) == 300
    assert prompt_cache_ttl_seconds(caps, "long") == 3600
    assert prompt_cache_ttl_seconds(caps, "none") == 300


def test_local_gateway_without_ttl_disables_warming() -> None:
    clear_live_models_cache()
    provider = HttpModelProvider(config=_config("custom", "local-llm", "openai"))
    caps = provider.capabilities_for("chat")
    assert caps.prompt_cache_ttl_short_s == 0
    assert prompt_cache_ttl_seconds(caps) is None
    assert prompt_cache_ttl_seconds(caps, "long") is None


def test_live_directory_parses_declared_ttl() -> None:
    items = _parse_live_model_items(
        {
            "data": [
                {
                    "id": "some-model",
                    "prompt_cache_ttl_short_s": 120,
                    "prompt_cache_ttl_long_s": 7200,
                }
            ]
        }
    )
    assert items[0]["prompt_cache_ttl_short_s"] == 120
    assert items[0]["prompt_cache_ttl_long_s"] == 7200


# ----------------------------------------------------------------------
# 调度与经济学决策
# ----------------------------------------------------------------------
def test_warm_delay_uses_ninety_percent_with_safety_margin() -> None:
    policy = CacheWarmingPolicy()
    assert policy.warm_delay_s(300) == pytest.approx(270.0)
    assert policy.warm_delay_s(20) == pytest.approx(10.0)  # min(18, 20-10) = 10
    assert policy.warm_delay_s(10) is None  # 不足以保留 10 秒余量
    assert policy.warm_delay_s(None) is None
    assert policy.warm_delay_s(0) is None


def test_evaluate_cache_warming_streaming_is_more_aggressive_than_idle() -> None:
    streaming = evaluate_cache_warming(50_000, PRICING, "streaming")
    idle = evaluate_cache_warming(50_000, PRICING, "idle")

    assert streaming.continuation_probability == 1.0
    assert idle.continuation_probability == pytest.approx(0.15)
    assert streaming.miss_cost > streaming.warm_cost
    assert streaming.expected_savings > idle.expected_savings
    assert streaming.action == "warm"


def test_evaluate_cache_warming_respects_threshold_and_missing_pricing() -> None:
    strict = CacheWarmingPolicy(minimum_expected_savings_usd=10.0)
    decision = evaluate_cache_warming(50_000, PRICING, "streaming", strict)
    assert decision.economics_available is True
    assert decision.action == "stop"

    unknown = evaluate_cache_warming(50_000, None, "streaming")
    assert unknown.economics_available is False
    assert unknown.action == "stop"
    assert unknown.expected_savings == 0.0


def test_replayable_rejects_non_adaptive_anthropic_thinking() -> None:
    plain = ModelCapabilities(
        context_window=200_000,
        max_output_tokens=8_192,
        supports_prompt_cache=True,
        is_reasoning_model=True,
        supports_parallel_tool_calls=True,
    )
    adaptive = ModelCapabilities(
        context_window=200_000,
        max_output_tokens=8_192,
        supports_prompt_cache=True,
        is_reasoning_model=True,
        supports_parallel_tool_calls=True,
        supports_adaptive_thinking=True,
    )
    assert is_cache_warming_replayable(plain, "anthropic", "off") is True
    assert is_cache_warming_replayable(plain, "anthropic", "high") is False
    assert is_cache_warming_replayable(adaptive, "anthropic", "high") is True
    assert is_cache_warming_replayable(plain, "openai", "high") is True


# ----------------------------------------------------------------------
# 缓存失配归因
# ----------------------------------------------------------------------
def test_detect_cache_miss_counts_idle_rebilling_above_noise_floor() -> None:
    previous = PreviousRequest(
        prompt_tokens=50_000,
        model_key="anthropic/claude-sonnet-4-5",
        timestamp=1_000.0,
        reported_cache=True,
    )
    usage = Usage(input_tokens=20_000, cache_read_tokens=40_000, output_tokens=100)
    miss = detect_cache_miss(
        previous,
        usage=usage,
        pricing=PRICING,
        model_key="anthropic/claude-sonnet-4-5",
        timestamp=1_010.0,
    )

    assert miss is not None
    assert miss.missed_tokens == 10_000  # min(50000, 60000) - 40000
    expected_cost = 10_000 * (1e-5 - 1e-7)
    assert miss.missed_cost == pytest.approx(expected_cost)
    assert miss.idle_ms == 10_000
    assert miss.model_changed is False


def test_detect_cache_miss_ignores_noise_and_non_reporting_providers() -> None:
    pricing_previous = PreviousRequest(
        prompt_tokens=50_000, model_key="p/m", timestamp=1_000.0, reported_cache=True
    )
    tiny = Usage(input_tokens=1_000, output_tokens=10)
    assert (
        detect_cache_miss(
            pricing_previous,
            usage=tiny,
            pricing=PRICING,
            model_key="p/m",
            timestamp=1_001.0,
        )
        is None
    )

    first_turn = detect_cache_miss(
        None, usage=Usage(input_tokens=50_000), pricing=PRICING, model_key="p/m", timestamp=1.0
    )
    assert first_turn is None

    silent_previous = PreviousRequest(
        prompt_tokens=50_000, model_key="p/m", timestamp=1_000.0, reported_cache=False
    )
    silent_usage = Usage(input_tokens=50_000, output_tokens=10)
    assert (
        detect_cache_miss(
            silent_previous,
            usage=silent_usage,
            pricing=PRICING,
            model_key="p/m",
            timestamp=1_010.0,
        )
        is None
    )


def test_next_previous_request_is_sticky_for_cache_reporting() -> None:
    first = next_previous_request(
        None,
        usage=Usage(input_tokens=2_000, cache_read_tokens=3_000),
        model_key="p/m",
        timestamp=10.0,
    )
    assert first is not None
    assert first.prompt_tokens == 5_000
    assert first.reported_cache is True

    second = next_previous_request(
        first,
        usage=Usage(input_tokens=4_000),
        model_key="p/m",
        timestamp=20.0,
    )
    assert second is not None
    assert second.reported_cache is True
    assert second.prompt_tokens == 4_000


# ----------------------------------------------------------------------
# 会话调度器
# ----------------------------------------------------------------------
def _fast_policy(**overrides) -> CacheWarmingPolicy:
    values = {
        "minimum_expected_savings_usd": 0.0,
        "ttl_ratio": 0.5,
        "ttl_safety_margin_s": 0.0,
        "idle_continuation_probability": 1.0,
    }
    values.update(overrides)
    return CacheWarmingPolicy(**values)


async def test_session_manager_schedules_and_replays_at_ttl_ratio() -> None:
    recorder = ReplayRecorder()
    manager = SessionCacheManager("conv-warm", policy=_fast_policy())
    manager.begin_run()

    manager.record_request(_warm_request(recorder, ttl_s=0.3), Usage())
    assert manager.status["state"] == "scheduled"

    await asyncio.sleep(0.2)

    assert len(recorder.calls) == 1
    assert manager.totals.warm_count == 1
    assert manager.totals.warm_cost > 0
    manager.close()


async def test_session_manager_cancel_stops_pending_warm() -> None:
    recorder = ReplayRecorder()
    manager = SessionCacheManager("conv-cancel", policy=_fast_policy())
    manager.begin_run()
    manager.record_request(_warm_request(recorder, ttl_s=0.1), Usage())

    manager.begin_real_request()  # 新真实请求到来，取消待执行的预热
    await asyncio.sleep(0.12)

    assert recorder.calls == []
    assert manager.status["reason"] == "real request started"
    manager.close()


async def test_session_manager_switch_off_and_unknown_ttl_never_warm() -> None:
    disabled_recorder = ReplayRecorder()
    disabled = SessionCacheManager("conv-off", policy=_fast_policy(enabled=False))
    disabled.record_request(_warm_request(disabled_recorder, ttl_s=0.1), Usage())
    await asyncio.sleep(0.08)
    assert disabled_recorder.calls == []
    assert disabled.status == {
        "state": "inactive",
        "reason": "cache warming disabled",
        "decision": None,
    }

    unknown_recorder = ReplayRecorder()
    unknown = SessionCacheManager("conv-unknown", policy=_fast_policy())
    unknown.record_request(_warm_request(unknown_recorder, ttl_s=None), Usage())
    await asyncio.sleep(0.08)
    assert unknown_recorder.calls == []
    assert unknown.status["state"] == "inactive"
    assert unknown.status["reason"] == "cache lifetime unavailable"


async def test_session_manager_skips_warm_below_expected_savings_threshold() -> None:
    recorder = ReplayRecorder()
    manager = SessionCacheManager(
        "conv-threshold", policy=_fast_policy(minimum_expected_savings_usd=10.0)
    )
    manager.record_request(_warm_request(recorder, ttl_s=0.1), Usage())
    await asyncio.sleep(0.08)
    assert recorder.calls == []
    assert manager.status["reason"] == "expected savings below threshold"
    manager.close()


async def test_warm_waits_for_real_request_lock() -> None:
    recorder = ReplayRecorder()
    policy = _fast_policy(ttl_ratio=0.2, ttl_safety_margin_s=0.0)
    manager = SessionCacheManager("conv-mutex", policy=policy)
    manager.begin_run()
    # ttl=1.0s, delay=0.2s, deadline=0.6s，足够覆盖持锁窗口。
    manager.record_request(_warm_request(recorder, ttl_s=1.0), Usage())

    async with manager.request_lock:
        await asyncio.sleep(0.35)
        assert recorder.calls == []  # 预热已到点，但真实请求持锁 -> 必须等待

    await asyncio.sleep(0.1)
    assert len(recorder.calls) == 1
    manager.close()


# ----------------------------------------------------------------------
# Provider 包装：maxTokens:1 重放与归因接线
# ----------------------------------------------------------------------
class FakeProvider(ModelProvider):
    def __init__(
        self,
        usages: list[Usage],
        *,
        ttl_s: int = 1,
        long_ttl_s: int = 0,
        retention: str = "short",
        protocol: str = "anthropic",
        capabilities: ModelCapabilities | None = None,
        pricing: ModelPricing | None = PRICING,
        base_url: str = "https://api.example.com/v1",
    ) -> None:
        self.usages = list(usages)
        self.calls: list[int | None] = []
        self.thinking_levels: list[str | None] = []
        self.retention = retention
        self.protocol = protocol
        self.base_url = base_url
        self._capabilities = capabilities or ModelCapabilities(
            context_window=200_000,
            max_output_tokens=8_192,
            supports_prompt_cache=True,
            is_reasoning_model=False,
            supports_parallel_tool_calls=True,
            pricing=pricing,
            prompt_cache_ttl_short_s=ttl_s,
            prompt_cache_ttl_long_s=long_ttl_s,
        )

    def capabilities_for(self, role: str | None = None) -> ModelCapabilities:
        return self._capabilities

    def model_for(self, role: str | None = None) -> str:
        return "fake-model"

    @property
    def config(self) -> AIConfig:
        return _config(
            "anthropic",
            "fake-model",
            self.protocol,
            retention=self.retention,
            base_url=self.base_url,
        )

    async def stream(
        self,
        messages,
        *,
        system_prompt: str = "",
        tools=None,
        tool_choice: str | None = "auto",
        temperature: float | None = 0.0,
        max_tokens: int | None = None,
        role: str | None = "chat",
        abort_event=None,
        thinking_level: str | None = None,
    ):
        self.calls.append(max_tokens)
        self.thinking_levels.append(thinking_level)
        usage = self.usages.pop(0) if self.usages else Usage(output_tokens=1)
        yield StreamEnd(
            message=AgentMessage.assistant(text="ok"),
            usage=usage,
            stop_reason="stop",
            model="fake-model",
        )


async def test_provider_replays_with_one_output_token() -> None:
    inner = FakeProvider([Usage(input_tokens=5_000, cache_read_tokens=5_000, output_tokens=10)])
    manager = SessionCacheManager(
        "conv-provider",
        policy=_fast_policy(ttl_ratio=0.1, ttl_safety_margin_s=0.0),
    )
    provider = CacheWarmingProvider(inner, conversation_id="conv-provider", manager=manager)
    provider.notify_run_started()

    events = [
        event
        async for event in provider.stream(
            [LLMMessage(role="user", content="hello")], system_prompt="sys"
        )
    ]
    assert any(isinstance(event, StreamEnd) for event in events)
    assert inner.calls == [None]

    await asyncio.sleep(0.15)

    assert inner.calls == [None, 1]
    assert inner.thinking_levels[-1] == "off"
    assert manager.totals.warm_count == 1
    provider.notify_run_settled()
    manager.close()


async def test_provider_replays_adaptive_thinking_with_real_level() -> None:
    """自适应思考预热必须透传真实档位，避免 disabled 与 adaptive 缓存键不一致。"""
    adaptive = ModelCapabilities(
        context_window=200_000,
        max_output_tokens=8_192,
        supports_prompt_cache=True,
        is_reasoning_model=True,
        supports_parallel_tool_calls=True,
        supports_adaptive_thinking=True,
        supported_thinking_levels=("off", "low", "medium", "high"),
        pricing=PRICING,
        prompt_cache_ttl_short_s=1,
    )
    inner = FakeProvider(
        [Usage(input_tokens=5_000, cache_read_tokens=5_000, output_tokens=10)],
        capabilities=adaptive,
    )
    manager = SessionCacheManager(
        "conv-adaptive",
        policy=_fast_policy(ttl_ratio=0.1, ttl_safety_margin_s=0.0),
    )
    provider = CacheWarmingProvider(inner, conversation_id="conv-adaptive", manager=manager)
    provider.notify_run_started()

    async for _ in provider.stream(
        [LLMMessage(role="user", content="hello")],
        system_prompt="sys",
        thinking_level="high",
    ):
        pass

    await asyncio.sleep(0.15)

    assert inner.calls == [None, 1]
    # 真实请求 high，预热也必须是 high，而不是被强制关闭成 off/disabled。
    assert inner.thinking_levels[-1] == "high"
    assert manager.totals.warm_count == 1
    provider.notify_run_settled()
    manager.close()


async def test_provider_skips_warm_for_forced_reasoning_model() -> None:
    """不允许关闭思考的强制推理模型无法对齐真实档位，应整体跳过预热。"""
    forced = ModelCapabilities(
        context_window=200_000,
        max_output_tokens=8_192,
        supports_prompt_cache=True,
        is_reasoning_model=True,
        supports_parallel_tool_calls=True,
        supports_adaptive_thinking=False,
        supported_thinking_levels=("high",),
        pricing=PRICING,
        prompt_cache_ttl_short_s=1,
    )
    inner = FakeProvider(
        [Usage(input_tokens=5_000, cache_read_tokens=5_000, output_tokens=10)],
        capabilities=forced,
    )
    manager = SessionCacheManager(
        "conv-forced",
        policy=_fast_policy(ttl_ratio=0.1, ttl_safety_margin_s=0.0),
    )
    provider = CacheWarmingProvider(inner, conversation_id="conv-forced", manager=manager)
    provider.notify_run_started()

    async for _ in provider.stream(
        [LLMMessage(role="user", content="hello")],
        system_prompt="sys",
        thinking_level="high",
    ):
        pass

    await asyncio.sleep(0.15)

    # 只发生真实请求，不安排预热（否则 off 会被 clamp 抬成 high 并额外计费）。
    assert inner.calls == [None]
    assert manager._warm is None
    assert manager._state == "inactive"
    assert "cannot be replayed" in manager._reason
    provider.notify_run_settled()
    manager.close()


async def test_provider_skips_warm_for_forced_model_with_explicit_off() -> None:
    """强制推理模型 + 显式 off：真实请求被 clamp 抬档，预热不得再发 off。"""
    forced = ModelCapabilities(
        context_window=200_000,
        max_output_tokens=8_192,
        supports_prompt_cache=True,
        is_reasoning_model=True,
        supports_parallel_tool_calls=True,
        supports_adaptive_thinking=False,
        supported_thinking_levels=("high",),
        pricing=PRICING,
        prompt_cache_ttl_short_s=1,
    )
    inner = FakeProvider(
        [Usage(input_tokens=5_000, cache_read_tokens=5_000, output_tokens=10)],
        capabilities=forced,
    )
    manager = SessionCacheManager(
        "conv-forced-off",
        policy=_fast_policy(ttl_ratio=0.1, ttl_safety_margin_s=0.0),
    )
    provider = CacheWarmingProvider(inner, conversation_id="conv-forced-off", manager=manager)
    provider.notify_run_started()

    async for _ in provider.stream(
        [LLMMessage(role="user", content="hello")],
        system_prompt="sys",
        thinking_level="off",
    ):
        pass

    await asyncio.sleep(0.15)

    # 真实请求的 off 会被 build_wire_request clamp 成 high，而预热走 max_tokens=1
    # 分支会强制发送 off：两者档位/缓存键不一致，且部分强制推理模型直接拒绝 off。
    # 因此该组合必须整体跳过预热，只发生真实请求。
    assert inner.calls == [None]
    assert inner.thinking_levels == ["off"]
    assert manager._warm is None
    assert manager._state == "inactive"
    assert "cannot be replayed" in manager._reason
    provider.notify_run_settled()
    manager.close()


async def test_provider_records_cache_miss_totals() -> None:
    inner = FakeProvider(
        [
            Usage(input_tokens=5_000, cache_read_tokens=5_000, output_tokens=10),
            Usage(input_tokens=8_000, output_tokens=10),
        ]
    )
    manager = SessionCacheManager("conv-miss", policy=_fast_policy(enabled=False))
    provider = CacheWarmingProvider(inner, conversation_id="conv-miss", manager=manager)

    async for _ in provider.stream([LLMMessage(role="user", content="first")]):
        pass
    async for _ in provider.stream([LLMMessage(role="user", content="second")]):
        pass

    assert manager.totals.missed_tokens == 8_000
    assert manager.totals.miss_count == 1
    assert manager.totals.missed_cost > 0
    assert manager.last_miss is not None
    assert manager.last_miss.model_changed is False


# ----------------------------------------------------------------------
# 统一保留档位：long 预热 TTL 与 1h 计费口径（#11/#18 整合）
# ----------------------------------------------------------------------
def _long_caps(*, long_ttl_s: int = 3600) -> ModelCapabilities:
    return ModelCapabilities(
        context_window=200_000,
        max_output_tokens=8_192,
        supports_prompt_cache=True,
        is_reasoning_model=False,
        supports_parallel_tool_calls=True,
        pricing=PRICING,
        prompt_cache_ttl_short_s=300,
        prompt_cache_ttl_long_s=long_ttl_s,
    )


async def test_provider_long_retention_schedules_one_hour_warm_ttl() -> None:
    """官方端点 + long 且模型支持 1h 时，预热按 3600s 调度，请求带 1h 标记并按 2× 计价。"""
    caps = _long_caps()
    inner = FakeProvider(
        [Usage(input_tokens=5_000, cache_read_tokens=5_000, output_tokens=10)],
        capabilities=caps,
        retention="long",
        base_url="https://api.anthropic.com",
    )
    manager = SessionCacheManager("conv-long")
    provider = CacheWarmingProvider(inner, conversation_id="conv-long", manager=manager)
    provider.notify_run_started()

    async for _ in provider.stream([LLMMessage(role="user", content="hello")], system_prompt="sys"):
        pass

    assert manager._warm is not None
    assert manager._warm.ttl_s == 3600.0

    # 真实请求与预热重放共用同一 config：long 档下缓存断点必须带 ttl="1h"。
    _url, _headers, payload = build_wire_request(
        protocol="anthropic",
        config=inner.config,
        model="fake-model",
        messages=[LLMMessage(role="user", content="hi", cache_breakpoint=True)],
        system_prompt="sys",
        capabilities=caps,
    )
    assert payload["system"][0]["cache_control"] == {"type": "ephemeral", "ttl": "1h"}

    # 预热成本同样走 1h 口径：子集按同档 input ×2，其余按普通缓存写单价。
    usage = Usage(cache_write_tokens=100, cache_write_1h_tokens=40)
    expected = 60 * PRICING.cache_write_per_token + 40 * (PRICING.input_per_token * 2)
    assert estimate_usage_cost(PRICING, usage) == pytest.approx(expected)

    provider.notify_run_settled()
    # 1h 预热不因进入空闲期被提前停掉：状态回到 idle 且调度仍按 3600s。
    assert manager._phase == "idle"
    manager.close()


async def test_provider_long_retention_on_third_party_proxy_falls_back_to_short() -> None:
    """第三方兼容代理不下发 1h（R4-P0-4），预热调度必须同步退回 short。"""
    caps = _long_caps()
    inner = FakeProvider(
        [Usage(input_tokens=5_000, cache_read_tokens=5_000, output_tokens=10)],
        capabilities=caps,
        retention="long",
        base_url="https://proxy.example.com/anthropic",
    )
    manager = SessionCacheManager("conv-long-proxy")
    provider = CacheWarmingProvider(inner, conversation_id="conv-long-proxy", manager=manager)
    provider.notify_run_started()

    async for _ in provider.stream([LLMMessage(role="user", content="hello")], system_prompt="sys"):
        pass

    assert manager._warm is not None
    assert manager._warm.ttl_s == 300.0
    assert manager._warm.cache_retention == "short"

    _url, headers, payload = build_wire_request(
        protocol="anthropic",
        config=inner.config,
        model="fake-model",
        messages=[LLMMessage(role="user", content="hi", cache_breakpoint=True)],
        system_prompt="sys",
        capabilities=caps,
    )
    assert "ttl" not in payload["system"][0]["cache_control"]
    assert "anthropic-beta" not in headers

    provider.notify_run_settled()
    manager.close()


async def test_provider_short_retention_keeps_short_warm_ttl() -> None:
    """默认 short 档行为不变：按 300s 调度，缓存断点不带 ttl。"""
    caps = _long_caps()
    inner = FakeProvider(
        [Usage(input_tokens=5_000, cache_read_tokens=5_000, output_tokens=10)],
        capabilities=caps,
        retention="short",
    )
    manager = SessionCacheManager("conv-short")
    provider = CacheWarmingProvider(inner, conversation_id="conv-short", manager=manager)
    provider.notify_run_started()

    async for _ in provider.stream([LLMMessage(role="user", content="hello")], system_prompt="sys"):
        pass

    assert manager._warm is not None
    assert manager._warm.ttl_s == 300.0

    _url, _headers, payload = build_wire_request(
        protocol="anthropic",
        config=inner.config,
        model="fake-model",
        messages=[LLMMessage(role="user", content="hi", cache_breakpoint=True)],
        system_prompt="sys",
        capabilities=caps,
    )
    assert payload["system"][0]["cache_control"] == {"type": "ephemeral"}

    provider.notify_run_settled()
    manager.close()


async def test_provider_long_retention_without_long_ttl_falls_back_to_short() -> None:
    """配置 long 但模型未声明 1h TTL 时，预热仍按 short 调度，不能盲按 1h 排程。"""
    caps = _long_caps(long_ttl_s=0)
    inner = FakeProvider(
        [Usage(input_tokens=5_000, cache_read_tokens=5_000, output_tokens=10)],
        capabilities=caps,
        retention="long",
    )
    manager = SessionCacheManager("conv-long-unsupported")
    provider = CacheWarmingProvider(inner, conversation_id="conv-long-unsupported", manager=manager)
    provider.notify_run_started()

    async for _ in provider.stream([LLMMessage(role="user", content="hello")], system_prompt="sys"):
        pass

    assert manager._warm is not None
    assert manager._warm.ttl_s == 300.0

    provider.notify_run_settled()
    manager.close()


def test_registry_reads_switch_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import settings

    monkeypatch.setattr(settings, "agent_prompt_cache_warming", False)
    manager = get_cache_manager("conv-settings")
    assert manager is not None
    assert manager.policy.enabled is False
    assert cache_stats_for("conv-settings") == {
        "cache_miss_tokens": 0,
        "cache_miss_cost_usd": 0.0,
        "cache_miss_count": 0,
        "cache_warm_count": 0,
        "cache_warm_cost_usd": 0.0,
    }
    assert cache_stats_for("missing") is None


# ----------------------------------------------------------------------
# 会话关闭生命周期 / 注册表淘汰
# ----------------------------------------------------------------------
async def test_close_cache_manager_cancels_scheduled_and_evicts_registry() -> None:
    recorder = ReplayRecorder()
    manager = get_cache_manager("conv-close")
    assert manager is not None
    manager.policy = _fast_policy()
    manager.begin_run()
    manager.record_request(_warm_request(recorder, ttl_s=5.0), Usage())
    assert manager.status["state"] == "scheduled"

    assert close_cache_manager("conv-close") is True
    assert get_cache_manager("conv-close", create=False) is None
    assert manager.status["state"] == "inactive"
    await asyncio.sleep(0.05)
    assert recorder.calls == []


async def test_close_cache_manager_aborts_in_flight_warm() -> None:
    started = asyncio.Event()
    cancelled = asyncio.Event()

    async def _blocking_replay(
        warm: WarmRequest, abort_event: asyncio.Event
    ) -> AsyncIterator[StreamEvent]:
        started.set()
        try:
            await asyncio.sleep(10)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        yield StreamEnd(  # pragma: no cover - 正常路径不会走到
            message=AgentMessage.assistant(text="ok"),
            usage=Usage(output_tokens=1),
            stop_reason="stop",
            model="fake",
        )

    manager = get_cache_manager("conv-inflight")
    assert manager is not None
    manager.policy = _fast_policy()
    manager.begin_run()
    manager.record_request(_warm_request(_blocking_replay, ttl_s=0.1), Usage())

    await asyncio.wait_for(started.wait(), timeout=2.0)
    assert manager.status["state"] == "refreshing"

    assert close_cache_manager("conv-inflight") is True
    await asyncio.wait_for(cancelled.wait(), timeout=2.0)
    assert get_cache_manager("conv-inflight", create=False) is None


async def test_closed_manager_never_resurrects_warm_from_inflight_stream() -> None:
    """已关闭 manager 在在途流收尾调用 record_request 时不得复活孤儿预热。"""
    recorder = ReplayRecorder()
    manager = SessionCacheManager(
        "conv-closed-resurrect",
        policy=_fast_policy(ttl_ratio=0.1),
    )
    manager.begin_run()
    manager.close()

    # 在途流收尾（例如会话归档后 finally 中的 record_request）传入旧请求。
    result = manager.record_request(_warm_request(recorder, ttl_s=1.0), Usage())
    assert result is None
    assert manager._scheduled_task is None
    assert manager._warm is None
    assert manager.status["state"] == "inactive"

    await asyncio.sleep(0.15)
    assert recorder.calls == []
    assert manager.totals.warm_count == 0


async def test_close_manager_terminal_state_blocks_all_schedule_entries() -> None:
    """close() 后 begin_run/end_run/record_request/_schedule 均不得调度预热。"""
    recorder = ReplayRecorder()
    manager = SessionCacheManager(
        "conv-terminal",
        policy=_fast_policy(ttl_ratio=0.1),
    )
    manager.close()

    manager.begin_run()
    manager.end_run()
    manager.record_request(_warm_request(recorder, ttl_s=1.0), Usage())
    manager._schedule()

    assert manager._scheduled_task is None
    await asyncio.sleep(0.15)
    assert recorder.calls == []


def test_registry_evicts_oldest_idle_manager_at_capacity(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent.cache import warmer as warmer_module

    monkeypatch.setattr(warmer_module, "MAX_CACHE_MANAGERS", 2)
    first = get_cache_manager("conv-oldest")
    second = get_cache_manager("conv-second")
    third = get_cache_manager("conv-third")

    assert first is not None and second is not None and third is not None
    assert warmer_module._MANAGERS.get("conv-oldest") is None
    assert set(warmer_module._MANAGERS) == {"conv-second", "conv-third"}


def test_registry_never_evicts_manager_with_active_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.agent.cache import warmer as warmer_module

    monkeypatch.setattr(warmer_module, "MAX_CACHE_MANAGERS", 2)
    busy = get_cache_manager("conv-busy")
    idle = get_cache_manager("conv-idle")
    assert busy is not None and idle is not None
    busy.begin_run()  # 有运行中的 Agent：即使最老也不应被淘汰

    get_cache_manager("conv-new")

    assert warmer_module._MANAGERS.get("conv-busy") is busy
    assert warmer_module._MANAGERS.get("conv-idle") is None
    busy.end_run()


async def test_conversation_cleanup_closes_cache_manager() -> None:
    from app.services.chat.persist import _abort_conversation_runtime

    manager = get_cache_manager("conv-cleanup")
    assert manager is not None
    manager.policy = _fast_policy()
    manager.begin_run()
    manager.record_request(_warm_request(ReplayRecorder(), ttl_s=5.0), Usage())

    await _abort_conversation_runtime("conv-cleanup")

    assert get_cache_manager("conv-cleanup", create=False) is None


async def test_archive_conversation_closes_cache_manager(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.services.chat import persist

    manager = get_cache_manager("conv-archive")
    assert manager is not None

    class _FakeConversation:
        def __init__(self, workspace_id: uuid.UUID) -> None:
            self.workspace_id = workspace_id
            self.archived_at = None

    workspace_id = uuid.uuid4()
    conversation = _FakeConversation(workspace_id)

    class _FakeDB:
        async def get(self, _model: Any, _key: Any) -> _FakeConversation:
            return conversation

        async def commit(self) -> None:
            return None

        async def refresh(self, _item: Any) -> None:
            return None

    monkeypatch.setattr(persist, "_conversation_out", lambda item: item)

    result = await persist.set_conversation_archived(
        _FakeDB(), workspace_id, uuid.UUID("11111111-1111-1111-1111-111111111111"), True
    )

    assert result is conversation
    assert get_cache_manager("11111111-1111-1111-1111-111111111111", create=False) is None


# ----------------------------------------------------------------------
# long TTL / model_changed 成本口径 / settings 透传
# ----------------------------------------------------------------------
def test_long_ttl_requires_explicit_long_cache_write() -> None:
    caps = ModelCapabilities(
        context_window=200_000,
        max_output_tokens=8_192,
        supports_prompt_cache=True,
        is_reasoning_model=False,
        supports_parallel_tool_calls=True,
        prompt_cache_ttl_short_s=300,
        prompt_cache_ttl_long_s=3600,
    )
    assert prompt_cache_ttl_seconds(caps, "long") == 3600
    # 未实际写入 1h 缓存断点时，预热仍按 short 档调度。
    assert prompt_cache_retention_for_request(caps) == "short"
    assert prompt_cache_retention_for_request(caps, long_cache_written=True) == "long"

    no_long = ModelCapabilities(
        context_window=200_000,
        max_output_tokens=8_192,
        supports_prompt_cache=True,
        is_reasoning_model=False,
        supports_parallel_tool_calls=True,
        prompt_cache_ttl_short_s=300,
    )
    assert prompt_cache_retention_for_request(no_long, long_cache_written=True) == "short"


def test_model_changed_miss_is_flagged_but_not_counted_as_waste() -> None:
    manager = SessionCacheManager("conv-switch", policy=_fast_policy(enabled=False))
    manager.record_request(
        _warm_request(ReplayRecorder(), ttl_s=None, prompt_tokens=10_000),
        Usage(input_tokens=5_000, cache_read_tokens=5_000),
    )
    switched = WarmRequest(
        messages=(),
        replay=ReplayRecorder(),
        prompt_tokens=8_000,
        pricing=PRICING,
        model_key="openai/gpt-4.1",
        replayable=True,
    )
    miss = manager.record_request(switched, Usage(input_tokens=8_000))

    assert miss is not None
    assert miss.model_changed is True
    assert miss.counts_as_waste is False
    assert manager.last_miss is miss
    assert manager.totals.miss_count == 0
    assert manager.totals.missed_tokens == 0
    assert manager.totals.missed_cost == 0.0


async def test_official_preset_without_pricing_never_warms() -> None:
    inner = FakeProvider(
        [Usage(input_tokens=5_000, cache_read_tokens=5_000, output_tokens=10)],
        ttl_s=300,
        pricing=None,
    )
    manager = SessionCacheManager("conv-nopricing", policy=_fast_policy())
    provider = CacheWarmingProvider(inner, conversation_id="conv-nopricing", manager=manager)
    provider.notify_run_started()

    async for _ in provider.stream([LLMMessage(role="user", content="hello")]):
        pass
    await asyncio.sleep(0.05)

    assert inner.calls == [None]
    assert manager.status["state"] == "inactive"
    assert manager.status["reason"] == "cache economics unavailable"
    provider.notify_run_settled()
    manager.close()


def test_registry_reads_min_savings_from_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core.config import settings

    monkeypatch.setattr(settings, "agent_prompt_cache_warming_min_savings_usd", 1.25)
    manager = get_cache_manager("conv-min-savings")
    assert manager is not None
    assert manager.policy.minimum_expected_savings_usd == pytest.approx(1.25)


def test_official_anthropic_preset_has_ttl_but_no_pricing() -> None:
    clear_live_models_cache()
    provider = HttpModelProvider(config=_config("anthropic", "claude-sonnet-4-5", "anthropic"))
    caps = provider.capabilities_for("chat")
    assert prompt_cache_ttl_seconds(caps) == 300
    # 官方预设没有 pricing 元数据：经济学不可得，预热自动停用（端到端降级）。
    assert caps.pricing is None


def test_stop_releases_message_snapshot() -> None:
    manager = SessionCacheManager(
        "conv-release", policy=_fast_policy(minimum_expected_savings_usd=10.0)
    )
    manager.record_request(_warm_request(ReplayRecorder(), ttl_s=0.1), Usage())

    assert manager.has_snapshot is False  # 不划算而终止后立即释放完整消息快照
    manager.close()
    assert manager.has_snapshot is False


def test_registry_logs_capacity_pressure_when_all_active(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    import logging

    from app.agent.cache import warmer as warmer_module

    monkeypatch.setattr(warmer_module, "MAX_CACHE_MANAGERS", 2)
    caplog.set_level(logging.DEBUG, logger="app.agent.cache.warmer")

    busy_first = get_cache_manager("conv-pressure-1")
    busy_second = get_cache_manager("conv-pressure-2")
    assert busy_first is not None and busy_second is not None
    busy_first.begin_run()
    busy_second.begin_run()

    third = get_cache_manager("conv-pressure-3")

    assert third is not None
    # 全部活跃时无法淘汰，接受临时超限，但必须留下可观测日志。
    assert len(warmer_module._MANAGERS) == 3
    assert "容量压力" in caplog.text
    busy_first.end_run()
    busy_second.end_run()


# ----------------------------------------------------------------------
# S2-P2-1：并发竞态、失败熔断与优雅退出
# ----------------------------------------------------------------------
async def test_warm_once_finally_keeps_new_abort_event_on_cancel_race() -> None:
    """_warm_once 收尾时若 _abort_event 已被新任务替换，不得误清新任务句柄。

    真实时序：旧预热任务在等待 request_lock 时被取消，而新预热任务已经接管
    并写入自己的 abort 事件；旧任务的 finally 只能清理自己持有的旧句柄。
    """
    manager = SessionCacheManager("conv-race", policy=_fast_policy())
    started = asyncio.Event()
    release = asyncio.Event()
    captured: dict[str, asyncio.Event] = {}

    async def replay(warm: WarmRequest, abort_event: asyncio.Event) -> AsyncIterator[StreamEvent]:
        captured["abort"] = abort_event
        started.set()
        await release.wait()
        yield StreamEnd(
            message=AgentMessage.assistant(text="ok"),
            usage=Usage(input_tokens=0, output_tokens=1, cache_read_tokens=warm.prompt_tokens),
            stop_reason="stop",
            model="fake",
        )

    async def _wait_until(predicate) -> None:
        for _ in range(200):
            if predicate():
                return
            await asyncio.sleep(0.01)
        raise AssertionError("等待条件超时")

    manager._warm = _warm_request(replay)
    # 模拟真实请求持锁：旧任务的 _warm_once 在拿到 request_lock 前被取消。
    await manager.request_lock.acquire()
    old_task = asyncio.create_task(manager._warm_once(manager._generation))
    await _wait_until(lambda: manager._abort_event is not None)
    old_abort = manager._abort_event

    # 新任务接管：generation 递增后启动新一轮 _warm_once，写入新的 abort 事件。
    manager._generation += 1
    new_task = asyncio.create_task(manager._warm_once(manager._generation))
    await _wait_until(lambda: manager._abort_event is not old_abort)
    new_abort = manager._abort_event
    assert new_abort is not None and new_abort is not old_abort

    # 取消旧任务并等待其收尾：finally 不得清掉新任务的句柄与在途标志。
    old_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await old_task
    assert manager._abort_event is new_abort
    assert manager._warm_in_flight is True

    # 释放锁后新任务进入重放，拿到的必须是自己那份 abort 事件。
    manager._warm = None  # 本轮收尾后不再调度下一轮
    manager.request_lock.release()
    await asyncio.wait_for(started.wait(), timeout=2.0)
    assert captured["abort"] is new_abort
    release.set()
    await asyncio.wait_for(new_task, timeout=2.0)
    assert manager._abort_event is None
    manager.close()


async def test_warm_once_circuit_breaks_on_non_retryable_stream_error() -> None:
    """401/403/400 等不可重试错误触发熔断，不再按 TTL 继续调度。"""
    calls = 0

    async def unauthorized(
        warm: WarmRequest, abort_event: asyncio.Event
    ) -> AsyncIterator[StreamEvent]:
        nonlocal calls
        calls += 1
        yield StreamError(error="LLM HTTP 401: invalid api key", status_code=401, retryable=False)

    manager = SessionCacheManager("conv-circuit-401", policy=_fast_policy())
    manager.begin_run()
    manager.record_request(_warm_request(unauthorized, ttl_s=0.2), Usage())

    for _ in range(100):
        if calls:
            break
        await asyncio.sleep(0.01)
    await asyncio.sleep(0.1)
    assert calls == 1
    assert manager._circuit_open is True
    assert manager.status["state"] == "inactive"
    assert "non-retryable stream error" in manager.status["reason"]
    manager.close()


async def test_warm_once_circuit_breaks_after_consecutive_failures() -> None:
    """连续失败达到阈值后熔断，阻止无限重放。"""
    calls = 0

    async def failing(warm: WarmRequest, abort_event: asyncio.Event) -> AsyncIterator[StreamEvent]:
        nonlocal calls
        calls += 1
        yield StreamError(error="temporary provider failure", retryable=True)

    manager = SessionCacheManager("conv-circuit-fail", policy=_fast_policy())
    manager.begin_run()
    manager.record_request(_warm_request(failing, ttl_s=0.1), Usage())

    for _ in range(100):
        if manager._circuit_open:
            break
        await asyncio.sleep(0.01)
    assert calls == MAX_CONSECUTIVE_WARM_FAILURES
    assert manager._circuit_open is True
    manager.close()


async def test_record_request_resets_circuit_breaker() -> None:
    """真实请求成功后熔断复位，下一轮恢复预热。"""
    outcomes = iter(
        [
            StreamError(error="bad request", status_code=400, retryable=False),
            StreamEnd(
                message=AgentMessage.assistant(text="ok"),
                usage=Usage(input_tokens=0, output_tokens=1),
                stop_reason="stop",
                model="fake",
            ),
        ]
    )

    async def flaky(warm: WarmRequest, abort_event: asyncio.Event) -> AsyncIterator[StreamEvent]:
        yield next(outcomes)

    manager = SessionCacheManager("conv-circuit-reset", policy=_fast_policy())
    manager.begin_run()
    manager.record_request(_warm_request(flaky, ttl_s=0.1), Usage())
    for _ in range(100):
        if manager._circuit_open:
            break
        await asyncio.sleep(0.01)
    assert manager._circuit_open is True

    # 真实请求成功：熔断复位，允许再次预热。
    manager.record_request(_warm_request(ReplayRecorder(), ttl_s=3), Usage())
    assert manager._circuit_open is False
    assert manager._consecutive_failures == 0
    manager.close()


async def test_areset_cache_managers_waits_for_inflight_tasks() -> None:
    """优雅退出：areset 取消并等待所有在途预热任务退出。"""
    from app.agent.cache import areset_cache_managers
    from app.agent.cache import warmer as warmer_module

    entered = asyncio.Event()
    release = asyncio.Event()

    async def slow_replay(
        warm: WarmRequest, abort_event: asyncio.Event
    ) -> AsyncIterator[StreamEvent]:
        entered.set()
        await release.wait()
        yield StreamEnd(
            message=AgentMessage.assistant(text="ok"),
            usage=Usage(),
            stop_reason="stop",
            model="fake",
        )

    manager = SessionCacheManager("conv-shutdown", policy=_fast_policy())
    warmer_module._MANAGERS["conv-shutdown"] = manager
    manager.record_request(_warm_request(slow_replay, ttl_s=0.1), Usage())

    for _ in range(100):
        if entered.is_set():
            break
        await asyncio.sleep(0.01)
    assert entered.is_set()

    task = manager._scheduled_task
    assert task is not None and not task.done()

    # areset 取消在途任务并等待其退出：不等 release，取消会中断 replay 的 wait。
    await asyncio.wait_for(areset_cache_managers(), timeout=1.0)
    assert task.done()
    assert manager._warm_in_flight is False
    assert "conv-shutdown" not in warmer_module._MANAGERS
    release.set()  # 释放 replay 事件，避免残留协程警告
