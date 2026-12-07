"""Process-wide effective AI configuration.

The database row (edited from the Settings page) wins over `.env`, and `.env`
is the bootstrap so a fresh checkout still runs. The active config is kept in
a module global because every agent step and every embedder call needs it
without a database round trip; the settings service refreshes it on write and
the lifespan hook loads it once at startup.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import OrderedDict
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlparse

from app.ai.catalog import get_embedding_provider, get_llm_provider
from app.core.config import settings

DEFAULT_WEB_FETCH_URL = "https://api.deepseek.com/v1/tools/fetch"

# 审计 #28：按请求原因选择物理模型的合法原因集合。
ModelRouteReason = Literal["user", "tool_continuation", "retry", "compaction", "classify"]
MODEL_ROUTE_REASONS: frozenset[str] = frozenset(
    {"user", "tool_continuation", "retry", "compaction", "classify"}
)

# 路由状态常驻进程内存（不写 DB）：有界 LRU，按 conversation/run key 隔离。
_MAX_ROUTE_STATE_KEYS = 512
_route_state_lock = threading.Lock()
_route_failures: OrderedDict[str, int] = OrderedDict()
_route_fallbacks: dict[str, str] = {}


def normalize_web_fetch_url(raw_url: str | None) -> str:
    """规范化网页抓取 API 地址。

    - 留空时默认回退到 DeepSeek 官方 Fetch 接口 ``https://api.deepseek.com/v1/tools/fetch``；
    - 若用户填写了 ``https://api.deepseek.com`` 或 ``.../v1`` 基础路径，自动补齐为 ``.../v1/tools/fetch``；
    - 若用户已填写具体接口路径（如 ``.../v1/tools/fetch`` 或自定义抓取服务 URL），原样保留。
    """
    cleaned = (raw_url or "").strip().rstrip("/")
    if not cleaned:
        return DEFAULT_WEB_FETCH_URL
    parsed = urlparse(cleaned)
    path = (parsed.path or "").rstrip("/")
    if not path:
        return f"{cleaned}/v1/tools/fetch"
    if path == "/v1":
        return f"{cleaned}/tools/fetch"
    return cleaned


@dataclass(frozen=True)
class LLMProfile:
    """用户已配置的单套对话模型套餐/供应商档案。"""

    id: str
    name: str
    provider: str
    base_url: str
    model: str
    models: tuple[str, ...] = ()
    api_key: str = ""
    protocol: str = "openai"
    auth_type: str = "api_key"
    temperature: float = 0.1
    max_tokens: int = 8192
    thinking_level: str = "off"
    oauth_token: str = ""
    oauth_expires_at: float | None = None
    oauth_refresher: Any = None

    @property
    def configured(self) -> bool:
        auth = (self.auth_type or "").strip().lower()
        if auth == "none":
            return bool(self.base_url and self.model)
        if auth == "oauth":
            if self.oauth_refresher is not None:
                return bool(self.base_url and self.model)
            # OAuth 模式只认真正的 OAuth 令牌，静态 API Key 不再隐式回退。
            token = (self.oauth_token or "").strip()
            if not token:
                return False
            if self.oauth_expires_at is not None and time.time() >= self.oauth_expires_at:
                return False
            return bool(self.base_url and self.model)
        preset = get_llm_provider(self.provider)
        requires_key = preset.requires_key if preset else True
        return bool(self.base_url and self.model and (self.api_key.strip() or not requires_key))

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "name": self.name,
            "provider": self.provider,
            "base_url": self.base_url,
            "model": self.model,
            "models": list(self.models),
            "api_key": self.api_key,
            "protocol": self.protocol,
            "auth_type": self.auth_type,
            "temperature": self.temperature,
            "max_tokens": self.max_tokens,
            "thinking_level": self.thinking_level,
        }


def normalize_profile_models(
    raw_models: list[str] | tuple[str, ...] | None,
    primary_model: str,
    provider_id: str = "",
) -> tuple[str, ...]:
    """规范化套餐内的可用模型列表，确保主模型始终包含在首位或列表中。"""
    cleaned: list[str] = []
    seen: set[str] = set()
    primary = (primary_model or "").strip()
    if raw_models:
        for item in raw_models:
            if not isinstance(item, str):
                continue
            m = item.strip()[:160]
            if m and m not in seen:
                seen.add(m)
                cleaned.append(m)
    if not cleaned and provider_id:
        preset = get_llm_provider(provider_id)
        if preset and preset.models:
            for pm in preset.models:
                if pm.id not in seen:
                    seen.add(pm.id)
                    cleaned.append(pm.id)
    if primary and primary not in seen:
        cleaned.insert(0, primary)
    return tuple(cleaned[:50])


def parse_llm_profiles(raw: str) -> tuple[LLMProfile, ...]:
    """解析数据库保存的 llm_profiles JSON（兼容旧 list 格式与含可见性配置的新 dict 格式）。"""
    if not raw or not raw.strip():
        return ()
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return ()
    raw_list = payload.get("profiles") if isinstance(payload, dict) else payload
    if not isinstance(raw_list, list):
        return ()
    profiles: list[LLMProfile] = []
    seen_ids: set[str] = set()
    for item in raw_list:
        if not isinstance(item, dict):
            continue
        pid = str(item.get("id") or item.get("provider") or "").strip()[:64]
        provider = str(item.get("provider") or pid).strip()[:48]
        base_url = str(item.get("base_url") or "").strip().rstrip("/")
        model = str(item.get("model") or "").strip()[:160]
        if not pid or not provider or not base_url or not model or pid in seen_ids:
            continue
        seen_ids.add(pid)
        preset = get_llm_provider(provider)
        default_name = preset.label if preset else provider
        name = str(item.get("name") or default_name).strip()[:120] or default_name
        raw_models = item.get("models")
        models = normalize_profile_models(
            raw_models if isinstance(raw_models, list) else None,
            model,
            provider,
        )
        profiles.append(
            LLMProfile(
                id=pid,
                name=name,
                provider=provider,
                base_url=base_url,
                model=model,
                models=models,
                api_key=str(item.get("api_key") or ""),
                protocol=str(item.get("protocol") or "openai").strip() or "openai",
                auth_type=str(item.get("auth_type") or "api_key").strip() or "api_key",
                temperature=float(
                    item.get("temperature") if item.get("temperature") is not None else 0.1
                ),
                max_tokens=int(
                    item.get("max_tokens") if item.get("max_tokens") is not None else 8192
                ),
                thinking_level=str(item.get("thinking_level") or "off").strip().lower() or "off",
            )
        )
    return tuple(profiles)


def parse_hidden_picker_models(raw: str) -> tuple[str, ...]:
    """解析隐藏在聊天模型选择器里的 ``profile_id::model_id`` 或 ``profile_id::*`` 列表。"""
    if not raw or not raw.strip():
        return ()
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return ()
    if not isinstance(payload, dict):
        return ()
    raw_hidden = payload.get("hidden_picker_models")
    if not isinstance(raw_hidden, list):
        return ()
    seen: set[str] = set()
    cleaned: list[str] = []
    for item in raw_hidden:
        if not isinstance(item, str):
            continue
        key = item.strip()[:240]
        if key and "::" in key and key not in seen:
            seen.add(key)
            cleaned.append(key)
    return tuple(cleaned)


def parse_model_thinking_levels(raw: str) -> dict[str, str]:
    """解析每个模型独立的思考强度配置（键为 ``profile_id::model_id``）。"""
    if not raw or not raw.strip():
        return {}
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(payload, dict):
        return {}
    raw_map = payload.get("model_thinking_levels")
    if not isinstance(raw_map, dict):
        return {}
    valid_levels = {"off", "minimal", "low", "medium", "high", "xhigh", "max"}
    cleaned: dict[str, str] = {}
    for raw_key, raw_level in raw_map.items():
        if not isinstance(raw_key, str) or "::" not in raw_key:
            continue
        key = raw_key.strip()[:240]
        level = str(raw_level or "").strip().lower()
        if key and level in valid_levels:
            cleaned[key] = level
    return cleaned


_BUDGET_KEYS = ("minimal", "low", "medium", "high", "xhigh", "max")


def normalize_thinking_budgets(raw: dict[str, int] | None) -> dict[str, int]:
    """规范化自定义思考预算映射（限制单档 512~200000 tokens）。"""
    if not raw or not isinstance(raw, dict):
        return {}
    cleaned: dict[str, int] = {}
    for k, v in raw.items():
        key = str(k or "").strip().lower()
        if key not in _BUDGET_KEYS:
            continue
        if isinstance(v, bool):
            continue
        try:
            tokens = int(v)
        except (TypeError, ValueError):
            continue
        if tokens > 0:
            cleaned[key] = max(512, min(tokens, 200_000))
    return cleaned


def parse_thinking_budgets(raw: str) -> dict[str, int]:
    """从 `llm_profiles` JSON 包装对象中读取自定义思考预算配置。"""
    if not raw or not raw.strip():
        return {}
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(payload, dict):
        return {}
    return normalize_thinking_budgets(payload.get("thinking_budgets"))


def serialize_llm_profiles(
    profiles: tuple[LLMProfile, ...],
    hidden_picker_models: tuple[str, ...] = (),
    model_thinking_levels: dict[str, str] | None = None,
    thinking_budgets: dict[str, int] | None = None,
) -> str:
    """序列化多套餐档案、选择器可见性、单模型思考强度与自定义预算到数据库字段。"""
    valid_levels = {"off", "minimal", "low", "medium", "high", "xhigh", "max"}
    clean_thinking = {
        k.strip()[:240]: str(v).strip().lower()
        for k, v in (model_thinking_levels or {}).items()
        if isinstance(k, str) and "::" in k and str(v or "").strip().lower() in valid_levels
    }
    clean_budgets = normalize_thinking_budgets(thinking_budgets)
    if not profiles and not hidden_picker_models and not clean_thinking and not clean_budgets:
        return ""
    profile_dicts = [p.to_dict() for p in profiles]
    if hidden_picker_models or clean_thinking or clean_budgets:
        payload: dict[str, object] = {"profiles": profile_dicts}
        if hidden_picker_models:
            payload["hidden_picker_models"] = list(hidden_picker_models)
        if clean_thinking:
            payload["model_thinking_levels"] = clean_thinking
        if clean_budgets:
            payload["thinking_budgets"] = clean_budgets
        return json.dumps(payload, ensure_ascii=False)
    return json.dumps(profile_dicts, ensure_ascii=False)


@dataclass(frozen=True)
class AIConfig:
    llm_provider: str
    llm_base_url: str
    llm_model: str
    llm_api_key: str
    llm_temperature: float
    llm_max_tokens: int
    embedding_provider: str
    embedding_base_url: str
    embedding_model: str
    embedding_api_key: str
    embedding_dim: int
    role_models: dict[str, str] = field(default_factory=dict)
    # 审计 #28：按请求原因覆写物理模型；空表示沿用 role_models / 默认模型。
    model_route_rules: dict[str, str] = field(default_factory=dict)
    # 审计 #28：仅 retry 支持降级；主模型连续失败达到阈值后于下一次请求生效。
    model_route_fallback: dict[str, str] = field(default_factory=dict)
    # 审计 #28：降级触发阈值（连续失败次数，默认 1）。
    model_route_fallback_threshold: int = 1
    # 审计 #28：失败后曾降级时，后续 user 消息在显式开启升级时才恢复主模型。
    upgrade_on_success: bool = False
    # wire 协议：openai（/chat/completions）/ responses（/responses）/ anthropic（/messages）
    llm_protocol: str = "openai"
    # 模型目录元数据（CR·模型配置）：激活模型的上下文长度与输出上限；
    # None 表示目录未登记，消费点回退到全局默认。
    llm_context_tokens: int | None = None
    llm_max_output_tokens: int | None = None
    # 模型鉴权方式：api_key（静态密钥）/ oauth（Bearer 令牌）/ none（无鉴权）
    llm_auth_type: str = "api_key"
    # 网页/文档抓取（web_fetch）配置：默认使用 DeepSeek Fetch API
    web_fetch_url: str = DEFAULT_WEB_FETCH_URL
    web_fetch_api_key: str = ""
    # 当前激活的模型套餐 ID 与已保存的多套餐列表
    llm_profile_id: str = ""
    llm_profiles: tuple[LLMProfile, ...] = ()
    # 聊天模型选择器中隐藏的条目（"profile_id::model_id" 或 "profile_id::*"）
    hidden_picker_models: tuple[str, ...] = ()
    # 默认思考强度档位：off | minimal | low | medium | high | xhigh | max
    llm_thinking_level: str = "off"
    # 单模型思考强度映射：键为 "profile_id::model_id"，值为合法思考强度
    model_thinking_levels: dict[str, str] = field(default_factory=dict)
    # 自定义每档思考预算（仅对 budget_tokens 协议生效）
    thinking_budgets: dict[str, int] = field(default_factory=dict)
    # 出站网络治理（审计 #12）：流式空闲看门狗与自定义请求头。
    # 代理与 HTTP 超时是进程级设置，直接由 app.ai.http 读取 Settings。
    llm_stream_idle_timeout_s: float = 0.0
    llm_custom_headers: dict[str, str] = field(default_factory=dict)
    llm_provider_headers: dict[str, dict[str, str]] = field(default_factory=dict)
    # Prompt Cache 保留档位：short | long（审计 #18）。
    llm_cache_retention: str = "short"
    # OAuth 运行时扩展令牌字段（与 CredentialProvider 契约对齐）。
    # llm_oauth_provider + llm_oauth_base_url 共同记录持久化令牌的归属：
    # 只有目标 provider 与 base_url 都与登录时一致，才允许把令牌/刷新器
    # 继承给新配置，防止攻击者改写 base_url 后把真实令牌发往任意主机。
    llm_oauth_provider: str = ""
    llm_oauth_base_url: str = ""
    llm_oauth_token: str = ""
    llm_oauth_expires_at: float | None = None
    llm_oauth_refresher: Any = None
    # 当非空且归属合法（oauth_provider + oauth_base_url 非空）时，保存一份
    # 独立于当前激活套餐的持久化 OAuth 快照 (provider, base, access, expires, refresher)，
    # 供先登录后切换保存、多套餐切出再切回及非激活套餐会话路由按归属继承；
    # 历史空 base 行始终保持 None。
    persisted_oauth: tuple[str, str, str, float | None, Any] | None = None

    @property
    def effective_web_fetch_url(self) -> str:
        return normalize_web_fetch_url(self.web_fetch_url or settings.web_fetch_url)

    @property
    def effective_web_fetch_api_key(self) -> str:
        if self.web_fetch_api_key and self.web_fetch_api_key.strip():
            return self.web_fetch_api_key.strip()
        if settings.web_fetch_api_key and settings.web_fetch_api_key.strip():
            return settings.web_fetch_api_key.strip()
        for env_name in ("WEB_FETCH_API_KEY", "DEEPSEEK_API_KEY"):
            env_val = os.environ.get(env_name, "").strip()
            if env_val:
                return env_val
        # 当主对话模型配置为 DeepSeek 或与 web_fetch 同域名时，允许自动复用对话模型 Key
        fetch_host = (urlparse(self.effective_web_fetch_url).hostname or "").lower()
        llm_host = (urlparse(self.llm_base_url or "").hostname or "").lower()
        if (
            self.llm_provider == "deepseek"
            or "deepseek" in (self.llm_base_url or "").lower()
            or (fetch_host and fetch_host == llm_host)
        ) and self.llm_api_key.strip():
            return self.llm_api_key.strip()
        return ""

    @property
    def web_fetch_configured(self) -> bool:
        return bool(self.effective_web_fetch_url and self.effective_web_fetch_api_key)

    @property
    def llm_requires_key(self) -> bool:
        preset = get_llm_provider(self.llm_provider)
        return preset.requires_key if preset else True

    @property
    def llm_configured(self) -> bool:
        from app.ai.credentials import resolve_credential_provider

        return resolve_credential_provider(self).is_configured()

    @property
    def embedding_engine(self) -> str:
        """Which client implementation serves the configured embedding provider."""
        if self.embedding_provider in {"hash", "local"}:
            return self.embedding_provider
        return "openai"

    @property
    def embedding_requires_key(self) -> bool:
        preset = get_embedding_provider(self.embedding_provider)
        return preset.requires_key if preset else True

    @property
    def embedding_configured(self) -> bool:
        if self.embedding_engine in {"hash", "local"}:
            return True
        return bool(self.embedding_api_key.strip()) or not self.embedding_requires_key


def normalize_role_models(raw_map: dict[str, str] | None) -> dict[str, str]:
    """规范化角色模型路由映射：key 转小写、去首尾空白、过滤空值并限制键值长度。"""
    if not raw_map or not isinstance(raw_map, dict):
        return {}
    models: dict[str, str] = {}
    for raw_role, raw_model in raw_map.items():
        if not isinstance(raw_role, str) or not isinstance(raw_model, str):
            continue
        role = raw_role.strip().lower()[:64]
        model = raw_model.strip()[:160]
        if role and model:
            models[role] = model
            if len(models) >= 32:
                break
    return models


def parse_role_models(raw: str) -> dict[str, str]:
    """解析 ``LLM_ROLE_MODELS`` JSON；兼容包装了路由规则的复合格式。"""
    if not raw or not raw.strip():
        return {}
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(payload, dict):
        return {}
    # 审计 #28：复合格式用 ``role_models`` 承载角色映射，其余键为路由规则。
    if "role_models" in payload and isinstance(payload["role_models"], dict):
        return normalize_role_models(payload["role_models"])
    return normalize_role_models(payload)


def normalize_model_route_rules(raw_map: dict[str, str] | None) -> dict[str, str]:
    """规范化按原因的模型路由映射：仅接受合法原因与非空模型名。"""
    if not isinstance(raw_map, dict):
        return {}
    cleaned: dict[str, str] = {}
    for raw_reason, raw_model in raw_map.items():
        if not isinstance(raw_reason, str) or not isinstance(raw_model, str):
            continue
        reason = raw_reason.strip().lower()[:64]
        model = raw_model.strip()[:160]
        if reason in MODEL_ROUTE_REASONS and model:
            cleaned[reason] = model
    return cleaned


def normalize_model_route_fallback(raw_map: dict[str, str] | None) -> dict[str, str]:
    """规范化降级模型映射：当前仅 ``retry`` 原因有效。"""
    cleaned = normalize_model_route_rules(raw_map)
    return {"retry": cleaned["retry"]} if "retry" in cleaned else {}


def parse_model_route_rules(raw: str) -> dict[str, str]:
    """解析 llm_role_models JSON 中可选的 ``model_route_rules`` 包装字段。"""
    if not raw or not raw.strip():
        return {}
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(payload, dict):
        return {}
    return normalize_model_route_rules(payload.get("model_route_rules"))


def parse_model_route_fallback(raw: str) -> dict[str, str]:
    """解析 llm_role_models JSON 中可选的 ``model_route_fallback`` 包装字段。"""
    if not raw or not raw.strip():
        return {}
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(payload, dict):
        return {}
    return normalize_model_route_fallback(payload.get("model_route_fallback"))


def parse_model_route_threshold(raw: str) -> int:
    """解析 llm_role_models JSON 中的降级阈值；非法值回退默认 1。"""
    if not raw or not raw.strip():
        return 1
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return 1
    if not isinstance(payload, dict):
        return 1
    value = payload.get("model_route_fallback_threshold", 1)
    if isinstance(value, bool) or not isinstance(value, int):
        return 1
    return max(1, min(100, value))


def parse_upgrade_on_success(raw: str) -> bool:
    """解析 llm_role_models JSON 中的升级开关；缺省为 False。"""
    if not raw or not raw.strip():
        return False
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return False
    if not isinstance(payload, dict):
        return False
    return bool(payload.get("upgrade_on_success", False))


def serialize_route_config(
    role_models: dict[str, str],
    route_rules: dict[str, str],
    route_fallback: dict[str, str],
    *,
    fallback_threshold: int = 1,
    upgrade_on_success: bool = False,
) -> str:
    """把角色模型与路由配置序列化为同一 JSON 列，兼容旧的纯 role_models 格式。"""
    roles = normalize_role_models(role_models)
    rules = normalize_model_route_rules(route_rules)
    fallback = normalize_model_route_fallback(route_fallback)
    threshold = max(1, min(100, int(fallback_threshold or 1)))
    upgrade = bool(upgrade_on_success)
    if not rules and not fallback and threshold == 1 and not upgrade:
        return json.dumps(roles, ensure_ascii=False) if roles else ""
    payload: dict[str, Any] = {"role_models": roles}
    if rules:
        payload["model_route_rules"] = rules
    if fallback:
        payload["model_route_fallback"] = fallback
    if threshold != 1:
        payload["model_route_fallback_threshold"] = threshold
    if upgrade:
        payload["upgrade_on_success"] = True
    return json.dumps(payload, ensure_ascii=False)


def _route_state_touch(key: str) -> None:
    """把 key 移到 LRU 末端并在超限时淘汰最久未用项。"""
    _route_failures.move_to_end(key)
    while len(_route_failures) > _MAX_ROUTE_STATE_KEYS:
        oldest, _ = _route_failures.popitem(last=False)
        _route_fallbacks.pop(oldest, None)


def route_state_snapshot(key: str) -> tuple[int, str]:
    """读取会话/运行键的路由状态 ``(连续失败次数, 已激活降级模型)``。"""
    with _route_state_lock:
        if key not in _route_failures:
            return 0, ""
        _route_state_touch(key)
        return _route_failures[key], _route_fallbacks.get(key, "")


def record_route_failure(key: str, threshold: int = 1) -> None:
    """记录主模型失败；达到阈值后标记下一次请求走降级模型。"""
    with _route_state_lock:
        count = _route_failures.get(key, 0) + 1
        _route_failures[key] = count
        _route_state_touch(key)
        if count >= max(1, threshold):
            _route_fallbacks[key] = _route_fallbacks.get(key, "") or "__pending__"


def record_route_success(key: str) -> None:
    """成功后清除失败计数与降级标记（用户新消息会恢复主模型）。"""
    with _route_state_lock:
        _route_failures.pop(key, None)
        _route_fallbacks.pop(key, None)


def record_route_outcome(
    config: "AIConfig",
    *,
    reason: str | None,
    session_id: str,
    fallback_used: bool = False,
) -> bool:
    """按路由配置与请求原因决定是否恢复主模型；开启 ``upgrade_on_success`` 时降级重试成功也立即升级。"""
    normalized_reason = (reason or "user").strip().lower() if reason else "user"
    key = route_state_session_key(session_id)
    with _route_state_lock:
        had_state = key in _route_failures or key in _route_fallbacks
    if normalized_reason in {"user", "tool_continuation"}:
        record_route_success(key)
        return had_state
    if normalized_reason == "retry" and bool(getattr(config, "upgrade_on_success", False)):
        record_route_success(key)
        return bool(had_state or fallback_used)
    return False


def consume_route_fallback(key: str) -> str:
    """取出并消费一次降级标记；同一会话的后续请求可继续使用已激活降级。"""
    with _route_state_lock:
        fallback = _route_fallbacks.get(key, "")
        if fallback == "__pending__":
            return "__pending__"
        _route_state_touch(key)
        return fallback


def activate_route_fallback(key: str, model: str) -> None:
    """把挂起的降级标记落实为具体模型，供同一会话后续 retry 继续使用。"""
    with _route_state_lock:
        if _route_fallbacks.get(key) == "__pending__":
            _route_fallbacks[key] = model
        _route_state_touch(key)


def reset_route_state() -> None:
    """清空全部进程内路由状态（供测试与配置刷新使用）。"""
    with _route_state_lock:
        _route_failures.clear()
        _route_fallbacks.clear()


def route_state_session_key(session_id: str) -> str:
    """会话级路由状态键：失败计数与降级标记按会话隔离，可跨轮次持续。"""
    session = (session_id or "default").strip()[:120] or "default"
    return f"session:{session}"


def resolve_route(
    config: "AIConfig",
    *,
    role: str | None,
    reason: str | None,
    session_id: str = "",
    round_index: int = 0,
) -> tuple[str, dict[str, Any]]:
    """按请求原因解析实际物理模型，并返回可解释的路由元数据。

    优先级：显式 route_rules > 已激活降级 > 旧 role_models / 默认模型。
    降级仅在 ``retry`` 原因、连续失败达到阈值后的下一次请求生效。
    每次调用独立解析并持有自己的模型；进程内不保存跨请求的 pin 状态，
    因此不同网关/会话/请求不会互相串模型。
    """
    normalized_reason = (reason or "user").strip().lower() if reason else "user"
    if normalized_reason not in MODEL_ROUTE_REASONS:
        normalized_reason = "user"
    key = route_state_session_key(session_id)
    rules = getattr(config, "model_route_rules", {}) or {}
    fallback_rules = getattr(config, "model_route_fallback", {}) or {}
    threshold = max(1, int(getattr(config, "model_route_fallback_threshold", 1) or 1))

    base_model = config.llm_model
    if role:
        base_model = (getattr(config, "role_models", {}) or {}).get(role) or base_model

    explicit = rules.get(normalized_reason) if normalized_reason in rules else ""
    fallback_used = False
    selected = explicit or base_model

    if not explicit and normalized_reason == "retry" and fallback_rules.get("retry"):
        failures, active = route_state_snapshot(key)
        if active == "__pending__" and failures >= threshold:
            selected = fallback_rules["retry"]
            activate_route_fallback(key, selected)
            fallback_used = True
        elif active and active != "__pending__":
            selected = active
            fallback_used = True

    # 显式 route_rules 也记录为已选中模型，但不视为降级。
    metadata: dict[str, Any] = {
        "route_reason": normalized_reason,
        "routed_model": selected,
        "fallback_used": fallback_used,
    }
    return selected, metadata


def pin_route(metadata: dict[str, Any], *, session_id: str, round_index: int) -> str:
    """把已解析模型写入本次调用的元数据并返回（纯函数，不跨调用共享）。

    ``session_id`` / ``round_index`` 仅为兼容旧调用签名保留；模型固定由
    调用方在单次请求内持有 ``resolve_route`` 的返回值实现，进程内不缓存，
    因此不存在跨网关/跨请求串模型，也不会阻断 retry 降级。
    """
    selected = str(metadata.get("routed_model") or "")
    metadata["routed_model"] = selected
    return selected


def unpin_route(*, session_id: str, round_index: int) -> None:
    """兼容旧调用的空操作：模型固定不再使用进程内状态，无需释放。"""
    return None


# 出站请求头名称的保守白名单：RFC 7230 token 字符；含冒号/空白的键直接丢弃，
# 避免请求头注入。值与键中的换行一律拒绝。
_HEADER_NAME_RE = re.compile(r"^[!#$%&'*+\-.^_`|~0-9A-Za-z]+$")
# 由 httpx 自行管理的逐跳/框架头，用户覆盖只会制造无效请求。
_FORBIDDEN_CUSTOM_HEADERS = frozenset(
    {"host", "content-length", "transfer-encoding", "connection", "upgrade"}
)
_MAX_CUSTOM_HEADERS = 64


def normalize_custom_headers(raw: object) -> dict[str, str]:
    """规范化自定义请求头：仅保留合法的字符串键值对（兼容任意 Mapping）。

    请求头名大小写不敏感：同名头按小写去重，保留最后一次出现的键名与值；
    值中的一切控制字符（含 CR/LF 与 ``\\x00``）一律拒绝，避免把非法字节
    透传给 httpx 或上游。
    """
    if not isinstance(raw, Mapping):
        return {}
    headers: dict[str, str] = {}
    index: dict[str, str] = {}
    for raw_key, raw_value in raw.items():
        if not isinstance(raw_key, str) or not isinstance(raw_value, str):
            continue
        name = raw_key.strip()
        value = raw_value.strip()
        if not name or not value or not _HEADER_NAME_RE.fullmatch(name):
            continue
        if name.lower() in _FORBIDDEN_CUSTOM_HEADERS:
            continue
        if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
            continue
        lowered = name.lower()
        previous = index.get(lowered)
        if previous is not None:
            headers.pop(previous, None)
        index[lowered] = name
        headers[name] = value
        if len(headers) >= _MAX_CUSTOM_HEADERS:
            break
    return headers


def parse_custom_headers(raw: str | None) -> dict[str, str]:
    """解析全局自定义请求头 JSON；非法输入按空表处理。"""
    if not raw or not str(raw).strip():
        return {}
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    return normalize_custom_headers(payload)


def parse_provider_headers(raw: str | None) -> dict[str, dict[str, str]]:
    """解析 provider/profile 级自定义请求头 JSON（键为 provider 或 profile id）。"""
    if not raw or not str(raw).strip():
        return {}
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(payload, dict):
        return {}
    parsed: dict[str, dict[str, str]] = {}
    for raw_key, raw_headers in payload.items():
        if not isinstance(raw_key, str):
            continue
        key = raw_key.strip()[:120]
        if not key:
            continue
        cleaned = normalize_custom_headers(raw_headers)
        if cleaned:
            parsed[key] = cleaned
        if len(parsed) >= 64:
            break
    return parsed


def normalize_cache_retention(raw: str | None) -> str:
    """归一化 Prompt Cache 保留档位：仅 ``long`` 开启 1h，其余一律 ``short``。"""
    value = str(raw or "").strip().lower()
    return "long" if value == "long" else "short"


def _infer_provider(base_url: str) -> str:
    url = (base_url or "").lower()
    if "anthropic" in url:
        return "anthropic"
    if "openrouter.ai" in url:
        return "openrouter"
    if "deepseek" in url:
        return "deepseek"
    if "moonshot.cn" in url:
        return "moonshotai-cn"
    if "moonshot" in url:
        return "moonshotai"
    if "bigmodel.cn" in url:
        return "zai-coding-cn"
    if "api.z.ai" in url:
        return "zai"
    if "openai.com" in url:
        return "openai"
    return "custom"


def env_config() -> AIConfig:
    llm_base = settings.llm_base_url.rstrip("/")
    embedding_base = (
        settings.openai_base_url.rstrip("/") if settings.embedding_provider != "hash" else ""
    )
    return AIConfig(
        llm_provider=_infer_provider(llm_base),
        llm_base_url=llm_base,
        llm_model=settings.llm_model,
        llm_api_key=settings.llm_api_key,
        llm_temperature=settings.llm_temperature,
        llm_max_tokens=settings.llm_max_tokens,
        embedding_provider=settings.embedding_provider,
        embedding_base_url=embedding_base,
        embedding_model=settings.embedding_model,
        embedding_api_key=settings.openai_api_key,
        embedding_dim=settings.embedding_dim,
        role_models=parse_role_models(settings.llm_role_models),
        model_route_rules=parse_model_route_rules(settings.llm_role_models),
        model_route_fallback=parse_model_route_fallback(settings.llm_role_models),
        model_route_fallback_threshold=parse_model_route_threshold(settings.llm_role_models),
        upgrade_on_success=parse_upgrade_on_success(settings.llm_role_models),
        web_fetch_url=normalize_web_fetch_url(settings.web_fetch_url),
        web_fetch_api_key=settings.web_fetch_api_key,
        llm_stream_idle_timeout_s=max(0.0, float(settings.llm_stream_idle_timeout_s or 0.0)),
        llm_custom_headers=parse_custom_headers(settings.llm_custom_headers),
        llm_provider_headers=parse_provider_headers(settings.llm_provider_headers),
        llm_cache_retention=normalize_cache_retention(settings.llm_cache_retention),
    )


_current: AIConfig | None = None


def current() -> AIConfig:
    global _current
    if _current is None:
        _current = env_config()
    return _current


def set_config(config: AIConfig) -> None:
    global _current
    _current = config


def reset() -> None:
    global _current
    _current = None
