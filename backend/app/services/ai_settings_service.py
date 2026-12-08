from __future__ import annotations

import asyncio
import ipaddress
import logging
import threading
import time
from dataclasses import replace
from datetime import datetime
from typing import Any
from urllib.parse import urlparse

from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.capabilities import (
    clamp_thinking_level,
    normalize_thinking_level,
    resolve_capabilities,
)
from app.ai.catalog import (
    EMBEDDING_PROVIDERS,
    LLM_PROVIDERS,
    ProviderPreset,
    get_embedding_provider,
    get_llm_provider,
)
from app.ai.credentials import (
    OAuthToken,
    normalize_oauth_base_url,
    normalize_oauth_provider_id,
    oauth_ownership_matches,
)
from app.ai.http import redact_url_credentials
from app.ai.model_directory import _same_host_as_preset, extract_authoritative_live_limits
from app.ai.protocols import normalize_protocol
from app.core.security import redact_secrets
from app.ai.registry import ModelRegistry
from app.ai.runtime import (
    DEFAULT_WEB_FETCH_URL,
    AIConfig,
    LLMProfile,
    current,
    env_config,
    normalize_cache_retention,
    normalize_profile_models,
    normalize_model_route_fallback,
    normalize_model_route_rules,
    normalize_role_models,
    normalize_thinking_budgets,
    normalize_web_fetch_url,
    parse_custom_headers,
    parse_hidden_picker_models,
    parse_llm_profiles,
    parse_model_route_fallback,
    parse_model_route_rules,
    parse_model_route_threshold,
    parse_model_thinking_levels,
    parse_upgrade_on_success,
    parse_provider_headers,
    parse_role_models,
    parse_thinking_budgets,
    reset_route_state,
    serialize_llm_profiles,
    serialize_route_config,
    set_config,
)
from app.core.config import (
    _CONFIG_VAR_PATTERN,
    ConfigIssue,
    config_commands_enabled,
    resolve_config_data,
    resolve_config_value,
    settings,
)
from app.core.errors import AppError
from app.kb.embeddings import get_embedder, reset_embedder_cache
from app.models.ai_settings import SINGLETON_ID, AISettings
from app.schemas.ai import (
    AIConfigUpdate,
    AIConfigView,
    AIProviderModel,
    AIProviderView,
    AITestRequest,
    AITestResult,
    EmbeddingConfigIn,
    EmbeddingConfigView,
    LLMConfigIn,
    LLMConfigView,
    LLMProfileView,
    ModelSwitchRequest,
    PickerVisibilityRequest,
    WebFetchConfigIn,
    WebFetchConfigView,
)

logger = logging.getLogger(__name__)


def reset_cache_managers_safely() -> None:
    """配置更新/清除后清空全部会话缓存预热，避免旧凭据/旧模型继续后台计费。

    安全兜底：预热清理是旁路能力，任何异常都不能阻断配置持久化。
    """
    try:
        from app.agent.cache import reset_cache_managers

        reset_cache_managers()
    except Exception:  # noqa: BLE001 - 旁路能力尽力而为
        logger.warning("清空会话缓存预热失败", exc_info=True)


# ---------------------------------------------------------------- persistence


def _env_api_key(provider_id: str, kind: str = "llm") -> str:
    """未在界面填写密钥时，按供应商的 env_keys 依次读取环境变量。

    对齐 DeepSeek Harness：凭据可以来自环境（如 DASHSCOPE_API_KEY /
    DEEPSEEK_API_KEY），界面留空并不等于没有凭据。
    """
    import os

    lookup = {
        "llm": get_llm_provider,
        "embedding": get_embedding_provider,
    }[kind]
    preset = lookup(provider_id)
    if preset is None:
        return ""
    for name in preset.env_keys:
        value = os.environ.get(name, "").strip()
        if value:
            return value
    return ""


_VALID_AUTH_TYPES = frozenset({"api_key", "oauth", "none"})


def _normalize_auth_type(
    value: str | None,
    *,
    fallback: str = "api_key",
    strict: bool = False,
) -> str:
    """校验并归一化模型鉴权方式为 api_key | oauth | none。"""
    if value is None:
        raw = (fallback or "api_key").strip().lower()
        return raw if raw in _VALID_AUTH_TYPES else "api_key"
    candidate = str(value).strip().lower()
    if candidate in _VALID_AUTH_TYPES:
        return candidate
    if strict:
        raise AppError(
            400,
            "invalid_auth_type",
            f"Unsupported auth_type: {value}. Expected one of: api_key, oauth, none.",
        )
    raw = (fallback or "api_key").strip().lower()
    return raw if raw in _VALID_AUTH_TYPES else "api_key"


def _upsert_profile_list(
    existing: tuple[LLMProfile, ...],
    profile: LLMProfile,
) -> tuple[LLMProfile, ...]:
    """将套餐插入或更新到已保存套餐列表中（保持原有顺序）。"""
    updated: list[LLMProfile] = []
    found = False
    for item in existing:
        if item.id == profile.id:
            updated.append(profile)
            found = True
        else:
            updated.append(item)
    if not found:
        updated.append(profile)
    return tuple(updated)


def config_from_row(row: AISettings) -> AIConfig:
    raw_roles = (getattr(row, "llm_role_models", "") or "").strip()
    # 数据库存在非空角色模型映射时优先使用，否则回退到 .env 的默认配置。
    role_models = (
        parse_role_models(raw_roles) if raw_roles else parse_role_models(settings.llm_role_models)
    )
    llm_key = row.llm_api_key or _env_api_key(row.llm_provider, "llm")
    llm_proto = getattr(row, "llm_protocol", "openai") or "openai"
    llm_auth = _normalize_auth_type(getattr(row, "llm_auth_type", None))
    # OAuth 令牌只在持久化归属（provider + base_url）与当前激活配置完全
    # 一致时注入运行时：否则“先改 base 再切 oauth”的请求会直接拿到真实
    # Bearer。归属不匹配时连同 oauth_provider/base 一并清空，避免后续
    # 保存/切换路径再次继承历史令牌（迁移后的空 base 行也因此失效）。
    oauth_provider_raw = str(getattr(row, "llm_oauth_provider", "") or "").strip()
    oauth_base_raw = normalize_oauth_base_url(getattr(row, "llm_oauth_base_url", ""))
    raw_oauth_access = str(getattr(row, "llm_oauth_access_token", "") or "").strip()
    raw_oauth_expires: float | None = getattr(row, "llm_oauth_expires_at", None)
    raw_oauth_refresh = str(getattr(row, "llm_oauth_refresh_token", "") or "").strip()
    raw_oauth_refresher: Any = None
    if oauth_provider_raw and oauth_base_raw and raw_oauth_refresh:
        from app.ai.oauth import build_oauth_refresher

        raw_oauth_refresher = build_oauth_refresher()
    persisted_oauth: tuple[str, str, str, float | None, Any] | None = (
        (
            oauth_provider_raw,
            oauth_base_raw,
            raw_oauth_access,
            raw_oauth_expires,
            raw_oauth_refresher,
        )
        if (
            oauth_provider_raw
            and oauth_base_raw
            and (raw_oauth_access or raw_oauth_refresher is not None)
        )
        else None
    )
    oauth_owned = oauth_ownership_matches(
        provider=row.llm_provider,
        base_url=row.llm_base_url,
        oauth_provider=oauth_provider_raw,
        oauth_base_url=oauth_base_raw,
    )
    oauth_access_token = raw_oauth_access if oauth_owned else ""
    oauth_expires_at: float | None = raw_oauth_expires if oauth_owned else None
    oauth_refresher: Any = raw_oauth_refresher if oauth_owned else None
    raw_profiles = getattr(row, "llm_profiles", "") or ""
    stored_profiles = parse_llm_profiles(raw_profiles)
    if persisted_oauth is not None:
        stored_profiles = tuple(
            replace(
                prof,
                oauth_token=prof.oauth_token or raw_oauth_access,
                oauth_expires_at=(
                    prof.oauth_expires_at
                    if prof.oauth_expires_at is not None
                    else raw_oauth_expires
                ),
                oauth_refresher=prof.oauth_refresher or raw_oauth_refresher,
            )
            if (
                prof.auth_type == "oauth"
                and oauth_ownership_matches(
                    provider=prof.provider,
                    base_url=prof.base_url,
                    oauth_provider=oauth_provider_raw,
                    oauth_base_url=oauth_base_raw,
                )
            )
            else prof
            for prof in stored_profiles
        )
    hidden_picker_models = parse_hidden_picker_models(raw_profiles)
    model_thinking_levels = parse_model_thinking_levels(raw_profiles)
    thinking_budgets = parse_thinking_budgets(raw_profiles)

    # 定位或补齐当前激活套餐
    matched = next(
        (
            p
            for p in stored_profiles
            if p.provider == row.llm_provider and p.base_url == row.llm_base_url
        ),
        None,
    ) or next((p for p in stored_profiles if p.provider == row.llm_provider), None)
    preset = get_llm_provider(row.llm_provider)
    active_id = matched.id if matched else (row.llm_provider or "default")
    active_name = (
        matched.name if matched else (preset.label if preset else (row.llm_provider or "Default"))
    )
    active_models = normalize_profile_models(
        list(matched.models) if matched else None,
        row.llm_model,
        row.llm_provider,
    )
    active_model_key = f"{active_id}::{row.llm_model}" if active_id and row.llm_model else ""
    if active_model_key and active_model_key in model_thinking_levels:
        active_thinking = normalize_thinking_level(model_thinking_levels[active_model_key])
    else:
        active_thinking = normalize_thinking_level(matched.thinking_level) if matched else "off"
    if row.llm_base_url and row.llm_model:
        active_prof = LLMProfile(
            id=active_id,
            name=active_name,
            provider=row.llm_provider,
            base_url=row.llm_base_url,
            model=row.llm_model,
            models=active_models,
            api_key=llm_key,
            protocol=llm_proto,
            auth_type=llm_auth,
            temperature=row.llm_temperature,
            max_tokens=row.llm_max_tokens,
            thinking_level=active_thinking,
            oauth_token=oauth_access_token,
            oauth_expires_at=oauth_expires_at,
            oauth_refresher=oauth_refresher,
        )
        stored_profiles = _upsert_profile_list(stored_profiles, active_prof)

    return AIConfig(
        llm_provider=row.llm_provider,
        llm_base_url=row.llm_base_url,
        llm_model=row.llm_model,
        llm_api_key=llm_key,
        llm_protocol=llm_proto,
        llm_auth_type=llm_auth,
        llm_temperature=row.llm_temperature,
        llm_max_tokens=row.llm_max_tokens,
        llm_thinking_level=active_thinking,
        model_thinking_levels=model_thinking_levels,
        thinking_budgets=thinking_budgets,
        embedding_provider=row.embedding_provider,
        embedding_base_url=row.embedding_base_url,
        embedding_model=row.embedding_model,
        embedding_api_key=row.embedding_api_key
        or _env_api_key(row.embedding_provider, "embedding"),
        embedding_dim=row.embedding_dim,
        role_models=role_models,
        model_route_rules=(
            parse_model_route_rules(raw_roles)
            if raw_roles
            else parse_model_route_rules(settings.llm_role_models)
        ),
        model_route_fallback=(
            parse_model_route_fallback(raw_roles)
            if raw_roles
            else parse_model_route_fallback(settings.llm_role_models)
        ),
        model_route_fallback_threshold=(
            parse_model_route_threshold(raw_roles)
            if raw_roles
            else parse_model_route_threshold(settings.llm_role_models)
        ),
        upgrade_on_success=(
            parse_upgrade_on_success(raw_roles)
            if raw_roles
            else parse_upgrade_on_success(settings.llm_role_models)
        ),
        web_fetch_url=normalize_web_fetch_url(
            getattr(row, "web_fetch_url", "") or settings.web_fetch_url
        ),
        web_fetch_api_key=(getattr(row, "web_fetch_api_key", "") or settings.web_fetch_api_key),
        llm_profile_id=active_id,
        llm_profiles=stored_profiles,
        hidden_picker_models=hidden_picker_models,
        llm_oauth_provider=oauth_provider_raw if oauth_owned else "",
        llm_oauth_base_url=oauth_base_raw if oauth_owned else "",
        llm_oauth_token=oauth_access_token,
        llm_oauth_expires_at=oauth_expires_at,
        llm_oauth_refresher=oauth_refresher,
        persisted_oauth=persisted_oauth,
        # 出站网络治理与缓存档位来自进程级 Settings（env），数据库行不持久化。
        llm_stream_idle_timeout_s=max(0.0, float(settings.llm_stream_idle_timeout_s or 0.0)),
        llm_custom_headers=parse_custom_headers(settings.llm_custom_headers),
        llm_provider_headers=parse_provider_headers(settings.llm_provider_headers),
        llm_cache_retention=normalize_cache_retention(settings.llm_cache_retention),
    )


