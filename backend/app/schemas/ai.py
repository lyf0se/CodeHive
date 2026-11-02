from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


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


class LLMConfigView(BaseModel):
    provider: str
    base_url: str
    model: str
    api_key_set: bool
    api_key_hint: str | None = None
    temperature: float
    max_tokens: int
    configured: bool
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


class AIConfigView(BaseModel):
    llm: LLMConfigView
    embedding: EmbeddingConfigView
    rerank: RerankConfigView
    catalog: dict[str, list[AIProviderView]]


class LLMConfigIn(BaseModel):
    provider: str
    base_url: str | None = None
    model: str | None = None
    api_key: str | None = Field(
        default=None,
        description="Omit to keep the stored key, send an empty string to clear it.",
    )
    temperature: float | None = None
    max_tokens: int | None = None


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


class AIConfigUpdate(BaseModel):
    llm: LLMConfigIn | None = None
    embedding: EmbeddingConfigIn | None = None
    rerank: RerankConfigIn | None = None


class AITestRequest(AIConfigUpdate):
    target: Literal["llm", "embedding", "rerank"]


class AITestResult(BaseModel):
    ok: bool
    target: str
    latency_ms: int
    model: str
    detail: str = ""
    dim: int | None = None
