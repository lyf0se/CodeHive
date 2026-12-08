"""模型目录服务（CR·模型配置）：拉取远端模型列表 + 元数据登记 + 消费点。

- ``fetch_provider_models``：用 provider 的 key 调 OpenAI 兼容 ``GET /models``
  （Ollama 本机特判 /api/tags），返回带自动推断元数据的**预览**，不落库。
- ``upsert_entries`` / ``list_entries`` / ``delete_entry``：目录维护。
- ``lookup_entry`` / ``effective_context_window`` / ``effective_max_output``：
  消费点——用量统计与输出上限按激活模型的真实元数据计算。
- ``classify`` / ``generate_image``：#31 多类型运行时入口，按 modality 选择
  目录条目并通过共享 HTTP 客户端调用；未配置对应类型时抛 AppError。
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import inspect
import ipaddress
import json
import logging
import math
import os
import posixpath
import re
import time
from collections.abc import Mapping, Sequence
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.catalog import LLM_PROVIDERS, get_llm_provider
from app.ai.http import apply_auth_headers, get_http_client, redact_url_credentials
from app.ai.native_protocols import resolve_native_protocol_alias
from app.core.config import settings
from app.core.errors import AppError
from app.core.security import redact_secrets
from app.models.ai_models import AIModelEntry

LIVE_MODELS_TTL_SECONDS = 600.0
_LIVE_MODELS_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}
_LIVE_CACHE_LOADED = False
_LIVE_CACHE_PATH = settings.clone_root.parent / "live_models_cache.json"
_logger = logging.getLogger(__name__)

# #31 安全约束：secret_ref 环境变量名格式与受控白名单（严禁任意读取 DATABASE_URL 等系统变量）
_ENV_NAME_RE = re.compile(r"^[A-Z][A-Z0-9_]{1,63}$")
_SECRET_ENV_PREFIX = "CODEHIVE_SECRET_"
_PRESET_SECRET_ENV_KEYS = frozenset(
    key
    for preset in LLM_PROVIDERS
    for key in (getattr(preset, "env_keys", ()) or ())
    if isinstance(key, str) and _ENV_NAME_RE.match(key)
)
_ALLOWED_META_KEYS = frozenset(
    {
        "model_type",
        "protocol",
        "base_url",
        "profile_id",
        "secret_ref",
        "max_labels",
        "supported_sizes",
        "supported_qualities",
        "cost_hint",
        "labels",
        "description",
    }
)
_SENSITIVE_META_KEY_RE = re.compile(
    r"(?:^|[-_])(?:api[-_]?key|apikey|secret|token|password|passwd|authorization|"
    r"auth[-_]?header|bearer|credential|credentials|private[-_]?key)(?:$|[-_])",
    re.IGNORECASE,
)
_MAX_META_NESTING_DEPTH = 8
_NUMERIC_OR_HEX_HOST_RE = re.compile(r"^(?:0x[0-9a-f]+|\d+)$", re.IGNORECASE)
_MAX_META_JSON_BYTES = 16 * 1024
_MAX_CLASSIFY_TEXT_CHARS = 32_000
_MAX_CLASSIFY_LABELS = 64
_MAX_CLASSIFY_LABEL_CHARS = 128
_CLASSIFY_TIMEOUT_S = 30.0
_CLASSIFY_MAX_RESPONSE_BYTES = 256 * 1024
_MAX_IMAGE_PROMPT_CHARS = 4_000
_IMAGE_TIMEOUT_S = 60.0
_IMAGE_MAX_RESPONSE_BYTES = 20 * 1024 * 1024
_IMAGE_ALLOWED_SIZES = frozenset(
    {"256x256", "512x512", "1024x1024", "1024x1792", "1792x1024", "1536x1024", "1024x1536"}
)
_IMAGE_ALLOWED_QUALITIES = frozenset({"standard", "hd", "low", "medium", "high", "auto"})
_IMAGE_ALLOWED_STYLES = frozenset({"vivid", "natural"})
_IMAGE_ALLOWED_RESPONSE_FORMATS = frozenset({"url", "b64_json"})


def load_persisted_live_models(*, force: bool = False) -> dict[str, list[dict[str, Any]]]:
    """从磁盘加载上次保存的实时模型元数据，避免服务重启后丢失真实能力与上下文窗口。"""
    global _LIVE_CACHE_LOADED
    if _LIVE_CACHE_LOADED and not force:
        return get_cached_live_models()
    _LIVE_CACHE_LOADED = True
    try:
        if not _LIVE_CACHE_PATH.is_file():
            return {}
        raw = json.loads(_LIVE_CACHE_PATH.read_text(encoding="utf-8"))
        entries = raw.get("entries") if isinstance(raw, dict) else None
        if not isinstance(entries, dict):
            return {}
        now_wall = time.time()
        now_mono = time.monotonic()
        for key, record in entries.items():
            if not isinstance(record, dict):
                continue
            items = record.get("models")
            if not isinstance(items, list) or not items:
                continue
            saved_at = float(record.get("saved_at") or 0.0)
            age = max(0.0, now_wall - saved_at) if saved_at > 0 else LIVE_MODELS_TTL_SECONDS
            _LIVE_MODELS_CACHE[str(key)] = (now_mono - age, list(items))
    except Exception:
        _logger.debug("读取磁盘实时模型缓存失败，已忽略", exc_info=True)
    return {k: list(v) for k, (_, v) in _LIVE_MODELS_CACHE.items() if v}


def _save_persisted_live_models() -> None:
    """把进程内的实时模型缓存原子写入本地 JSON 文件。"""
    try:
        _LIVE_CACHE_PATH.parent.mkdir(parents=True, exist_ok=True)
        now_wall = time.time()
        now_mono = time.monotonic()
        entries: dict[str, Any] = {}
        for key, (ts_mono, items) in _LIVE_MODELS_CACHE.items():
            if not items:
                continue
            age = max(0.0, now_mono - ts_mono)
            entries[key] = {
                "saved_at": now_wall - age,
                "models": list(items),
            }
        payload = json.dumps({"version": 1, "entries": entries}, ensure_ascii=False)
        tmp_path = _LIVE_CACHE_PATH.with_suffix(".tmp")
        tmp_path.write_text(payload, encoding="utf-8")
        os.replace(tmp_path, _LIVE_CACHE_PATH)
    except Exception:
        _logger.debug("保存磁盘实时模型缓存失败，已忽略", exc_info=True)


def get_cached_live_models() -> dict[str, list[dict[str, Any]]]:
    """返回进程内/已加载的实时模型缓存快照（保留上次拉取结果作为重启与离线兜底）。"""
    if not _LIVE_CACHE_LOADED:
        load_persisted_live_models()
    return {key: list(items) for key, (_, items) in list(_LIVE_MODELS_CACHE.items()) if items}


def clear_live_models_cache(*, clear_disk: bool = False) -> None:
    """清空进程内实时模型缓存（测试可传入 clear_disk=False 隔离，同时跳过磁盘重复加载）。"""
    global _LIVE_CACHE_LOADED
    _LIVE_MODELS_CACHE.clear()
    _LIVE_CACHE_LOADED = True
    if clear_disk:
        try:
            if _LIVE_CACHE_PATH.exists():
                _LIVE_CACHE_PATH.unlink()
        except Exception:
            pass


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and int(value) > 0:
        return int(value)
    return None


def _parse_live_model_items(payload: Any) -> list[dict[str, Any]]:
    """从 OpenAI / OpenRouter / Anthropic / Ollama 响应中提取模型 ID 与真实元数据。"""
    raw_list: list[Any] = []
    if isinstance(payload, dict) and isinstance(payload.get("data"), list):
        raw_list = payload["data"]
    elif isinstance(payload, dict) and isinstance(payload.get("models"), list):
        raw_list = payload["models"]

    parsed: list[dict[str, Any]] = []
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or item.get("name") or item.get("model") or "").strip()
        if not model_id:
            continue
        top_provider = (
            item.get("top_provider") if isinstance(item.get("top_provider"), dict) else {}
        )
        ctx = (
            _positive_int(item.get("context_length"))
            or _positive_int(item.get("context_window"))
            or _positive_int(item.get("max_context_length"))
            or _positive_int(item.get("inputTokenLimit"))
            or _positive_int(top_provider.get("context_length"))
        )
        max_out = (
            _positive_int(item.get("max_completion_tokens"))
            or _positive_int(item.get("max_output_tokens"))
            or _positive_int(item.get("outputTokenLimit"))
            or _positive_int(item.get("max_tokens"))
            or _positive_int(top_provider.get("max_completion_tokens"))
        )
        display_name = str(item.get("display_name") or item.get("name") or "").strip()
        raw_reasoning = item.get("reasoning")
        is_reasoning: bool | None = raw_reasoning if isinstance(raw_reasoning, bool) else None

        # 解析上游接口声明的真实思考档位（兼容多种常见网关字段格式）。
        extracted_levels: list[str] = []
        raw_levels = item.get("reasoning_levels")
        if isinstance(raw_levels, list):
            for lvl in raw_levels:
                val = str(lvl or "").strip().lower()
                if val and val not in extracted_levels:
                    extracted_levels.append(val)
        raw_supported = item.get("supported_reasoning_levels")
        if isinstance(raw_supported, list):
            for entry_lvl in raw_supported:
                if isinstance(entry_lvl, dict):
                    val = (
                        str(entry_lvl.get("effort") or entry_lvl.get("level") or "").strip().lower()
                    )
                else:
                    val = str(entry_lvl or "").strip().lower()
                if val and val not in extracted_levels:
                    extracted_levels.append(val)
        raw_opts = item.get("reasoning_options")
        if isinstance(raw_opts, list):
            for opt in raw_opts:
                if (
                    isinstance(opt, dict)
                    and opt.get("type") == "effort"
                    and isinstance(opt.get("values"), list)
                ):
                    for v in opt["values"]:
                        val = str(v or "").strip().lower()
                        if val and val not in ("default", "null") and val not in extracted_levels:
                            extracted_levels.append(val)

        from app.ai.capabilities import build_thinking_level_map, parse_model_pricing

        thinking_level_map = (
            build_thinking_level_map(extracted_levels) if extracted_levels else None
        )
        if is_reasoning is None and extracted_levels:
            if any(lvl not in ("none", "off") for lvl in extracted_levels):
                is_reasoning = True

        raw_mods = None
        if isinstance(item.get("modalities"), dict):
            raw_mods = item["modalities"].get("input")
        elif isinstance(item.get("architecture"), dict):
            raw_mods = item["architecture"].get("input_modalities")
        elif isinstance(item.get("input_modalities"), list):
            raw_mods = item.get("input_modalities")
        input_modalities = (
            [str(m).strip().lower() for m in raw_mods if str(m or "").strip()]
            if isinstance(raw_mods, list)
            else None
        )
        parsed_pricing = parse_model_pricing(
            item.get("pricing") if isinstance(item.get("pricing"), dict) else None
        )
        # Prompt Cache TTL：仅采信上游显式声明的秒数；缺失保持 None，
        # 由 capabilities 回落到预设；预设也没有时预热自动停用。
        ttl_short = (
            _positive_int(item.get("prompt_cache_ttl_short_s"))
            or _positive_int(item.get("cache_ttl_short_s"))
            or _positive_int(item.get("prompt_cache_ttl_seconds"))
        )
        ttl_long = _positive_int(item.get("prompt_cache_ttl_long_s")) or _positive_int(
            item.get("cache_ttl_long_s")
        )

        parsed.append(
            {
                "model_id": model_id,
                "display_name": display_name,
                "context_tokens": ctx,
                "max_output_tokens": max_out,
                "is_reasoning": is_reasoning,
                "reasoning_levels": extracted_levels or None,
                "thinking_level_map": thinking_level_map,
                "input_modalities": input_modalities or None,
                "pricing": parsed_pricing.to_dict() if parsed_pricing is not None else None,
                "prompt_cache_ttl_short_s": ttl_short,
                "prompt_cache_ttl_long_s": ttl_long,
            }
        )
    return parsed


# #31 多类型模型运行时：在原有 chat/vision/embedding 之上接纳 classifier/image。
MODALITIES = ("chat", "vision", "embedding", "classifier", "image")
DEFAULT_CONTEXT_TOKENS = 32_768
DEFAULT_MAX_OUTPUT_TOKENS = 4_096

_CONTEXT_HINTS: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"1m|1m\b|million", re.IGNORECASE), 1_000_000),
    (re.compile(r"256k"), 256_000),
    (re.compile(r"200k"), 200_000),
    (
        re.compile(
            r"128k|4o|omni|gemini|claude|gpt-4\.1|gpt-5|o[34](?:$|[-_])|deepseek-(?:flash|v[34])",
            re.IGNORECASE,
        ),
        128_000,
    ),
    (re.compile(r"64k"), 64_000),
    (re.compile(r"32k"), 32_768),
    (re.compile(r"16k"), 16_384),
    (re.compile(r"8k|-8b", re.IGNORECASE), 8_192),
)


def extract_authoritative_live_limits(
    live_meta: Mapping[str, Any] | None,
) -> tuple[int | None, int | None]:
    """仅从实时目录缓存提取上游实测限制（严禁启发式默认值毒化现代模型窗口/输出推导）。"""
    if not isinstance(live_meta, Mapping):
        return None, None
    # 新版缓存已显式写入 context_tokens 键（上游未返回时为 None），绝不回退 suggested_*。
    if "context_tokens" in live_meta:
        raw_ctx = live_meta.get("context_tokens")
        ctx = (
            raw_ctx
            if isinstance(raw_ctx, int) and not isinstance(raw_ctx, bool) and raw_ctx > 0
            else None
        )
        raw_max = live_meta.get("max_output_tokens")
        max_out = (
            raw_max
            if isinstance(raw_max, int) and not isinstance(raw_max, bool) and raw_max > 0
            else None
        )
        return ctx, max_out

    # 兼容缺失 context_tokens 键的旧缓存/外部测试条目：忽略 8K/32K/64K 默认启发值，仅采信显式高上限实测值。
    raw_ctx = live_meta.get("suggested_context_tokens")
    ctx = (
        raw_ctx
        if isinstance(raw_ctx, int)
        and not isinstance(raw_ctx, bool)
        and raw_ctx > 32_768
        and raw_ctx != 65_536
        else None
    )
    raw_max = live_meta.get("suggested_max_output_tokens")
    max_out = (
        raw_max
        if isinstance(raw_max, int) and not isinstance(raw_max, bool) and raw_max > 8_192
        else None
    )
    return ctx, max_out


_REASONER_RE = re.compile(r"reasoner|r1|thinking|deepseek-r", re.IGNORECASE)
_VISION_RE = re.compile(r"-vl|vision|4o|omni|gemini|gpt-4-turbo|qvq", re.IGNORECASE)
_EMBED_RE = re.compile(r"embed|bge|text-embedding", re.IGNORECASE)
_CLASSIFIER_RE = re.compile(r"classif|intent|moderat|nli|rerank", re.IGNORECASE)
_IMAGE_RE = re.compile(
    r"image|dall[-_]?e|imagen|stable[-_]?diffusion|flux|midjourney", re.IGNORECASE
)


def suggest_modality(model_id: str, provider_id: str = "") -> str:
    lowered = f"{provider_id} {model_id}".lower()
    # classifier/image 优先于既有类型判定：reranker 名字含 bge 但语义是排序而非向量化，
    # 图像生成模型名常含 image/vision 字样但语义是产出图像而非消费图像。
    # 归错类型会让运行时选错端点，故必须在 embedding/vision 之前判定。
    if _IMAGE_RE.search(lowered):
        return "image"
    if _CLASSIFIER_RE.search(lowered):
        return "classifier"
    if _EMBED_RE.search(lowered) or provider_id in {"hash"}:
        return "embedding"
    if _VISION_RE.search(lowered):
        return "vision"
    return "chat"


def suggest_context_tokens(model_id: str) -> int | None:
    for pattern, tokens in _CONTEXT_HINTS:
        if pattern.search(model_id):
            return tokens
    if _REASONER_RE.search(model_id):
        return 65_536
    return DEFAULT_CONTEXT_TOKENS


def suggest_max_output_tokens(model_id: str) -> int | None:
    if _REASONER_RE.search(model_id):
        return 8_192
    return DEFAULT_MAX_OUTPUT_TOKENS


def _resolve_base_url(provider_id: str, override: str | None) -> str:
    if override and override.strip():
        return override.strip().rstrip("/")
    preset = get_llm_provider(provider_id)
    if preset and preset.base_url:
        return preset.base_url.rstrip("/")
    raise ValueError(f"unknown provider or missing base_url: {provider_id}")


def _is_ollama(base_url: str) -> bool:
    return "127.0.0.1" in base_url or "localhost" in base_url


def _same_host_as_preset(base_url: str, preset: Any) -> bool:
    """判断给定 base_url 与供应商官方预设是否同源（方案/主机名/端口一致）。"""
    preset_base = getattr(preset, "base_url", "") if preset is not None else ""
    if not preset_base:
        return False
    target = urlparse(str(base_url or "").strip())
    official = urlparse(str(preset_base).strip())
    if not target.scheme or not target.hostname or not official.scheme or not official.hostname:
        return False
    return (
        target.scheme.lower() == official.scheme.lower()
        and target.hostname.lower() == official.hostname.lower()
        and target.port == official.port
    )


async def fetch_provider_models(
    provider_id: str,
    *,
    base_url: str | None = None,
    api_key: str | None = None,
    profile_id: str | None = None,
    protocol: str | None = None,
    auth_type: str | None = None,
    cache_live: bool = False,
) -> dict[str, Any]:
    """跨协议实时拉取供应商远端模型列表（OpenAI / Responses / Anthropic / Ollama）。

    返回预览（不写库）：提取远端上下文/输出长度等真实字段，缺失时回落内置预设与命名推断。
    """
    from app.ai.runtime import current
    from app.services.ai_settings_service import (
        _env_api_key,
        _require_key_for_base_url_change,
        _validate_base_url,
    )

    stored = current()
    profiles = getattr(stored, "llm_profiles", ()) or ()
    matched_prof = None
    if profile_id:
        matched_prof = next((p for p in profiles if getattr(p, "id", "") == profile_id), None)
    if matched_prof is None and not profile_id and provider_id != "custom":
        matched_prof = next(
            (p for p in profiles if getattr(p, "provider", "") == provider_id), None
        )

    preset = get_llm_provider(provider_id)
    effective_base_override = base_url or (matched_prof.base_url if matched_prof else None)
    resolved_base = _resolve_base_url(provider_id, effective_base_override)

    eff_auth = (
        (auth_type or (getattr(matched_prof, "auth_type", "") if matched_prof else "") or "api_key")
        .strip()
        .lower()
    )
    eff_proto = resolve_native_protocol_alias(
        protocol
        or (getattr(matched_prof, "protocol", "") if matched_prof else "")
        or (preset.protocol if preset else "openai")
    )

    # 显式传入的 key 优先；当鉴权为 none 时严禁加载或外泄任何 Key；
    # 仅在未指定 profile_id（未传套餐）或命中的正是当前激活主套餐时才允许回退 stored.llm_api_key；
    # 且仅当目标端点与预设官方同源时，无 Key 套餐才允许回退环境变量 Key，防止发往自定义三方域名。
    if eff_auth == "none":
        resolved_key = ""
    else:
        resolved_key = (api_key or "").strip()
        if not resolved_key and matched_prof is not None:
            resolved_key = (getattr(matched_prof, "api_key", "") or "").strip()
        can_fallback_stored_key = (matched_prof is None and not profile_id) or (
            matched_prof is not None
            and getattr(matched_prof, "id", "") == getattr(stored, "llm_profile_id", "")
        )
        if (
            not resolved_key
            and can_fallback_stored_key
            and provider_id != "custom"
            and getattr(stored, "llm_provider", "") == provider_id
        ):
            resolved_key = (getattr(stored, "llm_api_key", "") or "").strip()
        if (
            not resolved_key
            and not (profile_id and matched_prof is None)
            and preset is not None
            and _same_host_as_preset(resolved_base, preset)
        ):
            resolved_key = _env_api_key(provider_id, "llm")

    # 审计约束：更换目标主机必须在同一请求里显式携带 key，禁止把旧密钥发往未知域名。
    stored_key_for_guard = (
        (getattr(matched_prof, "api_key", "") or "")
        if matched_prof is not None
        else (
            getattr(stored, "llm_api_key", "")
            if (not profile_id and provider_id != "custom")
            else ""
        )
    )
    if matched_prof is not None or (
        not profile_id
        and provider_id != "custom"
        and getattr(stored, "llm_provider", "") == provider_id
    ):
        old_base = (
            (
                (
                    getattr(matched_prof, "base_url", "")
                    if matched_prof is not None
                    else getattr(stored, "llm_base_url", "")
                )
                or ""
            )
            .strip()
            .rstrip("/")
        )
        if not old_base and preset is not None:
            old_base = (preset.base_url or "").rstrip("/")
        if old_base:
            _require_key_for_base_url_change(
                old_base_url=old_base,
                new_base_url=resolved_base,
                key_provided=bool((api_key or "").strip()),
                stored_key=stored_key_for_guard,
                label="LLM",
            )

    requires_key = (preset.requires_key if preset is not None else True) and eff_auth != "none"
    # 需要认证的供应商无密钥时直接返回静态内置目录，不发网络请求避免无意义 401。
    if not resolved_key and requires_key and preset is not None:
        builtin = list(preset.models)
        if builtin:
            return {
                "provider_id": provider_id,
                "base_url": resolved_base,
                "models": [
                    {
                        "model_id": model.id,
                        "display_name": model.label,
                        "known": True,
                        "suggested_modality": model.modality
                        if model.modality != "chat"
                        else suggest_modality(model.id, provider_id),
                        "suggested_context_tokens": model.context_tokens
                        or suggest_context_tokens(model.id),
                        "suggested_max_output_tokens": model.max_output_tokens
                        or suggest_max_output_tokens(model.id),
                        "prompt_cache_ttl_short_s": model.prompt_cache_ttl_short_s or None,
                        "prompt_cache_ttl_long_s": model.prompt_cache_ttl_long_s or None,
                    }
                    for model in builtin
                ],
                "error": "",
            }

    resolved_base = _validate_base_url(resolved_base, allow_empty=False)

    # Bedrock / Vertex / Azure 没有兼容 OpenAI GET /models 列表接口；
    # 严禁将 Bedrock AK:SK 填入 Bearer 头外发，统一返回预设目录或提示手动填写。
    if eff_proto in {"bedrock", "vertex", "azure"}:
        builtin = list(preset.models) if preset is not None else []
        return {
            "provider_id": provider_id,
            "base_url": resolved_base,
            "models": [
                {
                    "model_id": model.id,
                    "display_name": model.label,
                    "known": True,
                    "suggested_modality": model.modality
                    if model.modality != "chat"
                    else suggest_modality(model.id, provider_id),
                    "suggested_context_tokens": model.context_tokens
                    or suggest_context_tokens(model.id),
                    "suggested_max_output_tokens": model.max_output_tokens
                    or suggest_max_output_tokens(model.id),
                    "prompt_cache_ttl_short_s": model.prompt_cache_ttl_short_s or None,
                    "prompt_cache_ttl_long_s": model.prompt_cache_ttl_long_s or None,
                }
                for model in builtin
            ],
            "error": ""
            if builtin
            else f"{eff_proto} 协议暂不支持自动拉取远端模型列表，请手动填写模型或 Deployment ID。",
        }

    headers: dict[str, str] = dict(preset.headers) if preset is not None else {}
    if eff_proto == "anthropic":
        headers["anthropic-version"] = "2023-06-01"
        if resolved_key:
            if eff_auth == "oauth":
                headers["Authorization"] = f"Bearer {resolved_key}"
            else:
                headers["x-api-key"] = resolved_key
    elif eff_proto == "gemini":
        if resolved_key:
            headers["x-goog-api-key"] = resolved_key
    elif resolved_key:
        headers["Authorization"] = f"Bearer {resolved_key}"

    client = get_http_client()
    if eff_proto == "anthropic":
        models_url = (
            f"{resolved_base}/models"
            if resolved_base.endswith("/v1")
            else f"{resolved_base}/v1/models"
        )
        urls = [models_url]
    elif eff_proto == "gemini":
        gemini_models_url = (
            f"{resolved_base}/models"
            if re.search(r"/v1(?:beta\d*)?$", resolved_base)
            else f"{resolved_base}/v1beta/models"
        )
        urls = [gemini_models_url]
    else:
        urls = [f"{resolved_base}/models"]
        if _is_ollama(resolved_base):
            ollama_base = re.sub(r"/v1/?$", "", resolved_base)
            urls.append(f"{ollama_base}/api/tags")

    preset_by_id = {pm.id: pm for pm in (preset.models if preset else ())}
    last_error = ""
    for url in urls:
        try:
            response = await client.get(url, headers=headers)
        except httpx.HTTPError as exc:
            # 异常文案可能内嵌代理 URL（含账号密码），预览错误必须先脱敏。
            last_error = redact_url_credentials(str(exc))[:300]
            continue
        if response.status_code >= 400:
            last_error = f"HTTP {response.status_code}: {response.text[:200]}"
            continue
        try:
            payload = response.json()
        except ValueError:
            last_error = "endpoint returned non-JSON"
            continue
        parsed_items = _parse_live_model_items(payload)
        models = []
        for entry in parsed_items:
            model_id = entry["model_id"]
            if eff_proto == "gemini" and model_id.startswith("models/"):
                model_id = model_id[len("models/") :]
            pm = preset_by_id.get(model_id)
            ctx = (
                entry["context_tokens"]
                or (pm.context_tokens if pm and pm.context_tokens > 0 else None)
                or suggest_context_tokens(model_id)
            )
            max_out = (
                entry["max_output_tokens"]
                or (pm.max_output_tokens if pm and pm.max_output_tokens > 0 else None)
                or suggest_max_output_tokens(model_id)
            )
            modality = (
                pm.modality
                if pm and pm.modality != "chat"
                else suggest_modality(model_id, provider_id)
            )
            mods = entry.get("input_modalities") or (
                list(pm.input_modalities) if pm and pm.input_modalities else None
            )
            models.append(
                {
                    "model_id": model_id,
                    "display_name": entry["display_name"] or (pm.label if pm else ""),
                    "known": model_id in preset_by_id,
                    "suggested_modality": modality,
                    "context_tokens": entry["context_tokens"],
                    "max_output_tokens": entry["max_output_tokens"],
                    "suggested_context_tokens": ctx,
                    "suggested_max_output_tokens": max_out,
                    "is_reasoning": entry.get("is_reasoning"),
                    "reasoning_levels": entry.get("reasoning_levels"),
                    "thinking_level_map": entry.get("thinking_level_map"),
                    "input_modalities": mods,
                    "supports_vision": bool(mods and "image" in mods),
                    "pricing": entry.get("pricing"),
                    "prompt_cache_ttl_short_s": entry.get("prompt_cache_ttl_short_s")
                    or (
                        pm.prompt_cache_ttl_short_s
                        if pm and pm.prompt_cache_ttl_short_s > 0
                        else None
                    ),
                    "prompt_cache_ttl_long_s": entry.get("prompt_cache_ttl_long_s")
                    or (
                        pm.prompt_cache_ttl_long_s
                        if pm and pm.prompt_cache_ttl_long_s > 0
                        else None
                    ),
                }
            )
        if cache_live and models:
            cache_key = profile_id or provider_id
            _LIVE_MODELS_CACHE[cache_key] = (time.monotonic(), list(models))
            _save_persisted_live_models()
        return {
            "provider_id": provider_id,
            "base_url": resolved_base,
            "models": models,
            "error": "",
        }
    return {
        "provider_id": provider_id,
        "base_url": resolved_base,
        "models": [],
        "error": last_error or "no models returned",
    }


async def refresh_registry_live_models(
    config: Any,
    *,
    provider_id: str | None = None,
    profile_id: str | None = None,
    force: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """并发刷新单个或全部已配置供应商的实时模型缓存。"""
    from app.services.ai_settings_service import _env_api_key

    now = time.monotonic()
    targets: list[tuple[str, str, str | None, str | None, str | None, str | None, str | None]] = []
    seen_providers: set[str] = set()

    for prof in getattr(config, "llm_profiles", ()) or ():
        seen_providers.add(prof.provider)
        if profile_id and prof.id != profile_id:
            continue
        if provider_id and prof.provider != provider_id:
            continue
        preset = get_llm_provider(prof.provider)
        allow_env = (
            prof.auth_type != "none"
            and preset is not None
            and _same_host_as_preset(prof.base_url, preset)
        )
        eff_key = (
            ""
            if prof.auth_type == "none"
            else (
                (prof.api_key or "").strip()
                or (_env_api_key(prof.provider, "llm") if allow_env else "")
            )
        )
        requires_key = (preset.requires_key if preset else True) and prof.auth_type != "none"
        if not prof.base_url or (requires_key and not eff_key):
            continue
        targets.append(
            (
                prof.id,
                prof.provider,
                prof.id,
                prof.base_url,
                eff_key or None,
                prof.protocol,
                prof.auth_type,
            )
        )

    for preset in LLM_PROVIDERS:
        if preset.custom or preset.id in seen_providers or not preset.base_url:
            continue
        if profile_id and preset.id != profile_id:
            continue
        if provider_id and preset.id != provider_id:
            continue
        env_key = _env_api_key(preset.id, "llm")
        if preset.requires_key and not env_key:
            continue
        targets.append(
            (
                preset.id,
                preset.id,
                None,
                preset.base_url,
                env_key or None,
                preset.protocol,
                "api_key",
            )
        )

    async def _fetch_one(
        cache_key: str,
        prov_id: str,
        target_profile_id: str | None,
        base: str | None,
        key: str | None,
        proto: str | None,
        auth: str | None,
    ) -> None:
        if not force:
            cached = _LIVE_MODELS_CACHE.get(cache_key)
            if cached and (now - cached[0]) < LIVE_MODELS_TTL_SECONDS:
                return
        try:
            await asyncio.wait_for(
                fetch_provider_models(
                    prov_id,
                    base_url=base,
                    api_key=key,
                    profile_id=target_profile_id,
                    protocol=proto,
                    auth_type=auth,
                    cache_live=True,
                ),
                timeout=8.0,
            )
        except Exception:
            return None

    if targets:
        await asyncio.gather(
            *(_fetch_one(ck, pv, pid, bu, ak, pr, au) for ck, pv, pid, bu, ak, pr, au in targets),
            return_exceptions=True,
        )
    return get_cached_live_models()


async def list_entries(
    db: AsyncSession,
    *,
    provider_id: str | None = None,
    modality: str | None = None,
) -> list[AIModelEntry]:
    statement = select(AIModelEntry).order_by(AIModelEntry.provider_id, AIModelEntry.model_id)
    if provider_id:
        statement = statement.where(AIModelEntry.provider_id == provider_id)
    if modality:
        statement = statement.where(AIModelEntry.modality == modality)
    rows = await db.scalars(statement)
    return list(rows)


async def lookup_entry(db: AsyncSession, provider_id: str, model_id: str) -> AIModelEntry | None:
    return await db.scalar(
        select(AIModelEntry).where(
            AIModelEntry.provider_id == provider_id,
            AIModelEntry.model_id == model_id,
        )
    )


async def upsert_entries(
    db: AsyncSession,
    provider_id: str,
    items: list[dict[str, Any]],
) -> list[AIModelEntry]:
    """批量登记/更新；已存在的按 (provider_id, model_id) 覆盖元数据。"""
    existing = {entry.model_id: entry for entry in await list_entries(db, provider_id=provider_id)}
    result: list[AIModelEntry] = []
    for item in items:
        model_id = str(item.get("model_id") or "").strip()
        if not model_id:
            continue
        modality = str(item.get("modality") or suggest_modality(model_id, provider_id))
        if modality not in MODALITIES:
            modality = "chat"
        source = str(item.get("source") or "manual")
        if source not in {"preset", "fetched", "manual"}:
            source = "manual"
        raw_meta = item.get("meta")
        sanitized_meta = _sanitize_model_meta(raw_meta) if isinstance(raw_meta, Mapping) else None
        entry = existing.get(model_id)
        if entry is None:
            entry = AIModelEntry(provider_id=provider_id, model_id=model_id)
            db.add(entry)
        entry.display_name = str(item.get("display_name") or model_id)
        entry.modality = modality
        # #31 meta 画像（model_type / protocol 等）走既有 JSON 列，无需新迁移；
        # 本次登记未携带 meta（或显式为 None）时保留原值，避免覆盖已录入的能力声明。
        if sanitized_meta is not None:
            entry.meta = sanitized_meta
        elif getattr(entry, "meta", None) is None:
            entry.meta = {}
        entry.context_tokens = item.get("context_tokens")
        entry.max_output_tokens = item.get("max_output_tokens")
        entry.enabled = bool(item.get("enabled", True))
        entry.source = source
        result.append(entry)
    await db.commit()
    return result


async def delete_entry(db: AsyncSession, entry_id: Any) -> bool:
    entry = await db.get(AIModelEntry, entry_id)
    if entry is None:
        return False
    await db.delete(entry)
    await db.commit()
    return True


async def lookup_active_entry(db: AsyncSession) -> AIModelEntry | None:
    """当前激活 provider+model 的目录条目（无则 None）。"""
    from app.ai.runtime import current

    config = current()
    if not config.llm_model:
        return None
    return await lookup_entry(db, config.llm_provider, config.llm_model)


async def effective_context_window(db: AsyncSession) -> int:
    """激活模型的上下文长度；目录未登记时回退全局默认。"""
    entry = await lookup_active_entry(db)
    if entry is not None and entry.context_tokens:
        return int(entry.context_tokens)
    return settings.llm_context_window


async def effective_max_output_tokens(db: AsyncSession) -> int | None:
    entry = await lookup_active_entry(db)
    if entry is not None and entry.max_output_tokens:
        return int(entry.max_output_tokens)
    return None


# ------------------------------------------------------------------ #31 多类型运行时


def _is_allowed_secret_env(env_name: str) -> bool:
    """仅允许符合命名规范且位于受控凭据白名单内的环境变量名。"""
    if not _ENV_NAME_RE.match(env_name):
        return False
    return env_name.startswith(_SECRET_ENV_PREFIX) or env_name in _PRESET_SECRET_ENV_KEYS


def _validate_secret_ref(raw_ref: Any) -> str | None:
    """校验并返回合法的 ``env:NAME``；非法或不在白名单内则抛出 400 AppError。"""
    if raw_ref is None:
        return None
    text = str(raw_ref).strip()
    if not text:
        return None
    if not text.startswith("env:"):
        raise AppError(400, "invalid_secret_ref", "secret_ref 必须以 env: 开头")
    env_name = text[4:].strip()
    if not _is_allowed_secret_env(env_name):
        raise AppError(
            400,
            "invalid_secret_ref",
            f"secret_ref 环境变量不在安全白名单中：{env_name or '<empty>'}",
            {"env_name": env_name},
        )
    return f"env:{env_name}"


def _contains_sensitive_meta_key(value: Any, *, _depth: int = 0) -> str | None:
    """递归检测嵌套结构中是否包含疑似密钥/令牌字段名，超过深度上限直接拒之门外。"""
    if _depth > _MAX_META_NESTING_DEPTH:
        raise AppError(
            400,
            "invalid_model_meta",
            f"模型 meta 嵌套层级超过上限（最大 {_MAX_META_NESTING_DEPTH} 层）",
        )
    if isinstance(value, Mapping):
        for key, item in value.items():
            key_str = str(key).strip()
            if _SENSITIVE_META_KEY_RE.search(key_str):
                return key_str
            nested = _contains_sensitive_meta_key(item, _depth=_depth + 1)
            if nested is not None:
                return nested
    elif isinstance(value, (list, tuple)):
        for item in value:
            nested = _contains_sensitive_meta_key(item, _depth=_depth + 1)
            if nested is not None:
                return nested
    return None


def _sanitize_model_meta(raw_meta: Mapping[str, Any]) -> dict[str, Any]:
    """对目录条目的 meta 实行键白名单、密钥拦截、URL 校验与体积上限。"""
    from app.services.ai_settings_service import _validate_base_url

    cleaned: dict[str, Any] = {}
    for raw_key, value in raw_meta.items():
        key = str(raw_key)
        # 兼容旧调用方传小写 api_key：直接剥离并记录告警，严禁隐式提升为 secret_ref。
        if key == "api_key":
            if isinstance(value, str) and value.strip():
                _logger.warning(
                    "模型目录条目含明文 api_key，已丢弃；请改用 secret_ref=env:CODEHIVE_SECRET_*"
                )
            continue
        if key not in _ALLOWED_META_KEYS:
            raise AppError(
                400,
                "invalid_model_meta",
                f"模型 meta 包含未允许的字段：{key}",
                {"field": key},
            )
        if key == "secret_ref":
            validated_ref = _validate_secret_ref(value)
            if validated_ref is not None:
                cleaned["secret_ref"] = validated_ref
            continue
        if key == "base_url":
            raw_url = str(value or "").strip()
            if raw_url:
                cleaned["base_url"] = _validate_base_url(raw_url, allow_empty=False)
            continue
        if key in {"supported_sizes", "supported_qualities"}:
            if not isinstance(value, (list, tuple)) or not value:
                raise AppError(
                    400,
                    "invalid_model_meta",
                    f"模型 meta 字段 {key} 必须为非空字符串列表",
                    {"field": key},
                )
            normalized_items: list[str] = []
            for item in value:
                if not isinstance(item, str) or not item.strip():
                    raise AppError(
                        400,
                        "invalid_model_meta",
                        f"模型 meta 字段 {key} 仅允许包含非空字符串",
                        {"field": key},
                    )
                normalized_items.append(item.strip())
            cleaned[key] = normalized_items
            continue
        nested_secret = _contains_sensitive_meta_key(value)
        if nested_secret is not None:
            raise AppError(
                400,
                "invalid_model_meta",
                f"模型 meta 嵌套结构禁止包含敏感字段：{nested_secret}",
                {"field": nested_secret},
            )
        cleaned[key] = value

    try:
        encoded = json.dumps(cleaned, ensure_ascii=False).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise AppError(400, "invalid_model_meta", "模型 meta 必须可 JSON 序列化") from exc
    if len(encoded) > _MAX_META_JSON_BYTES:
        raise AppError(
            400,
            "invalid_model_meta",
            f"模型 meta 体积超过上限（最大 {_MAX_META_JSON_BYTES} 字节）",
        )
    return cleaned


async def _resolve_modality_entry(
    db: AsyncSession,
    modality: str,
    *,
    provider_id: str | None = None,
    model_id: str | None = None,
) -> AIModelEntry:
    """为 classifier/image 运行时选定目录条目。

    优先按调用方指定的 provider_id / model_id 筛选；未配置时抛 503，非法 modality 抛 400。
    """
    if modality not in MODALITIES:
        raise AppError(
            400,
            "invalid_modality",
            f"不支持的模型类型：{modality}",
            {"modality": modality, "supported": list(MODALITIES)},
        )
    if provider_id and model_id:
        entry = await lookup_entry(db, provider_id, model_id)
        if entry is not None and entry.enabled and entry.modality == modality:
            return entry
        raise AppError(
            503,
            f"{modality}_model_not_configured",
            f"指定的 {modality} 模型未在目录中登记或类型不匹配：{provider_id}/{model_id}",
            {"provider_id": provider_id, "model_id": model_id, "modality": modality},
        )
    rows = await list_entries(db, provider_id=provider_id, modality=modality)
    entry = next(
        (row for row in rows if row.enabled and (not model_id or row.model_id == model_id)),
        None,
    )
    if entry is None:
        raise AppError(
            503,
            f"{modality}_model_not_configured",
            f"未配置可用的 {modality} 模型，请先在 AI 模型目录中登记",
            {"modality": modality, "provider_id": provider_id, "model_id": model_id},
        )
    return entry


def _entry_protocol(entry: AIModelEntry) -> str:
    """按 meta → profile → preset → openai 回退解析协议画像；非 openai 明确 501。

    #31 契约：classifier/image 运行时只实现了 OpenAI 兼容端点构建，
    非 openai 值在入口处明确抛 501，绝不悄悄按 openai 发包造成协议错配。
    """
    from app.ai.protocols import PROTOCOLS
    from app.ai.runtime import current

    meta = entry.meta if isinstance(entry.meta, Mapping) else {}
    protocol = str(meta.get("protocol") or "").strip().lower()
    if not protocol:
        config = current()
        profile_id = str(meta.get("profile_id") or "").strip()
        profiles = getattr(config, "llm_profiles", ()) or ()
        matched_profile = (
            next((p for p in profiles if getattr(p, "id", "") == profile_id), None)
            if profile_id
            else next(
                (p for p in profiles if getattr(p, "provider", "") == entry.provider_id),
                None,
            )
        )
        if matched_profile is not None:
            protocol = str(getattr(matched_profile, "protocol", "") or "").strip().lower()
    if not protocol:
        preset = get_llm_provider(entry.provider_id)
        if preset is not None and getattr(preset, "protocol", ""):
            protocol = str(preset.protocol).strip().lower()
    if not protocol:
        protocol = "openai"
    protocol = resolve_native_protocol_alias(protocol)
    if protocol not in PROTOCOLS:
        raise AppError(
            400,
            "invalid_modality_protocol",
            f"不支持的协议画像：{protocol}（仅接受 openai）",
            {"protocol": protocol},
        )
    if protocol != "openai":
        raise AppError(
            501,
            f"protocol_{protocol}_not_implemented",
            f"classifier/image 运行时尚未实现 {protocol} 协议构建，请使用 openai 兼容端点",
            {"protocol": protocol},
        )
    return protocol


def _check_runtime_protocol(entry: AIModelEntry) -> None:
    """在发请求前显式校验协议，确保 501 契约稳定生效。"""
    _entry_protocol(entry)


def _origin_and_path(url: str) -> tuple[str, str, int, str] | None:
    parsed = urlparse(str(url or "").strip())
    if not parsed.scheme or not parsed.hostname:
        return None
    raw_path = parsed.path or ""
    if "\\" in raw_path or any(part == ".." for part in raw_path.split("/")):
        return None
    norm_path = ""
    if raw_path:
        norm_path = posixpath.normpath(raw_path).rstrip("/")
        if norm_path == ".":
            norm_path = ""
    scheme = parsed.scheme.lower()
    port = parsed.port or (443 if scheme == "https" else 80 if scheme == "http" else 0)
    return (scheme, parsed.hostname.lower().rstrip("."), port, norm_path)


def _same_origin_and_prefix(target_url: str, source_url: str) -> bool:
    """仅当 scheme/host/port 同源且路径匹配时允许继承主 LLM 凭据。"""
    target = _origin_and_path(target_url)
    source = _origin_and_path(source_url)
    if target is None or source is None:
        return False
    if target[:3] != source[:3]:
        return False
    src_path = source[3]
    tgt_path = target[3]
    if not src_path:
        return True
    return tgt_path == src_path or tgt_path.startswith(src_path + "/")


def _primary_base_url_for_config(config: Any) -> str:
    explicit = str(getattr(config, "llm_base_url", "") or "").strip()
    if explicit:
        return explicit
    preset = get_llm_provider(str(getattr(config, "llm_provider", "") or ""))
    return str(preset.base_url or "") if preset is not None else ""


async def _entry_headers(entry: AIModelEntry) -> dict[str, str]:
    """按目录条目所属 provider 与同源边界生成鉴权头；严禁将主凭据发往非同源外部地址。"""
    from app.ai.credentials import resolve_credential_provider
    from app.ai.runtime import current

    config = current()
    proto = _entry_protocol(entry)
    target_base = _entry_base_url(entry)
    meta = entry.meta if isinstance(entry.meta, Mapping) else {}
    headers: dict[str, str] = {}

    profile_id = str(meta.get("profile_id") or "").strip()
    matched_profile = None
    if profile_id:
        matched_profile = next(
            (
                p
                for p in (getattr(config, "llm_profiles", ()) or ())
                if getattr(p, "id", "") == profile_id
            ),
            None,
        )

    inherit_primary = False
    if profile_id:
        # 显式绑定套餐时，只有命中同源激活套餐本身才继承主配置凭据；
        # 命中非激活套餐时严格隔离，绝不读取主配置的 llm_api_key/oauth/custom_headers。
        if matched_profile is not None:
            prof_provider = getattr(matched_profile, "provider", "")
            prof_base = str(getattr(matched_profile, "base_url", "") or "").strip()
            if not prof_base:
                prof_preset = get_llm_provider(prof_provider)
                prof_base = str(prof_preset.base_url or "") if prof_preset is not None else ""
            if (
                prof_provider == entry.provider_id
                and prof_base
                and _same_origin_and_prefix(target_base, prof_base)
            ):
                active_profile_id = str(getattr(config, "llm_profile_id", "") or "").strip()
                if active_profile_id and getattr(matched_profile, "id", "") == active_profile_id:
                    inherit_primary = True
                else:
                    provider_headers = (getattr(config, "llm_provider_headers", None) or {}).get(
                        prof_provider
                    )
                    if isinstance(provider_headers, Mapping):
                        headers = dict(provider_headers)
                    prof_preset = get_llm_provider(prof_provider)
                    prof_auth_type = (
                        str(getattr(matched_profile, "auth_type", "api_key") or "api_key")
                        .strip()
                        .lower()
                    )
                    isolated_cfg = SimpleNamespace(
                        llm_provider=prof_provider,
                        llm_base_url=prof_base,
                        llm_model=getattr(matched_profile, "model", ""),
                        llm_api_key=getattr(matched_profile, "api_key", ""),
                        llm_protocol=getattr(matched_profile, "protocol", "openai"),
                        llm_auth_type=prof_auth_type,
                        llm_oauth_token=getattr(matched_profile, "oauth_token", ""),
                        llm_oauth_expires_at=getattr(matched_profile, "oauth_expires_at", None),
                        llm_oauth_refresher=getattr(matched_profile, "oauth_refresher", None),
                        llm_oauth_provider=prof_provider if prof_auth_type == "oauth" else "",
                        llm_oauth_base_url=prof_base if prof_auth_type == "oauth" else "",
                        llm_requires_key=prof_preset.requires_key if prof_preset else True,
                    )
                    cred_provider = resolve_credential_provider(isolated_cfg)  # type: ignore[arg-type]
                    headers = apply_auth_headers(headers, await cred_provider.get_headers(proto))
    elif entry.provider_id == getattr(config, "llm_provider", ""):
        primary_base = _primary_base_url_for_config(config)
        if primary_base and _same_origin_and_prefix(target_base, primary_base):
            inherit_primary = True

    if inherit_primary:
        headers = dict(getattr(config, "llm_custom_headers", None) or {})
        provider = resolve_credential_provider(config)
        headers = apply_auth_headers(headers, await provider.get_headers(proto))

    # secret_ref 显式覆盖/注入鉴权头：必须通过格式与环境变量白名单双重校验
    raw_secret_ref = meta.get("secret_ref")
    if raw_secret_ref is not None and str(raw_secret_ref).strip():
        validated_ref = _validate_secret_ref(raw_secret_ref)
        env_name = validated_ref[4:] if validated_ref else ""
        env_key = os.environ.get(env_name, "").strip() if env_name else ""
        if env_key:
            headers = apply_auth_headers(headers, {"Authorization": f"Bearer {env_key}"})
    return headers


def _entry_base_url(entry: AIModelEntry) -> str:
    """解析并强制校验条目端点（禁止空地址、内嵌账密、私网/元数据 IP 等 SSRF 地址）。"""
    from app.ai.runtime import current
    from app.services.ai_settings_service import _validate_base_url

    meta = entry.meta if isinstance(entry.meta, Mapping) else {}
    config = current()
    candidate = str(meta.get("base_url") or "").strip()
    if not candidate:
        profile_id = str(meta.get("profile_id") or "").strip()
        if profile_id:
            for profile in getattr(config, "llm_profiles", ()) or ():
                if getattr(profile, "id", "") == profile_id and getattr(profile, "base_url", ""):
                    candidate = str(profile.base_url).strip()
                    break
    if not candidate:
        preset = get_llm_provider(entry.provider_id)
        if preset is not None and preset.base_url:
            candidate = preset.base_url.strip()
    if not candidate and entry.provider_id == getattr(config, "llm_provider", ""):
        candidate = str(getattr(config, "llm_base_url", "") or "").strip()
    return _validate_base_url(candidate, allow_empty=False)


def _upstream_error(status_code: int, body: str, *, label: str) -> AppError:
    """统一上游错误文案：截断并脱敏裸 token 与 URL 账密，不回显原始响应全文。"""
    detail = redact_secrets(body)[:300]
    return AppError(
        502,
        f"{label}_upstream_error",
        f"{label} 上游调用失败（HTTP {status_code}）：{detail}",
        {"status": status_code, "body": detail},
    )


async def _post_json_bounded(
    client: Any,
    url: str,
    *,
    headers: dict[str, str],
    json_payload: dict[str, Any],
    timeout_s: float,
    max_bytes: int,
    label: str,
) -> tuple[int, dict[str, Any]]:
    """发起 POST 请求并强制限制响应体积与超时，兼容生产 httpx 与测试桩客户端。"""
    stream_fn = getattr(client, "stream", None)
    if callable(stream_fn):
        async with client.stream(
            "POST", url, headers=headers, json=json_payload, timeout=timeout_s
        ) as resp:
            chunks: list[bytes] = []
            total = 0
            async for chunk in resp.aiter_bytes():
                total += len(chunk)
                if total > max_bytes:
                    raise AppError(
                        502,
                        f"{label}_response_too_large",
                        f"{label} 上游响应超过体积上限（{max_bytes} 字节）",
                    )
                chunks.append(chunk)
            raw_bytes = b"".join(chunks)
            raw_text = raw_bytes.decode("utf-8", errors="replace")
            if resp.status_code >= 400:
                raise _upstream_error(resp.status_code, raw_text, label=label)
            try:
                parsed = json.loads(raw_text)
            except ValueError as exc:
                raise AppError(
                    502, f"{label}_bad_response", f"{label} 上游返回了非法 JSON"
                ) from exc
            if not isinstance(parsed, Mapping):
                raise AppError(502, f"{label}_bad_response", f"{label} 上游返回了非对象 JSON")
            return resp.status_code, dict(parsed)

    post_kwargs: dict[str, Any] = {"headers": headers, "json": json_payload}
    try:
        if "timeout" in inspect.signature(client.post).parameters:
            post_kwargs["timeout"] = timeout_s
    except (TypeError, ValueError):
        pass
    response = await client.post(url, **post_kwargs)
    raw_content = getattr(response, "content", None)
    if isinstance(raw_content, (bytes, bytearray)) and len(raw_content) > max_bytes:
        raise AppError(
            502,
            f"{label}_response_too_large",
            f"{label} 上游响应超过体积上限（{max_bytes} 字节）",
        )
    raw_text = str(getattr(response, "text", "") or "")
    if len(raw_text.encode("utf-8", errors="ignore")) > max_bytes:
        raise AppError(
            502,
            f"{label}_response_too_large",
            f"{label} 上游响应超过体积上限（{max_bytes} 字节）",
        )
    if response.status_code >= 400:
        raise _upstream_error(response.status_code, raw_text, label=label)
    try:
        parsed = response.json()
    except ValueError as exc:
        raise AppError(502, f"{label}_bad_response", f"{label} 上游返回了非法 JSON") from exc
    if not isinstance(parsed, Mapping):
        raise AppError(502, f"{label}_bad_response", f"{label} 上游返回了非对象 JSON")
    if len(json.dumps(parsed, ensure_ascii=False).encode("utf-8")) > max_bytes:
        raise AppError(
            502,
            f"{label}_response_too_large",
            f"{label} 上游响应超过体积上限（{max_bytes} 字节）",
        )
    return response.status_code, dict(parsed)


def _validate_returned_image_url(raw_url: Any) -> str:
    """仅允许返回公网 https 图片地址，阻断 javascript:/data:/私网与元数据 SSRF。"""
    url = str(raw_url or "").strip()
    parsed = urlparse(url)
    host = (parsed.hostname or "").rstrip(".").lower()
    if parsed.scheme.lower() != "https" or not host or parsed.username or parsed.password:
        raise AppError(502, "image_bad_response", "image 上游返回了不安全的图片 URL")
    if (
        host == "localhost"
        or host.endswith(".localhost")
        or host.endswith(".local")
        or host.endswith(".internal")
    ):
        raise AppError(502, "image_bad_response", "image 上游返回了内网图片 URL")
    if _NUMERIC_OR_HEX_HOST_RE.match(host):
        raise AppError(502, "image_bad_response", "image 上游返回了非法的数字主机图片 URL")
    host_parts = [p for p in host.split(".") if p]
    if host_parts and all(_NUMERIC_OR_HEX_HOST_RE.match(p) for p in host_parts):
        if len(host_parts) != 4 or any(
            p.lower().startswith("0x") or (len(p) > 1 and p.startswith("0") and p.isdigit())
            for p in host_parts
        ):
            raise AppError(502, "image_bad_response", "image 上游返回了非法的进制主机图片 URL")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None and not ip.is_global:
        raise AppError(502, "image_bad_response", "image 上游返回了非公网 IP 图片 URL")
    return url


def _validate_image_b64(raw_b64: Any) -> str:
    """校验返回 Base64 字符串合法性及 PNG/JPEG/GIF/WEBP 文件魔数。"""
    text = str(raw_b64 or "").strip()
    if not text or len(text) > 28 * 1024 * 1024:
        raise AppError(502, "image_bad_response", "image 上游返回了空或超长的图片数据")
    try:
        decoded = base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AppError(502, "image_bad_response", "image 上游返回了非法的 Base64 图片数据") from exc
    if len(decoded) > _IMAGE_MAX_RESPONSE_BYTES:
        raise AppError(502, "image_bad_response", "image 解码体积超过上限")
    is_png = decoded.startswith(b"\x89PNG\r\n\x1a\n")
    is_jpeg = decoded.startswith(b"\xff\xd8\xff")
    is_gif = decoded.startswith((b"GIF87a", b"GIF89a"))
    is_webp = len(decoded) >= 12 and decoded[:4] == b"RIFF" and decoded[8:12] == b"WEBP"
    if not (is_png or is_jpeg or is_gif or is_webp):
        raise AppError(502, "image_bad_response", "image 上游返回了非支持图片格式的字节流")
    return text


async def classify(
    db: AsyncSession,
    text: str,
    labels: Sequence[str],
    *,
    provider_id: str | None = None,
    model_id: str | None = None,
) -> dict[str, Any]:
    """按目录中的 classifier 模型对文本分类，返回 ``{label, confidence, meta}``。

    仅支持 OpenAI 兼容 chat completions + JSON 模式（其他协议画像明确 501）；
    upstream 返回非法结构时用 502 AppError 明确拒绝，不把脏数据透传给主对话链路。
    """
    if not isinstance(text, str) or not text.strip():
        raise AppError(400, "classify_text_required", "classify 需要非空文本")
    if len(text) > _MAX_CLASSIFY_TEXT_CHARS:
        raise AppError(
            400,
            "classify_text_too_long",
            f"classify 文本长度超出上限（最大 {_MAX_CLASSIFY_TEXT_CHARS} 字符）",
        )
    if isinstance(labels, (str, bytes)) or not isinstance(labels, Sequence):
        raise AppError(400, "classify_labels_required", "classify 的 labels 必须为非字符串序列")
    cleaned_labels = [str(label).strip() for label in labels if str(label or "").strip()]
    if not cleaned_labels:
        raise AppError(400, "classify_labels_required", "classify 需要至少一个候选标签")
    if len(cleaned_labels) > _MAX_CLASSIFY_LABELS:
        raise AppError(
            400,
            "classify_too_many_labels",
            f"classify 候选标签数量超出上限（最大 {_MAX_CLASSIFY_LABELS} 个）",
        )
    if any(len(lbl) > _MAX_CLASSIFY_LABEL_CHARS for lbl in cleaned_labels):
        raise AppError(
            400,
            "classify_label_too_long",
            f"classify 单个标签长度超出上限（最大 {_MAX_CLASSIFY_LABEL_CHARS} 字符）",
        )

    entry = await _resolve_modality_entry(
        db, "classifier", provider_id=provider_id, model_id=model_id
    )
    _check_runtime_protocol(entry)
    meta = entry.meta if isinstance(entry.meta, Mapping) else {}
    raw_max_labels = meta.get("max_labels")
    if (
        isinstance(raw_max_labels, int)
        and not isinstance(raw_max_labels, bool)
        and raw_max_labels > 0
    ):
        if len(cleaned_labels) > raw_max_labels:
            raise AppError(
                400,
                "classify_too_many_labels",
                f"候选标签数超过该模型上限（最大 {raw_max_labels} 个）",
            )

    instructions = (
        "你是文本分类器。只输出一个 JSON 对象，形如 "
        '{"label": "<标签>", "confidence": 0到1之间的数值}。'
        f"label 必须属于候选列表：{json.dumps(cleaned_labels, ensure_ascii=False)}。"
    )
    payload = {
        "model": entry.model_id,
        "messages": [
            {"role": "system", "content": instructions},
            {"role": "user", "content": text},
        ],
        "response_format": {"type": "json_object"},
        "temperature": 0,
        "max_tokens": 256,
    }
    target_url = f"{_entry_base_url(entry)}/chat/completions"
    headers = await _entry_headers(entry)
    client = get_http_client()
    try:
        _, data = await _post_json_bounded(
            client,
            target_url,
            headers=headers,
            json_payload=payload,
            timeout_s=_CLASSIFY_TIMEOUT_S,
            max_bytes=_CLASSIFY_MAX_RESPONSE_BYTES,
            label="classify",
        )
    except AppError:
        raise
    except Exception as exc:  # 网络错误统一脱敏：裸 token 与代理账密均不得外泄
        raise AppError(502, "classify_upstream_error", redact_secrets(str(exc))[:300]) from exc

    try:
        content = data["choices"][0]["message"]["content"]
        result = json.loads(content) if isinstance(content, str) else content
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise AppError(502, "classify_bad_response", "classify 上游返回了非 JSON 分类结果") from exc
    if not isinstance(result, Mapping):
        raise AppError(502, "classify_bad_response", "classify 上游返回了非对象 JSON")

    label = str(result.get("label") or "").strip()
    if label not in cleaned_labels:
        raise AppError(502, "classify_bad_response", "classify 上游返回了候选列表外的标签")
    try:
        confidence = float(result.get("confidence", 0.0))
    except (TypeError, ValueError):
        confidence = 0.0
    if not math.isfinite(confidence):
        confidence = 0.0
    confidence = max(0.0, min(1.0, confidence))
    return {
        "label": label,
        "confidence": confidence,
        "meta": {
            "provider_id": entry.provider_id,
            "model_id": entry.model_id,
            "protocol": _entry_protocol(entry),
            "model_type": str(meta.get("model_type") or "classifier"),
        },
    }


async def generate_image(
    db: AsyncSession,
    prompt: str,
    *,
    provider_id: str | None = None,
    model_id: str | None = None,
    **opts: Any,
) -> dict[str, Any]:
    """按目录中的 image 模型生成图片，返回 ``{url|b64, meta}``。

    仅支持 OpenAI 兼容 ``POST /images/generations``（其他协议画像明确 501）；
    ``size`` / ``quality`` / ``n`` 等参数受白名单约束，未配置 image 模型时抛 503。
    """
    if not isinstance(prompt, str) or not prompt.strip():
        raise AppError(400, "image_prompt_required", "generate_image 需要非空 prompt")
    if len(prompt) > _MAX_IMAGE_PROMPT_CHARS:
        raise AppError(
            400,
            "image_prompt_too_long",
            f"generate_image prompt 超过上限（最大 {_MAX_IMAGE_PROMPT_CHARS} 字符）",
        )

    entry = await _resolve_modality_entry(db, "image", provider_id=provider_id, model_id=model_id)
    _check_runtime_protocol(entry)
    meta = entry.meta if isinstance(entry.meta, Mapping) else {}
    payload: dict[str, Any] = {"model": entry.model_id, "prompt": prompt}

    if "n" in opts and opts["n"] is not None:
        raw_n = opts["n"]
        if isinstance(raw_n, bool) or not isinstance(raw_n, int) or not (1 <= raw_n <= 4):
            raise AppError(400, "invalid_image_option", "参数 n 必须为 1 到 4 的整数")
        payload["n"] = raw_n
    if "size" in opts and opts["size"] is not None:
        size = str(opts["size"]).strip()
        raw_sizes = meta.get("supported_sizes")
        extra_sizes = (
            {str(s).strip() for s in raw_sizes if isinstance(s, str) and s.strip()}
            if isinstance(raw_sizes, (list, tuple))
            else set()
        )
        if size not in (_IMAGE_ALLOWED_SIZES | extra_sizes):
            raise AppError(400, "invalid_image_option", f"不支持的图片尺寸：{size}")
        payload["size"] = size
    if "quality" in opts and opts["quality"] is not None:
        quality = str(opts["quality"]).strip()
        raw_qualities = meta.get("supported_qualities")
        extra_qualities = (
            {str(q).strip() for q in raw_qualities if isinstance(q, str) and q.strip()}
            if isinstance(raw_qualities, (list, tuple))
            else set()
        )
        if quality not in (_IMAGE_ALLOWED_QUALITIES | extra_qualities):
            raise AppError(400, "invalid_image_option", f"不支持的图片质量：{quality}")
        payload["quality"] = quality
    if "style" in opts and opts["style"] is not None:
        style = str(opts["style"]).strip()
        if style not in _IMAGE_ALLOWED_STYLES:
            raise AppError(400, "invalid_image_option", f"不支持的图片风格：{style}")
        payload["style"] = style
    if "response_format" in opts and opts["response_format"] is not None:
        fmt = str(opts["response_format"]).strip()
        if fmt not in _IMAGE_ALLOWED_RESPONSE_FORMATS:
            raise AppError(400, "invalid_image_option", f"不支持的返回格式：{fmt}")
        payload["response_format"] = fmt

    target_url = f"{_entry_base_url(entry)}/images/generations"
    headers = await _entry_headers(entry)
    client = get_http_client()
    try:
        _, data = await _post_json_bounded(
            client,
            target_url,
            headers=headers,
            json_payload=payload,
            timeout_s=_IMAGE_TIMEOUT_S,
            max_bytes=_IMAGE_MAX_RESPONSE_BYTES,
            label="image",
        )
    except AppError:
        raise
    except Exception as exc:
        raise AppError(502, "image_upstream_error", redact_secrets(str(exc))[:300]) from exc

    try:
        item = data["data"][0]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise AppError(502, "image_bad_response", "image 上游返回了非预期结构") from exc
    if not isinstance(item, Mapping):
        raise AppError(502, "image_bad_response", "image 上游返回了非对象数据")

    result: dict[str, Any] = {
        "meta": {
            "provider_id": entry.provider_id,
            "model_id": entry.model_id,
            "protocol": _entry_protocol(entry),
            "model_type": str(meta.get("model_type") or "image"),
        }
    }
    if item.get("url"):
        result["url"] = _validate_returned_image_url(item["url"])
    elif item.get("b64_json"):
        result["b64"] = _validate_image_b64(item["b64_json"])
    else:
        raise AppError(502, "image_bad_response", "image 上游未返回 url 或 b64_json")
    if isinstance(data, Mapping) and data.get("created") is not None:
        result["meta"]["created"] = data["created"]
    return result
