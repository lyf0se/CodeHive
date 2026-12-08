"""通用模型能力画像推导模块。

将分散在各处的模型特性判断集中到单一纯函数：
上下文窗口、默认输出上限、Prompt Cache 支持、推理模型特征与并行工具调用能力。
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

from app.ai.model_directory import (
    DEFAULT_CONTEXT_TOKENS,
    suggest_context_tokens,
    suggest_max_output_tokens,
)

ThinkingLevel = Literal["off", "minimal", "low", "medium", "high", "xhigh", "max"]
THINKING_LEVELS: tuple[ThinkingLevel, ...] = (
    "off",
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)
DEFAULT_REASONING_LEVELS: tuple[ThinkingLevel, ...] = (
    "off",
    "minimal",
    "low",
    "medium",
    "high",
)
ThinkingLevelMap = dict[str, str | None]

DEFAULT_CODING_CONTEXT_TOKENS = 128_000
DEFAULT_CODING_MIN_OUTPUT_TOKENS = 8_192
HIGH_OUTPUT_TOKENS = 16_384

# 使用路径/连字符/冒号等词段边界匹配推理/混合推理模型，避免把 gpt-4o / llama3.1 误判。
_REASONING_MODEL_RE = re.compile(
    r"(?:^|[/:\-_])(?:o[134]|qwq|r1|reasoner|thinking)(?:$|[/:\-_])"
    r"|deepseek[-_]?reasoner"
    r"|deepseek[-_]?r1"
    r"|claude[-_]?(?:3[-_.]?7|sonnet[-_]?4|opus[-_]?4|haiku[-_]?4)"
    r"|gemini[-_]?2\.5"
    r"|qwen3"
    r"|spark[-_]?x"
    r"|kimi[-_]?k2"
    r"|deepseek[-_]?v4"
    r"|deepseek[-_]?flash"
    r"|glm[-_]?(?:4\.7|5)"
    r"|mimo[-_]?v2"
    r"|ring[-_]?2",
    re.IGNORECASE,
)

# 早期 o1 系列不支持 parallel_tool_calls 参数。
_NO_PARALLEL_TOOLS_RE = re.compile(r"(?:^|[/:\-_])o1(?:$|[/:\-_])", re.IGNORECASE)

# 显式标注窗口大小的后缀，如 8k / 32k / 128k / 200k / 1m。
_EXPLICIT_CONTEXT_SUFFIX_RE = re.compile(
    r"(?:^|[/:\-_])(?:8k|16k|32k|64k|128k|200k|256k|1m)(?:$|[/:\-_])|million",
    re.IGNORECASE,
)

# 现代长上下文大模型家族：即使名称含 mini / flash，也不应被降档到 8K。
_MODERN_LARGE_CONTEXT_RE = re.compile(
    r"claude|anthropic|gemini|gpt-4o|gpt-4\.1|gpt-5|deepseek|qwen3|kimi"
    r"|(?:^|[/:\-_])o[134](?:$|[/:\-_])",
    re.IGNORECASE,
)

# 高输出上限模型（默认给 16K）。
_HIGH_OUTPUT_MODEL_RE = re.compile(
    r"claude|gemini|gpt-4o|gpt-4\.1|gpt-5|qwen3-coder|qwen3-max|qwen3-plus",
    re.IGNORECASE,
)

_PROMPT_CACHE_MODEL_RE = re.compile(
    r"claude|anthropic|gpt-|deepseek|gemini|nova-(?:pro|lite|premier|2)|(?:^|[/:\-_])o[134](?:$|[/:\-_])",
    re.IGNORECASE,
)
_PROMPT_CACHE_PROVIDERS = frozenset(
    {
        "anthropic",
        "claude",
        "openai",
        "deepseek",
        "gemini",
        "google",
        "vertex",
        "bedrock",
        "azure",
    }
)
_VISION_INPUT_MODEL_RE = re.compile(
    r"vl|vision|4o|omni|gemini|claude|nova-(?:pro|lite|premier|2)|gpt-4\.1|gpt-5|kimi-k2\.5|glm-4\.6v|mimo|hy4flash|deepseek-v4",
    re.IGNORECASE,
)


# 服务档位默认倍率：flex / batch 半价，priority / fast 双倍（个别模型可由目录覆盖）。
# 未识别或 default/standard/auto 一律按 1×，保证老目录行为不变。
DEFAULT_SERVICE_TIER_MULTIPLIERS: dict[str, float] = {
    "flex": 0.5,
    "batch": 0.5,
    "priority": 2.0,
    "fast": 2.0,
}
# Anthropic 1h 缓存写的默认倍率：按同档 input 单价 2× 计费。
DEFAULT_CACHE_WRITE_1H_MULTIPLIER = 2.0


@dataclass(frozen=True, slots=True)
class PricingTier:
    """长上下文阶梯定价：请求总输入超过阈值时整单切换单价。"""

    input_tokens_above: int = 0
    input_per_token: float = 0.0
    output_per_token: float = 0.0
    cache_read_per_token: float = 0.0
    cache_write_per_token: float = 0.0
    # 该档位的 1h 缓存写单价；缺省时按本档 input 单价 ×2 派生。
    cache_write_1h_per_token: float | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_tokens_above": self.input_tokens_above,
            "input_per_token": self.input_per_token,
            "output_per_token": self.output_per_token,
            "cache_read_per_token": self.cache_read_per_token,
            "cache_write_per_token": self.cache_write_per_token,
            "cache_write_1h_per_token": self.cache_write_1h_per_token,
        }


@dataclass(frozen=True, slots=True)
class ModelPricing:
    """单次调用 Token 计费单价（美元 / Token）。

    ``tiers`` 为长上下文阶梯：命中输入区间最高的阈值后，整单按该档单价计价；
    ``cache_write_1h_per_token`` 缺省时按同档 input 单价 ×2 计算 1h 缓存写；
    ``service_tier_multipliers`` 覆盖 fast/flex/priority 的默认倍率。
    """

    input_per_token: float = 0.0
    output_per_token: float = 0.0
    cache_read_per_token: float = 0.0
    cache_write_per_token: float = 0.0
    tiers: tuple[PricingTier, ...] = ()
    cache_write_1h_per_token: float | None = None
    service_tier_multipliers: Mapping[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "input_per_token": self.input_per_token,
            "output_per_token": self.output_per_token,
            "cache_read_per_token": self.cache_read_per_token,
            "cache_write_per_token": self.cache_write_per_token,
            "tiers": [tier.to_dict() for tier in self.tiers],
            "cache_write_1h_per_token": self.cache_write_1h_per_token,
            "service_tier_multipliers": dict(self.service_tier_multipliers),
        }


def _non_negative_float(value: Any) -> float | None:
    """解析非负浮点数；NaN / inf 与负数一律视为非法，避免污染计价。"""
    if isinstance(value, bool) or value is None:
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(parsed) or parsed < 0:
        return None
    return parsed


def _non_negative_int(value: Any) -> int:
    """把 TTL 等整型元数据规范为非负整数；非法/缺失一律回落到 0（未知）。"""
    if isinstance(value, bool) or value is None:
        return 0
    try:
        parsed = int(value)
    except (TypeError, ValueError, OverflowError):
        return 0
    return parsed if parsed > 0 else 0


def _first_non_none(*values: float | None) -> float | None:
    """按顺序返回首个非 None 值，确保显式 0.0 免费定价不会被误当作 falsy 跳过。"""
    for val in values:
        if val is not None:
            return val
    return None


def _parse_service_tier_multipliers(raw: Mapping[str, Any]) -> dict[str, float]:
    """解析目录里的服务档位倍率，非法值忽略；键统一小写。"""
    source = _first_non_none_mapping(
        raw.get("service_tier_multipliers"),
        raw.get("service_tiers"),
    )
    if source is None:
        return {}
    result: dict[str, float] = {}
    for key, value in source.items():
        multiplier = _non_negative_float(value)
        if multiplier is None:
            continue
        cleaned = str(key or "").strip().lower()
        if cleaned:
            result[cleaned] = float(multiplier)
    return result


def _first_non_none_mapping(*values: Any) -> Mapping[str, Any] | None:
    for value in values:
        if isinstance(value, Mapping):
            return value
    return None


def _string_tuple(raw: Any) -> tuple[str, ...]:
    """把目录 meta 里的列表规范成去重后的非空字符串元组（#31 画像用）。"""
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return ()
    return tuple(dict.fromkeys(str(item).strip() for item in raw if str(item or "").strip()))


