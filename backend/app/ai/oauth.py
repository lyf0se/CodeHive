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
import ipaddress
import os
import secrets
import tempfile
import threading
import time
import weakref
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlencode, urlparse

import httpx

from app.ai.credentials import (
    OAUTH_REFRESH_SKEW_S,
    OAuthToken,
    TokenRefresher,
    normalize_oauth_base_url,
    normalize_oauth_provider_id,
    oauth_ownership_matches,
)
from app.ai.http import get_http_client
from app.core.config import settings
from app.core.errors import AppError

OAuthFlow = Literal["pkce", "device_code"]

# PKCE state 在进程内的有效期：覆盖用户在浏览器完成授权所需时间。
PKCE_STATE_TTL_S = 600.0
# 进程内待完成授权数量上限：防止匿名请求无限调用 pkce/start 撑爆内存。
MAX_PENDING_PKCE = 256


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
    """一次待完成的 PKCE 授权（以 state 为一次性句柄）。

    ``created_at`` 使用 ``time.monotonic()``：TTL 判断只关心时长，
    不受系统时钟回拨/校时影响。
    """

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
    now = time.monotonic()
    with _PENDING_PKCE_LOCK:
        _purge_expired_pkce(now)
        # 达到容量上限时淘汰最早创建的条目（dict 保持插入顺序），
        # 保证内存占用有界；被淘汰的 state 会在 exchange 时按无效处理。
        while len(_PENDING_PKCE) >= MAX_PENDING_PKCE:
            oldest_state = next(iter(_PENDING_PKCE), None)
            if oldest_state is None:
                break
            _PENDING_PKCE.pop(oldest_state, None)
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
    now = time.monotonic()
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


def _validate_external_url(value: str, *, field: str) -> str:
    """校验上游返回的外链：仅允许 http(s)、必须含主机、禁止内嵌账号密码。

    Device Code 的验证地址与 PKCE 授权地址都会交给浏览器打开；若上游被
    投毒返回 ``javascript:`` / ``data:`` 或带 userinfo 的地址，可能诱导
    用户执行脚本或把凭据发送到伪造主机，因此必须在进入响应前拦截。
    """
    candidate = str(value or "").strip()
    parsed = urlparse(candidate)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or not parsed.hostname
        or parsed.username
        or parsed.password
    ):
        raise AppError(
            502,
            "oauth_insecure_url",
            f"OAuth 返回的 {field} 不是安全的 http(s) 地址",
        )
    return candidate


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
    return _validate_external_url(
        f"{spec.authorize_url}?{urlencode(params)}",
        field="authorize_url",
    )


def _is_loopback_host(host: str) -> bool:
    cleaned = (host or "").strip().rstrip(".").lower()
    if cleaned == "localhost" or cleaned.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


def _validate_redirect_uri(value: str) -> str:
    """校验 PKCE redirect_uri：仅允许 http(s)，且 http 必须指向回环地址。

    授权码最终会回传到该地址；允许任意明文 http 远端地址会把授权码暴露在
    网络链路上。HTTPS 远端地址（如 Anthropic 官方回调）与本地回环 http
    （桌面 CLI 的 localhost 回调）是仅有的两种安全形态。
    """
    candidate = str(value or "").strip()
    if not candidate:
        raise AppError(400, "oauth_redirect_missing", "PKCE 流程需要 redirect_uri")
    parsed = urlparse(candidate)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise AppError(
            400,
            "oauth_redirect_invalid",
            "redirect_uri 必须是 http(s) 地址",
        )
    if parsed.username or parsed.password:
        raise AppError(
            400,
            "oauth_redirect_invalid",
            "redirect_uri 不能内嵌用户名或密码",
        )
    if parsed.scheme == "http" and not _is_loopback_host(parsed.hostname or ""):
        raise AppError(
            400,
            "oauth_redirect_invalid",
            "http 协议的 redirect_uri 仅允许回环地址（localhost / 127.0.0.1 / ::1）",
        )
    return candidate


