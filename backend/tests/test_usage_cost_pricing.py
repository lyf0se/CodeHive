"""多维成本核算（审计 #11）：阶梯定价、1h 缓存写倍率与 service_tier。"""

from __future__ import annotations

import pytest

from app.ai.capabilities import (
    ModelPricing,
    PricingTier,
    calculate_usage_cost,
    parse_model_pricing,
    resolve_service_tier_multiplier,
)


def test_linear_cost_without_new_fields_is_backward_compatible() -> None:
    """不传任何新字段时，结果与旧版四项线性计价完全一致。"""
    pricing = ModelPricing(
        input_per_token=1e-6,
        output_per_token=2e-6,
        cache_read_per_token=1e-7,
        cache_write_per_token=3e-6,
    )

    cost = calculate_usage_cost(
        pricing,
        input_tokens=1_000,
        output_tokens=500,
        cache_read_tokens=200,
        cache_write_tokens=100,
    )

    assert cost == {
        "input_cost": pytest.approx(0.001),
        "output_cost": pytest.approx(0.001),
        "cache_read_cost": pytest.approx(0.00002),
        "cache_write_cost": pytest.approx(0.0003),
        "total_cost": pytest.approx(0.00232),
    }


def test_cost_tier_switches_on_strict_threshold_for_whole_request() -> None:
    """请求总输入严格大于阈值才切档；等于阈值仍按基础价（与 Pi 语义一致）。"""
    pricing = ModelPricing(
        input_per_token=1e-6,
        output_per_token=2e-6,
        tiers=(
            PricingTier(
                input_tokens_above=1_000,
                input_per_token=3e-6,
                output_per_token=4e-6,
            ),
        ),
    )

    at_threshold = calculate_usage_cost(pricing, input_tokens=1_000, output_tokens=100)
    above_threshold = calculate_usage_cost(pricing, input_tokens=1_001, output_tokens=100)

    assert at_threshold["input_cost"] == pytest.approx(0.001)
    assert at_threshold["output_cost"] == pytest.approx(0.0002)
    assert above_threshold["input_cost"] == pytest.approx(0.003003)
    assert above_threshold["output_cost"] == pytest.approx(0.0004)


def test_cost_tier_counts_cache_tokens_toward_input_threshold() -> None:
    """阶梯阈值按 input + cache_read + cache_write 的总输入判断。"""
    pricing = ModelPricing(
        input_per_token=1e-6,
        output_per_token=1e-6,
        cache_read_per_token=2e-7,
        tiers=(
            PricingTier(
                input_tokens_above=1_000,
                input_per_token=5e-6,
                output_per_token=1e-6,
                cache_read_per_token=2e-7,
            ),
        ),
    )

    cost = calculate_usage_cost(
        pricing,
        input_tokens=600,
        output_tokens=10,
        cache_read_tokens=300,
        cache_write_tokens=101,
    )

    # 总输入 1001 命中阶梯：输入 600 * 5e-6 = 0.003。
    assert cost["input_cost"] == pytest.approx(0.003)
    # 阶梯未列 cache_read，沿用基础价：300 * 2e-7。
    assert cost["cache_read_cost"] == pytest.approx(0.00006)


def test_one_hour_cache_write_uses_twice_input_rate() -> None:
    """1h 缓存写子集按同档 input ×2，剩余部分仍走普通缓存写单价。"""
    pricing = ModelPricing(
        input_per_token=1e-6,
        cache_write_per_token=5e-6,
    )

    cost = calculate_usage_cost(
        pricing,
        input_tokens=0,
        output_tokens=0,
        cache_write_tokens=100,
        cache_write_1h_tokens=40,
    )

    # 60 * 5e-6 + 40 * (1e-6 * 2) = 0.0003 + 0.00008
    assert cost["cache_write_cost"] == pytest.approx(0.00038)


