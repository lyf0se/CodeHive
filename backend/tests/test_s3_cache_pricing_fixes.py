"""S3 二次审查缓存/计价修复回归测试（P1-8 / P1-9 / P1-10 / P2）。

覆盖 long TTL 调度存活、long 档协议门控、网关 TTL 透传、部分答案只落
本轮增量、1h/阶梯/service_tier 计价口径一致，以及跨请求累计统计续传。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from types import SimpleNamespace

import pytest

from app.agent.bridge import chat_adapter
from app.agent.cache import (
    CacheWarmingPolicy,
    PreviousRequest,
    SessionCacheManager,
    WarmRequest,
    detect_cache_miss,
    evaluate_cache_warming,
)
from app.agent.cache.provider import _long_cache_active
from app.ai.capabilities import (
    ModelCapabilities,
    ModelPricing,
    PricingTier,
)
from app.ai.gateway import LLMGateway
from app.ai.protocols import parse_stream_event
from app.ai.runtime import AIConfig
from app.ai.types import AgentMessage, StreamEnd, StreamEvent, Usage
from app.services.chat.prepare import _carry_cumulative_stats
from app.services.chat.types import PreparedChat

PRICING = ModelPricing(
    input_per_token=1e-5,
    output_per_token=1e-5,
    cache_read_per_token=1e-7,
    cache_write_per_token=1.25e-5,
)

# 阶梯价：请求总输入 >200k 时整单切到高档，且 1h 写单价随档位切换。
TIERED_PRICING = ModelPricing(
    input_per_token=1e-6,
    output_per_token=2e-6,
    cache_read_per_token=1e-7,
    cache_write_per_token=5e-6,
    cache_write_1h_per_token=2e-6,
    tiers=(
        PricingTier(
            input_tokens_above=200_000,
            input_per_token=2e-6,
            output_per_token=4e-6,
            cache_read_per_token=2e-7,
            cache_write_per_token=6e-6,
            cache_write_1h_per_token=3e-6,
        ),
    ),
)


def _config(
    *,
    provider: str = "anthropic",
    protocol: str = "anthropic",
    model: str = "claude-sonnet-4-5",
    retention: str = "short",
    profile_id: str = "",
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
        llm_cache_retention=retention,
        llm_profile_id=profile_id,
    )


class _RecordingReplay:
    def __init__(self) -> None:
        self.calls = 0

    async def __call__(
        self, warm: WarmRequest, abort_event: asyncio.Event
    ) -> AsyncIterator[StreamEvent]:
        self.calls += 1
        yield StreamEnd(
            message=AgentMessage.assistant(text="ok"),
            usage=Usage(output_tokens=1),
            stop_reason="stop",
            model="fake",
        )


def _warm_request(
    replay,
    *,
    ttl_s: float,
    prompt_tokens: int = 50_000,
    retention: str = "short",
    service_tier: str = "",
) -> WarmRequest:
    return WarmRequest(
        messages=(),
        replay=replay,
        ttl_s=ttl_s,
        prompt_tokens=prompt_tokens,
        pricing=PRICING,
        cache_retention=retention,
        service_tier=service_tier,
        model_key="anthropic/claude-sonnet-4-5",
        replayable=True,
    )


def _long_caps() -> ModelCapabilities:
    return ModelCapabilities(
        context_window=200_000,
        max_output_tokens=8_192,
        supports_prompt_cache=True,
        is_reasoning_model=False,
        supports_parallel_tool_calls=True,
        pricing=PRICING,
        prompt_cache_ttl_short_s=300,
        prompt_cache_ttl_long_s=3600,
    )


# ----------------------------------------------------------------------
# P1-8：long TTL 与空闲 max_age 冲突
# ----------------------------------------------------------------------
def test_long_ttl_derives_idle_max_age_beyond_ttl() -> None:
    policy = CacheWarmingPolicy()
    assert policy.max_age_s("idle", 3600) >= 3600
    # short 档保持原有空闲 30 分钟上限，不因传入 TTL 而被放大。
    assert policy.max_age_s("idle", 300) == policy.idle_max_age_s
    assert policy.max_age_s("streaming", 3600) >= 3600


async def test_long_ttl_warm_survives_idle_phase_scheduling() -> None:
    """idle 相位下 1h 缓存按 54 分钟排程时不能被 30 分钟上限立即终止。"""
    manager = SessionCacheManager(
        "conv-long-idle",
        policy=CacheWarmingPolicy(
            minimum_expected_savings_usd=0.0,
            idle_continuation_probability=1.0,
        ),
    )
    replay = _RecordingReplay()
    # 不调用 begin_run：保持 idle 相位。
    manager.record_request(
        _warm_request(replay, ttl_s=3600, retention="long"),
        Usage(input_tokens=5_000, cache_read_tokens=45_000),
    )

    assert manager.status["state"] == "scheduled"
    assert manager._next_warm_at is not None
    # long TTL 的排程点为 TTL 90%（3240s），必须已被接受。
    assert manager._next_warm_at - manager._chain_started_at == pytest.approx(3240.0)
    assert manager.status["reason"] == ""
    manager.close()


async def test_short_ttl_idle_scheduling_is_unchanged() -> None:
    manager = SessionCacheManager(
        "conv-short-idle",
        policy=CacheWarmingPolicy(
            minimum_expected_savings_usd=0.0,
            idle_continuation_probability=1.0,
        ),
    )
    replay = _RecordingReplay()
    manager.record_request(
        _warm_request(replay, ttl_s=300, retention="short"),
        Usage(input_tokens=5_000, cache_read_tokens=45_000),
    )

    assert manager.status["state"] == "scheduled"
    assert manager._next_warm_at - manager._chain_started_at == pytest.approx(270.0)
    manager.close()


# ----------------------------------------------------------------------
# P1-9：long 档协议门控与网关 TTL 透传
# ----------------------------------------------------------------------
def test_long_cache_active_requires_anthropic_and_cache_support() -> None:
    caps = _long_caps()
    official = replace(_config(retention="long"), llm_base_url="https://api.anthropic.com")
    assert _long_cache_active(official, caps) is True
    # 非官方第三方代理即使 anthropic 协议 + long，也不得按 1h 排程（R4-P0-4）。
    assert _long_cache_active(_config(retention="long"), caps) is False
    # 非 Anthropic 协议即使目录声明 1h TTL，也不得按 54 分钟排程。
    assert (
        _long_cache_active(
            replace(
                _config(protocol="openai", retention="long"),
                llm_base_url="https://api.anthropic.com",
            ),
            caps,
        )
        is False
    )
    assert (
        _long_cache_active(
            replace(
                _config(protocol="responses", retention="long"),
                llm_base_url="https://api.anthropic.com",
            ),
            caps,
        )
        is False
    )
    # 模型不支持 Prompt Cache 时同样回退 short。
    assert _long_cache_active(official, replace(caps, supports_prompt_cache=False)) is False
    assert _long_cache_active(replace(official, llm_cache_retention="short"), caps) is False


def test_gateway_capabilities_passes_live_prompt_cache_ttl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """网关路径必须透传实时目录 TTL，否则 long 档 1h 缓存无法生效。"""
    from app.ai import model_directory

    monkeypatch.setattr(
        model_directory,
        "get_cached_live_models",
        lambda: {
            "profile-1": [
                {
                    "model_id": "claude-sonnet-4-5",
                    "prompt_cache_ttl_short_s": 120,
                    "prompt_cache_ttl_long_s": 7200,
                }
            ]
        },
    )
    gateway = LLMGateway(_config(profile_id="profile-1", retention="long"))
    caps = gateway.capabilities_for()

    assert caps.prompt_cache_ttl_short_s == 120
    assert caps.prompt_cache_ttl_long_s == 7200


def test_gateway_capabilities_falls_back_to_preset_ttl(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.ai import model_directory

    monkeypatch.setattr(model_directory, "get_cached_live_models", lambda: {})
    gateway = LLMGateway(_config(profile_id="", retention="long"))
    caps = gateway.capabilities_for()

    assert caps.prompt_cache_ttl_short_s == 300
    assert caps.prompt_cache_ttl_long_s == 3600


def test_gateway_wire_emits_one_hour_cache_control(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LLMGateway 在官方端点走 long 档时必须真正带 ttl=1h 缓存断点；第三方代理不得下发。"""
    from app.ai import model_directory

    monkeypatch.setattr(
        model_directory,
        "get_cached_live_models",
        lambda: {
            "profile-1": [
                {
                    "model_id": "claude-sonnet-4-5",
                    "prompt_cache_ttl_short_s": 300,
                    "prompt_cache_ttl_long_s": 3600,
                }
            ]
        },
    )
    official_gateway = LLMGateway(
        replace(
            _config(profile_id="profile-1", retention="long"),
            llm_base_url="https://api.anthropic.com",
        )
    )
    wire = official_gateway._wire(
        messages=[{"role": "system", "content": "SYS"}, {"role": "user", "content": "hi"}],
        model="claude-sonnet-4-5",
        temperature=0.0,
        max_tokens=16,
        stream=False,
        capabilities=official_gateway.capabilities_for(),
    )

    assert wire.payload["system"][0]["cache_control"] == {
        "type": "ephemeral",
        "ttl": "1h",
    }
    assert wire.headers["anthropic-beta"] == "extended-cache-ttl-2025-04-11"

    # 第三方兼容端点：不得下发 ttl=1h，也不得追加官方 beta 头（R4-P0-4）。
    proxy_gateway = LLMGateway(_config(profile_id="profile-1", retention="long"))
    proxy_wire = proxy_gateway._wire(
        messages=[{"role": "system", "content": "SYS"}, {"role": "user", "content": "hi"}],
        model="claude-sonnet-4-5",
        temperature=0.0,
        max_tokens=16,
        stream=False,
        capabilities=proxy_gateway.capabilities_for(),
    )
    assert "ttl" not in proxy_wire.payload["system"][0]["cache_control"]
    assert "anthropic-beta" not in proxy_wire.headers


