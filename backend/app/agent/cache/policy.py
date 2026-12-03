"""Prompt Cache 预热策略与经济学决策。

规则对齐 Pi ``packages/ai/src/cache-warming.ts``：

- 在 TTL 的 90% 处调度刷新，并保留至少 10 秒安全余量；
- 仅当 ``续用概率 × 缓存失效多付成本 - 预热成本`` 达到阈值时才真正 warm；
- 请求无法安全重放时（如 Anthropic 非自适应思考的 budget_tokens 随
  ``max_tokens`` 变化，会改变缓存键）直接停用预热。

本模块只做纯函数决策，不持有任何任务或网络状态，便于单测与复用。
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Literal

from app.ai.capabilities import ModelCapabilities, ModelPricing, normalize_thinking_level

CacheWarmingPhase = Literal["streaming", "idle"]
CacheWarmingAction = Literal["warm", "stop"]

# 预期节省门槛（美元）：低于该值时预热本身不划算。
DEFAULT_MINIMUM_EXPECTED_SAVINGS_USD = 0.05
# 在 TTL 的 90% 处刷新，保留 10% 安全余量。
DEFAULT_TTL_RATIO = 0.9
DEFAULT_TTL_SAFETY_MARGIN_S = 10.0
# 空闲期真实请求到来的概率（按自有用量实测的保守常数）。
DEFAULT_IDLE_CONTINUATION_PROBABILITY = 0.15
# 预热链最长存活时间：运行中 1 小时、空闲 30 分钟。
DEFAULT_STREAMING_MAX_AGE_S = 3600.0
DEFAULT_IDLE_MAX_AGE_S = 1800.0


@dataclass(frozen=True, slots=True)
class CacheWarmingPolicy:
    """预热开关、阈值与调度参数（可注入短 TTL 用于单测）。"""

    enabled: bool = True
    minimum_expected_savings_usd: float = DEFAULT_MINIMUM_EXPECTED_SAVINGS_USD
    ttl_ratio: float = DEFAULT_TTL_RATIO
    ttl_safety_margin_s: float = DEFAULT_TTL_SAFETY_MARGIN_S
    idle_continuation_probability: float = DEFAULT_IDLE_CONTINUATION_PROBABILITY
    streaming_max_age_s: float = DEFAULT_STREAMING_MAX_AGE_S
    idle_max_age_s: float = DEFAULT_IDLE_MAX_AGE_S

    def warm_delay_s(self, ttl_s: float | None) -> float | None:
        """返回距下次预热的秒数；TTL 未知或不足以留出余量时返回 ``None``。"""
        if ttl_s is None:
            return None
        ttl = float(ttl_s)
        if ttl <= self.ttl_safety_margin_s:
            return None
        delay = min(ttl * self.ttl_ratio, ttl - self.ttl_safety_margin_s)
        if delay <= 0:
            return None
        # 保留毫秒精度（生产 TTL 为秒级，测试可注入亚秒 TTL）。
        return max(0.001, math.floor(delay * 1000) / 1000)

    def refresh_deadline_s(self, ttl_s: float, next_warm_at: float, delay_s: float) -> float:
        """最晚可发送的安全时刻：只保留一半的原过期余量，迟到即停用。

        定时器可能因事件循环阻塞或休眠而迟到；迟到的请求大概率变成全价
        缓存写入而不是低成本刷新，因此宁可停用。
        """
        return next_warm_at + max(0.0, (float(ttl_s) - float(delay_s)) / 2.0)

    def max_age_s(self, phase: CacheWarmingPhase) -> float:
        return self.idle_max_age_s if phase == "idle" else self.streaming_max_age_s


@dataclass(frozen=True, slots=True)
class CacheWarmingDecision:
    """一次 warm-or-stop 决策的完整输入与结论。"""

    phase: CacheWarmingPhase
    warm_cost: float
    miss_cost: float
    continuation_probability: float
    expected_savings: float
    economics_available: bool
    action: CacheWarmingAction


def evaluate_cache_warming(
    prompt_tokens: int,
    pricing: ModelPricing | None,
    phase: CacheWarmingPhase,
    policy: CacheWarmingPolicy | None = None,
) -> CacheWarmingDecision:
    """判断为 ``prompt_tokens`` 大小的请求续命缓存是否划算。

    - ``warm_cost``：缓存读价格 × 前缀 token + 1 个输出 token；
    - ``miss_cost``：若缓存失效，这部分前缀会按输入/缓存写价格重复计费，
      减去本应支付的缓存读价格；
    - ``continuation_probability``：运行中按 1 估算，空闲时用保守常数。
    """
    active_policy = policy or CacheWarmingPolicy()
    tokens = max(0, int(prompt_tokens))
    if pricing is None or tokens <= 0:
        return CacheWarmingDecision(
            phase=phase,
            warm_cost=0.0,
            miss_cost=0.0,
            continuation_probability=0.0,
            expected_savings=0.0,
            economics_available=False,
            action="stop",
        )

    cache_hit_cost = pricing.cache_read_per_token * tokens
    # 部分供应商不单列缓存写价格，此时失效前缀按普通输入价格重复计费。
    miss_unit_price = (
        pricing.cache_write_per_token
        if pricing.cache_write_per_token > 0
        else pricing.input_per_token
    )
    cache_miss_cost = miss_unit_price * tokens
    warm_cost = cache_hit_cost + pricing.output_per_token
    miss_cost = max(0.0, cache_miss_cost - cache_hit_cost)
    continuation_probability = (
        1.0 if phase == "streaming" else max(0.0, active_policy.idle_continuation_probability)
    )
    economics_available = cache_hit_cost > 0 or cache_miss_cost > 0
    expected_savings = continuation_probability * miss_cost - warm_cost
    action: CacheWarmingAction = (
        "warm"
        if economics_available and expected_savings >= active_policy.minimum_expected_savings_usd
        else "stop"
    )
    return CacheWarmingDecision(
        phase=phase,
        warm_cost=warm_cost,
        miss_cost=miss_cost,
        continuation_probability=continuation_probability,
        expected_savings=expected_savings,
        economics_available=economics_available,
        action=action,
    )


def is_cache_warming_replayable(
    capabilities: ModelCapabilities | None,
    protocol: str,
    thinking_level: str | None,
) -> bool:
    """重放（``maxTokens:1``）是否还能命中同一份缓存。

    Anthropic 的非自适应思考由 ``max_tokens`` 推导 ``budget_tokens``，而
    ``budget_tokens`` 是缓存键的一部分；把输出上限压到 1 会得到不同缓存键，
    因此这类请求不做预热。自适应思考与普通请求不受影响。
    """
    if capabilities is None:
        return True
    level = normalize_thinking_level(thinking_level or "off")
    if level == "off":
        return True
    if str(protocol or "").strip().lower() == "anthropic":
        return bool(capabilities.supports_adaptive_thinking)
    return True