def _extract_token_price(
    raw: Mapping[str, Any],
    *direct_keys: str,
    per_1m_key: str,
) -> float | None:
    """优先提取每 token 单价键，缺失时回退 ``*_per_1m`` 并换算为每 token 单价。"""
    for key in direct_keys:
        val = _non_negative_float(raw.get(key))
        if val is not None:
            return val
    per_1m = _non_negative_float(raw.get(per_1m_key))
    return per_1m / 1_000_000.0 if per_1m is not None else None


def _parse_pricing_tiers(
    raw: Any,
    *,
    fallback: tuple[float, float, float, float],
) -> tuple[PricingTier, ...]:
    """解析阶梯定价列表；未列出的单价沿用基础档（与 Pi 的语义一致）。

    阈值支持 ``input_tokens_above`` / ``min_prompt_tokens`` / ``input_tokens`` 三种写法。
    """
    if not isinstance(raw, Sequence) or isinstance(raw, (str, bytes)):
        return ()
    base_inp, base_out, base_cr, base_cw = fallback
    tiers: list[PricingTier] = []
    for item in raw:
        if not isinstance(item, Mapping):
            continue
        threshold = _non_negative_int(
            _first_non_none(
                _non_negative_float(item.get("input_tokens_above")),
                _non_negative_float(item.get("min_prompt_tokens")),
                _non_negative_float(item.get("input_tokens")),
            )
        )
        if threshold <= 0:
            continue
        inp = _extract_token_price(
            item,
            "input_per_token",
            "input",
            "prompt",
            per_1m_key="input_per_1m",
        )
        out = _extract_token_price(
            item,
            "output_per_token",
            "output",
            "completion",
            per_1m_key="output_per_1m",
        )
        cr = _extract_token_price(
            item,
            "cache_read_per_token",
            "cache_read",
            "input_cache_read",
            per_1m_key="cache_read_per_1m",
        )
        cw = _extract_token_price(
            item,
            "cache_write_per_token",
            "cache_write",
            "input_cache_write",
            per_1m_key="cache_write_per_1m",
        )
        cw_1h = _extract_token_price(
            item,
            "cache_write_1h_per_token",
            "input_cache_write_1h",
            "cache_write_1h",
            per_1m_key="cache_write_1h_per_1m",
        )
        tiers.append(
            PricingTier(
                input_tokens_above=threshold,
                input_per_token=float(inp if inp is not None else base_inp),
                output_per_token=float(out if out is not None else base_out),
                cache_read_per_token=float(cr if cr is not None else base_cr),
                cache_write_per_token=float(cw if cw is not None else base_cw),
                cache_write_1h_per_token=float(cw_1h) if cw_1h is not None else None,
            )
        )
    tiers.sort(key=lambda tier: tier.input_tokens_above)
    return tuple(tiers)