def _write_row(row: AISettings, config: AIConfig) -> None:
    previous_base = (row.llm_base_url or "").strip().rstrip("/")
    row.llm_provider = config.llm_provider
    row.llm_base_url = config.llm_base_url
    row.llm_model = config.llm_model
    row.llm_api_key = config.llm_api_key
    row.llm_protocol = config.llm_protocol
    row.llm_auth_type = _normalize_auth_type(config.llm_auth_type)
    new_base = (row.llm_base_url or "").strip().rstrip("/")
    base_changed = new_base != previous_base
    if row.llm_auth_type == "oauth":
        # access token 随配置快照回写；refresh/scope/provider/base_url 由登录
        # 流程维护，保存其他设置时不能被空值覆盖，否则自动续期会失效。
        oauth_access = (config.llm_oauth_token or "").strip()
        previous_access = (row.llm_oauth_access_token or "").strip()
        # 显式提交了不同的新令牌：旧 refresh_token/scope 属于旧令牌，必须清空。
        # 否则旧刷新令牌会被用于续期新令牌，甚至跨供应商发往错误端点。
        explicit_new_token = bool(oauth_access) and oauth_access != previous_access
        persisted_oauth_owned = oauth_ownership_matches(
            provider=row.llm_provider,
            base_url=new_base,
            oauth_provider=getattr(row, "llm_oauth_provider", ""),
            oauth_base_url=getattr(row, "llm_oauth_base_url", ""),
        )
        if base_changed and not explicit_new_token and not persisted_oauth_owned:
            # 当前 base 已变化且与已持久化登录归属不匹配：
            # 整体清除，禁止“先改 base、再切 oauth”的两步继承绕过；
            # 但当目标配置与持久化登录归属完全匹配时（例如先登录再切换/切回套餐）必须保留。
            row.llm_oauth_access_token = ""
            row.llm_oauth_expires_at = None
            row.llm_oauth_refresh_token = ""
            row.llm_oauth_scope = ""
            row.llm_oauth_provider = ""
            row.llm_oauth_base_url = ""
        else:
            row.llm_oauth_access_token = oauth_access
            row.llm_oauth_expires_at = config.llm_oauth_expires_at if oauth_access else None
            if explicit_new_token:
                row.llm_oauth_refresh_token = ""
                row.llm_oauth_scope = ""
                row.llm_oauth_provider = (config.llm_oauth_provider or "").strip() or (
                    row.llm_provider or ""
                ).strip()
                # 手动新令牌明确指定给本次请求的目标 base。
                row.llm_oauth_base_url = new_base
            elif oauth_access:
                row.llm_oauth_provider = (config.llm_oauth_provider or "").strip() or (
                    row.llm_oauth_provider or ""
                ).strip()
                # 继承保存不得用当前 base 反推归属：历史数据缺少登录 base 时
                # 保持为空，宁可要求重新登录也不能凭空建立可继承关系。
                row.llm_oauth_base_url = (config.llm_oauth_base_url or "").strip().rstrip("/") or (
                    row.llm_oauth_base_url or ""
                ).strip().rstrip("/")
            # 显式清空访问令牌且没有刷新器时，视为登出并清掉整套令牌。
            elif config.llm_oauth_refresher is None:
                row.llm_oauth_refresh_token = ""
                row.llm_oauth_scope = ""
                row.llm_oauth_provider = ""
                row.llm_oauth_base_url = ""
    # 非 oauth 模式下只有“同一供应商改 base”才与令牌归属冲突（两步继承
    # 攻击的入口）；保存其它供应商的无关配置不应误清已登录令牌。
    oauth_fields_present = bool(
        row.llm_oauth_access_token
        or row.llm_oauth_refresh_token
        or row.llm_oauth_provider
        or row.llm_oauth_base_url
    )
    same_as_oauth_provider = normalize_oauth_provider_id(
        row.llm_oauth_provider
    ) == normalize_oauth_provider_id(row.llm_provider)
    oauth_base_conflicts = normalize_oauth_base_url(row.llm_oauth_base_url) != new_base
    if (
        row.llm_auth_type != "oauth"
        and oauth_fields_present
        and same_as_oauth_provider
        and oauth_base_conflicts
    ):
        # 目标 base 已偏离登录归属：整体清除，禁止“先改 base、再切 oauth”
        # 的两步继承绕过。
        row.llm_oauth_access_token = ""
        row.llm_oauth_expires_at = None
        row.llm_oauth_refresh_token = ""
        row.llm_oauth_scope = ""
        row.llm_oauth_provider = ""
        row.llm_oauth_base_url = ""
    row.llm_role_models = serialize_route_config(
        config.role_models,
        getattr(config, "model_route_rules", None),
        getattr(config, "model_route_fallback", None),
        fallback_threshold=getattr(config, "model_route_fallback_threshold", 1),
        upgrade_on_success=getattr(config, "upgrade_on_success", False),
    )
    row.llm_profiles = serialize_llm_profiles(
        config.llm_profiles,
        config.hidden_picker_models,
        getattr(config, "model_thinking_levels", None),
        getattr(config, "thinking_budgets", None),
    )
    row.llm_temperature = config.llm_temperature
    row.llm_max_tokens = config.llm_max_tokens
    row.embedding_provider = config.embedding_provider
    row.embedding_base_url = config.embedding_base_url
    row.embedding_model = config.embedding_model
    row.embedding_api_key = config.embedding_api_key
    row.embedding_dim = config.embedding_dim
    row.web_fetch_url = normalize_web_fetch_url(config.web_fetch_url)
    row.web_fetch_api_key = config.web_fetch_api_key


# ------------------------------------------------------- config indirection
# 审计 #32：运行时允许用 $VAR / ${VAR} / ${VAR:-default} / !command 间接引用
# 配置值（便于接 secret manager）。解析只发生在运行期副本上，_write_row 始终
# 写入用户原始字面量，绝不把解析后的密钥回写数据库或落盘。

_runtime_state_lock = threading.RLock()
_runtime_raw_config: AIConfig | None = None
_runtime_config_issues: tuple[ConfigIssue, ...] = ()

_PRESET_SECRET_ENV_KEYS: frozenset[str] = frozenset(
    key
    for preset in (*LLM_PROVIDERS, *EMBEDDING_PROVIDERS)
    for key in (getattr(preset, "env_keys", ()) or ())
    if isinstance(key, str) and key
)


def _is_allowed_http_db_secret_env(name: str) -> bool:
    """HTTP/DB 配置仅允许 CODEHIVE_SECRET_* 或预设供应商凭据环境变量，禁止 DATABASE_URL 等。"""
    return name.startswith("CODEHIVE_SECRET_") or name in _PRESET_SECRET_ENV_KEYS


def _is_allowed_http_db_endpoint_env(name: str) -> bool:
    """回显的 URL 字段仅允许显式端点环境变量 CODEHIVE_ENDPOINT_*，严禁展开密钥变量。"""
    return name.startswith("CODEHIVE_ENDPOINT_")


def _indirect(
    value: str,
    field: str,
    issues: list[ConfigIssue],
    *,
    trusted_source: bool = False,
    endpoint_only: bool = False,
    cache: dict[tuple[str, bool, str], str] | None = None,
) -> str:
    if not value:
        return value
    cache_key = ("endpoint" if endpoint_only else "secret", trusted_source, value)
    if cache is not None and cache_key in cache:
        return cache[cache_key]
    allowed_env = (
        None
        if trusted_source
        else (_is_allowed_http_db_endpoint_env if endpoint_only else _is_allowed_http_db_secret_env)
    )
    resolution = resolve_config_value(
        value,
        field=field,
        allow_commands=None if trusted_source else False,
        allowed_env=allowed_env,
    )
    issues.extend(resolution.issues)
    if cache is not None:
        cache[cache_key] = resolution.value
    return resolution.value


def _validate_resolved_url(
    raw_value: str,
    resolved_value: str,
    *,
    field: str,
    allow_empty: bool,
    issues: list[ConfigIssue],
) -> str:
    """对展开后的 URL 再次执行 SSRF/scheme/账密校验；失败时拒绝使用不安全地址。"""
    if not resolved_value and allow_empty:
        return ""
    try:
        return _validate_base_url(resolved_value, allow_empty=allow_empty)
    except AppError:
        issues.append(ConfigIssue(field=field, expression=raw_value, reason="invalid_base_url"))
        return ""