def start_pkce_authorization(provider_id: str, redirect_uri: str = "") -> dict[str, Any]:
    """发起 PKCE 授权：返回授权 URL、state 与本地保存的 code_verifier。"""
    spec = get_oauth_provider(provider_id)
    if spec.flow != "pkce":
        raise AppError(
            400,
            "oauth_flow_unsupported",
            f"供应商 {spec.id} 不支持 PKCE 授权码流程",
        )
    redirect = _validate_redirect_uri(redirect_uri or spec.redirect_uri)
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
    try:
        response = await get_http_client().post(url, data=data, headers=headers, timeout=30.0)
    except httpx.HTTPError as exc:
        # 网络/代理/超时错误统一转换为稳定的 502，避免泄漏底层堆栈导致 500。
        raise AppError(
            502,
            "oauth_transport_error",
            "OAuth 端点请求失败，请检查网络或代理配置",
        ) from exc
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
    verification_uri = _validate_external_url(verification_uri, field="verification_uri")
    complete_raw = str(payload.get("verification_uri_complete") or "").strip()
    verification_uri_complete: str | None = None
    if complete_raw:
        try:
            verification_uri_complete = _validate_external_url(
                complete_raw, field="verification_uri_complete"
            )
        except AppError:
            # 可选字段不合规时置空，不把危险链接带进响应。
            verification_uri_complete = None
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
        "verification_uri_complete": verification_uri_complete,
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


# 同一 (事件循环, 持久化行) 只允许一个刷新在飞，避免并发请求各自构造的
# OAuthTokenProvider 同时刷新消耗一次性 refresh_token。键使用事件循环对象
# 本身（WeakKeyDictionary）而不是 id(loop)：事件循环回收后 id 可能被新循环
# 复用，会让两代循环误共享同一把 asyncio.Lock。
_REFRESH_LOCKS: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)
_REFRESH_LOCKS_GUARD = threading.Lock()

# 跨 Worker（同机多进程）刷新锁的超时与陈旧判定；刷新 HTTP 超时为 30s，
# 120s 未释放视为持锁进程已崩溃，允许后来者接管。
_REFRESH_FILE_LOCK_TIMEOUT_S = 45.0
_REFRESH_FILE_LOCK_STALE_S = 120.0


def _refresh_lock(key: str) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    with _REFRESH_LOCKS_GUARD:
        per_loop = _REFRESH_LOCKS.get(loop)
        if per_loop is None:
            per_loop = {}
            _REFRESH_LOCKS[loop] = per_loop
        lock = per_loop.get(key)
        if lock is None:
            lock = asyncio.Lock()
            per_loop[key] = lock
        return lock


def _refresh_lock_file() -> Path:
    """按数据库地址派生锁文件路径：不同实例互不影响，同实例多 Worker 共享。"""
    digest = hashlib.sha256(settings.database_url.encode("utf-8")).hexdigest()[:20]
    return Path(tempfile.gettempdir()) / f"codehive-oauth-refresh-{digest}.lock"


class _RefreshFileLockAborted(Exception):
    """acquire 因任务取消而主动退出（仅内部使用）。"""