def parse_model_pricing(raw: Mapping[str, Any] | ModelPricing | None) -> ModelPricing | None:
    """兼容 OpenRouter/网关 `prompt`/`completion`、标准 `*_per_token` 与 `*_per_1m` 计费字典。

    除基础四项线性单价外，还支持 ``tiers`` 阶梯、``cache_write_1h_per_token``
    与 ``service_tier_multipliers``；缺失这些新字段时行为与旧版完全一致。
    只提供 ``tiers`` 的目录按基础价 0 处理，请求落入阶梯后才产生费用。
    """
    if raw is None:
        return None
    if isinstance(raw, ModelPricing):
        return raw
    if not isinstance(raw, Mapping):
        return None
    inp = _extract_token_price(
        raw,
        "input_per_token",
        "input",
        "prompt",
        per_1m_key="input_per_1m",
    )
    out = _extract_token_price(
        raw,
        "output_per_token",
        "output",
        "completion",
        per_1m_key="output_per_1m",
    )
    cr = _extract_token_price(
        raw,
        "cache_read_per_token",
        "cache_read",
        "input_cache_read",
        per_1m_key="cache_read_per_1m",
    )
    cw = _extract_token_price(
        raw,
        "cache_write_per_token",
        "cache_write",
        "input_cache_write",
        per_1m_key="cache_write_per_1m",
    )
    base_inp = float(inp if inp is not None else 0.0)
    base_out = float(out if out is not None else 0.0)
    base_cr = float(cr if cr is not None else 0.0)
    base_cw = float(cw if cw is not None else 0.0)
    # 只有阶梯、没有基础价的目录也有效：基础价按 0 处理，命中阶梯才计费。
    tiers = _parse_pricing_tiers(
        raw.get("tiers"),
        fallback=(base_inp, base_out, base_cr, base_cw),
    )
    if inp is None and out is None and cr is None and cw is None and not tiers:
        return None
    cw_1h = _extract_token_price(
        raw,
        "cache_write_1h_per_token",
        "input_cache_write_1h",
        "cache_write_1h",
        per_1m_key="cache_write_1h_per_1m",
    )
    return ModelPricing(
        input_per_token=base_inp,
        output_per_token=base_out,
        cache_read_per_token=base_cr,
        cache_write_per_token=base_cw,
        tiers=tiers,
        cache_write_1h_per_token=float(cw_1h) if cw_1h is not None else None,
        service_tier_multipliers=_parse_service_tier_multipliers(raw),
    )


