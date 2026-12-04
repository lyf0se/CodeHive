from __future__ import annotations

from sqlalchemy import Float, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import TimestampMixin

SINGLETON_ID = 1


class AISettings(Base, TimestampMixin):
    """Single-row override for the `.env` AI defaults.

    Keys are stored as plain text in the local PostgreSQL instance: this is a
    local-first app, the database never leaves the machine, and the API only
    ever returns a masked hint. A hosted deployment would need encryption at
    rest and per-user scoping instead.
    """

    __tablename__ = "ai_settings"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, default=SINGLETON_ID)

    llm_provider: Mapped[str] = mapped_column(String(48), nullable=False, default="qwen")
    llm_base_url: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    llm_model: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    # OpenAI Chat Completions / OpenAI Responses / Anthropic Messages
    llm_protocol: Mapped[str] = mapped_column(String(24), nullable=False, default="openai")
    # 模型鉴权方式：api_key / oauth / none
    llm_auth_type: Mapped[str] = mapped_column(String(24), nullable=False, default="api_key")
    llm_api_key: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # OAuth 登录令牌（PKCE / Device Code 流程写入）：与 api_key 同样按本地
    # 明文规范保存在本机 PostgreSQL；API 只返回掩码提示。
    llm_oauth_access_token: Mapped[str] = mapped_column(Text, nullable=False, default="")
    llm_oauth_refresh_token: Mapped[str] = mapped_column(Text, nullable=False, default="")
    llm_oauth_expires_at: Mapped[float | None] = mapped_column(Float, nullable=True, default=None)
    llm_oauth_scope: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    # 登录令牌所属的 OAuth Provider（刷新时据此选择 token 端点）。
    llm_oauth_provider: Mapped[str] = mapped_column(String(48), nullable=False, default="")
    # 登录令牌所属的 base_url：provider + base_url 共同构成凭据归属。
    # 继承持久化令牌时必须同时匹配二者，防止先改 base 再切 oauth 的两步外泄。
    llm_oauth_base_url: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    llm_temperature: Mapped[float] = mapped_column(nullable=False, default=0.1)
    llm_max_tokens: Mapped[int] = mapped_column(Integer, nullable=False, default=2048)
    # 按角色覆写的模型路由 JSON 映射（例如 subagent / compaction / planner）
    llm_role_models: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 已配置的多个对话模型套餐/供应商列表 JSON（每个套餐独立保存 base_url / api_key / models 等）
    llm_profiles: Mapped[str] = mapped_column(Text, nullable=False, default="")

    embedding_provider: Mapped[str] = mapped_column(String(48), nullable=False, default="hash")
    embedding_base_url: Mapped[str] = mapped_column(String(400), nullable=False, default="")
    embedding_model: Mapped[str] = mapped_column(String(160), nullable=False, default="hash-1024")
    embedding_api_key: Mapped[str] = mapped_column(Text, nullable=False, default="")
    embedding_dim: Mapped[int] = mapped_column(Integer, nullable=False, default=1024)

    # 网页/文档抓取（web_fetch）默认使用 DeepSeek 官方 Fetch API，支持自定义 API 路径与密钥
    web_fetch_url: Mapped[str] = mapped_column(
        String(400), nullable=False, default="https://api.deepseek.com/v1/tools/fetch"
    )
    web_fetch_api_key: Mapped[str] = mapped_column(Text, nullable=False, default="")
