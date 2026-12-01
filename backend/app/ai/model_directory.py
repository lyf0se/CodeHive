"""模型目录服务（CR·模型配置）：拉取远端模型列表 + 元数据登记 + 消费点。

- ``fetch_provider_models``：用 provider 的 key 调 OpenAI 兼容 ``GET /models``
  （Ollama 本机特判 /api/tags），返回带自动推断元数据的**预览**，不落库。
- ``upsert_entries`` / ``list_entries`` / ``delete_entry``：目录维护。
- ``lookup_entry`` / ``effective_context_window`` / ``effective_max_output``：
  消费点——用量统计与输出上限按激活模型的真实元数据计算。
"""

from __future__ import annotations

import asyncio
import re
import time
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.catalog import LLM_PROVIDERS, get_llm_provider
from app.ai.http import get_http_client
from app.core.config import settings
from app.models.ai_models import AIModelEntry

LIVE_MODELS_TTL_SECONDS = 600.0
_LIVE_MODELS_CACHE: dict[str, tuple[float, list[dict[str, Any]]]] = {}


def get_cached_live_models() -> dict[str, list[dict[str, Any]]]:
    """返回尚未过期的实时拉取模型缓存快照（按 profile_id / provider_id 索引）。"""
    now = time.monotonic()
    out: dict[str, list[dict[str, Any]]] = {}
    for key, (ts, items) in list(_LIVE_MODELS_CACHE.items()):
        if now - ts <= LIVE_MODELS_TTL_SECONDS and items:
            out[key] = list(items)
    return out