def resolve_service_tier_multiplier(
    pricing: ModelPricing | Mapping[str, Any] | None,
    service_tier: str | None,
) -> float:
    """返回服务档位倍率：目录覆盖优先，其次内置默认，未知档位按 1×。"""
    cleaned = str(service_tier or "").strip().lower()
    if cleaned in {"", "default", "standard", "auto"}:
        return 1.0
    resolved = parse_model_pricing(pricing)
    if resolved is not None:
        override = resolved.service_tier_multipliers.get(cleaned)
        if override is not None:
            return float(override)
    return float(DEFAULT_SERVICE_TIER_MULTIPLIERS.get(cleaned, 1.0))


def _select_pricing_tier(
    pricing: ModelPricing,
    input_tokens: int,
    cache_read_tokens: int,
    cache_write_tokens: int,
) -> PricingTier | None:
    """按请求总输入（input + cache_read + cache_write）选择整单适用的阶梯。"""
    total_input = (
        max(0, int(input_tokens)) + max(0, int(cache_read_tokens)) + max(0, int(cache_write_tokens))
    )
    matched: PricingTier | None = None
    for tier in pricing.tiers:
        if total_input > tier.input_tokens_above and (
            matched is None or tier.input_tokens_above > matched.input_tokens_above
        ):
            matched = tier
    return matched


@dataclass(frozen=True, slots=True)
class EffectivePricingRates:
    """一次请求最终适用的单价（已选择阶梯并叠加服务档位倍率）。

    ``cache_write_1h_per_token`` 是 1h 缓存写的实际单价：命中阶梯时优先取
    该档显式覆盖，否则按该档 input 单价 ×2 派生；未命中阶梯时才使用基础档
    的显式覆盖/派生值。切到 >200k 档时 1h 单价随之切换，不再固定使用基础档
    价格。
    """

    input_per_token: float
    output_per_token: float
    cache_read_per_token: float
    cache_write_per_token: float
    cache_write_1h_per_token: float


