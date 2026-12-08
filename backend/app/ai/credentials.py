"""模型鉴权凭证抽象层。

统一静态 API Key、OAuth 自动刷新令牌与本地无鉴权（Ollama/vLLM）三种场景，
使网关与协议适配层不再假定鉴权永远是固定的单行字符串。
"""

from __future__ import annotations

import asyncio
import inspect
import re
import time
from abc import ABC, abstractmethod
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.ai.native_protocols import resolve_native_protocol_alias
from app.core.errors import AppError

_BARE_AWS_ACCESS_KEY_RE = re.compile(r"^(?:AKIA|ASIA)[0-9A-Z]{16}$")

if TYPE_CHECKING:
    from app.ai.runtime import AIConfig

TokenRefresher = Callable[[], Awaitable[tuple[str, float | None]] | tuple[str, float | None]]

# 访问令牌到期前提前刷新的默认窗口（秒）。
OAUTH_REFRESH_SKEW_S = 60.0


def normalize_oauth_provider_id(value: str) -> str:
    """归一化 OAuth provider：去空白并转小写，用于归属比对。"""
    return str(value or "").strip().lower()


def normalize_oauth_base_url(value: str) -> str:
    """归一化 OAuth 归属 base_url：去空白与末尾斜杠。"""
    return str(value or "").strip().rstrip("/")


def oauth_ownership_matches(
    *,
    provider: str,
    base_url: str,
    oauth_provider: str,
    oauth_base_url: str,
) -> bool:
    """判断持久化 OAuth 令牌是否归属当前 provider + base_url。

    两者都必须非空且（归一化后）完全一致，才允许把令牌注入运行时配置、
    凭证提供器或展示掩码；历史迁移行的空 ``llm_oauth_base_url`` 因此
    永远无法被继承。
    """
    stored_provider = normalize_oauth_provider_id(oauth_provider)
    stored_base = normalize_oauth_base_url(oauth_base_url)
    return (
        bool(stored_provider)
        and bool(stored_base)
        and (
            stored_provider == normalize_oauth_provider_id(provider)
            and stored_base == normalize_oauth_base_url(base_url)
        )
    )


def refresh_skew_for_ttl(
    expires_at: float | None,
    *,
    now: float | None = None,
    max_skew_s: float = OAUTH_REFRESH_SKEW_S,
) -> float:
    """按令牌剩余 TTL 计算提前刷新窗：``min(max_skew_s, ttl / 2)``。

    短 TTL 令牌（例如 30 秒）若仍使用 60 秒提前窗会在拿到令牌后立刻再次
    触发刷新；以剩余寿命的一半为上限可避免这种刷新风暴。长 TTL 令牌的
    剩余寿命通常远大于默认窗口，行为保持不变。
    """
    if expires_at is None:
        return float(max_skew_s)
    current = time.time() if now is None else now
    ttl = max(0.0, float(expires_at) - current)
    return min(float(max_skew_s), ttl / 2.0)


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

        proto = resolve_native_protocol_alias(protocol)
        if proto == "anthropic":
            return {"x-api-key": self._api_key}
        if proto == "gemini":
            return {"x-goog-api-key": self._api_key}
        if proto == "azure":
            return {"api-key": self._api_key}
        if proto == "bedrock":
            if (":" in self._api_key and not self._api_key.startswith("ABSK")) or (
                _BARE_AWS_ACCESS_KEY_RE.fullmatch(self._api_key)
            ):
                # AK:SK[:SESSION_TOKEN] 或裸 AWS_ACCESS_KEY_ID 绝不当 Bearer 明文发出，统一交由 Bedrock 签名链路处理。
                return {}
        return {"Authorization": f"{self._prefix}{self._api_key}"}


class OAuthTokenProvider(CredentialProvider):
    """支持并发安全自动刷新的 OAuth Bearer 令牌提供器。"""

    def __init__(
        self,
        access_token: str = "",
        *,
        expires_at: float | None = None,
        refresher: TokenRefresher | None = None,
        refresh_skew_s: float | None = None,
    ) -> None:
        self._access_token = (access_token or "").strip()
        self._expires_at = expires_at
        self._refresher = refresher
        # 显式传入的提前窗保持原义（调用方明确知道令牌生命周期）；
        # 未指定时按实际剩余 TTL 动态收缩，避免短 TTL 令牌刷新风暴。
        self._explicit_skew_s = None if refresh_skew_s is None else float(refresh_skew_s)
        self._refresh_skew_s = (
            self._explicit_skew_s
            if self._explicit_skew_s is not None
            else refresh_skew_for_ttl(expires_at)
        )
        self._lock = asyncio.Lock()

    def _update_skew(self) -> None:
        if self._explicit_skew_s is None:
            self._refresh_skew_s = refresh_skew_for_ttl(self._expires_at)

    def _needs_refresh(self) -> bool:
        if not self._access_token:
            return True
        if self._expires_at is None:
            return False
        # 只在初始化与刷新成功后重算 _refresh_skew_s；每次检查都按当前
        # 剩余寿命的一半重算会陷入“过期前永远不需要刷新”的数学陷阱。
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
                    self._update_skew()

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
        # 只有令牌的持久化归属（provider + base_url）与当前目标完全一致时
        # 才允许使用，防止“先改 base 再切 oauth”把 Bearer 发往攻击者主机。
        owned = oauth_ownership_matches(
            provider=str(getattr(config, "llm_provider", "") or ""),
            base_url=str(getattr(config, "llm_base_url", "") or ""),
            oauth_provider=str(getattr(config, "llm_oauth_provider", "") or ""),
            oauth_base_url=str(getattr(config, "llm_oauth_base_url", "") or ""),
        )
        if not owned:
            return OAuthTokenProvider("")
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