class _RefreshFileLock:
    """跨进程 OAuth 刷新互斥锁（O_CREAT|O_EXCL 原子创建锁文件）。

    使用文件锁而不是 PostgreSQL advisory lock，是为了在外部 HTTP 刷新期间
    不占用任何数据库连接；持锁进程崩溃时由 mtime 陈旧判定自动回收。
    """

    def __init__(
        self,
        path: Path,
        *,
        timeout_s: float = _REFRESH_FILE_LOCK_TIMEOUT_S,
        stale_s: float = _REFRESH_FILE_LOCK_STALE_S,
        abort_event: threading.Event | None = None,
    ) -> None:
        self._path = path
        self._timeout_s = timeout_s
        self._stale_s = stale_s
        self._fd: int | None = None
        self._token: str | None = None
        # 任务被取消时由事件循环置位，让后台线程尽快退出而不是空等超时。
        self._abort = abort_event if abort_event is not None else threading.Event()

    def abort(self) -> None:
        """请求后台 acquire 线程尽快退出（取消路径使用）。"""
        self._abort.set()

    def acquire(self) -> None:
        deadline = time.monotonic() + self._timeout_s
        while True:
            if self._abort.is_set():
                raise _RefreshFileLockAborted()
            try:
                fd = os.open(self._path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                if self._discard_if_stale():
                    continue
                if time.monotonic() >= deadline:
                    raise AppError(
                        503,
                        "oauth_refresh_busy",
                        "OAuth 令牌刷新正在其他进程中执行，请稍后重试",
                    ) from None
                if self._abort.wait(0.05):
                    raise _RefreshFileLockAborted() from None
            else:
                token = f"{os.getpid()}:{time.time():.3f}:{secrets.token_hex(8)}"
                try:
                    os.write(fd, token.encode("ascii"))
                except OSError:
                    try:
                        os.close(fd)
                    except OSError:
                        pass
                    try:
                        self._path.unlink()
                    except OSError:
                        pass
                    raise
                # 写入持有 token 后立刻关闭句柄：Windows 上持打开的 fd 会导致
                # 其他进程回收陈旧锁执行 unlink() 时被占用阻塞。
                try:
                    os.close(fd)
                except OSError:
                    pass
                self._fd = None
                self._token = token
                return

    def _read_identity(self) -> tuple[str, os.stat_result] | None:
        """读取锁文件当前的持有 token 与文件身份；文件不存在时返回 None。"""
        try:
            # 使用 with 确保句柄在 unlink 前关闭（Windows 不允许删除打开中的文件）。
            with self._path.open("rb") as handle:
                token = handle.read(256).decode("ascii", "replace")
                stat = os.fstat(handle.fileno())
        except (FileNotFoundError, OSError):
            return None
        return token, stat

    def _discard_if_stale(self) -> bool:
        first = self._read_identity()
        if first is None:
            return False
        token, stat = first
        try:
            age = time.time() - stat.st_mtime
        except (AttributeError, OSError):
            return False
        if age <= self._stale_s:
            return False
        # 回收前按持有 token + 文件身份复核：若期间已有新持有者重建锁文件，
        # 绝不能把新锁误删。
        second = self._read_identity()
        if second is None:
            return False
        new_token, new_stat = second
        if new_token != token:
            return False
        if (new_stat.st_ino, new_stat.st_dev) != (stat.st_ino, stat.st_dev):
            return False
        try:
            self._path.unlink()
        except (FileNotFoundError, OSError):
            return False
        return True

    def release(self) -> None:
        fd, self._fd = self._fd, None
        token, self._token = self._token, None
        if fd is not None:
            try:
                os.close(fd)
            except OSError:
                pass
        if token is None:
            # 从未成功持锁：不得删除其他进程持有的锁文件。
            return
        current = self._read_identity()
        if current is not None and current[0] != token:
            # 锁已被陈旧回收并重建为其他持有者的锁，不能误删。
            return
        try:
            self._path.unlink()
        except (FileNotFoundError, OSError):
            pass


def _normalized_oauth_base(value: str) -> str:
    return normalize_oauth_base_url(value)


def _sync_runtime_refreshed_token(
    *,
    provider: str,
    oauth_base_url: str,
    old_access_token: str,
    access_token: str,
    expires_at: float | None,
) -> None:
    """刷新写库后同步进程内 ``runtime._current``，避免继续使用旧令牌/旧过期时间。

    套餐快照只在 provider 与持久化的登录 base 都匹配时更新：base 已被改写的
    档案不能拿到刷新后的令牌，否则刷新路径会重新建立可外泄的继承关系。
    """
    from app.ai.runtime import current, set_config

    stored_base = _normalized_oauth_base(oauth_base_url)
    config = current()
    # 只有当前激活配置确实是该令牌的归属目标时，才更新全局令牌字段；
    # 否则只刷新归属匹配的套餐快照，避免把令牌“挂”到无关/被篡改的配置上。
    owned = oauth_ownership_matches(
        provider=config.llm_provider,
        base_url=config.llm_base_url,
        oauth_provider=provider,
        oauth_base_url=stored_base,
    )
    updated_profiles = tuple(
        replace(profile, oauth_token=access_token, oauth_expires_at=expires_at)
        if (
            profile.auth_type == "oauth"
            and profile.provider == provider
            and _normalized_oauth_base(profile.base_url) == stored_base
            and (profile.oauth_token == old_access_token or profile.id == config.llm_profile_id)
        )
        else profile
        for profile in config.llm_profiles
    )
    updated_persisted = config.persisted_oauth
    if updated_persisted is not None and len(updated_persisted) == 5:
        p_prov, p_base, _p_tok, _p_exp, p_ref = updated_persisted
        if (
            normalize_oauth_provider_id(p_prov) == provider
            and _normalized_oauth_base(p_base) == stored_base
        ):
            updated_persisted = (p_prov, p_base, access_token, expires_at, p_ref)
    set_config(
        replace(
            config,
            llm_oauth_provider=provider if owned else config.llm_oauth_provider,
            llm_oauth_base_url=stored_base if owned else config.llm_oauth_base_url,
            llm_oauth_token=access_token if owned else config.llm_oauth_token,
            llm_oauth_expires_at=expires_at if owned else config.llm_oauth_expires_at,
            llm_profiles=updated_profiles,
            persisted_oauth=updated_persisted,
        )
    )


async def _refresh_persisted_token_locked() -> tuple[str, float | None]:
    """在进程内/跨进程刷新锁已持有的前提下执行刷新。"""
    from app.core.db import SessionLocal
    from app.models.ai_settings import SINGLETON_ID, AISettings

    # 第一段短会话：只读取刷新所需快照，随后立即关闭，绝不在外部 HTTP 期间
    # 占用数据库连接（连接池只有 5 条，登录刷新不应挤占业务请求）。
    async with SessionLocal() as session:
        row = await session.get(AISettings, SINGLETON_ID)
        if row is None:
            raise AppError(401, "oauth_token_missing", "尚未完成 OAuth 登录")
        # 只认 llm_oauth_provider，绝不回退 row.llm_provider：后者是当前
        # 激活配置，可能在登出/切换后被改写，会把令牌发往错误端点。
        provider = normalize_oauth_provider_id(getattr(row, "llm_oauth_provider", ""))
        oauth_base_url = _normalized_oauth_base(getattr(row, "llm_oauth_base_url", ""))
        if not provider or not oauth_base_url:
            raise AppError(
                401,
                "oauth_token_missing",
                "OAuth 令牌缺少归属信息，请重新登录",
            )
        old_access_token = str(getattr(row, "llm_oauth_access_token", "") or "").strip()
        expires_at = getattr(row, "llm_oauth_expires_at", None)
        refresh_token = str(getattr(row, "llm_oauth_refresh_token", "") or "").strip()
        if old_access_token and (
            expires_at is None or expires_at - OAUTH_REFRESH_SKEW_S > time.time()
        ):
            # 其他并发请求/Worker 已完成刷新：直接复用，绝不再发一次 HTTP。
            # 同时同步本进程运行时快照，避免继续使用旧令牌。
            _sync_runtime_refreshed_token(
                provider=provider,
                oauth_base_url=oauth_base_url,
                old_access_token=old_access_token,
                access_token=old_access_token,
                expires_at=expires_at,
            )
            return old_access_token, expires_at
        if not refresh_token:
            raise AppError(
                401,
                "oauth_token_missing",
                "OAuth 访问令牌已过期且没有刷新令牌，请重新登录",
            )

    token = await refresh_oauth_token(provider, refresh_token)

    # 第二段短会话：写回新令牌前必须确认凭据归属与刷新链均未被改写。
    # 若刷新 HTTP 期间用户登出、修改 base_url 或完成了一次新登录，这里
    # 直接放弃写回（DB 与 runtime 都不写），否则会把已清空的令牌“诈尸”。
    async with SessionLocal() as session:
        row = await session.get(AISettings, SINGLETON_ID)
        if row is None:
            raise AppError(401, "oauth_token_missing", "尚未完成 OAuth 登录")
        current_provider = normalize_oauth_provider_id(getattr(row, "llm_oauth_provider", ""))
        current_base_url = _normalized_oauth_base(getattr(row, "llm_oauth_base_url", ""))
        current_refresh = str(getattr(row, "llm_oauth_refresh_token", "") or "").strip()
        if (
            current_provider != provider
            or current_refresh != refresh_token
            or current_base_url != oauth_base_url
        ):
            return token.access_token, token.expires_at
        # 登录流程可能在刷新期间写入了更新的令牌：以数据库里的新值为准，
        # 避免用旧刷新令牌的结果覆盖刚完成的登录。
        latest_access = str(getattr(row, "llm_oauth_access_token", "") or "").strip()
        latest_expires = getattr(row, "llm_oauth_expires_at", None)
        if (
            latest_access
            and latest_access != old_access_token
            and (latest_expires is None or latest_expires > time.time())
        ):
            _sync_runtime_refreshed_token(
                provider=provider,
                oauth_base_url=oauth_base_url,
                old_access_token=old_access_token,
                access_token=latest_access,
                expires_at=latest_expires,
            )
            return latest_access, latest_expires
        row.llm_oauth_access_token = token.access_token
        row.llm_oauth_refresh_token = token.refresh_token or refresh_token
        row.llm_oauth_expires_at = token.expires_at
        if token.scope:
            row.llm_oauth_scope = token.scope
        await session.commit()

    _sync_runtime_refreshed_token(
        provider=provider,
        oauth_base_url=oauth_base_url,
        old_access_token=old_access_token,
        access_token=token.access_token,
        expires_at=token.expires_at,
    )
    return token.access_token, token.expires_at


async def _acquire_refresh_file_lock(file_lock: _RefreshFileLock) -> None:
    """在线程中获取文件锁；任务被取消时等待线程退出并清理锁文件。

    ``asyncio.to_thread`` 无法真正取消底层线程：直接放弃 await 会让线程
    继续运行并在稍后创建锁文件，从而永久泄漏。这里先置 abort 信号让线程
    快速退出，再等待其结束并兜底释放。
    """
    task = asyncio.ensure_future(asyncio.to_thread(file_lock.acquire))
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        file_lock.abort()
        try:
            await asyncio.shield(task)
        except BaseException:  # noqa: BLE001 - 取消路径尽力清理，保留原始取消
            pass
        try:
            await asyncio.shield(asyncio.to_thread(file_lock.release))
        except BaseException:  # noqa: BLE001
            pass
        raise


async def _release_refresh_file_lock(file_lock: _RefreshFileLock) -> None:
    """在线程中释放文件锁；取消时也必须等线程完成后再传播取消。"""
    task = asyncio.ensure_future(asyncio.to_thread(file_lock.release))
    try:
        await asyncio.shield(task)
    except asyncio.CancelledError:
        try:
            await asyncio.shield(task)
        except BaseException:  # noqa: BLE001
            pass
        raise


async def refresh_persisted_token() -> tuple[str, float | None]:
    """从数据库读取持久化令牌并按需刷新（单飞 + 持锁后二次检查）。

    返回 ``(access_token, expires_at)``，供 OAuthTokenProvider 更新内存快照。
    """
    async with _refresh_lock("ai_settings"):
        file_lock = _RefreshFileLock(_refresh_lock_file())
        await _acquire_refresh_file_lock(file_lock)
        try:
            return await _refresh_persisted_token_locked()
        finally:
            await _release_refresh_file_lock(file_lock)


def build_oauth_refresher() -> TokenRefresher:
    """构造供 OAuthTokenProvider 调用的持久化刷新回调。"""

    async def _refresh() -> tuple[str, float | None]:
        return await refresh_persisted_token()

    return _refresh
