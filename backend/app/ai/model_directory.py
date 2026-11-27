"""模型目录服务（CR·模型配置）：拉取远端模型列表 + 元数据登记 + 消费点。

- ``fetch_provider_models``：用 provider 的 key 调 OpenAI 兼容 ``GET /models``
  （Ollama 本机特判 /api/tags），返回带自动推断元数据的**预览**，不落库。
- ``upsert_entries`` / ``list_entries`` / ``delete_entry``：目录维护。
- ``lookup_entry`` / ``effective_context_window`` / ``effective_max_output``：
  消费点——用量统计与输出上限按激活模型的真实元数据计算。
"""

from __future__ import annotations

import re
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.catalog import get_llm_provider
from app.ai.http import get_http_client
from app.core.config import settings
from app.models.ai_models import AIModelEntry

MODALITIES = ("chat", "vision", "embedding", "rerank")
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
_RERANK_RE = re.compile(r"rerank", re.IGNORECASE)


def suggest_modality(model_id: str, provider_id: str = "") -> str:
    lowered = f"{provider_id} {model_id}".lower()
    if _RERANK_RE.search(lowered):
        return "rerank"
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
) -> dict[str, Any]:
    """拉取供应商的远端模型列表（OpenAI 兼容 /models；Ollama 走 /api/tags）。

    返回预览（不落库）：每项带自动推断的 modality / context / max_output。
    """
    from app.ai.runtime import current

    resolved_base = _resolve_base_url(provider_id, base_url)
    # 显式传入的 key 优先；其次只复用"同一供应商"的存储密钥（凭据按供应商
    # 隔离，跨供应商复用只会换来 401）；最后回落到该供应商声明的环境变量。
    from app.services.ai_settings_service import _env_api_key

    stored = current()
    resolved_key = (api_key or "").strip()
    if not resolved_key and stored.llm_provider == provider_id:
        resolved_key = stored.llm_api_key
    if not resolved_key:
        resolved_key = _env_api_key(provider_id, "llm")

    # 审计发现：本函数会复用已存密钥去请求调用方可控的 base_url（等于把该
    # 密钥送给新主机）。与 /ai/config、/ai/test 保持同一约束——换主机必须在
    # 同一请求里显式带 key，否则拒绝。
    from app.services.ai_settings_service import _require_key_for_base_url_change

    if getattr(stored, "llm_provider", "") == provider_id:
        old_base = (getattr(stored, "llm_base_url", "") or "").strip().rstrip("/")
        if not old_base:
            preset_for_guard = get_llm_provider(provider_id)
            old_base = (preset_for_guard.base_url or "").rstrip("/") if preset_for_guard else ""
        _require_key_for_base_url_change(
            old_base_url=old_base,
            new_base_url=resolved_base,
            key_provided=bool((api_key or "").strip()),
            stored_key=getattr(stored, "llm_api_key", ""),
            label="LLM",
        )

    # 对齐 DeepSeek Harness 的做法：模型清单是随供应商适配器打包的静态目录
    # （"正在使用适配器默认模型"），没有凭据时直接返回它，不发起网络请求；
    # 只有拿到 key 才会去问远端的 /models。这样"获取可用模型"在未配置
    # 密钥时也能列出内置模型，而不是报 401。
    preset = get_llm_provider(provider_id)
    # 需要认证的供应商才用内置目录兜底；Ollama 本地、自定义端点无需认证，
    # 即使没有密钥也要照常向端点要列表。
    if not resolved_key and preset is not None and preset.requires_key:
        builtin = list(preset.models)
        if builtin:
            return {
                "provider_id": provider_id,
                "base_url": resolved_base,
                "models": [
                    {
                        "model_id": model.id,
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
    # 与 /ai/test 相同的边界：私网 IP 字面量拒绝（审计后修复的复用）。
    from app.services.ai_settings_service import _validate_base_url

    resolved_base = _validate_base_url(resolved_base, allow_empty=False)

    headers = {"Authorization": f"Bearer {resolved_key}"} if resolved_key else {}
    client = get_http_client()
    urls = [f"{resolved_base}/models"]
    if _is_ollama(resolved_base):
        ollama_base = re.sub(r"/v1/?$", "", resolved_base)
        urls.append(f"{ollama_base}/api/tags")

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
        items: list[str] = []
        if isinstance(payload, dict) and isinstance(payload.get("data"), list):
            items = [
                str(item.get("id"))
                for item in payload["data"]
                if isinstance(item, dict) and item.get("id")
            ]
        elif isinstance(payload, dict) and isinstance(payload.get("models"), list):
            items = [
                str(item.get("name") or item.get("model"))
                for item in payload["models"]
                if isinstance(item, dict) and (item.get("name") or item.get("model"))
            ]
        known = {
            preset.id
            for preset in (
                get_llm_provider(provider_id).models if get_llm_provider(provider_id) else []
            )
        }
        models = []
        for model_id in items:
            models.append(
                {
                    "model_id": model_id,
                    "known": model_id in known,
                    "suggested_modality": suggest_modality(model_id, provider_id),
                    "suggested_context_tokens": suggest_context_tokens(model_id),
                    "suggested_max_output_tokens": suggest_max_output_tokens(model_id),
                }
            )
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