def resolve_effective_rates(
    pricing: ModelPricing | Mapping[str, Any] | None,
    *,
    input_tokens: int = 0,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    service_tier: str | None = None,
) -> EffectivePricingRates | None:
    """解析请求最终适用的五项单价；无定价时返回 ``None``。"""
    resolved = parse_model_pricing(pricing)
    if resolved is None:
        return None
    tier = _select_pricing_tier(
        resolved,
        input_tokens,
        cache_read_tokens,
        cache_write_tokens,
    )
    if tier is not None:
        rate_in = tier.input_per_token
        rate_out = tier.output_per_token
        rate_cr = tier.cache_read_per_token
        rate_cw = tier.cache_write_per_token
        # 阶梯内的 1h 单价缺省时按本档 input ×2 派生，随阶梯一起切换。
        one_hour = (
            tier.cache_write_1h_per_token
            if tier.cache_write_1h_per_token is not None
            else rate_in * DEFAULT_CACHE_WRITE_1H_MULTIPLIER
        )
    else:
        rate_in = resolved.input_per_token
        rate_out = resolved.output_per_token
        rate_cr = resolved.cache_read_per_token
        rate_cw = resolved.cache_write_per_token
        one_hour = (
            resolved.cache_write_1h_per_token
            if resolved.cache_write_1h_per_token is not None
            else rate_in * DEFAULT_CACHE_WRITE_1H_MULTIPLIER
        )
    multiplier = resolve_service_tier_multiplier(resolved, service_tier)
    return EffectivePricingRates(
        input_per_token=rate_in * multiplier,
        output_per_token=rate_out * multiplier,
        cache_read_per_token=rate_cr * multiplier,
        cache_write_per_token=rate_cw * multiplier,
        cache_write_1h_per_token=one_hour * multiplier,
    )


def calculate_usage_cost(
    pricing: ModelPricing | Mapping[str, Any] | None,
    *,
    input_tokens: int,
    output_tokens: int,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    cache_write_1h_tokens: int = 0,
    service_tier: str | None = None,
) -> dict[str, float]:
    """根据单价与用量计算精确开销（美元，保留 6 位小数）。

    - 长上下文：请求总输入命中 ``tiers`` 最高阈值后整单切换单价；
    - 1h 缓存写：``cache_write_1h_tokens`` 为 ``cache_write_tokens`` 的子集，
      按同档 input 单价 ×2 计价（可由目录覆盖）；
    - 服务档位：fast/priority 双倍、flex 半价，未知档位 1×；
    - 不传任何新参数时与旧版线性计价完全一致。
    """
    resolved = parse_model_pricing(pricing)
    if resolved is None:
        return {
            "input_cost": 0.0,
            "output_cost": 0.0,
            "cache_read_cost": 0.0,
            "cache_write_cost": 0.0,
            "total_cost": 0.0,
        }
    input_tokens = max(0, int(input_tokens))
    output_tokens = max(0, int(output_tokens))
    cache_read_tokens = max(0, int(cache_read_tokens))
    cache_write_tokens = max(0, int(cache_write_tokens))
    rates = resolve_effective_rates(
        resolved,
        input_tokens=input_tokens,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
        service_tier=service_tier,
    )
    if rates is None:  # pragma: no cover - resolved 非 None 时必然有结果
        return {
            "input_cost": 0.0,
            "output_cost": 0.0,
            "cache_read_cost": 0.0,
            "cache_write_cost": 0.0,
            "total_cost": 0.0,
        }
    # Anthropic 的 cache_creation_input_tokens 已包含 ephemeral_1h 部分：
    # 这里把 1h 子集单独拆出按同档 1h 单价计价，剩余部分仍走短缓存写单价。
    one_hour_tokens = min(max(0, int(cache_write_1h_tokens)), cache_write_tokens)
    short_write_tokens = cache_write_tokens - one_hour_tokens
    inp_cost = input_tokens * rates.input_per_token
    out_cost = output_tokens * rates.output_per_token
    cr_cost = cache_read_tokens * rates.cache_read_per_token
    cw_cost = (
        short_write_tokens * rates.cache_write_per_token
        + one_hour_tokens * rates.cache_write_1h_per_token
    )
    total = inp_cost + out_cost + cr_cost + cw_cost
    return {
        "input_cost": round(inp_cost, 6),
        "output_cost": round(out_cost, 6),
        "cache_read_cost": round(cr_cost, 6),
        "cache_write_cost": round(cw_cost, 6),
        "total_cost": round(total, 6),
    }


