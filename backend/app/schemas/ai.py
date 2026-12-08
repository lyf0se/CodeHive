from __future__ import annotations

import re
import uuid
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    field_serializer,
    field_validator,
    model_validator,
)

from app.ai.capabilities import ThinkingLevel
from app.ai.runtime import MODEL_ROUTE_REASONS

_VALID_ROUTE_RULE_REASONS: frozenset[str] = frozenset(MODEL_ROUTE_REASONS) - {"classify"}
_SENSITIVE_META_KEY_RE = re.compile(
    r"(?:^|[-_])(?:api[-_]?key|apikey|secret|token|password|passwd|authorization|"
    r"auth[-_]?header|bearer|credential|credentials|private[-_]?key)(?:$|[-_])",
    re.IGNORECASE,
)


def _bare_route_model_id(raw: str) -> str:
    text = str(raw or "").strip()
    if "::" in text:
        return text.split("::", 1)[1].strip()
    return text


def _mask_meta_value(value: Any, *, _depth: int = 0) -> Any:
    """递归掩码目录 meta 中的敏感键值，防止历史脏数据从 API 读端回显。"""
    if _depth > 16:
        return value
    if isinstance(value, dict):
        masked: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            lower_key = key_str.strip().lower()
            if lower_key == "secret_ref":
                if v:
                    ref = str(v)
                    masked[k] = ref if ref.startswith("env:") else "[REDACTED]"
                else:
                    masked[k] = v
            elif _SENSITIVE_META_KEY_RE.search(lower_key):
                masked[k] = "[REDACTED]"
            else:
                masked[k] = _mask_meta_value(v, _depth=_depth + 1)
        return masked
    if isinstance(value, list):
        return [_mask_meta_value(item, _depth=_depth + 1) for item in value]
    if isinstance(value, tuple):
        return [_mask_meta_value(item, _depth=_depth + 1) for item in value]
    return value


class AIProviderModel(BaseModel):
    id: str
    label: str


class AIProviderView(BaseModel):
    id: str
    label: str
    description: str
    base_url: str
    docs_url: str = ""
    requires_key: bool = True
    models: list[AIProviderModel]
    default_model: str
    supports_dimensions: bool = False
    custom: bool = False
    protocol: str = "openai"
    category: str = "domestic"
    # 未填密钥时依次尝试的环境变量名（界面提示用）。
    env_keys: list[str] = []


class LLMProfileView(BaseModel):
    """已保存的单个对话模型套餐/供应商视图。"""

    id: str
    name: str
    provider: str
    base_url: str
    model: str
    models: list[str] = Field(default_factory=list)
    api_key_set: bool = False
    api_key_hint: str | None = None
    protocol: str = "openai"
    auth_type: str = "api_key"
    temperature: float = 0.1
    max_tokens: int = 8192
    thinking_level: str = "off"
    configured: bool = False
    active: bool = False
    context_window: int = 128000
    is_reasoning: bool = False
    supported_thinking_levels: list[str] = Field(default_factory=lambda: ["off"])
    input_modalities: list[str] = Field(default_factory=lambda: ["text"])
    supports_vision: bool = False
    # 定价是结构化对象：单价为数字，但还含 tiers(数组)、
    # service_tier_multipliers(对象)、cache_write_1h_per_token(null)。
    # 声明成 dict[str, float] 会让含这些键的模型整条校验失败（/api/ai/registry 500）。
    pricing: dict[str, Any] | None = None