def resolve_runtime_config(
    config: AIConfig,
    *,
    trusted_source: bool = False,
) -> tuple[AIConfig, tuple[ConfigIssue, ...]]:
    """解析运行时配置中的间接引用，返回解析副本与未解析诊断。

    - DB / HTTP 来源（``trusted_source=False``）禁止执行 ``!command``，仅允许受控凭据命名空间，
      且严禁在 ``model`` / ``role_models`` 等明文回显字段展开敏感变量；
    - URL 字段若发生间接展开，必须在展开后重新执行 ``_validate_base_url``；
    - 跳过已由 ``_env_api_key`` 直接读入的环境变量明文，避免真实密钥含 ``$`` / ``!`` 被二次解析；
    - 单次解析内对激活配置与 ``llm_profiles`` 复用结果，避免重复执行或重复诊断。
    """
    issues: list[ConfigIssue] = []
    cache: dict[tuple[str, bool, str], str] = {}
    llm_auth = (config.llm_auth_type or "api_key").strip().lower()
    env_llm_key = _env_api_key(config.llm_provider, "llm")
    if llm_auth != "api_key" or (env_llm_key and config.llm_api_key == env_llm_key):
        llm_api_key = config.llm_api_key
    else:
        llm_api_key = _indirect(
            config.llm_api_key,
            "llm.api_key",
            issues,
            trusted_source=trusted_source,
            cache=cache,
        )

    raw_llm_base = config.llm_base_url
    expanded_llm_base = _indirect(
        raw_llm_base,
        "llm.base_url",
        issues,
        trusted_source=trusted_source,
        endpoint_only=True,
        cache=cache,
    )
    resolved_llm_base = (
        _validate_resolved_url(
            raw_llm_base,
            expanded_llm_base,
            field="llm.base_url",
            allow_empty=True,
            issues=issues,
        )
        if expanded_llm_base != raw_llm_base
        else raw_llm_base
    )

    llm_profiles = []
    for index, profile in enumerate(config.llm_profiles):
        raw_prof_base = profile.base_url
        exp_prof_base = _indirect(
            raw_prof_base,
            f"llm_profiles[{index}].base_url",
            issues,
            trusted_source=trusted_source,
            endpoint_only=True,
            cache=cache,
        )
        valid_prof_base = (
            _validate_resolved_url(
                raw_prof_base,
                exp_prof_base,
                field=f"llm_profiles[{index}].base_url",
                allow_empty=True,
                issues=issues,
            )
            if exp_prof_base != raw_prof_base
            else raw_prof_base
        )
        prof_env_key = _env_api_key(profile.provider, "llm")
        if (profile.auth_type or "api_key").strip().lower() != "api_key" or (
            prof_env_key and profile.api_key == prof_env_key
        ):
            prof_key = profile.api_key
        else:
            prof_key = _indirect(
                profile.api_key,
                f"llm_profiles[{index}].api_key",
                issues,
                trusted_source=trusted_source,
                cache=cache,
            )
        llm_profiles.append(
            replace(
                profile,
                base_url=valid_prof_base,
                api_key=prof_key,
            )
        )

    allowed_secret_env = None if trusted_source else _is_allowed_http_db_secret_env
    custom_headers = resolve_config_data(
        config.llm_custom_headers,
        field="llm_custom_headers",
        allow_commands=None if trusted_source else False,
        allowed_env=allowed_secret_env,
    )
    provider_headers = resolve_config_data(
        config.llm_provider_headers,
        field="llm_provider_headers",
        allow_commands=None if trusted_source else False,
        allowed_env=allowed_secret_env,
    )
    issues.extend(custom_headers.issues)
    issues.extend(provider_headers.issues)

    env_emb_key = _env_api_key(config.embedding_provider, "embedding")
    if env_emb_key and config.embedding_api_key == env_emb_key:
        emb_api_key = config.embedding_api_key
    else:
        emb_api_key = _indirect(
            config.embedding_api_key,
            "embedding.api_key",
            issues,
            trusted_source=trusted_source,
            cache=cache,
        )

    raw_emb_base = config.embedding_base_url
    exp_emb_base = _indirect(
        raw_emb_base,
        "embedding.base_url",
        issues,
        trusted_source=trusted_source,
        endpoint_only=True,
        cache=cache,
    )
    valid_emb_base = (
        _validate_resolved_url(
            raw_emb_base,
            exp_emb_base,
            field="embedding.base_url",
            allow_empty=True,
            issues=issues,
        )
        if exp_emb_base != raw_emb_base
        else raw_emb_base
    )

    raw_wf_url = config.web_fetch_url
    exp_wf_url = _indirect(
        raw_wf_url,
        "web_fetch.url",
        issues,
        trusted_source=trusted_source,
        endpoint_only=True,
        cache=cache,
    )
    valid_wf_url = (
        _validate_resolved_url(
            raw_wf_url,
            exp_wf_url,
            field="web_fetch.url",
            allow_empty=False,
            issues=issues,
        )
        or DEFAULT_WEB_FETCH_URL
        if exp_wf_url != raw_wf_url
        else raw_wf_url
    )

    resolved = replace(
        config,
        llm_base_url=resolved_llm_base,
        llm_api_key=llm_api_key,
        llm_profiles=tuple(llm_profiles),
        role_models=normalize_role_models(config.role_models),
        model_route_rules=normalize_model_route_rules(
            getattr(config, "model_route_rules", None) or {}
        ),
        model_route_fallback=normalize_model_route_fallback(
            getattr(config, "model_route_fallback", None) or {}
        ),
        embedding_base_url=valid_emb_base,
        embedding_api_key=emb_api_key,
        web_fetch_url=valid_wf_url,
        web_fetch_api_key=_indirect(
            config.web_fetch_api_key,
            "web_fetch.api_key",
            issues,
            trusted_source=trusted_source,
            cache=cache,
        ),
        llm_custom_headers=custom_headers.value,
        llm_provider_headers=provider_headers.value,
    )
    return resolved, tuple(issues)


def _promote_runtime_config(raw: AIConfig, *, trusted_source: bool = False) -> AIConfig:
    """解析 raw 配置并登记诊断，返回可写入进程运行时的解析副本。"""
    global _runtime_raw_config, _runtime_config_issues
    resolved, issues = resolve_runtime_config(raw, trusted_source=trusted_source)
    with _runtime_state_lock:
        _runtime_raw_config = raw
        _runtime_config_issues = issues
    return resolved


def _raw_runtime_config() -> AIConfig:
    """返回未解析的运行时配置快照，供保存路径作为合并基线（避免回写解析值）。"""
    with _runtime_state_lock:
        if _runtime_raw_config is not None:
            return _runtime_raw_config
    return env_config()


def config_diagnostics() -> dict[str, Any]:
    """返回配置间接引用的未解析诊断，不包含任何解析后的密钥。"""
    with _runtime_state_lock:
        issues_snapshot = tuple(_runtime_config_issues)
    return {
        "unresolved": [
            {"field": issue.field, "expression": issue.expression, "reason": issue.reason}
            for issue in issues_snapshot
        ],
        "commands_enabled": config_commands_enabled(),
    }


# 进程内运行时配置的新鲜度记账（CR-14）：
# - _runtime_row_updated_at 记录加载时 ai_settings 单例行的 updated_at；
# - _runtime_refreshed_at 是上次检查的 monotonic 时间戳。
# 多 worker 部署下，A worker 保存的新配置 B worker 感知不到——
# ensure_current 按 TTL 抽查行版本，发现更新立即重载。
_runtime_row_updated_at: datetime | None = None
_runtime_refreshed_at: float = 0.0
RUNTIME_REFRESH_INTERVAL_SECONDS = 30.0


async def load_into_runtime(session: AsyncSession) -> AIConfig:
    """Called once at startup; falls back to `.env` when nothing is stored."""
    global _runtime_row_updated_at, _runtime_refreshed_at
    row = await session.get(AISettings, SINGLETON_ID)
    raw = config_from_row(row) if row else env_config()
    raw = replace(raw, embedding_dim=settings.embedding_dim)
    config = await asyncio.to_thread(_promote_runtime_config, raw, trusted_source=(row is None))
    config = await _apply_model_directory(session, config)
    set_config(config)
    reset_route_state()
    reset_embedder_cache()
    # 多 worker 场景下重载配置后必须清理本进程旧预热：旧 WarmRequest 闭包仍持有
    # 旧模型/旧凭据，否则会继续后台重放计费（S2-P1-3）。
    reset_cache_managers_safely()
    with _runtime_state_lock:
        _runtime_row_updated_at = row.updated_at if row is not None else None
        _runtime_refreshed_at = time.monotonic()
    return config


async def ensure_current(
    session: AsyncSession,
    *,
    max_age_seconds: float = RUNTIME_REFRESH_INTERVAL_SECONDS,
) -> AIConfig:
    """多 worker 同步（CR-14）：TTL 内直接返回缓存；过期后比对行版本。

    其他 worker 通过 PUT /ai/config 保存配置会更新单例行的 updated_at；
    本进程发现行版本比自己加载时的更新，就整份重载（含模型目录元数据）。
    返回当前生效配置。
    """
    global _runtime_refreshed_at
    now = time.monotonic()
    with _runtime_state_lock:
        if now - _runtime_refreshed_at < max_age_seconds:
            return current()
        _runtime_refreshed_at = now
        known_updated_at = _runtime_row_updated_at
    row = await session.get(AISettings, SINGLETON_ID)
    if row is None:
        return current()
    if (
        known_updated_at is not None
        and row.updated_at is not None
        and row.updated_at <= known_updated_at
    ):
        return current()
    logger.info("ai settings changed by another worker; reloading runtime config")
    return await load_into_runtime(session)


async def _apply_model_directory(session: AsyncSession, config: AIConfig) -> AIConfig:
    """用模型目录里激活模型的元数据回填 context/output（CR·模型配置）。"""
    from app.ai import model_directory

    if not config.llm_model:
        return config
    entry = await model_directory.lookup_entry(session, config.llm_provider, config.llm_model)
    if entry is None:
        return config
    return replace(
        config,
        llm_context_tokens=entry.context_tokens,
        llm_max_output_tokens=entry.max_output_tokens,
    )


# ------------------------------------------------------------------ validation


def _assert_routable_base_url(value: str) -> None:
    """Reject IP-literal base URLs that target non-loopback private ranges.

    Loopback is allowed on purpose: local providers such as Ollama listen on
    127.0.0.1. Cloud metadata (169.254.169.254) and LAN-IP spellings are
    rejected deterministically. Hostnames are intentionally NOT resolved here:
    developer machines frequently run fake-IP proxies (every name resolves to
    a 198.18.0.0/15 address) and DNS-then-connect is TOCTOU-prone anyway — the
    key-required rule below is the boundary that matters for this endpoint.
    """
    parsed = urlparse(value)
    host = (parsed.hostname or "").rstrip(".")
    if not host:
        return
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return
    if ip.is_loopback or ip.is_global:
        return
    raise AppError(
        400,
        "invalid_base_url",
        f"Base URL must not target private, link-local or otherwise non-routable addresses ({ip})",
    )