@dataclass(frozen=True, slots=True)
class ModelCapabilities:
    """模型的通用能力画像。"""

    context_window: int
    max_output_tokens: int
    supports_prompt_cache: bool
    is_reasoning_model: bool
    supports_parallel_tool_calls: bool
    supported_thinking_levels: tuple[ThinkingLevel, ...] = ("off",)
    thinking_level_map: ThinkingLevelMap | None = None
    input_modalities: tuple[str, ...] = ("text",)
    pricing: ModelPricing | None = None
    supports_adaptive_thinking: bool = False
    # Prompt Cache 生命周期（秒）：short 为默认缓存档，long 为显式长缓存档。
    # 0 表示上游未提供 TTL——缓存预热必须据此自动停用，避免对本地网关盲猜。
    prompt_cache_ttl_short_s: int = 0
    prompt_cache_ttl_long_s: int = 0
    # #31 多类型画像：以下字段仅对 classifier/image 有意义，默认值保证主对话链路零回归。
    modality: str = "chat"
    max_labels: int | None = None
    cost_hint: str | None = None
    supported_sizes: tuple[str, ...] = ()
    supported_qualities: tuple[str, ...] = ()

    @property
    def supports_vision(self) -> bool:
        return "image" in self.input_modalities


def prompt_cache_ttl_seconds(
    capabilities: ModelCapabilities | None,
    retention: str = "short",
) -> int | None:
    """返回模型某缓存档位的 TTL 秒数；未知时返回 ``None``（不预热）。"""
    if capabilities is None:
        return None
    ttl = (
        capabilities.prompt_cache_ttl_long_s
        if str(retention or "").strip().lower() == "long"
        else capabilities.prompt_cache_ttl_short_s
    )
    return int(ttl) if ttl and int(ttl) > 0 else None


def prompt_cache_retention_for_request(
    capabilities: ModelCapabilities | None,
    *,
    long_cache_written: bool = False,
) -> str:
    """预热应采用的缓存档位（``short`` / ``long``）。

    长缓存（1h）只有在请求侧**确实写入**了 1h 缓存断点时才可使用。调用方
    根据统一保留档位判断：配置为 ``long`` 且模型声明了 1h TTL 时传
    ``long_cache_written=True``，真实请求与预热重放都会带 ``ttl="1h"``，
    预热按 1 小时排程；否则保持 short，避免按 1 小时排程但实际缓存 5 分钟
    即过期。
    """
    if long_cache_written and prompt_cache_ttl_seconds(capabilities, "long") is not None:
        return "long"
    return "short"


_EFFORT_LEVEL_NAMES: tuple[ThinkingLevel, ...] = (
    "minimal",
    "low",
    "medium",
    "high",
    "xhigh",
    "max",
)


def build_thinking_level_map(raw_levels: Sequence[str] | None) -> ThinkingLevelMap | None:
    """根据上游接口返回的真实推理档位列表生成统一档位映射表。

    - `"none"` / `"off"` 存在时才允许 `"off"`，否则标为 `None`（代表不可关闭思考）；
    - 未包含的档位显式置为 `None`，后续据此裁剪并隐藏不支持的 UI 选项。
    """
    if not raw_levels:
        return None
    normalized = {str(item).strip().lower() for item in raw_levels if str(item or "").strip()}
    if not normalized:
        return None

    has_known = any(lvl in normalized for lvl in _EFFORT_LEVEL_NAMES) or (
        "none" in normalized or "off" in normalized
    )
    if not has_known:
        return None

    off_value: str | None = (
        "none" if "none" in normalized else ("off" if "off" in normalized else None)
    )
    mapping: ThinkingLevelMap = {"off": off_value}
    for lvl in _EFFORT_LEVEL_NAMES:
        mapping[lvl] = lvl if lvl in normalized else None
    return mapping


def get_supported_thinking_levels(
    is_reasoning: bool,
    thinking_level_map: Mapping[str, str | None] | None = None,
) -> tuple[ThinkingLevel, ...]:
    """根据模型是否为推理模型及 `thinking_level_map` 计算可用思考强度列表。"""
    if not is_reasoning:
        return ("off",)

    levels: list[ThinkingLevel] = []
    for level in THINKING_LEVELS:
        if thinking_level_map is not None and level in thinking_level_map:
            if thinking_level_map[level] is None:
                continue
            levels.append(level)
            continue
        if level in ("xhigh", "max"):
            # 高级扩展档位需显式声明支持才开放，避免对普通模型误发。
            if thinking_level_map is not None and thinking_level_map.get(level) is not None:
                levels.append(level)
            continue
        levels.append(level)
    return tuple(levels) if levels else ("off",)