# ----------------------------------------------------------------------
# P1-10：1h 写单价 / >200k 阶梯 / service_tier 口径一致
# ----------------------------------------------------------------------
def test_evaluate_cache_warming_long_uses_tier_1h_rate_and_service_tier() -> None:
    decision = evaluate_cache_warming(
        210_000,
        TIERED_PRICING,
        "streaming",
        CacheWarmingPolicy(minimum_expected_savings_usd=0.0),
        cache_retention="long",
        service_tier="flex",
    )

    # >200k 命中高档后叠加 flex 0.5 倍：read=1e-7，1h 写=1.5e-6，输出=2e-6。
    cache_hit_cost = 210_000 * 1e-7
    miss_cost = 210_000 * (1.5e-6 - 1e-7)
    warm_cost = cache_hit_cost + 2e-6
    assert decision.miss_cost == pytest.approx(miss_cost)
    assert decision.warm_cost == pytest.approx(warm_cost)
    assert decision.expected_savings == pytest.approx(miss_cost - warm_cost)

    short_decision = evaluate_cache_warming(
        210_000,
        TIERED_PRICING,
        "streaming",
        cache_retention="short",
        service_tier="flex",
    )
    # short 档按普通缓存写 3e-6 估算，收益仍高于 long 的 1.5e-6 写价。
    assert short_decision.miss_cost > decision.miss_cost