def test_one_hour_cache_write_rate_can_be_overridden_by_catalog() -> None:
    """目录可显式覆盖 1h 缓存写单价，优先级高于默认 2× input。"""
    pricing = ModelPricing(
        input_per_token=1e-6,
        cache_write_per_token=5e-6,
        cache_write_1h_per_token=7e-6,
    )

    cost = calculate_usage_cost(
        pricing,
        input_tokens=0,
        output_tokens=0,
        cache_write_tokens=100,
        cache_write_1h_tokens=40,
    )

    assert cost["cache_write_cost"] == pytest.approx(60 * 5e-6 + 40 * 7e-6)


def test_service_tier_multiplies_all_cost_components() -> None:
    """fast / priority / batch 双倍或半价、flex 半价、未知或 default 保持原价。"""
    pricing = ModelPricing(input_per_token=1e-6, output_per_token=2e-6)

    base = calculate_usage_cost(pricing, input_tokens=1_000, output_tokens=1_000)
    fast = calculate_usage_cost(
        pricing, input_tokens=1_000, output_tokens=1_000, service_tier="fast"
    )
    priority = calculate_usage_cost(
        pricing, input_tokens=1_000, output_tokens=1_000, service_tier="priority"
    )
    flex = calculate_usage_cost(
        pricing, input_tokens=1_000, output_tokens=1_000, service_tier="flex"
    )
    batch = calculate_usage_cost(
        pricing, input_tokens=1_000, output_tokens=1_000, service_tier="batch"
    )
    default = calculate_usage_cost(
        pricing, input_tokens=1_000, output_tokens=1_000, service_tier="default"
    )

    assert base["total_cost"] == pytest.approx(0.003)
    assert fast["total_cost"] == pytest.approx(0.006)
    assert priority["total_cost"] == pytest.approx(0.006)
    assert flex["total_cost"] == pytest.approx(0.0015)
    # OpenAI Batch API 半价，与 flex 同倍率（S3-P2-1）。
    assert batch["total_cost"] == pytest.approx(0.0015)
    assert default["total_cost"] == pytest.approx(base["total_cost"])


def test_catalog_can_override_service_tier_multiplier() -> None:
    """目录可覆盖档位倍率（如 gpt-5.5 priority 2.5×）。"""
    pricing = parse_model_pricing(
        {
            "input": "0.000001",
            "output": "0.000002",
            "service_tier_multipliers": {"priority": 2.5},
        }
    )
    assert pricing is not None
    assert resolve_service_tier_multiplier(pricing, "priority") == pytest.approx(2.5)
    # 目录未覆盖的档位仍走内置默认。
    assert resolve_service_tier_multiplier(pricing, "flex") == pytest.approx(0.5)

    cost = calculate_usage_cost(
        pricing, input_tokens=1_000, output_tokens=0, service_tier="priority"
    )
    assert cost["total_cost"] == pytest.approx(0.0025)


def test_parse_model_pricing_reads_tiers_and_inherits_base_rates() -> None:
    """阶梯缺失的单价沿用基础档；兼容 min_prompt_tokens 阈值别名。"""
    pricing = parse_model_pricing(
        {
            "input": "0.000001",
            "output": "0.000002",
            "cache_read": "0.0000001",
            "tiers": [
                {"min_prompt_tokens": 200_000, "input": "0.000003"},
                {"input_tokens_above": 500_000, "input": "0.000005", "output": "0.000006"},
            ],
        }
    )

    assert pricing is not None
    assert [tier.input_tokens_above for tier in pricing.tiers] == [200_000, 500_000]
    assert pricing.tiers[0].input_per_token == pytest.approx(3e-6)
    assert pricing.tiers[0].output_per_token == pytest.approx(2e-6)
    assert pricing.tiers[1].output_per_token == pytest.approx(6e-6)
    assert pricing.tiers[0].cache_read_per_token == pytest.approx(1e-7)