def normalize_thinking_level(raw: str | None, *, default: ThinkingLevel = "off") -> ThinkingLevel:
    """规范化思考强度档位，非法输入回落到默认值。"""
    cleaned = str(raw or "").strip().lower()
    if cleaned == "none":
        return "off"
    if cleaned in THINKING_LEVELS:
        return cleaned  # type: ignore[return-value]
    return default


def clamp_thinking_level(caps: ModelCapabilities, level: str | None) -> ThinkingLevel:
    """按模型自身支持的能力档位裁剪思考深度：优先向上匹配最近可用档位，再向下回退。"""
    normalized = normalize_thinking_level(level)
    supported = caps.supported_thinking_levels or (
        ("off",) if not caps.is_reasoning_model else DEFAULT_REASONING_LEVELS
    )
    if normalized in supported:
        return normalized

    requested_idx = THINKING_LEVELS.index(normalized)
    for i in range(requested_idx, len(THINKING_LEVELS)):
        candidate = THINKING_LEVELS[i]
        if candidate in supported:
            return candidate
    for i in range(requested_idx - 1, -1, -1):
        candidate = THINKING_LEVELS[i]
        if candidate in supported:
            return candidate
    return supported[0] if supported else "off"


def _is_reasoning_model(model: str) -> bool:
    return bool(model and _REASONING_MODEL_RE.search(model))


def _supports_parallel_tool_calls(model: str) -> bool:
    if model and _NO_PARALLEL_TOOLS_RE.search(model):
        return False
    return True


def _supports_prompt_cache(model: str, provider: str, protocol: str) -> bool:
    norm_proto = (protocol or "").strip().lower()
    if norm_proto in {"anthropic", "gemini", "vertex", "bedrock", "azure"}:
        return True
    prov = (provider or "").strip().lower()
    if any(token in prov for token in _PROMPT_CACHE_PROVIDERS):
        return True
    return bool(model and _PROMPT_CACHE_MODEL_RE.search(model))


def _resolve_context_window(model: str, catalog_context: int | None) -> int:
    if catalog_context is not None and catalog_context > 0:
        return int(catalog_context)

    suggested = suggest_context_tokens(model)
    if model and _EXPLICIT_CONTEXT_SUFFIX_RE.search(model):
        return int(suggested or DEFAULT_CODING_CONTEXT_TOKENS)

    if model and _MODERN_LARGE_CONTEXT_RE.search(model):
        return max(int(suggested or 0), DEFAULT_CODING_CONTEXT_TOKENS)

    if suggested is None or suggested == DEFAULT_CONTEXT_TOKENS:
        return DEFAULT_CODING_CONTEXT_TOKENS
    return int(suggested)


def _resolve_max_output_tokens(
    model: str,
    catalog_max_output: int | None,
    *,
    is_reasoning: bool,
) -> int:
    if catalog_max_output is not None and catalog_max_output > 0:
        return int(catalog_max_output)

    suggested = int(suggest_max_output_tokens(model) or 0)
    if is_reasoning or (model and _HIGH_OUTPUT_MODEL_RE.search(model)):
        return max(HIGH_OUTPUT_TOKENS, suggested)
    return max(DEFAULT_CODING_MIN_OUTPUT_TOKENS, suggested)


_ADAPTIVE_THINKING_MODEL_RE = re.compile(
    r"claude[-_]?(?:opus|sonnet)[-_]?4[-_.]?6",
    re.IGNORECASE,
)


