"""通用模型能力画像推导模块。

将分散在各处的模型特性判断集中到单一纯函数：
上下文窗口、默认输出上限、Prompt Cache 支持、推理模型特征与并行工具调用能力。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from app.ai.model_directory import (
    DEFAULT_CONTEXT_TOKENS,
    suggest_context_tokens,
    suggest_max_output_tokens,
)

ThinkingLevel = Literal["off", "low", "medium", "high"]
THINKING_LEVELS: tuple[ThinkingLevel, ...] = ("off", "low", "medium", "high")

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
    r"claude|anthropic|gpt-|deepseek|gemini|(?:^|[/:\-_])o[134](?:$|[/:\-_])",
    re.IGNORECASE,
)
_PROMPT_CACHE_PROVIDERS = frozenset(
    {"anthropic", "claude", "openai", "deepseek", "gemini", "google"}
)


@dataclass(frozen=True, slots=True)
class ModelCapabilities:
    """模型的通用能力画像。"""

    context_window: int
    max_output_tokens: int
    supports_prompt_cache: bool
    is_reasoning_model: bool
    supports_parallel_tool_calls: bool
    supported_thinking_levels: tuple[ThinkingLevel, ...] = ("off",)


def normalize_thinking_level(raw: str | None, *, default: ThinkingLevel = "off") -> ThinkingLevel:
    """规范化思考强度档位，非法输入回落到默认值。"""
    cleaned = str(raw or "").strip().lower()
    if cleaned in THINKING_LEVELS:
        return cleaned  # type: ignore[return-value]
    return default


def clamp_thinking_level(caps: ModelCapabilities, level: str | None) -> ThinkingLevel:
    """按模型自身支持的能力档位裁剪思考深度（不支持推理的模型固定回落为 ``off``）。"""
    normalized = normalize_thinking_level(level)
    supported = caps.supported_thinking_levels or (("off",) if not caps.is_reasoning_model else THINKING_LEVELS)
    if normalized in supported:
        return normalized
    return supported[-1] if normalized != "off" else "off"


def _is_reasoning_model(model: str) -> bool:
    return bool(model and _REASONING_MODEL_RE.search(model))


def _supports_parallel_tool_calls(model: str) -> bool:
    if model and _NO_PARALLEL_TOOLS_RE.search(model):
        return False
    return True


def _supports_prompt_cache(model: str, provider: str, protocol: str) -> bool:
    if (protocol or "").strip().lower() == "anthropic":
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


def resolve_capabilities(
    model: str,
    *,
    provider: str = "",
    protocol: str = "openai",
    catalog_context: int | None = None,
    catalog_max_output: int | None = None,
    catalog_reasoning: bool | None = None,
) -> ModelCapabilities:
    """结合模型目录元数据与命名特征推导模型能力画像。"""
    normalized_model = (model or "").strip()
    is_reasoning = (
        bool(catalog_reasoning)
        if catalog_reasoning is not None
        else _is_reasoning_model(normalized_model)
    )
    context_window = _resolve_context_window(normalized_model, catalog_context)
    max_output = _resolve_max_output_tokens(
        normalized_model, catalog_max_output, is_reasoning=is_reasoning
    )
    supports_cache = _supports_prompt_cache(normalized_model, provider, protocol)
    supports_parallel = _supports_parallel_tool_calls(normalized_model)

    supported_thinking = THINKING_LEVELS if is_reasoning else ("off",)

    return ModelCapabilities(
        context_window=context_window,
        max_output_tokens=max_output,
        supports_prompt_cache=supports_cache,
        is_reasoning_model=is_reasoning,
        supports_parallel_tool_calls=supports_parallel,
        supported_thinking_levels=supported_thinking,
    )