def test_detect_cache_miss_matches_tier_1h_and_service_tier() -> None:
    previous = PreviousRequest(
        prompt_tokens=200_000,
        model_key="anthropic/claude-sonnet-4-5",
        timestamp=1_000.0,
        reported_cache=True,
    )
    usage = Usage(
        input_tokens=150_000,
        cache_read_tokens=40_000,
        cache_write_tokens=20_000,
        cache_write_1h_tokens=10_000,
        output_tokens=10,
        service_tier="flex",
    )
    miss = detect_cache_miss(
        previous,
        usage=usage,
        pricing=TIERED_PRICING,
        model_key="anthropic/claude-sonnet-4-5",
        timestamp=1_100.0,
    )

    assert miss is not None
    # 总输入 210k > 200k，整单切到高档并叠加 flex 0.5 倍。
    paid_tokens = 150_000 + 20_000
    paid_cost = 150_000 * 1e-6 + 10_000 * 3e-6 + 10_000 * 1.5e-6  # 短写 10k；1h 写 10k
    expected = 160_000 * max(0.0, paid_cost / paid_tokens - 1e-7)
    assert miss.missed_tokens == 160_000
    assert miss.missed_cost == pytest.approx(expected)

    # service_tier 倍率对“多付单价”同步生效：flex 的失配成本是默认档的一半。
    baseline = detect_cache_miss(
        previous,
        usage=replace(usage, service_tier=""),
        pricing=TIERED_PRICING,
        model_key="anthropic/claude-sonnet-4-5",
        timestamp=1_100.0,
    )
    assert baseline is not None
    assert miss.missed_cost == pytest.approx(baseline.missed_cost * 0.5)