def resolve_capabilities(
    model: str,
    *,
    provider: str = "",
    protocol: str = "openai",
    catalog_context: int | None = None,
    catalog_max_output: int | None = None,
    catalog_reasoning: bool | None = None,
    catalog_thinking_level_map: Mapping[str, str | None] | None = None,
    catalog_reasoning_levels: Sequence[str] | None = None,
    catalog_input_modalities: Sequence[str] | None = None,
    catalog_pricing: Mapping[str, Any] | ModelPricing | None = None,
    catalog_adaptive_thinking: bool | None = None,
    catalog_prompt_cache_ttl_short_s: int | None = None,
    catalog_prompt_cache_ttl_long_s: int | None = None,
    modality: str = "chat",
    catalog_meta: Mapping[str, Any] | None = None,
) -> ModelCapabilities:
    """结合模型目录元数据与命名特征推导模型能力画像。

    ``modality`` / ``catalog_meta`` 为 #31 新增：classifier 暴露
    max_labels / cost_hint，image 暴露支持的 size / quality；未知类型
    保守降级为 chat 能力，确保主对话链路不崩。
    """
    normalized_model = (model or "").strip()
    effective_map: ThinkingLevelMap | None = (
        dict(catalog_thinking_level_map)
        if catalog_thinking_level_map is not None
        else build_thinking_level_map(catalog_reasoning_levels)
    )
    has_active_levels = bool(
        effective_map and any(effective_map.get(lvl) is not None for lvl in _EFFORT_LEVEL_NAMES)
    )
    is_reasoning = (
        bool(catalog_reasoning)
        if catalog_reasoning is not None
        else (has_active_levels or _is_reasoning_model(normalized_model))
    )
    context_window = _resolve_context_window(normalized_model, catalog_context)
    max_output = _resolve_max_output_tokens(
        normalized_model, catalog_max_output, is_reasoning=is_reasoning
    )
    supports_cache = _supports_prompt_cache(normalized_model, provider, protocol)
    supports_parallel = _supports_parallel_tool_calls(normalized_model)
    supported_thinking = get_supported_thinking_levels(is_reasoning, effective_map)

    if catalog_input_modalities:
        cleaned_mods = tuple(
            dict.fromkeys(
                str(m).strip().lower() for m in catalog_input_modalities if str(m or "").strip()
            )
        )
        input_modalities = cleaned_mods or ("text",)
    elif normalized_model and _VISION_INPUT_MODEL_RE.search(normalized_model):
        input_modalities = ("text", "image")
    else:
        input_modalities = ("text",)

    pricing = parse_model_pricing(catalog_pricing)
    supports_adaptive = (
        bool(catalog_adaptive_thinking)
        if catalog_adaptive_thinking is not None
        else bool(normalized_model and _ADAPTIVE_THINKING_MODEL_RE.search(normalized_model))
    )
    ttl_short = _non_negative_int(catalog_prompt_cache_ttl_short_s)
    ttl_long = _non_negative_int(catalog_prompt_cache_ttl_long_s)

    # #31：未知类型保守降级为 chat，主对话链路不会出现画像字段缺失。
    effective_modality = str(modality or "chat").strip().lower()
    if effective_modality not in {"chat", "vision", "embedding", "classifier", "image"}:
        effective_modality = "chat"
    meta = catalog_meta if isinstance(catalog_meta, Mapping) else {}

    max_labels: int | None = None
    cost_hint: str | None = None
    supported_sizes: tuple[str, ...] = ()
    supported_qualities: tuple[str, ...] = ()
    if effective_modality == "classifier":
        raw_max = meta.get("max_labels")
        if isinstance(raw_max, int) and not isinstance(raw_max, bool) and raw_max > 0:
            max_labels = raw_max
        cost_hint = str(meta.get("cost_hint") or "").strip() or None
    elif effective_modality == "image":
        supported_sizes = _string_tuple(meta.get("supported_sizes"))
        if not supported_sizes:
            supported_sizes = ("1024x1024", "1536x1024", "1024x1536")
        supported_qualities = _string_tuple(meta.get("supported_qualities"))
        if not supported_qualities:
            supported_qualities = ("standard", "hd")
        cost_hint = str(meta.get("cost_hint") or "").strip() or None

    return ModelCapabilities(
        context_window=context_window,
        max_output_tokens=max_output,
        supports_prompt_cache=supports_cache,
        is_reasoning_model=is_reasoning,
        supports_parallel_tool_calls=supports_parallel,
        supported_thinking_levels=supported_thinking,
        thinking_level_map=effective_map,
        input_modalities=input_modalities,
        pricing=pricing,
        supports_adaptive_thinking=supports_adaptive,
        prompt_cache_ttl_short_s=ttl_short,
        prompt_cache_ttl_long_s=ttl_long,
        modality=effective_modality,
        max_labels=max_labels,
        cost_hint=cost_hint,
        supported_sizes=supported_sizes,
        supported_qualities=supported_qualities,
    )
