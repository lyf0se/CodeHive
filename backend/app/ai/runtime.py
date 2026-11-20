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
from dataclasses import dataclass, field
from urllib.parse import urlparse

from app.ai.catalog import get_embedding_provider, get_llm_provider, get_rerank_provider
from app.core.config import settings

DEFAULT_WEB_FETCH_URL = "https://api.deepseek.com/v1/tools/fetch"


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
    rerank_provider: str = ""
    rerank_base_url: str = ""
    rerank_model: str = ""
    rerank_api_key: str = ""
    rerank_enabled: bool = False
    role_models: dict[str, str] = field(default_factory=dict)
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
        if (self.llm_auth_type or "").strip().lower() == "none":
            return True
        return bool(self.llm_api_key.strip()) or not self.llm_requires_key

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

    @property
    def rerank_requires_key(self) -> bool:
        preset = get_rerank_provider(self.rerank_provider)
        return preset.requires_key if preset else True

    @property
    def rerank_configured(self) -> bool:
        if not self.rerank_provider or not self.rerank_base_url or not self.rerank_model:
            return False
        # 重排序 Key 允许复用对话模型的 Key。
        return bool(self.rerank_api_key.strip() or self.llm_api_key.strip()) or not self.rerank_requires_key

    @property
    def rerank_api_style(self) -> str:
        preset = get_rerank_provider(self.rerank_provider)
        return preset.api_style if preset else "openai"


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
    """Parse the ``LLM_ROLE_MODELS`` JSON map; malformed input is ignored."""
    if not raw or not raw.strip():
        return {}
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    if not isinstance(payload, dict):
        return {}
    return normalize_role_models(payload)


def _infer_provider(base_url: str) -> str:
    url = (base_url or "").lower()
    if "qianwenaiapi" in url:
        return "qwen"
    if "dashscope" in url:
        return "qwen-dashscope"
    if "xf-yun.com" in url or "xfyun" in url:
        return "xfyun"
    if "deepseek" in url:
        return "deepseek"
    if "moonshot" in url:
        return "moonshot"
    if "bigmodel" in url:
        return "zhipu"
    if "openai.com" in url:
        return "openai"
    if "siliconflow" in url:
        return "siliconflow"
    if "127.0.0.1" in url or "localhost" in url:
        return "ollama"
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
        # 重排序默认关闭，只在 Settings 里显式开启后才参与检索。
        rerank_provider="",
        rerank_base_url="",
        rerank_model="",
        rerank_api_key="",
        rerank_enabled=False,
        role_models=parse_role_models(settings.llm_role_models),
        web_fetch_url=normalize_web_fetch_url(settings.web_fetch_url),
        web_fetch_api_key=settings.web_fetch_api_key,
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