# ----------------------------------------------------------------------
# P1-10：部分答案只落本轮增量
# ----------------------------------------------------------------------
def test_turn_usage_stats_contains_only_incremental_fields() -> None:
    stats = chat_adapter._turn_usage_stats(
        tokens_in=10,
        tokens_out=3,
        cache_read_tokens=5,
        cache_write_tokens=2,
        cost_usd=0.25,
    )
    assert stats == {
        "turn_tokens_in": 10,
        "turn_tokens_out": 3,
        "turn_usage": True,
        "turn_cache_read_tokens": 5,
        "turn_cache_write_tokens": 2,
        "turn_cost_usd": 0.25,
    }
    assert not {"tokens_in", "tokens_out", "cost_usd", "total"} & set(stats)

    empty = chat_adapter._turn_usage_stats()
    assert empty == {"turn_tokens_in": 0, "turn_tokens_out": 0, "turn_usage": False}
    assert "turn_cache_read_tokens" not in empty


async def test_persist_partial_answer_uses_turn_stats_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """断流部分落库不得带入会话累计 tokens，且必须保留本轮 cache/cost。"""
    captured: dict[str, object] = {}

    class _FakeSession:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args: object) -> bool:
            return False

    async def _fake_save(session, conversation_id, content, citations, stats, **kwargs):
        captured["stats"] = dict(stats)
        captured["content"] = content
        captured["context_stats"] = kwargs.get("context_stats")
        return SimpleNamespace(id=uuid.uuid4())

    monkeypatch.setattr(chat_adapter, "SessionLocal", lambda: _FakeSession())
    monkeypatch.setattr(chat_adapter, "_save_assistant_db", _fake_save)

    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=None,
        citations=[],
        hits=[],
        messages=[],
        injection_warnings=[],
        context_stats={
            "tokens_in": 99_999,
            "tokens_out": 88_888,
            "cache_read_tokens": 7_777,
            "cost_usd": 1.25,
            "total": 12_345,
        },
    )
    await chat_adapter._persist_partial_answer(
        prepared,
        "半截回答",
        [],
        False,
        turn_tokens_in=11,
        turn_tokens_out=7,
        turn_cache_read_tokens=3,
        turn_cache_write_tokens=2,
        turn_cost_usd=0.125,
    )

    stats = captured["stats"]
    assert isinstance(stats, dict)
    assert stats["turn_tokens_in"] == 11
    assert stats["turn_tokens_out"] == 7
    assert stats["turn_cache_read_tokens"] == 3
    assert stats["turn_cache_write_tokens"] == 2
    assert stats["turn_cost_usd"] == pytest.approx(0.125)
    # 会话累计字段不得混入消息级统计，避免 follow_up 重复计入。
    assert "tokens_in" not in stats
    assert "tokens_out" not in stats
    assert "cost_usd" not in stats
    assert "total" not in stats
    assert "连接中断" in str(captured["content"])
    # 会话累计统计必须用 prepared 的完整口径单独更新，不能被部分答案的
    # turn_* 增量覆盖，也不能停留在上一轮（R4-P1-5）。
    context_stats = captured["context_stats"]
    assert isinstance(context_stats, dict)
    assert context_stats["tokens_in"] == 99_999
    assert context_stats["tokens_out"] == 88_888
    assert context_stats["cost_usd"] == pytest.approx(1.25)


