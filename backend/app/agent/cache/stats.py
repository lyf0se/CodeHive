"""Prompt Cache 失配归因。

对齐 Pi ``packages/ai/src/cache-stats.ts``：按上一请求的 prompt 前缀大小，
计算本次有多少 token 本应命中缓存却被重复计费（``missedTokens``），以及多付
的美元金额（``missedCost``）。噪声下限用于过滤缓存断点粒度造成的个位数差异。

归因只统计“上一请求里已存在、本次仍存在但没有以缓存读计价”的 token；首次
请求、上下文压缩后、或供应商从不报告缓存活动时不计入。
"""

from __future__ import annotations

from dataclasses import dataclass

from app.ai.capabilities import ModelPricing, calculate_usage_cost, resolve_effective_rates
from app.ai.types import Usage

# 单轮失配低于该 token 数视为缓存断点粒度噪声，不计入浪费。
NOISE_FLOOR_TOKENS = 1024


@dataclass(frozen=True, slots=True)
class CacheMiss:
    """单次真实请求上被计价的缓存失配。"""

    missed_tokens: int
    missed_cost: float
    idle_ms: int
    model_changed: bool

    @property
    def counts_as_waste(self) -> bool:
        """模型切换导致的整段前缀重计费不是“空闲浪费”，只保留标志供日志展示。"""
        return not self.model_changed


@dataclass(slots=True)
class CacheWasteTotals:
    """会话累计的空闲缓存失配与预热成本（模型切换的整段重计费不计入）。"""

    missed_tokens: int = 0
    missed_cost: float = 0.0
    miss_count: int = 0
    warm_count: int = 0
    warm_cost: float = 0.0

    def add_miss(self, miss: CacheMiss) -> None:
        self.missed_tokens += miss.missed_tokens
        self.missed_cost += miss.missed_cost
        self.miss_count += 1


@dataclass(frozen=True, slots=True)
class PreviousRequest:
    """上一条真实请求的 prompt 画像；其前缀理论上都应处于缓存中。"""

    prompt_tokens: int
    model_key: str
    timestamp: float
    # 粘性标记：本段会话中出现过缓存活动，用于区分“整段全失配”与
    # “供应商根本不报告缓存”。
    reported_cache: bool = False


def usage_prompt_tokens(usage: Usage) -> int:
    """一次请求的完整前缀 token（含缓存读/写）。"""
    return max(
        0,
        int(usage.input_tokens) + int(usage.cache_read_tokens) + int(usage.cache_write_tokens),
    )


def estimate_usage_cost(pricing: ModelPricing | None, usage: Usage) -> float:
    """按单价估算一次用量成本（美元）。

    与全局计价口径保持一致：1h 缓存写子集按同档 input ×2（可被目录覆盖），
    服务档位倍率同样生效，避免预热成本在 long 档下被低估。
    """
    if pricing is None:
        return 0.0
    return calculate_usage_cost(
        pricing,
        input_tokens=usage.input_tokens,
        output_tokens=usage.output_tokens,
        cache_read_tokens=usage.cache_read_tokens,
        cache_write_tokens=usage.cache_write_tokens,
        cache_write_1h_tokens=usage.cache_write_1h_tokens,
        service_tier=usage.service_tier or None,
    )["total_cost"]


def detect_cache_miss(
    previous: PreviousRequest | None,
    *,
    usage: Usage,
    pricing: ModelPricing | None,
    model_key: str,
    timestamp: float,
    noise_floor_tokens: int = NOISE_FLOOR_TOKENS,
) -> CacheMiss | None:
    """相对上一请求计算本次因缓存失配而重复计费的前缀。

    返回 ``None`` 表示不应计数：首次请求、无 prompt、供应商从未报告缓存活动，
    或失配量低于噪声下限。
    """
    prompt_tokens = usage_prompt_tokens(usage)
    if previous is None or prompt_tokens <= 0:
        return None
    cache_activity = int(usage.cache_read_tokens) + int(usage.cache_write_tokens)
    if cache_activity == 0 and not previous.reported_cache:
        return None

    missed_tokens = min(previous.prompt_tokens, prompt_tokens) - int(usage.cache_read_tokens)
    if missed_tokens <= max(0, int(noise_floor_tokens)):
        return None

    paid_tokens = int(usage.input_tokens) + int(usage.cache_write_tokens)
    missed_cost = 0.0
    # 与实际计费共用同一套有效单价：阶梯档位、1h 缓存写子集与 service_tier
    # 倍率都参与计算，避免归因金额与实际账单口径不一致。
    rates = resolve_effective_rates(
        pricing,
        input_tokens=usage.input_tokens,
        cache_read_tokens=usage.cache_read_tokens,
        cache_write_tokens=usage.cache_write_tokens,
        service_tier=usage.service_tier or None,
    )
    if rates is not None and paid_tokens > 0:
        one_hour_tokens = min(
            max(0, int(usage.cache_write_1h_tokens)), int(usage.cache_write_tokens)
        )
        short_write_tokens = int(usage.cache_write_tokens) - one_hour_tokens
        paid_cost = (
            int(usage.input_tokens) * rates.input_per_token
            + short_write_tokens * rates.cache_write_per_token
            + one_hour_tokens * rates.cache_write_1h_per_token
        )
        paid_rate = paid_cost / paid_tokens
        read_rate = rates.cache_read_per_token
        missed_cost = missed_tokens * max(0.0, paid_rate - read_rate)

    return CacheMiss(
        missed_tokens=missed_tokens,
        missed_cost=missed_cost,
        idle_ms=max(0, int(round((timestamp - previous.timestamp) * 1000))),
        model_changed=model_key != previous.model_key,
    )


def next_previous_request(
    previous: PreviousRequest | None,
    *,
    usage: Usage,
    model_key: str,
    timestamp: float,
) -> PreviousRequest | None:
    """用当前请求更新“上一请求”画像；无 prompt 的请求不覆盖旧画像。"""
    prompt_tokens = usage_prompt_tokens(usage)
    if prompt_tokens <= 0:
        return previous
    reported = bool(previous.reported_cache) if previous is not None else False
    reported = reported or (int(usage.cache_read_tokens) + int(usage.cache_write_tokens) > 0)
    return PreviousRequest(
        prompt_tokens=prompt_tokens,
        model_key=model_key,
        timestamp=timestamp,
        reported_cache=reported,
    )
