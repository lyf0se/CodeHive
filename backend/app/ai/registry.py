"""统一多 Provider 模型注册表与凭证分级解析引擎。

将持久化保存的多套 Provider 档案（``AIConfig.llm_profiles``）与环境变量中已配置密钥的
预设供应商聚合到同一视图中，统一推导上下文窗口、推理能力与思考强度档位，并支持快速切换
及按序轮换模型。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Any

from app.ai.capabilities import (
    ModelCapabilities,
    ThinkingLevel,
    clamp_thinking_level,
    normalize_thinking_level,
    resolve_capabilities,
)
from app.ai.catalog import LLM_PROVIDERS, get_llm_provider
from app.ai.model_directory import extract_authoritative_live_limits
from app.ai.runtime import AIConfig, normalize_profile_models


def _mask_hint(key: str) -> str | None:
    cleaned = (key or "").strip()
    if not cleaned:
        return None
    return f"••••{cleaned[-4:]}" if len(cleaned) >= 8 else "••••"


def _resolve_env_key(provider_id: str) -> str:
    preset = get_llm_provider(provider_id)
    if preset is None:
        return ""
    for env_name in preset.env_keys:
        val = os.environ.get(env_name, "").strip()
        if val:
            return val
    return ""


@dataclass(frozen=True, slots=True)
class RegisteredModel:
    """注册表中的单个可用模型实例及其能力与所属档案信息。"""

    profile_id: str
    profile_name: str
    provider: str
    model_id: str
    label: str
    base_url: str
    protocol: str
    auth_type: str
    source: str  # "profile" | "env"
    configured: bool
    active: bool
    api_key_hint: str | None
    thinking_level: ThinkingLevel
    capabilities: ModelCapabilities
    visible_in_picker: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "profile_name": self.profile_name,
            "provider": self.provider,
            "model_id": self.model_id,
            "label": self.label,
            "base_url": self.base_url,
            "protocol": self.protocol,
            "auth_type": self.auth_type,
            "source": self.source,
            "configured": self.configured,
            "active": self.active,
            "api_key_hint": self.api_key_hint,
            "thinking_level": self.thinking_level,
            "context_window": self.capabilities.context_window,
            "max_output_tokens": self.capabilities.max_output_tokens,
            "is_reasoning": self.capabilities.is_reasoning_model,
            "supports_prompt_cache": self.capabilities.supports_prompt_cache,
            "prompt_cache_ttl_short_s": self.capabilities.prompt_cache_ttl_short_s or None,
            "prompt_cache_ttl_long_s": self.capabilities.prompt_cache_ttl_long_s or None,
            "supported_thinking_levels": list(self.capabilities.supported_thinking_levels),
            "input_modalities": list(self.capabilities.input_modalities),
            "supports_vision": self.capabilities.supports_vision,
            "pricing": (
                self.capabilities.pricing.to_dict()
                if self.capabilities.pricing is not None
                else None
            ),
            "visible_in_picker": self.visible_in_picker,
        }


@dataclass(frozen=True, slots=True)
class RegisteredProviderGroup:
    """按 Provider / 档案聚合的模型分组视图。"""

    profile_id: str
    name: str
    provider: str
    base_url: str
    protocol: str
    auth_type: str
    source: str
    configured: bool
    active: bool
    api_key_hint: str | None
    thinking_level: ThinkingLevel
    models: tuple[RegisteredModel, ...]
    live_synced: bool = False
    hidden_in_picker: bool = False

    def to_dict(self) -> dict[str, Any]:
        return {
            "profile_id": self.profile_id,
            "name": self.name,
            "provider": self.provider,
            "base_url": self.base_url,
            "protocol": self.protocol,
            "auth_type": self.auth_type,
            "source": self.source,
            "configured": self.configured,
            "active": self.active,
            "api_key_hint": self.api_key_hint,
            "thinking_level": self.thinking_level,
            "live_synced": self.live_synced,
            "hidden_in_picker": self.hidden_in_picker,
            "models": [m.to_dict() for m in self.models],
        }


class ModelRegistry:
    """进程内统一多 Provider / 多模型注册表。"""

    def __init__(
        self,
        groups: tuple[RegisteredProviderGroup, ...],
        *,
        active_profile_id: str = "",
        active_provider: str = "",
        active_model: str = "",
        active_thinking_level: ThinkingLevel = "off",
        hidden_picker_models: tuple[str, ...] = (),
    ) -> None:
        self._groups = groups
        self.active_profile_id = active_profile_id
        self.active_provider = active_provider
        self.active_model = active_model
        self.active_thinking_level = active_thinking_level
        self.hidden_picker_models = hidden_picker_models

    @classmethod
    def from_config(
        cls,
        config: AIConfig,
        *,
        live_models: dict[str, list[dict[str, Any]]] | None = None,
    ) -> ModelRegistry:
        from app.ai.model_directory import get_cached_live_models

        cached_live = live_models if live_models is not None else get_cached_live_models()
        hidden_set = set(getattr(config, "hidden_picker_models", ()) or ())
        model_thinking_map = getattr(config, "model_thinking_levels", None) or {}
        active_id = config.llm_profile_id or config.llm_provider
        groups: list[RegisteredProviderGroup] = []
        seen_providers: set[str] = set()

        def _index_live(live_items: list[dict[str, Any]]) -> dict[str, dict[str, Any]]:
            meta: dict[str, dict[str, Any]] = {}
            for item in live_items:
                mid = str(item.get("model_id") or "").strip()
                if mid:
                    meta[mid] = item
            return meta

        profiles = list(config.llm_profiles)
        if not profiles and config.llm_base_url and config.llm_model:
            from app.ai.runtime import LLMProfile

            preset = get_llm_provider(config.llm_provider)
            profiles = [
                LLMProfile(
                    id=active_id or "default",
                    name=preset.label if preset else (config.llm_provider or "Default"),
                    provider=config.llm_provider,
                    base_url=config.llm_base_url,
                    model=config.llm_model,
                    models=normalize_profile_models(None, config.llm_model, config.llm_provider),
                    api_key=config.llm_api_key,
                    protocol=config.llm_protocol,
                    auth_type=config.llm_auth_type,
                    temperature=config.llm_temperature,
                    max_tokens=config.llm_max_tokens,
                    thinking_level=config.llm_thinking_level,
                )
            ]

        active_live_items = cached_live.get(active_id) or cached_live.get(config.llm_provider) or []
        active_live_meta = _index_live(active_live_items).get(config.llm_model) or {}
        active_live_reasoning = active_live_meta.get("is_reasoning")
        active_live_ctx, active_live_max_out = extract_authoritative_live_limits(active_live_meta)
        active_live_thinking_map = active_live_meta.get("thinking_level_map")
        active_live_mods = active_live_meta.get("input_modalities")
        active_live_pricing = active_live_meta.get("pricing")
        active_live_ttl_short = active_live_meta.get("prompt_cache_ttl_short_s")
        active_live_ttl_long = active_live_meta.get("prompt_cache_ttl_long_s")
        active_preset = get_llm_provider(config.llm_provider)
        active_pm = next(
            (
                pm
                for pm in (active_preset.models if active_preset else ())
                if pm.id == config.llm_model
            ),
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
                or (
                    active_pm.context_tokens if active_pm and active_pm.context_tokens > 0 else None
                )
            ),
            catalog_max_output=(
                config.llm_max_output_tokens
                or (
                    active_live_max_out
                    if isinstance(active_live_max_out, int) and active_live_max_out > 0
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
            catalog_adaptive_thinking=(
                active_pm.adaptive_thinking if active_pm is not None else None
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

        for prof in profiles:
            seen_providers.add(prof.provider)
            env_key = _resolve_env_key(prof.provider)
            effective_key = prof.api_key or env_key
            preset = get_llm_provider(prof.provider)
            requires_key = preset.requires_key if preset else True
            prof_auth = (prof.auth_type or "").strip().lower()
            is_group_active = prof.id == active_id
            if prof_auth == "none" or not requires_key:
                is_configured = bool(prof.base_url and prof.model)
            elif prof_auth == "oauth":
                # 只认真实 OAuth 令牌/刷新器；静态 API Key 不再作为 oauth 回退。
                has_oauth = bool(
                    (getattr(prof, "oauth_token", "") or "").strip()
                    or getattr(prof, "oauth_refresher", None) is not None
                    or (
                        is_group_active
                        and (
                            bool((getattr(config, "llm_oauth_token", "") or "").strip())
                            or getattr(config, "llm_oauth_refresher", None) is not None
                        )
                    )
                )
                is_configured = bool(prof.base_url and prof.model and has_oauth)
            else:
                is_configured = bool(prof.base_url and prof.model and effective_key.strip())
            # 已保存套餐严格只展示用户在套餐内配置的模型，仅用实时拉取结果补全元数据。
            model_ids = list(normalize_profile_models(list(prof.models), prof.model, prof.provider))
            live_items = cached_live.get(prof.id) or cached_live.get(prof.provider) or []
            live_meta = _index_live(live_items)
            preset_labels = {pm.id: pm for pm in (preset.models if preset else ())}
            prof_level = normalize_thinking_level(prof.thinking_level)
            group_hidden = f"{prof.id}::*" in hidden_set

            reg_models: list[RegisteredModel] = []
            for m_id in model_ids:
                pm = preset_labels.get(m_id)
                lm = live_meta.get(m_id)
                live_ctx, live_max_out = extract_authoritative_live_limits(lm)
                live_reasoning = (lm or {}).get("is_reasoning")
                live_thinking_map = (lm or {}).get("thinking_level_map")
                live_mods = (lm or {}).get("input_modalities")
                live_pricing = (lm or {}).get("pricing")
                live_ttl_short = (lm or {}).get("prompt_cache_ttl_short_s")
                live_ttl_long = (lm or {}).get("prompt_cache_ttl_long_s")
                caps = resolve_capabilities(
                    m_id,
                    provider=prof.provider,
                    protocol=prof.protocol,
                    catalog_context=(
                        (live_ctx if isinstance(live_ctx, int) and live_ctx > 0 else None)
                        or (pm.context_tokens if pm and pm.context_tokens > 0 else None)
                    ),
                    catalog_max_output=(
                        (
                            live_max_out
                            if isinstance(live_max_out, int) and live_max_out > 0
                            else None
                        )
                        or (pm.max_output_tokens if pm and pm.max_output_tokens > 0 else None)
                    ),
                    catalog_reasoning=(
                        live_reasoning
                        if isinstance(live_reasoning, bool)
                        else (pm.reasoning if pm is not None else None)
                    ),
                    catalog_thinking_level_map=(
                        live_thinking_map
                        if isinstance(live_thinking_map, dict)
                        else (pm.thinking_level_map if pm is not None else None)
                    ),
                    catalog_input_modalities=(
                        live_mods
                        if isinstance(live_mods, list)
                        else (pm.input_modalities if pm is not None else None)
                    ),
                    catalog_pricing=(
                        live_pricing
                        if isinstance(live_pricing, dict)
                        else (pm.pricing if pm is not None else None)
                    ),
                    catalog_adaptive_thinking=(pm.adaptive_thinking if pm is not None else None),
                    catalog_prompt_cache_ttl_short_s=(
                        live_ttl_short
                        if isinstance(live_ttl_short, int) and live_ttl_short > 0
                        else (pm.prompt_cache_ttl_short_s if pm is not None else None)
                    ),
                    catalog_prompt_cache_ttl_long_s=(
                        live_ttl_long
                        if isinstance(live_ttl_long, int) and live_ttl_long > 0
                        else (pm.prompt_cache_ttl_long_s if pm is not None else None)
                    ),
                )
                is_model_active = is_group_active and m_id == config.llm_model
                visible = not group_hidden and f"{prof.id}::{m_id}" not in hidden_set
                model_key = f"{prof.id}::{m_id}"
                raw_model_thinking = model_thinking_map.get(model_key) or (
                    active_thinking
                    if is_model_active
                    else (prof_level if m_id == prof.model else "off")
                )
                reg_models.append(
                    RegisteredModel(
                        profile_id=prof.id,
                        profile_name=prof.name,
                        provider=prof.provider,
                        model_id=m_id,
                        label=str((lm or {}).get("display_name") or (pm.label if pm else m_id)),
                        base_url=prof.base_url,
                        protocol=prof.protocol,
                        auth_type=prof.auth_type,
                        source="profile",
                        configured=is_configured,
                        active=is_model_active,
                        api_key_hint=_mask_hint(effective_key),
                        thinking_level=clamp_thinking_level(caps, raw_model_thinking),
                        capabilities=caps,
                        visible_in_picker=visible,
                    )
                )

            groups.append(
                RegisteredProviderGroup(
                    profile_id=prof.id,
                    name=prof.name,
                    provider=prof.provider,
                    base_url=prof.base_url,
                    protocol=prof.protocol,
                    auth_type=prof.auth_type,
                    source="profile",
                    configured=is_configured,
                    active=is_group_active,
                    api_key_hint=_mask_hint(effective_key),
                    thinking_level=prof_level,
                    models=tuple(reg_models),
                    live_synced=bool(live_items),
                    hidden_in_picker=group_hidden,
                )
            )

        # 补充仅在环境变量中配置了密钥的预设供应商（环境变量级自动发现；实时拉取非空时覆盖预设）
        for preset in LLM_PROVIDERS:
            if preset.custom or preset.id in seen_providers or not preset.base_url:
                continue
            env_key = _resolve_env_key(preset.id)
            if not env_key:
                continue
            live_items = cached_live.get(preset.id) or []
            live_meta = _index_live(live_items)
            if live_items:
                model_ids = [
                    str(item.get("model_id")).strip()
                    for item in live_items
                    if str(item.get("model_id") or "").strip()
                ]
            else:
                model_ids = list(normalize_profile_models(None, preset.default_model, preset.id))
            preset_labels = {pm.id: pm for pm in preset.models}
            group_hidden = f"{preset.id}::*" in hidden_set
            reg_models = []
            for m_id in model_ids:
                pm = preset_labels.get(m_id)
                lm = live_meta.get(m_id)
                live_ctx, live_max_out = extract_authoritative_live_limits(lm)
                live_reasoning = (lm or {}).get("is_reasoning")
                live_thinking_map = (lm or {}).get("thinking_level_map")
                live_mods = (lm or {}).get("input_modalities")
                live_pricing = (lm or {}).get("pricing")
                live_ttl_short = (lm or {}).get("prompt_cache_ttl_short_s")
                live_ttl_long = (lm or {}).get("prompt_cache_ttl_long_s")
                caps = resolve_capabilities(
                    m_id,
                    provider=preset.id,
                    protocol=preset.protocol,
                    catalog_context=(
                        (live_ctx if isinstance(live_ctx, int) and live_ctx > 0 else None)
                        or (pm.context_tokens if pm and pm.context_tokens > 0 else None)
                    ),
                    catalog_max_output=(
                        (
                            live_max_out
                            if isinstance(live_max_out, int) and live_max_out > 0
                            else None
                        )
                        or (pm.max_output_tokens if pm and pm.max_output_tokens > 0 else None)
                    ),
                    catalog_reasoning=(
                        live_reasoning
                        if isinstance(live_reasoning, bool)
                        else (pm.reasoning if pm is not None else None)
                    ),
                    catalog_thinking_level_map=(
                        live_thinking_map
                        if isinstance(live_thinking_map, dict)
                        else (pm.thinking_level_map if pm is not None else None)
                    ),
                    catalog_input_modalities=(
                        live_mods
                        if isinstance(live_mods, list)
                        else (pm.input_modalities if pm is not None else None)
                    ),
                    catalog_pricing=(
                        live_pricing
                        if isinstance(live_pricing, dict)
                        else (pm.pricing if pm is not None else None)
                    ),
                    catalog_adaptive_thinking=(pm.adaptive_thinking if pm is not None else None),
                    catalog_prompt_cache_ttl_short_s=(
                        live_ttl_short
                        if isinstance(live_ttl_short, int) and live_ttl_short > 0
                        else (pm.prompt_cache_ttl_short_s if pm is not None else None)
                    ),
                    catalog_prompt_cache_ttl_long_s=(
                        live_ttl_long
                        if isinstance(live_ttl_long, int) and live_ttl_long > 0
                        else (pm.prompt_cache_ttl_long_s if pm is not None else None)
                    ),
                )
                visible = not group_hidden and f"{preset.id}::{m_id}" not in hidden_set
                raw_env_thinking = model_thinking_map.get(f"{preset.id}::{m_id}", "off")
                reg_models.append(
                    RegisteredModel(
                        profile_id=preset.id,
                        profile_name=preset.label,
                        provider=preset.id,
                        model_id=m_id,
                        label=str((lm or {}).get("display_name") or (pm.label if pm else m_id)),
                        base_url=preset.base_url,
                        protocol=preset.protocol,
                        auth_type="api_key",
                        source="env",
                        configured=True,
                        active=False,
                        api_key_hint=_mask_hint(env_key),
                        thinking_level=clamp_thinking_level(caps, raw_env_thinking),
                        capabilities=caps,
                        visible_in_picker=visible,
                    )
                )
            groups.append(
                RegisteredProviderGroup(
                    profile_id=preset.id,
                    name=preset.label,
                    provider=preset.id,
                    base_url=preset.base_url,
                    protocol=preset.protocol,
                    auth_type="api_key",
                    source="env",
                    configured=True,
                    active=False,
                    api_key_hint=_mask_hint(env_key),
                    thinking_level="off",
                    models=tuple(reg_models),
                    live_synced=bool(live_items),
                    hidden_in_picker=group_hidden,
                )
            )

        return cls(
            tuple(groups),
            active_profile_id=active_id,
            active_provider=config.llm_provider,
            active_model=config.llm_model,
            active_thinking_level=active_thinking,
            hidden_picker_models=tuple(sorted(hidden_set)),
        )

    def groups(self) -> tuple[RegisteredProviderGroup, ...]:
        return self._groups

    def list_all(self) -> list[RegisteredModel]:
        return [m for g in self._groups for m in g.models]

    def list_available(self) -> list[RegisteredModel]:
        return [m for m in self.list_all() if m.configured]

    def find(
        self,
        *,
        profile_id: str = "",
        provider: str = "",
        model_id: str = "",
    ) -> RegisteredModel | None:
        pid = profile_id.strip()
        prov = provider.strip()
        mid = model_id.strip()
        for item in self.list_all():
            if pid and item.profile_id != pid:
                continue
            if prov and item.provider != prov:
                continue
            if mid and item.model_id != mid:
                continue
            return item
        return None

    def cycle_next(
        self,
        current_profile_id: str = "",
        current_model_id: str = "",
    ) -> RegisteredModel | None:
        """按注册表可用模型顺序切换到下一个模型（用于快捷轮换）。"""
        available = self.list_available()
        if not available:
            return None
        pid = current_profile_id or self.active_profile_id
        mid = current_model_id or self.active_model
        for idx, item in enumerate(available):
            if item.profile_id == pid and item.model_id == mid:
                return available[(idx + 1) % len(available)]
        return available[0]

    def to_dict(self) -> dict[str, Any]:
        return {
            "active_profile_id": self.active_profile_id,
            "active_provider": self.active_provider,
            "active_model": self.active_model,
            "active_thinking_level": self.active_thinking_level,
            "hidden_picker_models": list(self.hidden_picker_models),
            "groups": [g.to_dict() for g in self._groups],
        }