# ----------------------------------------------------------------------
# P2：跨请求累计统计续传
# ----------------------------------------------------------------------
def test_carry_cumulative_stats_preserves_usage_and_cost() -> None:
    prev = {
        "tokens_in": 1_000,
        "tokens_out": 200,
        "cache_read_tokens": 300,
        "cache_write_tokens": 40,
        "cache_write_1h_tokens": 10,
        "cache_miss_tokens": 50,
        "cache_miss_count": 2,
        "cache_warm_count": 3,
        "cost_usd": 1.23456789,
        "cache_miss_cost_usd": 0.02,
        "cache_warm_cost_usd": 0.03,
        # 非累计字段不得续传，必须保留本轮新估算。
        "total": 777,
        "system_prompt": 111,
        "session_model": {"model": "old"},
    }
    merged = {"total": 5, "system_prompt": 9}

    _carry_cumulative_stats(prev, merged)

    assert merged["tokens_in"] == 1_000
    assert merged["tokens_out"] == 200
    assert merged["cache_read_tokens"] == 300
    assert merged["cache_write_tokens"] == 40
    assert merged["cache_write_1h_tokens"] == 10
    assert merged["cache_miss_tokens"] == 50
    assert merged["cache_miss_count"] == 2
    assert merged["cache_warm_count"] == 3
    assert merged["cost_usd"] == pytest.approx(1.234568)
    assert merged["cache_miss_cost_usd"] == pytest.approx(0.02)
    assert merged["cache_warm_cost_usd"] == pytest.approx(0.03)
    assert merged["total"] == 5
    assert merged["system_prompt"] == 9
    assert "session_model" not in merged


def test_carry_cumulative_stats_ignores_invalid_values() -> None:
    merged: dict[str, object] = {}
    _carry_cumulative_stats(
        {"tokens_in": "bad", "cost_usd": True, "cache_warm_count": -3},
        merged,
    )
    assert merged == {"cache_warm_count": 0}


# ----------------------------------------------------------------------
# P2：OpenAI Chat 流式尾块 service_tier
# ----------------------------------------------------------------------
def test_openai_stream_usage_tail_parses_service_tier() -> None:
    payload = json.dumps(
        {
            "choices": [],
            "usage": {"prompt_tokens": 12, "completion_tokens": 3},
            "service_tier": "flex",
        }
    )
    assert parse_stream_event("openai", payload) == [
        ("usage", {"tokens_in": 12, "tokens_out": 3, "service_tier": "flex"})
    ]

    # 尾块与 choices 同时出现时也要保留 usage 事件。
    mixed = json.dumps(
        {
            "choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 1},
            "service_tier": "priority",
        }
    )
    events = parse_stream_event("openai", mixed)
    assert ("usage", {"tokens_in": 5, "tokens_out": 1, "service_tier": "priority"}) in events
    assert ("content", "ok") in events