def clear_live_models_cache() -> None:
    """清空进程内实时模型缓存（用于测试隔离或强制重置）。"""
    _LIVE_MODELS_CACHE.clear()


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
        top_provider = item.get("top_provider") if isinstance(item.get("top_provider"), dict) else {}
        ctx = (
            _positive_int(item.get("context_length"))
            or _positive_int(item.get("context_window"))
            or _positive_int(item.get("max_context_length"))
            or _positive_int(top_provider.get("context_length"))
        )
        max_out = (
            _positive_int(item.get("max_completion_tokens"))
            or _positive_int(item.get("max_output_tokens"))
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
                    val = str(entry_lvl.get("effort") or entry_lvl.get("level") or "").strip().lower()
                else:
                    val = str(entry_lvl or "").strip().lower()
                if val and val not in extracted_levels:
                    extracted_levels.append(val)
        raw_opts = item.get("reasoning_options")
        if isinstance(raw_opts, list):
            for opt in raw_opts:
                if isinstance(opt, dict) and opt.get("type") == "effort" and isinstance(opt.get("values"), list):
                    for v in opt["values"]:
                        val = str(v or "").strip().lower()
                        if val and val not in ("default", "null") and val not in extracted_levels:
                            extracted_levels.append(val)

        from app.ai.capabilities import build_thinking_level_map

        thinking_level_map = build_thinking_level_map(extracted_levels) if extracted_levels else None
        if is_reasoning is None and extracted_levels:
            if any(lvl not in ("none", "off") for lvl in extracted_levels):
                is_reasoning = True

        parsed.append(
            {
                "model_id": model_id,
                "display_name": display_name,
                "context_tokens": ctx,
                "max_output_tokens": max_out,
                "is_reasoning": is_reasoning,
                "reasoning_levels": extracted_levels or None,
                "thinking_level_map": thinking_level_map,
            }
        )
    return parsed

MODALITIES = ("chat", "vision", "embedding")
DEFAULT_CONTEXT_TOKENS = 32_768
DEFAULT_MAX_OUTPUT_TOKENS = 4_096

_CONTEXT_HINTS: tuple[tuple[re.Pattern[str], int], ...] = (
    (re.compile(r"1m|1m\b|million", re.IGNORECASE), 1_000_000),
    (re.compile(r"256k"), 256_000),
    (re.compile(r"200k"), 200_000),
    (re.compile(r"128k|4o|omni|gemini|claude", re.IGNORECASE), 128_000),
    (re.compile(r"64k"), 64_000),
    (re.compile(r"32k"), 32_768),
    (re.compile(r"16k"), 16_384),
    (re.compile(r"8k|-8b|flash|mini|flash-lite", re.IGNORECASE), 8_192),
)

_REASONER_RE = re.compile(r"reasoner|r1|thinking|deepseek-r", re.IGNORECASE)
_VISION_RE = re.compile(r"-vl|vision|4o|omni|gemini|gpt-4-turbo|qvq", re.IGNORECASE)
_EMBED_RE = re.compile(r"embed|bge|text-embedding", re.IGNORECASE)


def suggest_modality(model_id: str, provider_id: str = "") -> str:
    lowered = f"{provider_id} {model_id}".lower()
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
    if matched_prof is None:
        matched_prof = next((p for p in profiles if getattr(p, "provider", "") == provider_id), None)

    preset = get_llm_provider(provider_id)
    effective_base_override = base_url or (matched_prof.base_url if matched_prof else None)
    resolved_base = _resolve_base_url(provider_id, effective_base_override)

    # 显式传入的 key 优先；其次查找对应套餐 / 同供应商的已保存密钥；最后回落到环境变量。
    resolved_key = (api_key or "").strip()
    if not resolved_key and matched_prof is not None:
        resolved_key = (getattr(matched_prof, "api_key", "") or "").strip()
    if not resolved_key and getattr(stored, "llm_provider", "") == provider_id:
        resolved_key = (getattr(stored, "llm_api_key", "") or "").strip()
    if not resolved_key:
        resolved_key = _env_api_key(provider_id, "llm")

    # 审计约束：更换目标主机必须在同一请求里显式携带 key，禁止把旧密钥发往未知域名。
    stored_key_for_guard = (
        (getattr(matched_prof, "api_key", "") or "")
        if matched_prof is not None
        else getattr(stored, "llm_api_key", "")
    )
    if matched_prof is not None or getattr(stored, "llm_provider", "") == provider_id:
        old_base = (
            (
                getattr(matched_prof, "base_url", "")
                if matched_prof is not None
                else getattr(stored, "llm_base_url", "")
            )
            or ""
        ).strip().rstrip("/")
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

    eff_auth = (
        (auth_type or (getattr(matched_prof, "auth_type", "") if matched_prof else "") or "api_key")
        .strip()
        .lower()
    )
    eff_proto = (
        (
            protocol
            or (getattr(matched_prof, "protocol", "") if matched_prof else "")
            or (preset.protocol if preset else "openai")
        )
        .strip()
        .lower()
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
                    }
                    for model in builtin
                ],
                "error": "",
            }

    resolved_base = _validate_base_url(resolved_base, allow_empty=False)

    headers: dict[str, str] = dict(preset.headers) if preset is not None else {}
    if eff_proto == "anthropic":
        headers["anthropic-version"] = "2023-06-01"
        if resolved_key:
            if eff_auth == "oauth":
                headers["Authorization"] = f"Bearer {resolved_key}"
            else:
                headers["x-api-key"] = resolved_key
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
            last_error = str(exc)[:300]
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
            models.append(
                {
                    "model_id": model_id,
                    "display_name": entry["display_name"] or (pm.label if pm else ""),
                    "known": model_id in preset_by_id,
                    "suggested_modality": modality,
                    "suggested_context_tokens": ctx,
                    "suggested_max_output_tokens": max_out,
                    "is_reasoning": entry.get("is_reasoning"),
                    "reasoning_levels": entry.get("reasoning_levels"),
                    "thinking_level_map": entry.get("thinking_level_map"),
                }
            )
        if cache_live and models:
            cache_key = profile_id or provider_id
            _LIVE_MODELS_CACHE[cache_key] = (time.monotonic(), list(models))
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
    targets: list[tuple[str, str, str | None, str | None, str | None, str | None]] = []
    seen_providers: set[str] = set()

    for prof in getattr(config, "llm_profiles", ()) or ():
        seen_providers.add(prof.provider)
        if profile_id and prof.id != profile_id:
            continue
        if provider_id and prof.provider != provider_id:
            continue
        preset = get_llm_provider(prof.provider)
        eff_key = (prof.api_key or "").strip() or _env_api_key(prof.provider, "llm")
        requires_key = (preset.requires_key if preset else True) and prof.auth_type != "none"
        if not prof.base_url or (requires_key and not eff_key):
            continue
        targets.append(
            (prof.id, prof.provider, prof.base_url, eff_key or None, prof.protocol, prof.auth_type)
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
            (preset.id, preset.id, preset.base_url, env_key or None, preset.protocol, "api_key")
        )

    async def _fetch_one(
        cache_key: str,
        prov_id: str,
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
                    profile_id=cache_key if cache_key != prov_id else None,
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
            *(_fetch_one(ck, pv, bu, ak, pr, au) for ck, pv, bu, ak, pr, au in targets),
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
        entry = existing.get(model_id)
        if entry is None:
            entry = AIModelEntry(provider_id=provider_id, model_id=model_id)
            db.add(entry)
        entry.display_name = str(item.get("display_name") or model_id)
        entry.modality = modality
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
