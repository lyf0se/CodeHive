"""Prompt Cache 生命周期管理（审计 #26）。

包含三块能力：
- ``policy``：TTL 90% 调度、预期节省门槛与可重放性判定等纯决策函数；
- ``stats``：按上一请求前缀归因空闲导致的缓存失配 token / 美元；
- ``warmer`` / ``provider``：会话级预热调度器与透明 Provider 包装。
"""

from .policy import (
    DEFAULT_IDLE_CONTINUATION_PROBABILITY,
    DEFAULT_MINIMUM_EXPECTED_SAVINGS_USD,
    CacheWarmingAction,
    CacheWarmingDecision,
    CacheWarmingPhase,
    CacheWarmingPolicy,
    evaluate_cache_warming,
    is_cache_warming_replayable,
)
from .provider import CacheWarmingProvider
from .stats import (
    NOISE_FLOOR_TOKENS,
    CacheMiss,
    CacheWasteTotals,
    PreviousRequest,
    detect_cache_miss,
    estimate_usage_cost,
    next_previous_request,
)
from .warmer import (
    MAX_CACHE_MANAGERS,
    SessionCacheManager,
    WarmRequest,
    areset_cache_managers,
    cache_stats_for,
    close_cache_manager,
    get_cache_manager,
    reset_cache_managers,
)

__all__ = [
    "DEFAULT_IDLE_CONTINUATION_PROBABILITY",
    "areset_cache_managers",
    "DEFAULT_MINIMUM_EXPECTED_SAVINGS_USD",
    "MAX_CACHE_MANAGERS",
    "NOISE_FLOOR_TOKENS",
    "CacheMiss",
    "CacheWarmingAction",
    "CacheWarmingDecision",
    "CacheWarmingPhase",
    "CacheWarmingPolicy",
    "CacheWarmingProvider",
    "CacheWasteTotals",
    "PreviousRequest",
    "SessionCacheManager",
    "WarmRequest",
    "cache_stats_for",
    "close_cache_manager",
    "detect_cache_miss",
    "estimate_usage_cost",
    "evaluate_cache_warming",
    "get_cache_manager",
    "is_cache_warming_replayable",
    "next_previous_request",
    "reset_cache_managers",
]