def _validate_base_url(value: str, *, allow_empty: bool) -> str:
    value = value.strip().rstrip("/")
    if not value:
        if allow_empty:
            return ""
        raise AppError(400, "invalid_base_url", "Base URL is required for this provider")
    parsed = urlparse(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise AppError(400, "invalid_base_url", "Base URL must be an http(s) address")
    if parsed.username or parsed.password:
        raise AppError(400, "invalid_base_url", "Base URL must not embed credentials")
    _assert_routable_base_url(value)
    return value


def _validate_http_base_url_candidate(raw_value: str, *, allow_empty: bool) -> str:
    """校验 HTTP API 提交的 base_url：禁止命令与受限变量，展开端点变量后再做 SSRF 校验。"""
    stripped = raw_value.strip()
    if stripped.lstrip().startswith("!"):
        raise AppError(400, "invalid_base_url", "Base URL must not use command substitution")
    if "$" in stripped:
        resolution = resolve_config_value(
            stripped,
            field="base_url",
            allow_commands=False,
            allowed_env=_is_allowed_http_db_endpoint_env,
        )
        if resolution.issues:
            raise AppError(
                400,
                "invalid_base_url",
                "Base URL contains disallowed or unresolved variable references",
            )
        _validate_base_url(resolution.value, allow_empty=allow_empty)
        return stripped.rstrip("/")
    return _validate_base_url(stripped, allow_empty=allow_empty)


def _extract_env_var_names(raw: str) -> tuple[str, ...]:
    """提取字符串中所有未转义的 $VAR / ${VAR} 环境变量名。"""
    names: list[str] = []
    for match in _CONFIG_VAR_PATTERN.finditer(raw):
        if match.group("escaped") is not None:
            continue
        name = match.group("braced") or match.group("plain")
        if name:
            names.append(name)
    return tuple(names)


def _validate_http_api_key_env_binding(
    raw_key: str | None,
    *,
    base_url: str,
    preset: ProviderPreset | None,
    label: str,
    is_web_fetch: bool = False,
) -> None:
    """禁止通过 HTTP API 把预设/宿主环境变量绑定到非同源或自定义外部地址。"""
    if raw_key is None:
        return
    stripped = raw_key.strip()
    if not stripped or stripped.lstrip().startswith("!"):
        return
    var_names = _extract_env_var_names(stripped)
    if not var_names:
        return
    for name in var_names:
        if name.startswith("CODEHIVE_SECRET_"):
            continue
        if is_web_fetch:
            default_host = (urlparse(DEFAULT_WEB_FETCH_URL).hostname or "").lower()
            target_host = (urlparse(base_url).hostname or "").lower()
            if (
                name in {"WEB_FETCH_API_KEY", "DEEPSEEK_API_KEY"}
                and default_host
                and target_host == default_host
            ):
                continue
            raise AppError(
                400,
                "env_key_host_mismatch",
                f"{label} 环境变量引用 ${name} 仅允许绑定官方默认域名",
            )
        preset_env_keys = tuple(getattr(preset, "env_keys", ()) or ()) if preset is not None else ()
        if (
            preset is not None
            and bool(preset.base_url)
            and name in preset_env_keys
            and (not base_url or _same_host_as_preset(base_url, preset))
        ):
            continue
        raise AppError(
            400,
            "env_key_host_mismatch",
            f"{label} 环境变量引用 ${name} 仅允许绑定匹配官方预设的同源端点",
        )


def _is_usable_http_api_key_change(raw_key: str | None) -> bool:
    """判断请求显式提交的 api_key 是否为用户自带新明文密钥（$ENV 与 !cmd 绝不放行换址守卫）。"""
    if raw_key is None:
        return False
    stripped = raw_key.strip()
    if not stripped:
        return False
    if stripped.lstrip().startswith("!"):
        return False
    if _extract_env_var_names(stripped):
        return False
    return True


def _require_key_for_base_url_change(
    *,
    old_base_url: str,
    new_base_url: str,
    key_provided: bool,
    stored_key: str,
    label: str,
) -> None:
    """A stored provider key must never be sent to a caller-chosen new host.

    Changing a provider's Base URL while keeping the stored key would transmit
    that key to the new host (see audit finding ai-settings.base-url.key-exfiltration),
    so the same request must carry an explicit api_key.
    """
    if new_base_url and new_base_url != old_base_url and not key_provided and stored_key:
        raise AppError(
            400,
            "base_url_key_required",
            f"Changing the {label} Base URL requires an explicit api_key in the same request",
        )


def _provider_or_400(preset: ProviderPreset | None, provider_id: str) -> ProviderPreset:
    if preset is None:
        raise AppError(400, "unknown_provider", f"Unknown provider: {provider_id}")
    return preset


def _apply_llm(config: AIConfig, data: LLMConfigIn) -> AIConfig:
    # 目录里没有的 provider id 允许当"自定义供应商"使用：只要给了 base_url，
    # 就是合法的 OpenAI 兼容端点（前端可自由填供应商名，不再 400 拦下保存）。
    provider_id = data.provider.strip()
    preset = get_llm_provider(provider_id)
    requested_profile_id = (data.profile_id or "").strip()
    existing_prof = (
        next((p for p in config.llm_profiles if p.id == requested_profile_id), None)
        if requested_profile_id
        else next(
            (p for p in config.llm_profiles if p.id == provider_id or p.provider == provider_id),
            None,
        )
    )
    same_provider_as_active = provider_id == config.llm_provider

    fallback_base_url = (
        existing_prof.base_url
        if existing_prof is not None
        else (
            preset.base_url
            if preset is not None
            else (config.llm_base_url if same_provider_as_active else "")
        )
    )
    if preset is None and not (data.base_url or fallback_base_url or "").strip():
        raise AppError(
            400,
            "unknown_provider",
            f"Unknown provider: {data.provider}（自定义供应商需要填写 API 地址）",
        )
    base_url = _validate_http_base_url_candidate(
        data.base_url if data.base_url is not None else fallback_base_url,
        allow_empty=False,
    )
    _validate_http_api_key_env_binding(data.api_key, base_url=base_url, preset=preset, label="LLM")
    default_model = (
        existing_prof.model
        if existing_prof is not None
        else (
            preset.default_model
            if preset is not None
            else (config.llm_model if same_provider_as_active else "")
        )
    )
    model = (data.model or default_model or config.llm_model).strip()
    if not model:
        raise AppError(400, "invalid_model", "Model id is required")

    stored_base_for_check = (
        existing_prof.base_url
        if existing_prof is not None
        else (
            config.llm_base_url
            if same_provider_as_active
            else (preset.base_url if preset is not None else "")
        )
    )
    stored_key_for_check = (
        existing_prof.api_key
        if existing_prof is not None
        else (config.llm_api_key if same_provider_as_active else _env_api_key(provider_id, "llm"))
    )
    key = (
        (
            existing_prof.api_key
            if existing_prof is not None
            else (
                config.llm_api_key if same_provider_as_active else _env_api_key(provider_id, "llm")
            )
        )
        if data.api_key is None
        else data.api_key.strip()
    )
    resolved_provider = preset.id if preset is not None else provider_id
    fallback_auth = existing_prof.auth_type if existing_prof is not None else config.llm_auth_type
    auth_type = _normalize_auth_type(
        data.auth_type,
        fallback=fallback_auth,
        strict=True,
    )
    # OAuth 持久化令牌只属于登录时的 provider + base_url；目标任一变化都不得
    # 继承，否则 /api/ai/test 这类“演练”请求可把真实令牌发往任意主机。
    # 当其他供应商激活时，全局 llm_oauth_* 会被隔离置空，但合法持久化快照仍保存在
    # config.persisted_oauth 中，允许“先登录非激活供应商、再保存/切回该套餐”。
    persisted_tuple = getattr(config, "persisted_oauth", None)
    oauth_provider_stored = (config.llm_oauth_provider or "").strip()
    oauth_base_stored = (config.llm_oauth_base_url or "").strip().rstrip("/")
    persisted_token_stored = config.llm_oauth_token
    persisted_expires_stored = config.llm_oauth_expires_at
    persisted_refresher_stored = config.llm_oauth_refresher
    if not (oauth_provider_stored and oauth_base_stored) and persisted_tuple:
        (
            p_prov,
            p_base,
            p_tok,
            p_exp,
            p_ref,
        ) = persisted_tuple
        oauth_provider_stored = (p_prov or "").strip()
        oauth_base_stored = (p_base or "").strip().rstrip("/")
        persisted_token_stored = p_tok or ""
        persisted_expires_stored = p_exp
        persisted_refresher_stored = p_ref
    oauth_inheritable = auth_type == "oauth" and oauth_ownership_matches(
        provider=resolved_provider,
        base_url=base_url,
        oauth_provider=oauth_provider_stored,
        oauth_base_url=oauth_base_stored,
    )
    # 防外泄守卫：OAuth 令牌/刷新器同样是敏感凭据，换 base_url 时必须显式给新 key。
    stored_oauth_secret = ""
    if auth_type == "oauth":
        if existing_prof is not None and existing_prof.oauth_token:
            stored_oauth_secret = existing_prof.oauth_token
        elif config.llm_oauth_token:
            stored_oauth_secret = config.llm_oauth_token
        elif (
            oauth_provider_stored
            and resolved_provider.lower() == oauth_provider_stored.lower()
            and persisted_token_stored
        ):
            stored_oauth_secret = persisted_token_stored
        elif (
            (existing_prof is not None and existing_prof.oauth_refresher is not None)
            or config.llm_oauth_refresher is not None
            or (
                oauth_provider_stored
                and resolved_provider.lower() == oauth_provider_stored.lower()
                and persisted_refresher_stored is not None
            )
        ):
            # 刷新器本身就能换出新令牌，同样视为敏感凭据。
            stored_oauth_secret = "<oauth-refresher>"
    guard_old_base = stored_base_for_check
    if (
        auth_type == "oauth"
        and oauth_provider_stored
        and resolved_provider.lower() == oauth_provider_stored.lower()
        and oauth_base_stored
        and (
            config.llm_oauth_token
            or config.llm_oauth_refresher is not None
            or persisted_token_stored
            or persisted_refresher_stored is not None
        )
    ):
        # 同一个 OAuth provider 下，base 变更必须相对“登录 base”判断；
        # 当前配置 base 可能已被前一步改写，不能作为守卫基准。
        guard_old_base = oauth_base_stored
    _require_key_for_base_url_change(
        old_base_url=guard_old_base,
        new_base_url=base_url,
        key_provided=(
            data.api_key is not None
            and (
                not data.api_key.strip()
                or _is_usable_http_api_key_change(data.api_key)
                or base_url == guard_old_base
            )
        ),
        stored_key=stored_key_for_check or stored_oauth_secret,
        label="LLM",
    )
    temperature = existing_prof.temperature if existing_prof is not None else config.llm_temperature
    if data.temperature is not None:
        temperature = min(2.0, max(0.0, float(data.temperature)))
    max_tokens = existing_prof.max_tokens if existing_prof is not None else config.llm_max_tokens
    if data.max_tokens is not None:
        max_tokens = min(32768, max(64, int(data.max_tokens)))
    # OAuth 令牌来源：显式提交的新令牌 > 同一 provider/base_url 下的持久化令牌。
    # 显式传空字符串表示清空；不再把 api_key 当作 oauth 模式的隐式回退。
    # 显式新令牌与旧刷新链无关，因此不继承 oauth_refresher。
    oauth_token = ""
    oauth_expires_at: float | None = None
    oauth_refresher: Any = None
    oauth_provider = "" if auth_type == "oauth" else (config.llm_oauth_provider or "")
    oauth_base = "" if auth_type == "oauth" else (config.llm_oauth_base_url or "")
    if auth_type == "oauth":
        if data.api_key is not None:
            oauth_token = data.api_key.strip()
            oauth_provider = resolved_provider if oauth_token else ""
            oauth_base = base_url if oauth_token else ""
        elif oauth_inheritable:
            # 套餐自己的令牌也只在该套餐的 provider/base_url 与目标一致时可用；
            # 否则（例如 profile_id 指向别的供应商档案）回退全局令牌。
            profile_matches_target = (
                existing_prof is not None
                and existing_prof.provider == resolved_provider
                and existing_prof.base_url == base_url
            )
            profile_token = existing_prof.oauth_token if profile_matches_target else ""
            if profile_token:
                oauth_token = profile_token
                oauth_expires_at = existing_prof.oauth_expires_at if existing_prof else None
                oauth_refresher = existing_prof.oauth_refresher if existing_prof else None
            else:
                oauth_token = persisted_token_stored
                oauth_expires_at = persisted_expires_stored
                oauth_refresher = persisted_refresher_stored
            oauth_provider = oauth_provider_stored
            oauth_base = oauth_base_stored
    # 仅当既有套餐与当前目标供应商一致时才沿用其协议；跨供应商复用 profile_id
    # 时不得继承旧供应商协议（如从 openai 切到 google_gemini 时误沿用 "openai"）。
    if existing_prof is not None and existing_prof.provider == provider_id:
        fallback_proto = existing_prof.protocol
    elif preset is not None:
        fallback_proto = preset.protocol
    elif same_provider_as_active:
        fallback_proto = config.llm_protocol
    else:
        fallback_proto = "openai"
    protocol = normalize_protocol(data.protocol or fallback_proto)
    role_models = (
        dict(config.role_models)
        if data.role_models is None
        else normalize_role_models(data.role_models)
    )
    model_route_rules = (
        dict(getattr(config, "model_route_rules", None) or {})
        if getattr(data, "model_route_rules", None) is None
        else normalize_model_route_rules(data.model_route_rules)
    )
    model_route_fallback = (
        dict(getattr(config, "model_route_fallback", None) or {})
        if getattr(data, "model_route_fallback", None) is None
        else normalize_model_route_fallback(data.model_route_fallback)
    )
    fallback_threshold = (
        int(getattr(config, "model_route_fallback_threshold", 1) or 1)
        if getattr(data, "model_route_fallback_threshold", None) is None
        else max(1, min(100, int(data.model_route_fallback_threshold)))
    )
    upgrade_on_success = (
        bool(getattr(config, "upgrade_on_success", False))
        if getattr(data, "upgrade_on_success", None) is None
        else bool(data.upgrade_on_success)
    )

    resolved_profile_id = requested_profile_id or (
        existing_prof.id if existing_prof is not None else resolved_provider
    )
    default_profile_name = (
        existing_prof.name
        if existing_prof is not None
        else (preset.label if preset is not None else resolved_provider)
    )
    resolved_profile_name = (data.profile_name or "").strip() or default_profile_name
    resolved_models = normalize_profile_models(
        data.models
        if data.models is not None
        else (list(existing_prof.models) if existing_prof is not None else None),
        model,
        resolved_provider,
    )
    updated_model_thinking = dict(getattr(config, "model_thinking_levels", None) or {})
    if existing_prof is not None and existing_prof.model:
        prev_key = f"{existing_prof.id}::{existing_prof.model}"
        if prev_key not in updated_model_thinking:
            updated_model_thinking[prev_key] = normalize_thinking_level(
                existing_prof.thinking_level
            )
    model_key = f"{resolved_profile_id}::{model}"
    if data.thinking_level is not None:
        resolved_thinking = normalize_thinking_level(data.thinking_level)
        updated_model_thinking[model_key] = resolved_thinking
    elif model_key in updated_model_thinking:
        resolved_thinking = normalize_thinking_level(updated_model_thinking[model_key])
    else:
        same_model = (existing_prof is not None and existing_prof.model == model) or (
            same_provider_as_active and config.llm_model == model
        )
        fallback_thinking = (
            existing_prof.thinking_level
            if (existing_prof is not None and same_model)
            else (config.llm_thinking_level if same_model else "off")
        )
        resolved_thinking = normalize_thinking_level(fallback_thinking)
    updated_profile = LLMProfile(
        id=resolved_profile_id,
        name=resolved_profile_name,
        provider=resolved_provider,
        base_url=base_url,
        model=model,
        models=resolved_models,
        api_key=key,
        protocol=protocol,
        auth_type=auth_type,
        temperature=temperature,
        max_tokens=max_tokens,
        thinking_level=resolved_thinking,
        oauth_token=oauth_token,
        oauth_expires_at=oauth_expires_at,
        oauth_refresher=oauth_refresher,
    )
    updated_profiles = _upsert_profile_list(config.llm_profiles, updated_profile)

    updated_budgets = (
        dict(getattr(config, "thinking_budgets", None) or {})
        if data.thinking_budgets is None
        else normalize_thinking_budgets(data.thinking_budgets)
    )

    return replace(
        config,
        llm_provider=resolved_provider,
        llm_protocol=protocol,
        llm_auth_type=auth_type,
        llm_base_url=base_url,
        llm_model=model,
        llm_api_key=key,
        llm_temperature=temperature,
        llm_max_tokens=max_tokens,
        llm_thinking_level=resolved_thinking,
        model_thinking_levels=updated_model_thinking,
        thinking_budgets=updated_budgets,
        role_models=role_models,
        model_route_rules=model_route_rules,
        model_route_fallback=model_route_fallback,
        model_route_fallback_threshold=fallback_threshold,
        upgrade_on_success=upgrade_on_success,
        llm_profile_id=resolved_profile_id,
        llm_profiles=updated_profiles,
        llm_oauth_provider=oauth_provider,
        llm_oauth_base_url=oauth_base,
        llm_oauth_token=oauth_token,
        llm_oauth_expires_at=oauth_expires_at,
        llm_oauth_refresher=oauth_refresher,
    )


def _apply_embedding(config: AIConfig, data: EmbeddingConfigIn) -> AIConfig:
    preset = _provider_or_400(get_embedding_provider(data.provider), data.provider)
    allow_empty = preset.id in {"hash", "local"}
    same_provider = preset.id == config.embedding_provider
    fallback_base = config.embedding_base_url if same_provider else (preset.base_url or "")
    base_url = _validate_http_base_url_candidate(
        data.base_url if data.base_url is not None else fallback_base,
        allow_empty=allow_empty,
    )
    _validate_http_api_key_env_binding(
        data.api_key, base_url=base_url, preset=preset, label="embedding"
    )
    default_model = preset.default_model or (config.embedding_model if same_provider else "")
    model = (data.model or default_model or config.embedding_model).strip()
    if not model:
        raise AppError(400, "invalid_model", "Embedding model id is required")
    fallback_key = (
        config.embedding_api_key
        if same_provider
        else ("" if allow_empty else _env_api_key(preset.id, "embedding"))
    )
    key = fallback_key if data.api_key is None else data.api_key.strip()
    if same_provider:
        _require_key_for_base_url_change(
            old_base_url=config.embedding_base_url,
            new_base_url=base_url,
            key_provided=(
                data.api_key is not None
                and (
                    not data.api_key.strip()
                    or _is_usable_http_api_key_change(data.api_key)
                    or base_url == config.embedding_base_url
                )
            ),
            stored_key=config.embedding_api_key,
            label="embedding",
        )
    return replace(
        config,
        embedding_provider=preset.id,
        embedding_base_url=base_url,
        embedding_model=model,
        embedding_api_key=key,
        # The vector column is created with the dimension from `.env`; runtime
        # changes would need a schema migration, so the value is pinned here.
        embedding_dim=settings.embedding_dim,
    )


def _apply_web_fetch(config: AIConfig, data: WebFetchConfigIn) -> AIConfig:
    raw_url = (
        data.url.strip()
        if data.url is not None
        else (config.web_fetch_url or DEFAULT_WEB_FETCH_URL)
    )
    validated = _validate_http_base_url_candidate(
        raw_url or DEFAULT_WEB_FETCH_URL, allow_empty=False
    )
    url = normalize_web_fetch_url(validated)
    _validate_http_api_key_env_binding(
        data.api_key, base_url=url, preset=None, label="web_fetch", is_web_fetch=True
    )
    key = config.web_fetch_api_key if data.api_key is None else data.api_key.strip()
    _require_key_for_base_url_change(
        old_base_url=normalize_web_fetch_url(config.web_fetch_url),
        new_base_url=url,
        key_provided=_is_usable_http_api_key_change(data.api_key),
        stored_key=config.web_fetch_api_key or config.effective_web_fetch_api_key,
        label="web_fetch",
    )
    return replace(
        config,
        web_fetch_url=url,
        web_fetch_api_key=key,
    )


def build_draft(config: AIConfig, payload: AIConfigUpdate) -> AIConfig:
    if payload.delete_profile_id:
        del_id = payload.delete_profile_id.strip()
        remaining = tuple(p for p in config.llm_profiles if p.id != del_id)
        config = replace(config, llm_profiles=remaining)
        if config.llm_profile_id == del_id and remaining:
            first = remaining[0]
            config = replace(
                config,
                llm_profile_id=first.id,
                llm_provider=first.provider,
                llm_base_url=first.base_url,
                llm_model=first.model,
                llm_api_key=first.api_key,
                llm_protocol=first.protocol,
                llm_auth_type=first.auth_type,
                llm_temperature=first.temperature,
                llm_max_tokens=first.max_tokens,
                llm_thinking_level=first.thinking_level,
                llm_oauth_provider=first.provider if first.auth_type == "oauth" else "",
                llm_oauth_base_url=(
                    first.base_url
                    if first.auth_type == "oauth"
                    and (first.oauth_token or first.oauth_refresher is not None)
                    else ""
                ),
                llm_oauth_token=first.oauth_token if first.auth_type == "oauth" else "",
                llm_oauth_expires_at=(
                    first.oauth_expires_at if first.auth_type == "oauth" else None
                ),
                llm_oauth_refresher=(first.oauth_refresher if first.auth_type == "oauth" else None),
            )
        elif config.llm_profile_id == del_id or not remaining:
            config = replace(
                config,
                llm_profile_id="",
                llm_provider="",
                llm_protocol="openai",
                llm_auth_type="api_key",
                llm_base_url="",
                llm_model="",
                llm_api_key="",
                llm_thinking_level="off",
                llm_oauth_provider="",
                llm_oauth_base_url="",
                llm_oauth_token="",
                llm_oauth_expires_at=None,
                llm_oauth_refresher=None,
            )
    if payload.llm is not None:
        config = _apply_llm(config, payload.llm)
    if payload.embedding is not None:
        config = _apply_embedding(config, payload.embedding)
    if payload.web_fetch is not None:
        config = _apply_web_fetch(config, payload.web_fetch)
    return config


async def update(session: AsyncSession, payload: AIConfigUpdate) -> AIConfig:
    global _runtime_row_updated_at, _runtime_refreshed_at
    row = await session.get(AISettings, SINGLETON_ID)
    prev_raw_roles = (row.llm_role_models or "").strip() if row is not None else ""
    # base 必须是未解析快照：若使用 current()（已解析），保存会把明文密钥回写数据库。
    base = config_from_row(row) if row else _raw_runtime_config()
    config = build_draft(base, payload)
    # 模型切换时重置目录回填的运行时元数据：base 可能带着旧模型的
    # context/output（例如空库路径复用的运行时快照就含上一模型的
    # 回填值），新模型查不到目录时应回到 None 供消费点回退全局默认，
    # 而不是把旧模型的元数据残留给新模型。
    if (config.llm_provider, config.llm_model) != (base.llm_provider, base.llm_model):
        config = replace(config, llm_context_tokens=None, llm_max_output_tokens=None)
    if row is None:
        row = AISettings(id=SINGLETON_ID)
        session.add(row)
    _write_row(row, config)
    explicit_route_clear = payload.llm is not None and (
        payload.llm.role_models == {}
        or payload.llm.model_route_rules == {}
        or payload.llm.model_route_fallback == {}
    )
    if not row.llm_role_models and (explicit_route_clear or prev_raw_roles == "{}"):
        # 显式清空（或此前已显式置空）写回 "{}" 哨兵，防止 config_from_row 回退 .env 复活旧路由。
        row.llm_role_models = "{}"
    await session.commit()
    # 激活模型变化后，从模型目录回填 context/output 元数据（CR·模型配置）。
    # 解析只作用于运行时副本，_write_row 已写入未解析的原始字面量。
    config = await asyncio.to_thread(_promote_runtime_config, config, trusted_source=False)
    config = await _apply_model_directory(session, config)
    set_config(config)
    reset_route_state()
    reset_embedder_cache()
    reset_cache_managers_safely()
    # 取回服务器端 onupdate 写入的 updated_at，供 ensure_current 做版本比对。
    await session.refresh(row, ["updated_at"])
    with _runtime_state_lock:
        _runtime_row_updated_at = row.updated_at
        _runtime_refreshed_at = time.monotonic()
    return config


async def switch_model(session: AsyncSession, payload: ModelSwitchRequest) -> AIConfig:
    """多 Provider 模型快速切换（支持已保存档案与环境变量发现的预设供应商，及单模型思考强度独立保存）。"""
    global _runtime_row_updated_at, _runtime_refreshed_at
    row = await session.get(AISettings, SINGLETON_ID)
    base = config_from_row(row) if row else _raw_runtime_config()
    registry = ModelRegistry.from_config(base)
    hit = registry.find(
        profile_id=payload.profile_id,
        provider=payload.provider,
        model_id=payload.model,
    )
    if not payload.activate:
        target_profile_id = (
            payload.profile_id or (hit.profile_id if hit else "") or payload.provider
        )
        raw_thinking = normalize_thinking_level(payload.thinking_level)
        if hit is not None:
            target_thinking = clamp_thinking_level(hit.capabilities, raw_thinking)
        else:
            fallback_caps = resolve_capabilities(payload.model, provider=payload.provider)
            target_thinking = clamp_thinking_level(fallback_caps, raw_thinking)
        updated_map = dict(getattr(base, "model_thinking_levels", None) or {})
        active_profile_key = base.llm_profile_id or base.llm_provider
        if active_profile_key and base.llm_model:
            active_key = f"{active_profile_key}::{base.llm_model}"
            if active_key not in updated_map:
                updated_map[active_key] = normalize_thinking_level(base.llm_thinking_level)
        updated_map[f"{target_profile_id}::{payload.model}"] = target_thinking
        updated_profiles = tuple(
            replace(prof, thinking_level=target_thinking)
            if (prof.id == target_profile_id and prof.model == payload.model)
            else prof
            for prof in base.llm_profiles
        )
        is_current_active = (
            target_profile_id == (base.llm_profile_id or base.llm_provider)
            and payload.model == base.llm_model
        )
        updated = replace(
            base,
            model_thinking_levels=updated_map,
            llm_profiles=updated_profiles,
            llm_thinking_level=target_thinking if is_current_active else base.llm_thinking_level,
        )
        if row is None:
            row = AISettings(id=SINGLETON_ID)
            session.add(row)
        _write_row(row, updated)
        await session.commit()
        resolved = await asyncio.to_thread(_promote_runtime_config, updated, trusted_source=False)
        set_config(resolved)
        reset_route_state()
        reset_cache_managers_safely()
        await session.refresh(row, ["updated_at"])
        with _runtime_state_lock:
            _runtime_row_updated_at = row.updated_at
            _runtime_refreshed_at = time.monotonic()
        return resolved

    if hit is not None:
        effective_thinking = (
            clamp_thinking_level(hit.capabilities, payload.thinking_level)
            if payload.thinking_level is not None
            else clamp_thinking_level(hit.capabilities, hit.thinking_level)
        )
    else:
        effective_thinking = payload.thinking_level

    if hit is not None and hit.source == "env":
        llm_in = LLMConfigIn(
            profile_id=hit.profile_id,
            profile_name=hit.profile_name,
            provider=hit.provider,
            base_url=hit.base_url,
            model=payload.model,
            protocol=hit.protocol,
            auth_type=hit.auth_type,  # type: ignore[arg-type]
            thinking_level=effective_thinking,
        )
    else:
        llm_in = LLMConfigIn(
            profile_id=payload.profile_id or (hit.profile_id if hit else None),
            provider=payload.provider,
            model=payload.model,
            thinking_level=effective_thinking,
        )
    return await update(session, AIConfigUpdate(llm=llm_in))


async def update_picker_visibility(
    session: AsyncSession,
    payload: PickerVisibilityRequest,
) -> AIConfig:
    """持久化更新模型或整组供应商在聊天模型选择器中的显示/隐藏状态。"""
    global _runtime_row_updated_at, _runtime_refreshed_at
    row = await session.get(AISettings, SINGLETON_ID)
    base = config_from_row(row) if row else _raw_runtime_config()
    hidden = set(getattr(base, "hidden_picker_models", ()) or ())
    pid = payload.profile_id.strip()
    group_key = f"{pid}::*"

    if payload.model_id is None:
        if payload.visible:
            hidden.discard(group_key)
            prefix = f"{pid}::"
            hidden = {entry for entry in hidden if not entry.startswith(prefix)}
        else:
            hidden.add(group_key)
    else:
        mid = payload.model_id.strip()
        item_key = f"{pid}::{mid}"
        if payload.visible:
            if group_key in hidden:
                registry = ModelRegistry.from_config(base)
                grp = next((g for g in registry.groups() if g.profile_id == pid), None)
                if grp is not None:
                    for m in grp.models:
                        if m.model_id != mid:
                            hidden.add(f"{pid}::{m.model_id}")
                hidden.discard(group_key)
            hidden.discard(item_key)
        else:
            hidden.add(item_key)

    updated = replace(base, hidden_picker_models=tuple(sorted(hidden)))
    prev_raw_roles = (row.llm_role_models or "").strip() if row is not None else ""
    if row is None:
        row = AISettings(id=SINGLETON_ID)
        session.add(row)
    _write_row(row, updated)
    if not row.llm_role_models and prev_raw_roles == "{}":
        row.llm_role_models = "{}"
    await session.commit()
    resolved = await asyncio.to_thread(_promote_runtime_config, updated, trusted_source=False)
    set_config(resolved)
    reset_cache_managers_safely()
    await session.refresh(row, ["updated_at"])
    with _runtime_state_lock:
        _runtime_row_updated_at = row.updated_at
        _runtime_refreshed_at = time.monotonic()
    return resolved


def _oauth_login_base_url(provider: str) -> str:
    """解析一次 OAuth 登录应归属的 base_url。

    归属 base 只能来自受信任的 provider preset（内置 openai / anthropic /
    github-copilot 的官方地址），绝不能采用当前行的 ``llm_base_url``：后者
    可被同一 PUT 流程改写（先保存 evil base + 显式 api_key 绕过守卫，再完成
    登录），否则令牌归属会被污染并把真实 Bearer 发往攻击者主机。

    自定义 OAuth provider / 自定义代理没有受信任预设时返回空字符串，该
    令牌不会被继承（必须重新登录），避免用可被配置流程写入的地址凭空建立
    凭据归属。
    """
    preset = get_llm_provider(normalize_oauth_provider_id(provider))
    return normalize_oauth_base_url(preset.base_url if preset is not None else "")


async def store_oauth_token(
    session: AsyncSession,
    token: OAuthToken,
    provider: str,
) -> AIConfig:
    """持久化一次 OAuth 登录/刷新得到的令牌，并重载进程内运行时配置。"""
    from app.ai.oauth import get_oauth_provider

    # provider 必须按内置规格归一化后写库（如 "OpenAI" → "openai"），
    # 否则后续归属比对（大小写不敏感）会与实际 provider 脱节。
    provider_key = get_oauth_provider(provider).id
    row = await session.get(AISettings, SINGLETON_ID)
    if row is None:
        row = AISettings(id=SINGLETON_ID)
        session.add(row)
    row.llm_oauth_access_token = token.access_token
    # 刷新令牌与 scope 必须与本次登录结果严格一致：新令牌没有 refresh_token
    # 时必须清空旧值，否则切换供应商（如 OpenAI → GitHub）后会把旧供应商的
    # 刷新令牌发往新供应商的 token 端点。
    row.llm_oauth_refresh_token = token.refresh_token
    row.llm_oauth_expires_at = token.expires_at
    row.llm_oauth_scope = token.scope
    row.llm_oauth_provider = provider_key
    # provider + base_url 共同构成凭据归属；继承时两者都必须匹配。
    row.llm_oauth_base_url = _oauth_login_base_url(provider_key)
    await session.commit()
    # commit 会过期 ORM 属性；先显式刷新，避免 config_from_row 在同步上下文
    # 触发懒加载（MissingGreenlet）。
    await session.refresh(row)
    return await load_into_runtime(session)


async def oauth_status(session: AsyncSession) -> dict[str, Any]:
    """返回 OAuth 令牌的只读状态（只暴露掩码，不返回明文令牌）。"""
    row = await session.get(AISettings, SINGLETON_ID)
    if row is None:
        return {
            "auth_type": "api_key",
            "provider": "",
            "has_token": False,
            "token_hint": None,
            "expires_at": None,
            "scope": "",
            "configured": False,
            "refresher_available": False,
        }
    access_token = str(getattr(row, "llm_oauth_access_token", "") or "").strip()
    refresh_token = str(getattr(row, "llm_oauth_refresh_token", "") or "").strip()
    expires_at = getattr(row, "llm_oauth_expires_at", None)
    access_valid = bool(access_token) and (expires_at is None or float(expires_at) > time.time())
    return {
        "auth_type": _normalize_auth_type(getattr(row, "llm_auth_type", None)),
        "provider": str(getattr(row, "llm_oauth_provider", "") or ""),
        "has_token": bool(access_token),
        "token_hint": _mask(access_token),
        "expires_at": expires_at,
        "scope": str(getattr(row, "llm_oauth_scope", "") or ""),
        "configured": bool(access_valid or refresh_token),
        "refresher_available": bool(refresh_token),
    }


def resolve_config_for_session(
    base: AIConfig,
    *,
    profile_id: str = "",
    provider: str = "",
    model: str = "",
    thinking_level: str | None = None,
) -> AIConfig:
    """为单个对话构造隔离的运行期配置，在不修改全局配置的前提下支持独立切换模型与思考强度。"""
    target_pid = (profile_id or "").strip()
    target_prov = (provider or "").strip()
    target_model = (model or "").strip()
    if not target_pid and not target_prov and not target_model and thinking_level is None:
        return base

    registry = ModelRegistry.from_config(base)
    hit = None
    if target_model or target_pid or target_prov:
        hit = registry.find(
            profile_id=target_pid,
            provider=target_prov,
            model_id=target_model,
        )

    if hit is None:
        eff_thinking = (
            normalize_thinking_level(thinking_level)
            if thinking_level is not None
            else normalize_thinking_level(base.llm_thinking_level)
        )
        if target_model and target_model != base.llm_model:
            caps = resolve_capabilities(
                target_model,
                provider=target_prov or base.llm_provider,
                protocol=base.llm_protocol,
            )
            eff_thinking = clamp_thinking_level(caps, eff_thinking)
            switched_scope = bool(target_prov and target_prov != base.llm_provider)
            return replace(
                base,
                llm_model=target_model,
                llm_provider=target_prov or base.llm_provider,
                llm_thinking_level=eff_thinking,
                role_models={} if switched_scope else base.role_models,
                model_route_rules=(
                    {} if switched_scope else getattr(base, "model_route_rules", {})
                ),
                model_route_fallback=(
                    {} if switched_scope else getattr(base, "model_route_fallback", {})
                ),
            )
        return replace(base, llm_thinking_level=eff_thinking)

    matched_prof = next((p for p in base.llm_profiles if p.id == hit.profile_id), None)
    preset = get_llm_provider(hit.provider)
    eff_auth = (
        (hit.auth_type or (matched_prof.auth_type if matched_prof else "") or "api_key")
        .strip()
        .lower()
    )
    raw_thinking = thinking_level if thinking_level is not None else hit.thinking_level
    clamped = clamp_thinking_level(hit.capabilities, raw_thinking)
    if eff_auth == "oauth":
        # 套餐自己的令牌（仅当前激活套餐在内存中携带）优先；全局令牌只在
        # 目标 provider 与 base_url 都与登录时完全一致时才允许回退继承，
        # 禁止任意 oauth 档案复用已登录令牌（否则可被路由到任意主机）。
        oauth_token = matched_prof.oauth_token if matched_prof is not None else ""
        oauth_expires_at = matched_prof.oauth_expires_at if matched_prof is not None else None
        oauth_refresher = matched_prof.oauth_refresher if matched_prof is not None else None
        target_base_url = (hit.base_url or base.llm_base_url or "").strip().rstrip("/")
        oauth_provider_stored = (base.llm_oauth_provider or "").strip()
        oauth_base_stored = (base.llm_oauth_base_url or "").strip().rstrip("/")
        persisted_token_stored = base.llm_oauth_token
        persisted_expires_stored = base.llm_oauth_expires_at
        persisted_refresher_stored = base.llm_oauth_refresher
        persisted_tuple = getattr(base, "persisted_oauth", None)
        if not (oauth_provider_stored and oauth_base_stored) and persisted_tuple:
            (
                p_prov,
                p_base,
                p_tok,
                p_exp,
                p_ref,
            ) = persisted_tuple
            oauth_provider_stored = (p_prov or "").strip()
            oauth_base_stored = (p_base or "").strip().rstrip("/")
            persisted_token_stored = p_tok or ""
            persisted_expires_stored = p_exp
            persisted_refresher_stored = p_ref
        inheritable = oauth_ownership_matches(
            provider=hit.provider,
            base_url=target_base_url,
            oauth_provider=oauth_provider_stored,
            oauth_base_url=oauth_base_stored,
        )
        if not oauth_token and oauth_refresher is None and inheritable:
            oauth_token = persisted_token_stored
            oauth_expires_at = persisted_expires_stored
            oauth_refresher = persisted_refresher_stored
    else:
        oauth_token = ""
        oauth_expires_at = None
        oauth_refresher = None
    if eff_auth == "none":
        eff_key = ""
    else:
        eff_key = matched_prof.api_key if matched_prof else ""
        if not eff_key and (
            (hit.profile_id and hit.profile_id == base.llm_profile_id)
            or (
                not hit.profile_id and not base.llm_profile_id and hit.provider == base.llm_provider
            )
        ):
            eff_key = base.llm_api_key
        eff_base_for_env = hit.base_url or (preset.base_url if preset else "")
        if (
            not eff_key
            and preset is not None
            and (not eff_base_for_env or _same_host_as_preset(eff_base_for_env, preset))
        ):
            eff_key = _env_api_key(hit.provider, "llm")
    switched_scope = hit.profile_id != (base.llm_profile_id or "") or hit.provider != (
        base.llm_provider or ""
    )
    scoped_role_models = dict(base.role_models)
    scoped_route_rules = dict(getattr(base, "model_route_rules", None) or {})
    scoped_route_fallback = dict(getattr(base, "model_route_fallback", None) or {})
    if switched_scope:
        allowed_models = {hit.model_id}
        has_closed_profile_models = bool(matched_prof is not None and matched_prof.models)
        if matched_prof is not None:
            if matched_prof.model:
                allowed_models.add(matched_prof.model)
            allowed_models.update(m for m in matched_prof.models if m)
        if preset is not None and not has_closed_profile_models:
            allowed_models.update(pm.id for pm in preset.models if pm.id)

        def _target_allowed(raw_target: str) -> bool:
            cand = str(raw_target or "").strip()
            if not cand:
                return False
            if "::" in cand:
                target_pid, bare_model = (part.strip() for part in cand.split("::", 1))
                if target_pid != hit.profile_id:
                    return False
                return bare_model in allowed_models
            return cand in allowed_models

        scoped_role_models = {r: m for r, m in scoped_role_models.items() if _target_allowed(m)}
        scoped_route_rules = {r: m for r, m in scoped_route_rules.items() if _target_allowed(m)}
        scoped_route_fallback = {
            r: m for r, m in scoped_route_fallback.items() if _target_allowed(m)
        }

    return replace(
        base,
        llm_profile_id=hit.profile_id,
        llm_provider=hit.provider,
        llm_base_url=hit.base_url or base.llm_base_url,
        llm_model=hit.model_id,
        llm_api_key=eff_key,
        llm_protocol=hit.protocol or base.llm_protocol,
        llm_auth_type=hit.auth_type or base.llm_auth_type,
        llm_temperature=matched_prof.temperature if matched_prof else base.llm_temperature,
        llm_max_tokens=matched_prof.max_tokens if matched_prof else base.llm_max_tokens,
        llm_thinking_level=clamped,
        llm_context_tokens=hit.capabilities.context_window,
        llm_max_output_tokens=hit.capabilities.max_output_tokens,
        role_models=scoped_role_models,
        model_route_rules=scoped_route_rules,
        model_route_fallback=scoped_route_fallback,
        # 有本次路由实际使用的令牌时记录其 provider，便于诊断与后续继承判断。
        llm_oauth_provider=(
            hit.provider
            if (oauth_token or oauth_refresher is not None)
            else base.llm_oauth_provider
        ),
        llm_oauth_base_url=(
            (hit.base_url or base.llm_oauth_base_url)
            if (oauth_token or oauth_refresher is not None)
            else base.llm_oauth_base_url
        ),
        llm_oauth_token=oauth_token,
        llm_oauth_expires_at=oauth_expires_at,
        llm_oauth_refresher=oauth_refresher,
    )


# ---------------------------------------------------------------------- views


def _mask(key: str) -> str | None:
    if not key:
        return None
    return f"••••{key[-4:]}" if len(key) >= 8 else "••••"


def _provider_view(preset: ProviderPreset) -> AIProviderView:
    return AIProviderView(
        id=preset.id,
        label=preset.label,
        description=preset.description,
        base_url=preset.base_url,
        docs_url=preset.docs_url,
        requires_key=preset.requires_key,
        models=[AIProviderModel(id=model.id, label=model.label) for model in preset.models],
        default_model=preset.default_model,
        supports_dimensions=preset.supports_dimensions,
        custom=preset.custom,
        protocol=preset.protocol,
        category=preset.category,
        env_keys=list(preset.env_keys),
    )


def view_of(config: AIConfig) -> AIConfigView:
    from app.ai.model_directory import get_cached_live_models

    cached_live = get_cached_live_models()
    active_id = config.llm_profile_id or config.llm_provider
    active_prof = next((p for p in config.llm_profiles if p.id == active_id), None)
    preset = get_llm_provider(config.llm_provider)
    active_name = (
        active_prof.name
        if active_prof is not None
        else (preset.label if preset is not None else config.llm_provider)
    )
    active_models = list(
        active_prof.models
        if active_prof is not None and active_prof.models
        else normalize_profile_models(None, config.llm_model, config.llm_provider)
    )
    # oauth 模式下 api_key_set/hint 应反映真正的 OAuth 令牌，且仅在归属匹配时展示。
    active_oauth_owned = oauth_ownership_matches(
        provider=config.llm_provider,
        base_url=config.llm_base_url,
        oauth_provider=config.llm_oauth_provider,
        oauth_base_url=config.llm_oauth_base_url,
    )
    active_effective_key = (
        (config.llm_oauth_token if active_oauth_owned else "")
        if config.llm_auth_type == "oauth"
        else config.llm_api_key
    )

    def _live_meta_for(profile_key: str, provider_key: str, model_id: str) -> dict[str, object]:
        items = cached_live.get(profile_key) or cached_live.get(provider_key) or []
        for item in items:
            if str(item.get("model_id") or "") == model_id:
                return item
        return {}

    active_live = _live_meta_for(active_id, config.llm_provider, config.llm_model)
    active_live_ctx, active_live_out = extract_authoritative_live_limits(active_live)
    active_live_reasoning = active_live.get("is_reasoning")
    active_live_thinking_map = active_live.get("thinking_level_map")
    active_live_mods = active_live.get("input_modalities")
    active_live_pricing = active_live.get("pricing")
    active_live_ttl_short = active_live.get("prompt_cache_ttl_short_s")
    active_live_ttl_long = active_live.get("prompt_cache_ttl_long_s")
    active_pm = next(
        (pm for pm in (preset.models if preset else ()) if pm.id == config.llm_model),
        None,
    )
    active_caps = resolve_capabilities(
        config.llm_model,
        provider=config.llm_provider,
        protocol=config.llm_protocol,
        catalog_context=(
            config.llm_context_tokens
            or (
                active_live_ctx
                if isinstance(active_live_ctx, int) and active_live_ctx > 0
                else None
            )
            or (active_pm.context_tokens if active_pm and active_pm.context_tokens > 0 else None)
        ),
        catalog_max_output=(
            config.llm_max_output_tokens
            or (
                active_live_out
                if isinstance(active_live_out, int) and active_live_out > 0
                else None
            )
            or (
                active_pm.max_output_tokens
                if active_pm and active_pm.max_output_tokens > 0
                else None
            )
        ),
        catalog_reasoning=(
            active_live_reasoning
            if isinstance(active_live_reasoning, bool)
            else (active_pm.reasoning if active_pm is not None else None)
        ),
        catalog_thinking_level_map=(
            active_live_thinking_map
            if isinstance(active_live_thinking_map, dict)
            else (active_pm.thinking_level_map if active_pm is not None else None)
        ),
        catalog_input_modalities=(
            active_live_mods
            if isinstance(active_live_mods, list)
            else (active_pm.input_modalities if active_pm is not None else None)
        ),
        catalog_pricing=(
            active_live_pricing
            if isinstance(active_live_pricing, dict)
            else (active_pm.pricing if active_pm is not None else None)
        ),
        catalog_prompt_cache_ttl_short_s=(
            active_live_ttl_short
            if isinstance(active_live_ttl_short, int) and active_live_ttl_short > 0
            else (active_pm.prompt_cache_ttl_short_s if active_pm is not None else None)
        ),
        catalog_prompt_cache_ttl_long_s=(
            active_live_ttl_long
            if isinstance(active_live_ttl_long, int) and active_live_ttl_long > 0
            else (active_pm.prompt_cache_ttl_long_s if active_pm is not None else None)
        ),
    )
    active_thinking = clamp_thinking_level(active_caps, config.llm_thinking_level)

    profile_views: list[LLMProfileView] = []
    for prof in config.llm_profiles:
        prof_live = _live_meta_for(prof.id, prof.provider, prof.model)
        p_ctx, p_max_out = extract_authoritative_live_limits(prof_live)
        p_reasoning = prof_live.get("is_reasoning")
        p_thinking_map = prof_live.get("thinking_level_map")
        p_mods = prof_live.get("input_modalities")
        p_pricing = prof_live.get("pricing")
        p_ttl_short = prof_live.get("prompt_cache_ttl_short_s")
        p_ttl_long = prof_live.get("prompt_cache_ttl_long_s")
        p_preset = get_llm_provider(prof.provider)
        p_pm = next(
            (pm for pm in (p_preset.models if p_preset else ()) if pm.id == prof.model),
            None,
        )
        prof_caps = resolve_capabilities(
            prof.model,
            provider=prof.provider,
            protocol=prof.protocol,
            catalog_context=(
                (p_ctx if isinstance(p_ctx, int) and p_ctx > 0 else None)
                or (p_pm.context_tokens if p_pm and p_pm.context_tokens > 0 else None)
            ),
            catalog_max_output=(
                (p_max_out if isinstance(p_max_out, int) and p_max_out > 0 else None)
                or (p_pm.max_output_tokens if p_pm and p_pm.max_output_tokens > 0 else None)
            ),
            catalog_reasoning=(
                p_reasoning
                if isinstance(p_reasoning, bool)
                else (p_pm.reasoning if p_pm is not None else None)
            ),
            catalog_thinking_level_map=(
                p_thinking_map
                if isinstance(p_thinking_map, dict)
                else (p_pm.thinking_level_map if p_pm is not None else None)
            ),
            catalog_input_modalities=(
                p_mods
                if isinstance(p_mods, list)
                else (p_pm.input_modalities if p_pm is not None else None)
            ),
            catalog_pricing=(
                p_pricing
                if isinstance(p_pricing, dict)
                else (p_pm.pricing if p_pm is not None else None)
            ),
            catalog_prompt_cache_ttl_short_s=(
                p_ttl_short
                if isinstance(p_ttl_short, int) and p_ttl_short > 0
                else (p_pm.prompt_cache_ttl_short_s if p_pm is not None else None)
            ),
            catalog_prompt_cache_ttl_long_s=(
                p_ttl_long
                if isinstance(p_ttl_long, int) and p_ttl_long > 0
                else (p_pm.prompt_cache_ttl_long_s if p_pm is not None else None)
            ),
        )
        p_is_active = prof.id == active_id
        # 非激活套餐只有在自身携带或与全局持久化 OAuth 归属一致时，
        # 才能展示 OAuth 令牌掩码/configured；切到别的供应商期间保留的
        # persisted_oauth 允许所属非激活套餐维持已连接显示。
        persisted_tuple = getattr(config, "persisted_oauth", None)
        p_oauth_prov = config.llm_oauth_provider
        p_oauth_base = config.llm_oauth_base_url
        p_oauth_tok = config.llm_oauth_token
        p_oauth_exp = config.llm_oauth_expires_at
        p_oauth_ref = config.llm_oauth_refresher
        if not (p_oauth_prov and p_oauth_base) and persisted_tuple:
            p_oauth_prov, p_oauth_base, p_oauth_tok, p_oauth_exp, p_oauth_ref = persisted_tuple
        p_global_oauth_owned = oauth_ownership_matches(
            provider=prof.provider,
            base_url=prof.base_url,
            oauth_provider=p_oauth_prov,
            oauth_base_url=p_oauth_base,
        )
        p_allow_env = (
            prof.auth_type == "api_key"
            and p_preset is not None
            and _same_host_as_preset(prof.base_url, p_preset)
        )
        p_effective_key = (
            active_effective_key
            if p_is_active
            else (
                ""
                if prof.auth_type == "none"
                else (
                    (
                        prof.oauth_token or (p_oauth_tok if p_global_oauth_owned else "")
                        if prof.auth_type == "oauth"
                        else prof.api_key
                    )
                    or (_env_api_key(prof.provider, "llm") if p_allow_env else "")
                )
            )
        )
        if p_is_active:
            p_configured = config.llm_configured
        elif prof.auth_type == "oauth":
            # 与全局 OAuth 过期逻辑保持一致，但仅在归属匹配时借用全局令牌。
            p_effective_oauth = replace(
                prof,
                oauth_token=prof.oauth_token or (p_oauth_tok if p_global_oauth_owned else ""),
                oauth_expires_at=(
                    prof.oauth_expires_at
                    if prof.oauth_expires_at is not None
                    else (p_oauth_exp if p_global_oauth_owned else None)
                ),
                oauth_refresher=prof.oauth_refresher
                or (p_oauth_ref if p_global_oauth_owned else None),
            )
            p_configured = p_effective_oauth.configured
        else:
            p_configured = prof.configured or (
                p_allow_env
                and bool(prof.base_url and prof.model and _env_api_key(prof.provider, "llm"))
            )
        profile_views.append(
            LLMProfileView(
                id=prof.id,
                name=prof.name,
                provider=prof.provider,
                base_url=prof.base_url,
                model=prof.model,
                models=list(prof.models),
                api_key_set=bool(p_effective_key),
                api_key_hint=_mask(p_effective_key),
                protocol=prof.protocol,
                auth_type=prof.auth_type,
                temperature=prof.temperature,
                max_tokens=prof.max_tokens,
                thinking_level=clamp_thinking_level(prof_caps, prof.thinking_level),
                configured=p_configured,
                active=p_is_active,
                context_window=prof_caps.context_window,
                is_reasoning=prof_caps.is_reasoning_model,
                supported_thinking_levels=list(prof_caps.supported_thinking_levels),
                input_modalities=list(prof_caps.input_modalities),
                supports_vision=prof_caps.supports_vision,
                pricing=prof_caps.pricing.to_dict() if prof_caps.pricing is not None else None,
            )
        )
    if not profile_views and config.llm_base_url and config.llm_model:
        profile_views.append(
            LLMProfileView(
                id=active_id,
                name=active_name,
                provider=config.llm_provider,
                base_url=config.llm_base_url,
                model=config.llm_model,
                models=active_models,
                api_key_set=bool(active_effective_key),
                api_key_hint=_mask(active_effective_key),
                protocol=config.llm_protocol,
                auth_type=config.llm_auth_type,
                temperature=config.llm_temperature,
                max_tokens=config.llm_max_tokens,
                thinking_level=active_thinking,
                configured=config.llm_configured,
                active=True,
                context_window=active_caps.context_window,
                is_reasoning=active_caps.is_reasoning_model,
                supported_thinking_levels=list(active_caps.supported_thinking_levels),
                input_modalities=list(active_caps.input_modalities),
                supports_vision=active_caps.supports_vision,
                pricing=active_caps.pricing.to_dict() if active_caps.pricing is not None else None,
            )
        )

    return AIConfigView(
        llm=LLMConfigView(
            profile_id=active_id,
            profile_name=active_name,
            provider=config.llm_provider,
            base_url=config.llm_base_url,
            model=config.llm_model,
            models=active_models,
            api_key_set=bool(active_effective_key),
            api_key_hint=_mask(active_effective_key),
            temperature=config.llm_temperature,
            max_tokens=config.llm_max_tokens,
            configured=config.llm_configured,
            protocol=config.llm_protocol,
            auth_type=config.llm_auth_type,
            thinking_level=active_thinking,
            thinking_budgets=dict(getattr(config, "thinking_budgets", None) or {}),
            context_window=active_caps.context_window,
            is_reasoning=active_caps.is_reasoning_model,
            supported_thinking_levels=list(active_caps.supported_thinking_levels),
            input_modalities=list(active_caps.input_modalities),
            supports_vision=active_caps.supports_vision,
            pricing=active_caps.pricing.to_dict() if active_caps.pricing is not None else None,
            role_models=dict(config.role_models),
            model_route_rules=dict(getattr(config, "model_route_rules", None) or {}),
            model_route_fallback=dict(getattr(config, "model_route_fallback", None) or {}),
            model_route_fallback_threshold=int(
                getattr(config, "model_route_fallback_threshold", 1) or 1
            ),
            upgrade_on_success=bool(getattr(config, "upgrade_on_success", False)),
        ),
        llm_profiles=profile_views,
        hidden_picker_models=list(getattr(config, "hidden_picker_models", ()) or ()),
        embedding=EmbeddingConfigView(
            provider=config.embedding_provider,
            base_url=config.embedding_base_url,
            model=config.embedding_model,
            api_key_set=bool(config.embedding_api_key),
            api_key_hint=_mask(config.embedding_api_key),
            dim=config.embedding_dim,
            configured=config.embedding_configured,
        ),
        web_fetch=WebFetchConfigView(
            url=config.effective_web_fetch_url,
            api_key_set=bool(config.web_fetch_api_key or config.effective_web_fetch_api_key),
            api_key_hint=_mask(config.web_fetch_api_key or config.effective_web_fetch_api_key),
            configured=config.web_fetch_configured,
        ),
        catalog={
            "llm": [_provider_view(item) for item in LLM_PROVIDERS],
            "embedding": [_provider_view(item) for item in EMBEDDING_PROVIDERS],
        },
    )


# ------------------------------------------------------------------ test calls


async def test_connection(payload: AITestRequest) -> AITestResult:
    with _runtime_state_lock:
        raw_snapshot = _runtime_raw_config
    draft = build_draft(raw_snapshot if raw_snapshot is not None else current(), payload)
    config, _ = await asyncio.to_thread(resolve_runtime_config, draft, trusted_source=False)
    started = time.perf_counter()
    try:
        if payload.target == "llm":
            from app.ai.gateway import LLMGateway

            # 测试连接必须直测表单指定的 config.llm_model，严禁受全局动态路由或降级规则劫持。
            direct_cfg = replace(
                config,
                role_models={},
                model_route_rules={},
                model_route_fallback={},
            )
            result = await LLMGateway(direct_cfg).complete(
                [{"role": "user", "content": "Reply with the single word: ok"}],
                temperature=0,
                max_tokens=512,
                reason=None,
            )
            elapsed = int((time.perf_counter() - started) * 1000)
            return AITestResult(
                ok=True,
                target="llm",
                latency_ms=elapsed,
                model=result.model,
                detail=(result.content or "").strip()[:160] or "connected",
            )

        if payload.target == "web_fetch":
            from app.services.web_fetch import execute_web_fetch

            fetch_res = await execute_web_fetch(
                "https://api-docs.deepseek.com/zh-cn/guides/search",
                config=config,
                max_chars=1200,
            )
            elapsed = int((time.perf_counter() - started) * 1000)
            if not fetch_res.get("ok"):
                return AITestResult(
                    ok=False,
                    target="web_fetch",
                    latency_ms=elapsed,
                    model="web_fetch",
                    detail=str(fetch_res.get("error") or "web_fetch failed")[:240],
                )
            title = str(fetch_res.get("title") or "ok").strip()
            total_chars = int(
                fetch_res.get("total_chars") or len(str(fetch_res.get("content") or ""))
            )
            return AITestResult(
                ok=True,
                target="web_fetch",
                latency_ms=elapsed,
                model="web_fetch",
                detail=f"{title} · {total_chars} chars",
            )

        embedder = get_embedder(config)
        vectors = await embedder.embed(["order service create order", "订单服务创建订单"])
        elapsed = int((time.perf_counter() - started) * 1000)
        dim = len(vectors[0]) if vectors else config.embedding_dim
        if dim != config.embedding_dim:
            return AITestResult(
                ok=False,
                target="embedding",
                latency_ms=elapsed,
                model=config.embedding_model,
                dim=dim,
                detail=f"dimension {dim} does not match the index column {config.embedding_dim}",
            )
        return AITestResult(
            ok=True,
            target="embedding",
            latency_ms=elapsed,
            model=config.embedding_model,
            dim=dim,
            detail=f"{len(vectors)} vectors · {dim} dims",
        )
    except AppError as exc:
        return AITestResult(
            ok=False,
            target=payload.target,
            latency_ms=int((time.perf_counter() - started) * 1000),
            model=_test_model(config, payload.target),
            detail=redact_secrets(redact_url_credentials(exc.message))[:300],
        )
    except Exception as exc:  # network, auth, wrong model id
        safe_detail = redact_secrets(redact_url_credentials(str(exc)))[:300]
        logger.warning("AI connection test failed: %s", safe_detail)
        return AITestResult(
            ok=False,
            target=payload.target,
            latency_ms=int((time.perf_counter() - started) * 1000),
            model=_test_model(config, payload.target),
            detail=safe_detail,
        )


def _test_model(config: AIConfig, target: str) -> str:
    if target == "llm":
        return config.llm_model
    if target == "web_fetch":
        return "web_fetch"
    return config.embedding_model