def test_tiers_only_catalog_defaults_base_rates_to_zero() -> None:
    """只给 tiers 的目录也有效：基础价按 0，只有命中阶梯才计费。"""
    pricing = parse_model_pricing(
        {
            "tiers": [
                {
                    "input_tokens_above": 100,
                    "input": "0.000002",
                    "output": "0.000003",
                }
            ]
        }
    )

    assert pricing is not None
    assert pricing.input_per_token == 0.0
    assert pricing.output_per_token == 0.0

    below = calculate_usage_cost(pricing, input_tokens=100, output_tokens=100)
    assert below["total_cost"] == 0.0

    above = calculate_usage_cost(pricing, input_tokens=101, output_tokens=100)
    assert above["input_cost"] == pytest.approx(101 * 2e-6)
    assert above["output_cost"] == pytest.approx(100 * 3e-6)


def test_parse_model_pricing_ignores_invalid_tiers() -> None:
    """非法阶梯（非映射/非正阈值）直接跳过，不影响基础线性计价。"""
    pricing = parse_model_pricing(
        {
            "input": "0.000001",
            "tiers": [
                "not-a-tier",
                {"input_tokens_above": 0, "input": "1"},
                {"input_tokens_above": -5, "input": "1"},
            ],
        }
    )

    assert pricing is not None
    assert pricing.tiers == ()
    assert pricing.input_per_token == pytest.approx(1e-6)


def test_one_hour_cache_write_rate_switches_with_tier() -> None:
    """>200k 档切换时 1h 写单价随档位 input 派生，不再固定用基础档价格。"""
    pricing = parse_model_pricing(
        {
            "input": "0.000001",
            "output": "0.000002",
            "cache_write": "0.000005",
            "cache_write_1h_per_token": "0.000002",
            "tiers": [{"input_tokens_above": 200_000, "input": "0.000002", "output": "0.000004"}],
        }
    )
    assert pricing is not None

    below = calculate_usage_cost(
        pricing,
        input_tokens=100_000,
        output_tokens=0,
        cache_write_tokens=100,
        cache_write_1h_tokens=40,
    )
    above = calculate_usage_cost(
        pricing,
        input_tokens=200_001,
        output_tokens=0,
        cache_write_tokens=100,
        cache_write_1h_tokens=40,
    )

    # 基础档：短写 60 × 5e-6，1h 写 40 × 2e-6（目录显式覆盖）。
    assert below["cache_write_cost"] == pytest.approx(60 * 5e-6 + 40 * 2e-6)
    # >200k 档：短写沿用基础档 5e-6，1h 写按本档 input 2e-6 ×2 = 4e-6。
    assert above["cache_write_cost"] == pytest.approx(60 * 5e-6 + 40 * 4e-6)


def test_one_hour_cache_write_rate_can_be_overridden_per_tier() -> None:
    pricing = parse_model_pricing(
        {
            "input": "0.000001",
            "cache_write": "0.000005",
            "tiers": [
                {
                    "input_tokens_above": 200_000,
                    "input": "0.000002",
                    "cache_write_1h_per_token": "0.000003",
                }
            ],
        }
    )
    assert pricing is not None

    cost = calculate_usage_cost(
        pricing,
        input_tokens=200_001,
        output_tokens=0,
        cache_write_tokens=100,
        cache_write_1h_tokens=40,
    )
    assert cost["cache_write_cost"] == pytest.approx(60 * 5e-6 + 40 * 3e-6)


def test_pricing_rejects_nan_and_infinity() -> None:
    """NaN / inf 不得进入计费，否则会污染全部成本汇总。"""
    assert parse_model_pricing({"input": float("nan"), "output": "inf"}) is None
    assert parse_model_pricing({"input": "nan", "cache_read": "Infinity"}) is None
    pricing = parse_model_pricing(
        {
            "input": "0.000001",
            "cache_write_1h_per_token": "nan",
            "tiers": [{"input_tokens_above": float("inf"), "input": "0.000002"}],
        }
    )
    assert pricing is not None
    assert pricing.input_per_token == pytest.approx(1e-6)
    assert pricing.cache_write_1h_per_token is None
    assert pricing.tiers == ()
