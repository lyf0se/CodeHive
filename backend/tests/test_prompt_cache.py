"""Prompt Cache 生命周期管理（审计 #26）单元测试。

覆盖：模型目录 TTL 元数据、90% 调度与安全余量、预期节省门槛、
maxTokens:1 重放、取消/互斥，以及缓存失配归因的噪声下限与成本换算。
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator

import pytest

from app.agent.cache import (
    CacheWarmingPolicy,
    CacheWarmingProvider,
    PreviousRequest,
    SessionCacheManager,
    WarmRequest,
    cache_stats_for,
    detect_cache_miss,
    evaluate_cache_warming,
    get_cache_manager,
    is_cache_warming_replayable,
    next_previous_request,
    reset_cache_managers,
)
from app.ai.capabilities import (
    ModelCapabilities,
    ModelPricing,
    prompt_cache_ttl_seconds,
    resolve_capabilities,
)
from app.ai.catalog import get_llm_provider
from app.ai.model_directory import _parse_live_model_items, clear_live_models_cache
from app.ai.runtime import AIConfig
from app.ai.stream import HttpModelProvider, ModelProvider
from app.ai.types import AgentMessage, LLMMessage, StreamEnd, StreamEvent, Usage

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
    provider: str = "anthropic", model: str = "claude-sonnet-4-5", protocol: str = "anthropic"
) -> AIConfig:
    return AIConfig(
        llm_provider=provider,
        llm_base_url="https://api.example.com/v1",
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
        capabilities: ModelCapabilities | None = None,
    ) -> None:
        self.usages = list(usages)
        self.calls: list[int | None] = []
        self._capabilities = capabilities or ModelCapabilities(
            context_window=200_000,
            max_output_tokens=8_192,
            supports_prompt_cache=True,
            is_reasoning_model=False,
            supports_parallel_tool_calls=True,
            pricing=PRICING,
            prompt_cache_ttl_short_s=ttl_s,
        )

    def capabilities_for(self, role: str | None = None) -> ModelCapabilities:
        return self._capabilities

    def model_for(self, role: str | None = None) -> str:
        return "fake-model"

    @property
    def config(self) -> AIConfig:
        return _config("anthropic", "fake-model", "openai")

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
    assert manager.totals.warm_count == 1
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
