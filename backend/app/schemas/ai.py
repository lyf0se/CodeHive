from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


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
    configured: bool = False
    active: bool = False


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
    role_models: dict[str, str] = Field(default_factory=dict)


class EmbeddingConfigView(BaseModel):
    provider: str
    base_url: str
    model: str
    api_key_set: bool
    api_key_hint: str | None = None
    dim: int
    configured: bool


class RerankConfigView(BaseModel):
    provider: str
    base_url: str
    model: str
    api_key_set: bool
    api_key_hint: str | None = None
    enabled: bool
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
    embedding: EmbeddingConfigView
    rerank: RerankConfigView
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
    provider: str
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
    temperature: float | None = None
    max_tokens: int | None = None
    protocol: str | None = Field(
        default=None,
        description="Wire protocol: openai | responses | anthropic.",
    )
    auth_type: Literal["api_key", "oauth", "none"] | None = Field(
        default=None,
        description="模型鉴权方式：api_key | oauth | none。",
    )
    role_models: dict[str, str] | None = Field(
        default=None,
        description="按角色覆写的模型路由映射（传空字典可清空数据库覆盖）。",
    )


class EmbeddingConfigIn(BaseModel):
    provider: str
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None


class RerankConfigIn(BaseModel):
    provider: str
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = None
    enabled: bool | None = None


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
    rerank: RerankConfigIn | None = None
    web_fetch: WebFetchConfigIn | None = None


class AITestRequest(AIConfigUpdate):
    target: Literal["llm", "embedding", "rerank", "web_fetch"]


class ModelEntryIn(BaseModel):
    model_id: str = Field(min_length=1, max_length=160)
    display_name: str = Field(default="", max_length=160)
    modality: Literal["chat", "vision", "embedding", "rerank"] = "chat"
    context_tokens: int | None = Field(default=None, ge=256, le=10_000_000)
    max_output_tokens: int | None = Field(default=None, ge=64, le=1_000_000)
    enabled: bool = True
    source: Literal["preset", "fetched", "manual"] = "manual"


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


class ModelUpsertRequest(BaseModel):
    provider_id: str = Field(min_length=1, max_length=48)
    items: list[ModelEntryIn] = Field(min_length=1, max_length=200)


class ModelFetchRequest(BaseModel):
    provider_id: str = Field(min_length=1, max_length=48)
    base_url: str | None = Field(default=None, max_length=400)
    api_key: str | None = Field(default=None, max_length=400)


class ModelFetchItem(BaseModel):
    model_id: str
    known: bool = False
    suggested_modality: str = "chat"
    suggested_context_tokens: int | None = None
    suggested_max_output_tokens: int | None = None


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
