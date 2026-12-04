"""OAuth 登录流程：PKCE 授权码、Device Code 与持久化令牌刷新。

Provider 规格只声明端点、客户端 ID 与流程类型；两种流程共享同一套
令牌解析与持久化逻辑。HTTP 调用集中收口到 ``_post_form``，测试可整体
monkeypatch 该函数模拟上游响应，而无需真实访问网络。

安全边界：本模块不把 access/refresh token 写日志，也不在 API 响应里回传
已持久化的 access token（只返回掩码提示）。
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import secrets
import threading
import time
from dataclasses import dataclass, replace
from typing import Any, Literal
from urllib.parse import urlencode

from app.ai.credentials import OAUTH_REFRESH_SKEW_S, OAuthToken, TokenRefresher
from app.ai.http import get_http_client
from app.core.errors import AppError

OAuthFlow = Literal["pkce", "device_code"]

# PKCE state 在进程内的有效期：覆盖用户在浏览器完成授权所需时间。
PKCE_STATE_TTL_S = 600.0


@dataclass(frozen=True, slots=True)
class OAuthProviderSpec:
    """单个 OAuth Provider 的静态协议参数。"""

    id: str
    label: str
    flow: OAuthFlow
    client_id: str = ""
    authorize_url: str = ""
    token_url: str = ""
    device_authorize_url: str = ""
    scopes: tuple[str, ...] = ()
    redirect_uri: str = ""
    extra_authorize_params: tuple[tuple[str, str], ...] = ()
    token_extra_params: tuple[tuple[str, str], ...] = ()


@dataclass(slots=True)
class DevicePollResult:
    """Device Code 轮询结果；仅 ``authorized`` 时携带令牌。"""

    status: Literal["pending", "slow_down", "authorized", "expired", "denied"]
    token: OAuthToken | None = None
    interval: int | None = None
    detail: str = ""


@dataclass(frozen=True, slots=True)
class PendingPkceAuthorization:
    """一次待完成的 PKCE 授权（以 state 为一次性句柄）。"""

    provider: str
    code_verifier: str
    redirect_uri: str
    created_at: float


# state -> 待完成授权。进程内存储服务 CSRF 防护与 code_verifier 托管；
# 多 worker 部署下 start 与 exchange 需要落在同一进程（本地单进程默认满足）。
_PENDING_PKCE: dict[str, PendingPkceAuthorization] = {}
_PENDING_PKCE_LOCK = threading.Lock()


def _purge_expired_pkce(now: float) -> None:
    """清理超过 TTL 的待完成授权；调用方必须已持有 ``_PENDING_PKCE_LOCK``。"""
    expired = [
        state
        for state, pending in _PENDING_PKCE.items()
        if now - pending.created_at > PKCE_STATE_TTL_S
    ]
    for state in expired:
        _PENDING_PKCE.pop(state, None)


def _remember_pkce_state(
    state: str, *, provider: str, code_verifier: str, redirect_uri: str
) -> None:
    now = time.time()
    with _PENDING_PKCE_LOCK:
        _purge_expired_pkce(now)
        _PENDING_PKCE[state] = PendingPkceAuthorization(
            provider=provider,
            code_verifier=code_verifier,
            redirect_uri=redirect_uri,
            created_at=now,
        )


def _consume_pkce_state(state: str, provider: str) -> PendingPkceAuthorization:
    """一次性取出并校验 state；缺失/不匹配/过期/重放均返回 400。"""
    key = str(state or "").strip()
    if not key:
        raise AppError(400, "oauth_state_missing", "PKCE 回调缺少 state 参数")
    now = time.time()
    with _PENDING_PKCE_LOCK:
        _purge_expired_pkce(now)
        pending = _PENDING_PKCE.pop(key, None)
    if pending is None:
        raise AppError(400, "oauth_state_invalid", "state 无效、已使用或已过期")
    if pending.provider != provider:
        raise AppError(400, "oauth_state_mismatch", "state 与当前供应商不匹配")
    return pending


# 内置 Provider 使用各官方 CLI 公开的客户端 ID（可被环境变量覆盖），
# 便于本地直接走真实登录；企业/自建网关可自行覆盖端点与客户端 ID。
_DEFAULT_PROVIDERS: tuple[OAuthProviderSpec, ...] = (
    OAuthProviderSpec(
        id="openai",
        label="OpenAI（ChatGPT 账号）",
        flow="pkce",
        client_id="app_EMoamEEZ73f0CkXaXp7hrann",
        authorize_url="https://auth.openai.com/oauth/authorize",
        token_url="https://auth.openai.com/oauth/token",
        scopes=("openid", "profile", "email", "offline_access"),
        redirect_uri="http://localhost:1455/auth/callback",
    ),
    OAuthProviderSpec(
        id="anthropic",
        label="Anthropic（Claude 账号）",
        flow="pkce",
        client_id="9d1c250a-e61b-44d9-88ed-5944d1962f5e",
        authorize_url="https://claude.ai/oauth/authorize",
        token_url="https://console.anthropic.com/v1/oauth/token",
        scopes=("org:create_api_key", "user:profile", "user:inference"),
        redirect_uri="https://console.anthropic.com/oauth/code/callback",
        extra_authorize_params=(("code", "true"),),
    ),
    OAuthProviderSpec(
        id="github-copilot",
        label="GitHub Copilot",
        flow="device_code",
        client_id="Iv1.b507a08c87ecfe98",
        device_authorize_url="https://github.com/login/device/code",
        token_url="https://github.com/login/oauth/access_token",
        scopes=("read:user",),
    ),
)


def _env_name(provider_id: str, suffix: str) -> str:
    return f"CODEHIVE_OAUTH_{provider_id.upper().replace('-', '_')}_{suffix}"


def get_oauth_provider(provider_id: str) -> OAuthProviderSpec:
    """按 ID 解析 Provider 规格并应用环境变量覆盖；不支持时返回明确错误。"""
    key = str(provider_id or "").strip().lower()
    base = next((item for item in _DEFAULT_PROVIDERS if item.id == key), None)
    if base is None:
        raise AppError(
            400,
            "oauth_provider_unsupported",
            f"供应商 {provider_id!r} 不支持 OAuth 登录",
        )
    spec = replace(
        base,
        client_id=os.environ.get(_env_name(key, "CLIENT_ID"), "").strip() or base.client_id,
        redirect_uri=os.environ.get(_env_name(key, "REDIRECT_URI"), "").strip()
        or base.redirect_uri,
    )
    if not spec.client_id:
        raise AppError(
            400,
            "oauth_provider_unconfigured",
            f"供应商 {key} 未配置 OAuth client_id",
        )
    return spec


def list_oauth_providers() -> list[OAuthProviderSpec]:
    """列出所有支持 OAuth 的 Provider（环境变量覆盖后的最终值）。"""
    return [get_oauth_provider(item.id) for item in _DEFAULT_PROVIDERS]


# ---------------------------------------------------------------- PKCE 工具


def generate_pkce_pair() -> tuple[str, str]:
    """生成 (code_verifier, code_challenge)；challenge 为 S256 的 base64url。"""
    verifier = secrets.token_urlsafe(64)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).decode("ascii").rstrip("=")
    return verifier, challenge


def build_pkce_authorize_url(
    spec: OAuthProviderSpec,
    *,
    redirect_uri: str,
    state: str,
    code_challenge: str,
) -> str:
    """拼装授权页 URL（含 PKCE 参数与 Provider 额外参数）。"""
    params: dict[str, str] = {
        "response_type": "code",
        "client_id": spec.client_id,
        "redirect_uri": redirect_uri,
        "state": state,
        "code_challenge": code_challenge,
        "code_challenge_method": "S256",
    }
    if spec.scopes:
        params["scope"] = " ".join(spec.scopes)
    params.update(dict(spec.extra_authorize_params))
    return f"{spec.authorize_url}?{urlencode(params)}"


def start_pkce_authorization(provider_id: str, redirect_uri: str = "") -> dict[str, Any]:
    """发起 PKCE 授权：返回授权 URL、state 与本地保存的 code_verifier。"""
    spec = get_oauth_provider(provider_id)
    if spec.flow != "pkce":
        raise AppError(
            400,
            "oauth_flow_unsupported",
            f"供应商 {spec.id} 不支持 PKCE 授权码流程",
        )
    redirect = (redirect_uri or spec.redirect_uri).strip()
    if not redirect:
        raise AppError(400, "oauth_redirect_missing", "PKCE 流程需要 redirect_uri")
    verifier, challenge = generate_pkce_pair()
    state = secrets.token_urlsafe(24)
    # 服务端保存 state→(provider, verifier, redirect_uri)，exchange 时一次性校验，
    # 防止攻击者用伪造 state 的回调做登录 CSRF 或替换授权码。
    _remember_pkce_state(
        state,
        provider=spec.id,
        code_verifier=verifier,
        redirect_uri=redirect,
    )
    return {
        "provider": spec.id,
        "authorize_url": build_pkce_authorize_url(
            spec,
            redirect_uri=redirect,
            state=state,
            code_challenge=challenge,
        ),
        "state": state,
        "code_verifier": verifier,
        "redirect_uri": redirect,
        "expires_in": 600,
    }


# --------------------------------------------------------------- HTTP 调用


async def _post_form(url: str, data: dict[str, str]) -> dict[str, Any]:
    """向 OAuth 端点提交表单并解析 JSON；测试通过 monkeypatch 本函数模拟上游。

    复用 #12 收口的进程级共享客户端：继承其 trust_env/代理与连接池配置，
    同时用较短的请求级超时避免登录流程被长连接拖住。
    """
    headers = {
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
    }
    response = await get_http_client().post(url, data=data, headers=headers, timeout=30.0)
    try:
        payload = response.json()
    except ValueError as exc:
        raise AppError(
            502,
            "oauth_bad_response",
            f"OAuth 端点返回了非 JSON 响应（HTTP {response.status_code}）",
        ) from exc
    if not isinstance(payload, dict):
        raise AppError(502, "oauth_bad_response", "OAuth 端点返回了非对象 JSON")
    if response.status_code >= 400 and not payload.get("error"):
        raise AppError(
            502,
            "oauth_http_error",
            f"OAuth 端点返回 HTTP {response.status_code}",
        )
    return payload


def _parse_token_payload(payload: dict[str, Any], *, fallback_refresh: str = "") -> OAuthToken:
    """把标准 token 响应解析为 OAuthToken；缺少 access_token 视为上游异常。"""
    access_token = str(payload.get("access_token") or "").strip()
    if not access_token:
        raise AppError(502, "oauth_bad_token_response", "OAuth 端点未返回 access_token")
    expires_at: float | None = None
    raw_expires = payload.get("expires_in")
    if raw_expires is not None and str(raw_expires).strip():
        try:
            expires_at = time.time() + max(0.0, float(raw_expires))
        except (TypeError, ValueError):
            expires_at = None
    raw_scope = payload.get("scope")
    scope = " ".join(str(raw_scope).split()) if raw_scope else ""
    return OAuthToken(
        access_token=access_token,
        refresh_token=str(payload.get("refresh_token") or "").strip() or fallback_refresh,
        expires_at=expires_at,
        scope=scope,
        token_type=str(payload.get("token_type") or "Bearer"),
    )


def _oauth_error(payload: dict[str, Any]) -> tuple[str, str]:
    code = str(payload.get("error") or "").strip()
    detail = str(payload.get("error_description") or payload.get("error_uri") or "").strip()
    return code, detail[:300]


# ------------------------------------------------------------- Device Code


async def start_device_authorization(provider_id: str) -> dict[str, Any]:
    """发起 Device Code 流程，返回设备码与用户需要在浏览器输入的短码。"""
    spec = get_oauth_provider(provider_id)
    if spec.flow != "device_code":
        raise AppError(
            400,
            "oauth_flow_unsupported",
            f"供应商 {spec.id} 不支持 Device Code 流程",
        )
    data = {"client_id": spec.client_id}
    if spec.scopes:
        data["scope"] = " ".join(spec.scopes)
    payload = await _post_form(spec.device_authorize_url, data)
    code, detail = _oauth_error(payload)
    if code:
        raise AppError(502, f"oauth_{code}", detail or "Device Code 申请失败")
    device_code = str(payload.get("device_code") or "").strip()
    user_code = str(payload.get("user_code") or "").strip()
    verification_uri = str(
        payload.get("verification_uri") or payload.get("verification_url") or ""
    ).strip()
    if not device_code or not user_code or not verification_uri:
        raise AppError(502, "oauth_bad_device_response", "Device Code 响应缺少必要字段")
    try:
        expires_in = max(1, int(payload.get("expires_in") or 900))
    except (TypeError, ValueError):
        expires_in = 900
    try:
        interval = max(1, int(payload.get("interval") or 5))
    except (TypeError, ValueError):
        interval = 5
    return {
        "provider": spec.id,
        "device_code": device_code,
        "user_code": user_code,
        "verification_uri": verification_uri,
        "verification_uri_complete": str(payload.get("verification_uri_complete") or "") or None,
        "expires_in": expires_in,
        "interval": interval,
    }


async def poll_device_authorization(provider_id: str, device_code: str) -> DevicePollResult:
    """轮询 Device Code 授权状态；仅在拿到令牌时返回 authorized。"""
    spec = get_oauth_provider(provider_id)
    if spec.flow != "device_code":
        raise AppError(
            400,
            "oauth_flow_unsupported",
            f"供应商 {spec.id} 不支持 Device Code 流程",
        )
    code = str(device_code or "").strip()
    if not code:
        raise AppError(400, "oauth_device_code_missing", "device_code 不能为空")
    data = {
        "client_id": spec.client_id,
        "device_code": code,
        "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
    }
    data.update(dict(spec.token_extra_params))
    payload = await _post_form(spec.token_url, data)
    error, detail = _oauth_error(payload)
    if error == "authorization_pending":
        return DevicePollResult("pending")
    if error == "slow_down":
        raw_interval = payload.get("interval")
        try:
            interval = max(1, int(raw_interval)) if raw_interval is not None else None
        except (TypeError, ValueError):
            interval = None
        return DevicePollResult("slow_down", interval=interval, detail=detail)
    if error == "expired_token":
        return DevicePollResult("expired", detail=detail or "设备码已过期")
    if error in {"access_denied", "authorization_denied"}:
        return DevicePollResult("denied", detail=detail or "用户拒绝了授权")
    if error:
        raise AppError(502, f"oauth_{error}", detail or "OAuth 授权失败")
    return DevicePollResult("authorized", token=_parse_token_payload(payload))


# ------------------------------------------------------------------- 刷新


async def refresh_oauth_token(provider_id: str, refresh_token: str) -> OAuthToken:
    """用 refresh_token 换取新的访问令牌；保留旧 refresh_token（若上游不轮换）。"""
    spec = get_oauth_provider(provider_id)
    token = str(refresh_token or "").strip()
    if not token:
        raise AppError(
            401, "oauth_refresh_token_missing", "缺少 refresh_token，无法刷新 OAuth 令牌"
        )
    data = {
        "grant_type": "refresh_token",
        "refresh_token": token,
        "client_id": spec.client_id,
    }
    data.update(dict(spec.token_extra_params))
    payload = await _post_form(spec.token_url, data)
    error, detail = _oauth_error(payload)
    if error:
        raise AppError(502, f"oauth_{error}", detail or "OAuth 令牌刷新失败")
    return _parse_token_payload(payload, fallback_refresh=token)


async def exchange_pkce_code(
    provider_id: str,
    *,
    code: str,
    state: str,
    code_verifier: str = "",
    redirect_uri: str = "",
) -> OAuthToken:
    """用授权码 + 一次性 state 换取令牌（state 防止登录 CSRF/回调伪造）。"""
    spec = get_oauth_provider(provider_id)
    if spec.flow != "pkce":
        raise AppError(
            400,
            "oauth_flow_unsupported",
            f"供应商 {spec.id} 不支持 PKCE 授权码流程",
        )
    # 先消费 state：即使后续兑换失败也不允许同一 state 被重放。
    pending = _consume_pkce_state(state, spec.id)
    auth_code = str(code or "").strip()
    if not auth_code:
        raise AppError(400, "oauth_code_missing", "授权码 code 不能为空")
    submitted_verifier = str(code_verifier or "").strip()
    if submitted_verifier and submitted_verifier != pending.code_verifier:
        raise AppError(
            400,
            "oauth_code_verifier_mismatch",
            "code_verifier 与发起授权时不一致",
        )
    # code_verifier 与 redirect_uri 以服务端保存的为准，客户端无法替换。
    data = {
        "grant_type": "authorization_code",
        "code": auth_code,
        "code_verifier": pending.code_verifier,
        "client_id": spec.client_id,
        "redirect_uri": (pending.redirect_uri or redirect_uri or spec.redirect_uri).strip(),
    }
    data.update(dict(spec.token_extra_params))
    payload = await _post_form(spec.token_url, data)
    error, detail = _oauth_error(payload)
    if error:
        raise AppError(502, f"oauth_{error}", detail or "OAuth 授权码兑换失败")
    return _parse_token_payload(payload)


# ------------------------------------------------------- 持久化令牌的刷新


# 同一 (事件循环, 持久化行/Provider) 只允许一个刷新在飞，避免并发请求
# 各自构造的 OAuthTokenProvider 同时刷新消耗一次性 refresh_token。
# 注：键数量等于「事件循环 × Provider」组合数，单进程生产环境规模很小，
# 暂不主动回收（复审建议留待后续按 loop 关闭钩子清理）。
_REFRESH_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}
_REFRESH_LOCKS_GUARD = threading.Lock()


def _refresh_lock(key: str) -> asyncio.Lock:
    loop_key = (id(asyncio.get_running_loop()), key)
    with _REFRESH_LOCKS_GUARD:
        lock = _REFRESH_LOCKS.get(loop_key)
        if lock is None:
            lock = asyncio.Lock()
            _REFRESH_LOCKS[loop_key] = lock
        return lock


async def refresh_persisted_token() -> tuple[str, float | None]:
    """从数据库读取持久化令牌并按需刷新（全局单飞 + 持锁后二次检查）。

    返回 ``(access_token, expires_at)``，供 OAuthTokenProvider 更新内存快照。
    """
    from app.core.db import SessionLocal
    from app.models.ai_settings import SINGLETON_ID, AISettings

    async with SessionLocal() as session:
        row = await session.get(AISettings, SINGLETON_ID)
        if row is None:
            raise AppError(401, "oauth_token_missing", "尚未完成 OAuth 登录")
        provider = str(getattr(row, "llm_oauth_provider", "") or row.llm_provider or "").strip()
        async with _refresh_lock(f"{row.id}:{provider}"):
            await session.refresh(row)
            now = time.time()
            access_token = str(getattr(row, "llm_oauth_access_token", "") or "").strip()
            expires_at = getattr(row, "llm_oauth_expires_at", None)
            if access_token and (expires_at is None or expires_at - OAUTH_REFRESH_SKEW_S > now):
                # 其他并发请求已完成刷新：直接复用，绝不再发一次 HTTP。
                return access_token, expires_at
            refresh_token = str(getattr(row, "llm_oauth_refresh_token", "") or "").strip()
            if not refresh_token:
                raise AppError(
                    401,
                    "oauth_token_missing",
                    "OAuth 访问令牌已过期且没有刷新令牌，请重新登录",
                )
            token = await refresh_oauth_token(provider, refresh_token)
            row.llm_oauth_access_token = token.access_token
            row.llm_oauth_refresh_token = token.refresh_token or refresh_token
            row.llm_oauth_expires_at = token.expires_at
            if token.scope:
                row.llm_oauth_scope = token.scope
            await session.commit()
            return token.access_token, token.expires_at


def build_oauth_refresher() -> TokenRefresher:
    """构造供 OAuthTokenProvider 调用的持久化刷新回调。"""

    async def _refresh() -> tuple[str, float | None]:
        return await refresh_persisted_token()

    return _refresh