class LLMConfigView(BaseModel):
    profile_id: str = ""
    profile_name: str = ""
    provider: str
    base_url: str
    model: str
    models: list[str] = Field(default_factory=list)
    api_key_set: bool
    api_key_hint: str | None = None
    temperature: float
    max_tokens: int
    configured: bool
    protocol: str = "openai"
    auth_type: str = "api_key"
    thinking_level: str = "off"
    thinking_budgets: dict[str, int] = Field(default_factory=dict)
    context_window: int = 128000
    is_reasoning: bool = False
    supported_thinking_levels: list[str] = Field(default_factory=lambda: ["off"])
    input_modalities: list[str] = Field(default_factory=lambda: ["text"])
    supports_vision: bool = False
    # 定价是结构化对象：单价为数字，但还含 tiers(数组)、
    # service_tier_multipliers(对象)、cache_write_1h_per_token(null)。
    # 声明成 dict[str, float] 会让含这些键的模型整条校验失败（/api/ai/registry 500）。
    pricing: dict[str, Any] | None = None
    role_models: dict[str, str] = Field(default_factory=dict)
    # 审计 #28：按请求原因的模型路由与降级配置（可解释性只读字段）。
    model_route_rules: dict[str, str] = Field(default_factory=dict)
    model_route_fallback: dict[str, str] = Field(default_factory=dict)
    model_route_fallback_threshold: int = 1
    upgrade_on_success: bool = False


class EmbeddingConfigView(BaseModel):
    provider: str
    base_url: str
    model: str
    api_key_set: bool
    api_key_hint: str | None = None
    dim: int
    configured: bool


class WebFetchConfigView(BaseModel):
    """网页/文档抓取（web_fetch）配置视图。"""

    url: str = "https://api.deepseek.com/v1/tools/fetch"
    api_key_set: bool = False
    api_key_hint: str | None = None
    configured: bool = False


class AIConfigView(BaseModel):
    llm: LLMConfigView
    llm_profiles: list[LLMProfileView] = Field(default_factory=list)
    hidden_picker_models: list[str] = Field(default_factory=list)
    embedding: EmbeddingConfigView
    web_fetch: WebFetchConfigView = Field(default_factory=WebFetchConfigView)
    catalog: dict[str, list[AIProviderView]]


