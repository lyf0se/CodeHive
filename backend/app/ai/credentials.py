"""模型鉴权凭证抽象层。

统一静态 API Key、OAuth 自动刷新令牌与本地无鉴权（Ollama/vLLM）三种场景，
使网关与协议适配层不再假定鉴权永远是固定的单行字符串。
"""

from __future__ import annotations

import asyncio
import inspect
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.core.errors import AppError

if TYPE_CHECKING:
    from app.ai.runtime import AIConfig

TokenRefresher = Callable[[], Awaitable[tuple[str, float | None]] | tuple[str, float | None]]

# 访问令牌到期前提前刷新的默认窗口（秒）。
OAUTH_REFRESH_SKEW_S = 60.0


@dataclass(frozen=True, slots=True)
class OAuthToken:
    """一次 OAuth 登录/刷新得到的令牌集合（仅持久化所需字段）。"""

    access_token: str
    refresh_token: str = ""
    expires_at: float | None = None
    scope: str = ""
    token_type: str = "Bearer"


class CredentialProvider(ABC):
    """模型请求鉴权凭证提供器抽象基类。"""

    @abstractmethod
    async def get_headers(self, protocol: str) -> dict[str, str]:
        """按目标 wire 协议返回需要注入的鉴权请求头。"""

    @abstractmethod
    def is_configured(self) -> bool:
        """当前凭证是否处于可用状态（或可通过刷新获取）。"""


class StaticApiKeyProvider(CredentialProvider):
    """基于静态 API Key 的鉴权提供器。"""

    def __init__(
        self,
        api_key: str,
        *,
        header_name: str | None = None,
        prefix: str = "Bearer ",
    ) -> None:
        self._api_key = (api_key or "").strip()
        cleaned_header = (header_name or "").strip()
        self._header_name: str | None = cleaned_header or None
        self._prefix = prefix

    def is_configured(self) -> bool:
        return bool(self._api_key)

    async def get_headers(self, protocol: str) -> dict[str, str]:
        if not self._api_key:
            return {}
        if self._header_name is not None:
            # 自定义非 Authorization 头时，仅当调用方显式指定非默认 prefix 才附加前缀，
            # 避免诸如 Azure `api-key` 等头意外拼接默认 `"Bearer "`。
            if self._header_name.lower() == "authorization" or self._prefix != "Bearer ":
                return {self._header_name: f"{self._prefix}{self._api_key}"}
            return {self._header_name: self._api_key}

        if (protocol or "").strip().lower() == "anthropic":
            return {"x-api-key": self._api_key}
        return {"Authorization": f"{self._prefix}{self._api_key}"}


class OAuthTokenProvider(CredentialProvider):
    """支持并发安全自动刷新的 OAuth Bearer 令牌提供器。"""

    def __init__(
        self,
        access_token: str = "",
        *,
        expires_at: float | None = None,
        refresher: TokenRefresher | None = None,
        refresh_skew_s: float = OAUTH_REFRESH_SKEW_S,
    ) -> None:
        self._access_token = (access_token or "").strip()
        self._expires_at = expires_at
        self._refresher = refresher
        self._refresh_skew_s = float(refresh_skew_s)
        self._lock = asyncio.Lock()

    def _needs_refresh(self) -> bool:
        if not self._access_token:
            return True
        if self._expires_at is None:
            return False
        return time.time() >= (self._expires_at - self._refresh_skew_s)

    def is_configured(self) -> bool:
        if self._refresher is not None:
            return True
        if not self._access_token:
            return False
        if self._expires_at is not None and time.time() >= self._expires_at:
            return False
        return True

    async def get_headers(self, protocol: str) -> dict[str, str]:  # noqa: ARG002
        if self._refresher is not None and self._needs_refresh():
            async with self._lock:
                # 持锁后二次检查，防止并发请求重复触发刷新回调。
                if self._needs_refresh():
                    result = self._refresher()
                    if inspect.isawaitable(result):
                        result = await result
                    new_token, new_expires_at = result
                    self._access_token = (new_token or "").strip()
                    self._expires_at = new_expires_at

        if not self._access_token:
            raise AppError(
                401,
                "oauth_token_missing",
                "OAuth 访问令牌缺失，请先在设置 → AI 模型 中完成 OAuth 登录",
            )
        if self._expires_at is not None and time.time() >= self._expires_at:
            raise AppError(
                401,
                "oauth_token_expired",
                "OAuth 访问令牌已过期且无法自动刷新，请重新登录",
            )
        return {"Authorization": f"Bearer {self._access_token}"}


class NoAuthProvider(CredentialProvider):
    """无鉴权提供器，适用于本地 Ollama / vLLM 等端点。"""

    async def get_headers(self, protocol: str) -> dict[str, str]:  # noqa: ARG002
        return {}

    def is_configured(self) -> bool:
        return True


def resolve_credential_provider(config: AIConfig) -> CredentialProvider:
    """根据运行时 AIConfig（含可选扩展属性）推导对应的凭证提供器。"""
    explicit = getattr(config, "credential_provider", None)
    if isinstance(explicit, CredentialProvider):
        return explicit

    auth_type = str(getattr(config, "llm_auth_type", "") or "").strip().lower()
    oauth_refresher = getattr(config, "llm_oauth_refresher", None)
    oauth_token = str(
        getattr(config, "llm_oauth_token", "")
        or getattr(config, "llm_oauth_access_token", "")
        or ""
    ).strip()
    oauth_expires_at = getattr(config, "llm_oauth_expires_at", None)

    if auth_type == "oauth":
        # OAuth 模式只认真实登录/持久化得到的令牌，绝不把静态 API Key 当作
        # Bearer 令牌隐式发送；缺失时由 OAuthTokenProvider 明确报错。
        return OAuthTokenProvider(
            oauth_token,
            expires_at=oauth_expires_at,
            refresher=oauth_refresher,
        )

    if auth_type == "none":
        return NoAuthProvider()

    api_key = (config.llm_api_key or "").strip()
    if not config.llm_requires_key and not api_key:
        return NoAuthProvider()

    header_name = getattr(config, "llm_auth_header", None)
    prefix = getattr(config, "llm_auth_prefix", "Bearer ")
    return StaticApiKeyProvider(api_key, header_name=header_name, prefix=prefix)