class LLMConfigIn(BaseModel):
    profile_id: str | None = Field(
        default=None,
        max_length=64,
        description="套餐唯一 ID（留空时默认使用 provider 作为套餐 ID）。",
    )
    profile_name: str | None = Field(
        default=None,
        max_length=120,
        description="套餐自定义显示名称（如 '星火免费10亿套餐'、'DeepSeek 主力'）。",
    )
    provider: str = Field(min_length=1, max_length=48)
    base_url: str | None = None
    model: str | None = None
    models: list[str] | None = Field(
        default=None,
        description="该套餐下启用并允许在右侧输入框一键切换的模型 ID 列表。",
    )
    api_key: str | None = Field(
        default=None,
        description="Omit to keep the stored key, send an empty string to clear it.",
    )
    temperature: float | None = Field(
        default=None,
        ge=0.0,
        le=2.0,
        description="采样温度（0.0 ~ 2.0）。",
    )
    max_tokens: int | None = Field(
        default=None,
        ge=64,
        le=32768,
        description="单次响应最大输出 Token 数（64 ~ 32768）。",
    )
    protocol: (
        Literal["openai", "responses", "anthropic", "gemini", "vertex", "bedrock", "azure"] | None
    ) = Field(
        default=None,
        description="Wire protocol: openai | responses | anthropic | gemini | vertex | bedrock | azure.",
    )
    auth_type: Literal["api_key", "oauth", "none"] | None = Field(
        default=None,
        description="模型鉴权方式：api_key | oauth | none。",
    )
    role_models: dict[str, str] | None = Field(
        default=None,
        description="按角色覆写的模型路由映射（传空字典可清空数据库覆盖）。",
    )
    model_route_rules: dict[str, str] | None = Field(
        default=None,
        description="按请求原因覆写的模型路由映射（user/tool_continuation/retry/compaction）。",
    )
    model_route_fallback: dict[str, str] | None = Field(
        default=None,
        description="按请求原因配置的降级模型映射（当前仅 retry 生效）。",
    )
    model_route_fallback_threshold: int | None = Field(
        default=None,
        ge=1,
        le=100,
        description="降级触发所需的连续失败次数（默认 1）。",
    )
    upgrade_on_success: bool | None = Field(
        default=None,
        description="失败降级后是否允许后续 user 消息恢复主模型（预留开关）。",
    )
    thinking_level: ThinkingLevel | None = Field(
        default=None,
        description="该套餐/模型默认思考强度档位（off | minimal | low | medium | high | xhigh | max）。",
    )
    thinking_budgets: dict[str, int] | None = Field(
        default=None,
        description="按思考档位自定义的预算 Token 上限（minimal/low/medium/high/xhigh/max）。",
    )

    @field_validator("model_route_rules")
    @classmethod
    def _validate_route_rules_keys(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        if value is None:
            return None
        for raw_key in value:
            key = str(raw_key or "").strip().lower()
            if key not in _VALID_ROUTE_RULE_REASONS:
                raise ValueError(f"不支持的路由原因键：{raw_key}")
        return value

    @field_validator("model_route_fallback")
    @classmethod
    def _validate_route_fallback_keys(cls, value: dict[str, str] | None) -> dict[str, str] | None:
        if value is None:
            return None
        for raw_key in value:
            key = str(raw_key or "").strip().lower()
            if key != "retry":
                raise ValueError(f"不支持的降级原因键：{raw_key}（仅支持 retry）")
        return value

    @model_validator(mode="after")
    def _validate_no_route_self_loop(self) -> "LLMConfigIn":
        if not self.model_route_fallback:
            return self
        fallback_retry = next(
            (
                str(v or "").strip()
                for k, v in self.model_route_fallback.items()
                if str(k or "").strip().lower() == "retry"
            ),
            "",
        )
        if not fallback_retry:
            return self
        fallback_cmp = fallback_retry.lower()
        bare_fallback = _bare_route_model_id(fallback_retry).lower()
        primary_model = str(self.model or "").strip()
        primary_cmp = primary_model.lower()
        bare_primary = _bare_route_model_id(primary_model).lower()
        retry_rule = (
            next(
                (
                    str(v or "").strip()
                    for k, v in self.model_route_rules.items()
                    if str(k or "").strip().lower() == "retry"
                ),
                "",
            )
            if self.model_route_rules
            else ""
        )
        retry_rule_cmp = retry_rule.lower()
        bare_retry_rule = _bare_route_model_id(retry_rule).lower()
        if primary_cmp and (
            fallback_cmp == primary_cmp or (bare_fallback and bare_fallback == bare_primary)
        ):
            raise ValueError("retry 降级模型不得与主模型相同（存在路由自环）")
        if retry_rule_cmp and (
            fallback_cmp == retry_rule_cmp or (bare_fallback and bare_fallback == bare_retry_rule)
        ):
            raise ValueError("retry 降级模型不得与 retry 主路由模型相同（存在路由自环）")
        return self


class EmbeddingConfigIn(BaseModel):
    provider: str = Field(min_length=1, max_length=48)
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None


class WebFetchConfigIn(BaseModel):
    """网页/文档抓取（web_fetch）配置输入。"""

    url: str | None = Field(
        default=None,
        max_length=400,
        description="网页抓取 API 地址，留空恢复默认 https://api.deepseek.com/v1/tools/fetch。",
    )
    api_key: str | None = Field(
        default=None,
        description="省略保持原密钥，传空字符串清空独立密钥。",
    )


class AIConfigUpdate(BaseModel):
    llm: LLMConfigIn | None = None
    delete_profile_id: str | None = Field(
        default=None,
        max_length=64,
        description="要删除的已保存模型套餐 ID。",
    )
    embedding: EmbeddingConfigIn | None = None
    web_fetch: WebFetchConfigIn | None = None


class AITestRequest(AIConfigUpdate):
    target: Literal["llm", "embedding", "web_fetch"]


class ModelEntryIn(BaseModel):
    model_id: str = Field(min_length=1, max_length=160)
    display_name: str = Field(default="", max_length=160)
    # #31 多类型运行时：新增 classifier / image，保留既有类型语义不变。
    modality: Literal["chat", "vision", "embedding", "classifier", "image"] = "chat"
    context_tokens: int | None = Field(default=None, ge=256, le=10_000_000)
    max_output_tokens: int | None = Field(default=None, ge=64, le=1_000_000)
    enabled: bool = True
    source: Literal["preset", "fetched", "manual"] = "manual"
    # 模型类型/线协议画像（model_type / protocol / base_url 等），无需新迁移；None 表示局部更新不覆盖既有值。
    meta: dict[str, Any] | None = None


class ModelEntryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    # ORM 行给的是 uuid.UUID；pydantic 序列化成字符串（前端按 string 用）。
    id: uuid.UUID
    provider_id: str
    model_id: str
    display_name: str
    modality: str
    context_tokens: int | None
    max_output_tokens: int | None
    enabled: bool
    source: str
    meta: dict[str, Any] = Field(default_factory=dict)

    @field_serializer("meta")
    def _mask_meta_secrets(self, value: dict[str, Any]) -> dict[str, Any]:
        """目录 API 回显绝不携带密钥：递归掩码复合敏感键与非法 secret_ref。"""
        masked = _mask_meta_value(value)
        return masked if isinstance(masked, dict) else {}


class ModelUpsertRequest(BaseModel):
    provider_id: str = Field(min_length=1, max_length=48)
    items: list[ModelEntryIn] = Field(min_length=1, max_length=200)


class ModelFetchRequest(BaseModel):
    provider_id: str = Field(min_length=1, max_length=48)
    base_url: str | None = Field(default=None, max_length=400)
    api_key: str | None = Field(default=None, max_length=400)
    profile_id: str | None = Field(default=None, max_length=64)
    protocol: str | None = Field(default=None, max_length=32)
    auth_type: str | None = Field(default=None, max_length=24)


class RegistryRefreshRequest(BaseModel):
    """刷新单个或全部已配置供应商远端模型列表的请求体。"""

    provider_id: str | None = Field(default=None, max_length=48)
    profile_id: str | None = Field(default=None, max_length=64)
    force: bool = True


class ModelFetchItem(BaseModel):
    model_id: str
    display_name: str = ""
    known: bool = False
    suggested_modality: str = "chat"
    suggested_context_tokens: int | None = None
    suggested_max_output_tokens: int | None = None
    is_reasoning: bool | None = None
    reasoning_levels: list[str] | None = None
    input_modalities: list[str] | None = None
    # 定价是结构化对象：单价为数字，但还含 tiers(数组)、
    # service_tier_multipliers(对象)、cache_write_1h_per_token(null)。
    # 声明成 dict[str, float] 会让含这些键的模型整条校验失败（/api/ai/registry 500）。
    pricing: dict[str, Any] | None = None
    # Prompt Cache 生命周期（秒）：上游/预设未提供时为 None。
    prompt_cache_ttl_short_s: int | None = None
    prompt_cache_ttl_long_s: int | None = None


class ModelFetchOut(BaseModel):
    provider_id: str
    base_url: str
    models: list[ModelFetchItem] = Field(default_factory=list)
    error: str = ""


class AITestResult(BaseModel):
    ok: bool
    target: str
    latency_ms: int
    model: str
    detail: str = ""
    dim: int | None = None


class ModelSwitchRequest(BaseModel):
    """快速切换当前激活的多 Provider / 模型 / 思考强度请求。"""

    profile_id: str = Field(default="", max_length=64)
    provider: str = Field(min_length=1, max_length=48)
    model: str = Field(min_length=1, max_length=160)
    thinking_level: ThinkingLevel | None = None
    activate: bool = True


class PickerVisibilityRequest(BaseModel):
    """控制模型或整组供应商是否在聊天模型选择器中显示的请求体。"""

    profile_id: str = Field(min_length=1, max_length=64)
    model_id: str | None = Field(default=None, max_length=160)
    visible: bool = True


class OAuthProviderView(BaseModel):
    """支持 OAuth 登录的供应商及其流程类型。"""

    id: str
    label: str
    flow: Literal["pkce", "device_code"]
    scopes: list[str] = Field(default_factory=list)
    redirect_uri: str = ""
    configured: bool = True


class OAuthDeviceStartRequest(BaseModel):
    provider: str = Field(min_length=1, max_length=48)


class OAuthDeviceStartOut(BaseModel):
    provider: str
    device_code: str
    user_code: str
    verification_uri: str
    verification_uri_complete: str | None = None
    expires_in: int = 900
    interval: int = 5


class OAuthDevicePollRequest(BaseModel):
    provider: str = Field(min_length=1, max_length=48)
    device_code: str = Field(min_length=1, max_length=4000)


class OAuthPkceStartRequest(BaseModel):
    provider: str = Field(min_length=1, max_length=48)
    redirect_uri: str | None = Field(default=None, max_length=400)


class OAuthPkceStartOut(BaseModel):
    provider: str
    authorize_url: str
    state: str
    code_verifier: str
    redirect_uri: str
    expires_in: int = 600


class OAuthPkceExchangeRequest(BaseModel):
    provider: str = Field(min_length=1, max_length=48)
    code: str = Field(min_length=1, max_length=4000)
    # state 必填（缺失时服务端返回 400）：用于一次性校验并取出服务端保存的
    # code_verifier / redirect_uri，客户端传入的 verifier 仅作一致性校验。
    state: str = Field(default="", max_length=200)
    code_verifier: str = Field(default="", max_length=200)
    redirect_uri: str | None = Field(default=None, max_length=400)


class OAuthExchangeOut(BaseModel):
    """统一登录结果：device 轮询可能返回 pending/slow_down 等中间状态。"""

    status: Literal["pending", "slow_down", "authorized", "expired", "denied"]
    provider: str
    expires_at: float | None = None
    scope: str = ""
    detail: str = ""
    interval: int | None = None


class OAuthStatusOut(BaseModel):
    auth_type: str = "api_key"
    provider: str = ""
    has_token: bool = False
    token_hint: str | None = None
    expires_at: float | None = None
    scope: str = ""
    configured: bool = False
    refresher_available: bool = False


class AIUnresolvedSetting(BaseModel):
    """一条未解析的配置间接引用诊断（只含表达式，不含解析后的密钥）。"""

    field: str
    expression: str
    reason: str


class AISettingsDiagnostics(BaseModel):
    """配置间接引用诊断：便于前端提示 secret manager 配置缺失。"""

    unresolved: list[AIUnresolvedSetting] = Field(default_factory=list)
    commands_enabled: bool = False


class RegisteredModelView(BaseModel):
    profile_id: str
    profile_name: str
    provider: str
    model_id: str
    label: str
    base_url: str
    protocol: str
    auth_type: str
    source: str
    configured: bool
    active: bool
    api_key_hint: str | None = None
    thinking_level: str = "off"
    context_window: int = 128000
    max_output_tokens: int = 8192
    is_reasoning: bool = False
    supports_prompt_cache: bool = False
    supported_thinking_levels: list[str] = Field(default_factory=lambda: ["off"])
    input_modalities: list[str] = Field(default_factory=lambda: ["text"])
    supports_vision: bool = False
    # 定价是结构化对象：单价为数字，但还含 tiers(数组)、
    # service_tier_multipliers(对象)、cache_write_1h_per_token(null)。
    # 声明成 dict[str, float] 会让含这些键的模型整条校验失败（/api/ai/registry 500）。
    pricing: dict[str, Any] | None = None
    visible_in_picker: bool = True


class RegisteredProviderGroupView(BaseModel):
    profile_id: str
    name: str
    provider: str
    base_url: str
    protocol: str
    auth_type: str
    source: str
    configured: bool
    active: bool
    api_key_hint: str | None = None
    thinking_level: str = "off"
    live_synced: bool = False
    hidden_in_picker: bool = False
    models: list[RegisteredModelView] = Field(default_factory=list)


class AIRegistryView(BaseModel):
    active_profile_id: str = ""
    active_provider: str = ""
    active_model: str = ""
    active_thinking_level: str = "off"
    hidden_picker_models: list[str] = Field(default_factory=list)
    groups: list[RegisteredProviderGroupView] = Field(default_factory=list)
