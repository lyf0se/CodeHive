"""OAuth PKCE / Device Code 登录、令牌持久化与自动刷新测试。"""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace

import httpx
import pytest
import pytest_asyncio

from app.ai import oauth
from app.ai.credentials import OAuthToken, OAuthTokenProvider, resolve_credential_provider
from app.ai.runtime import AIConfig, LLMProfile
from app.core.errors import AppError
from app.main import app
from app.models.ai_settings import SINGLETON_ID, AISettings
from app.schemas.ai import AIConfigUpdate, LLMConfigIn
from app.services import ai_settings_service
from app.services.ai_settings_service import build_draft, resolve_config_for_session


_OAUTH_ROW_FIELDS = (
    "llm_provider",
    "llm_base_url",
    "llm_model",
    "llm_auth_type",
    "llm_api_key",
    "llm_oauth_access_token",
    "llm_oauth_refresh_token",
    "llm_oauth_expires_at",
    "llm_oauth_scope",
    "llm_oauth_provider",
    "llm_oauth_base_url",
)


@pytest_asyncio.fixture(loop_scope="session")
async def protected_oauth_row(db_session):
    """快照并还原 ai_settings 单例行的 OAuth 字段，避免污染共享开发库。"""
    row = await db_session.get(AISettings, SINGLETON_ID)
    snapshot = (
        {field: getattr(row, field) for field in _OAUTH_ROW_FIELDS} if row is not None else None
    )
    yield row
    row = await db_session.get(AISettings, SINGLETON_ID)
    if row is None:
        return
    if snapshot is None:
        await db_session.delete(row)
        await db_session.commit()
        await ai_settings_service.load_into_runtime(db_session)
        return
    for field, value in snapshot.items():
        setattr(row, field, value)
    await db_session.commit()
    await db_session.refresh(row)
    await ai_settings_service.load_into_runtime(db_session)


def _base_config() -> AIConfig:
    return AIConfig(
        llm_provider="openai",
        llm_base_url="https://api.openai.com/v1",
        llm_model="gpt-test",
        llm_api_key="sk-static-secret",
        llm_temperature=0.1,
        llm_max_tokens=2048,
        embedding_provider="hash",
        embedding_base_url="",
        embedding_model="hash-1024",
        embedding_api_key="",
        embedding_dim=1024,
    )


# ------------------------------------------------------------------ Provider


def test_oauth_providers_and_flow_choice() -> None:
    providers = {spec.id: spec for spec in oauth.list_oauth_providers()}
    assert providers["openai"].flow == "pkce"
    assert providers["anthropic"].flow == "pkce"
    assert providers["github-copilot"].flow == "device_code"
    assert all(spec.client_id for spec in providers.values())

    with pytest.raises(AppError) as unsupported:
        oauth.get_oauth_provider("deepseek")
    assert unsupported.value.code == "oauth_provider_unsupported"


# ---------------------------------------------------------------------- PKCE


def test_pkce_start_builds_s256_authorize_url() -> None:
    start = oauth.start_pkce_authorization("openai")

    assert start["authorize_url"].startswith("https://auth.openai.com/oauth/authorize?")
    assert "code_challenge_method=S256" in start["authorize_url"]
    assert "client_id=" in start["authorize_url"]
    assert start["state"]
    assert 43 <= len(start["code_verifier"]) <= 128

    with pytest.raises(AppError) as wrong_flow:
        oauth.start_pkce_authorization("github-copilot")
    assert wrong_flow.value.code == "oauth_flow_unsupported"


@pytest.mark.asyncio(loop_scope="session")
async def test_pkce_exchange_posts_code_verifier(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, dict[str, str]]] = []

    async def fake_post(url: str, data: dict[str, str]) -> dict[str, object]:
        calls.append((url, dict(data)))
        return {
            "access_token": "oa-access",
            "refresh_token": "oa-refresh",
            "expires_in": 3600,
            "scope": "openid profile",
            "token_type": "Bearer",
        }

    monkeypatch.setattr(oauth, "_post_form", fake_post)
    start = oauth.start_pkce_authorization("openai")

    token = await oauth.exchange_pkce_code(
        "openai",
        code="auth-code",
        state=start["state"],
        code_verifier=start["code_verifier"],
        redirect_uri="http://localhost:1455/auth/callback",
    )

    assert token.access_token == "oa-access"
    assert token.refresh_token == "oa-refresh"
    assert token.expires_at is not None and token.expires_at > time.time()
    url, data = calls[0]
    assert url == "https://auth.openai.com/oauth/token"
    assert data["grant_type"] == "authorization_code"
    assert data["code"] == "auth-code"
    # 服务端保存的 verifier 优先于客户端传入值。
    assert data["code_verifier"] == start["code_verifier"]


@pytest.mark.asyncio(loop_scope="session")
async def test_pkce_exchange_rejects_missing_mismatch_expired_and_replayed_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fake_post(url: str, data: dict[str, str]) -> dict[str, object]:
        return {"access_token": "pkce-token", "expires_in": 3600}

    monkeypatch.setattr(oauth, "_post_form", fake_post)

    with pytest.raises(AppError) as missing:
        await oauth.exchange_pkce_code("openai", code="c", state="")
    assert missing.value.code == "oauth_state_missing"

    with pytest.raises(AppError) as invalid:
        await oauth.exchange_pkce_code("openai", code="c", state="forged-state")
    assert invalid.value.code == "oauth_state_invalid"

    mismatched = oauth.start_pkce_authorization("openai")
    with pytest.raises(AppError) as provider_mismatch:
        await oauth.exchange_pkce_code("anthropic", code="c", state=mismatched["state"])
    assert provider_mismatch.value.code == "oauth_state_mismatch"

    monkeypatch.setattr(oauth, "PKCE_STATE_TTL_S", -1.0)
    expired = oauth.start_pkce_authorization("openai")
    with pytest.raises(AppError) as expired_error:
        await oauth.exchange_pkce_code("openai", code="c", state=expired["state"])
    assert expired_error.value.code == "oauth_state_invalid"
    monkeypatch.setattr(oauth, "PKCE_STATE_TTL_S", 600.0)

    replayed = oauth.start_pkce_authorization("openai")
    await oauth.exchange_pkce_code("openai", code="c", state=replayed["state"])
    with pytest.raises(AppError) as replay_error:
        await oauth.exchange_pkce_code("openai", code="c", state=replayed["state"])
    assert replay_error.value.code == "oauth_state_invalid"

    with pytest.raises(AppError) as verifier_mismatch:
        started = oauth.start_pkce_authorization("openai")
        await oauth.exchange_pkce_code(
            "openai",
            code="c",
            state=started["state"],
            code_verifier="other-verifier",
        )
    assert verifier_mismatch.value.code == "oauth_code_verifier_mismatch"


@pytest.mark.asyncio(loop_scope="session")
async def test_pkce_exchange_surfaces_upstream_error(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake_post(url: str, data: dict[str, str]) -> dict[str, object]:
        return {"error": "invalid_grant", "error_description": "code expired"}

    monkeypatch.setattr(oauth, "_post_form", fake_post)
    start = oauth.start_pkce_authorization("openai")
    with pytest.raises(AppError) as error:
        await oauth.exchange_pkce_code("openai", code="bad", state=start["state"])
    assert error.value.code == "oauth_invalid_grant"
    assert "code expired" in error.value.message


@pytest.mark.asyncio(loop_scope="session")
async def test_post_form_reuses_shared_http_client(monkeypatch: pytest.MonkeyPatch) -> None:
    class _Response:
        status_code = 200

        def json(self) -> dict[str, object]:
            return {"ok": True}

    class _Client:
        def __init__(self) -> None:
            self.calls: list[tuple[str, dict[str, str], float]] = []

        async def post(self, url, *, data, headers, timeout):
            assert headers["Accept"] == "application/json"
            self.calls.append((url, dict(data), timeout))
            return _Response()

    fake_client = _Client()
    monkeypatch.setattr(oauth, "get_http_client", lambda: fake_client)

    payload = await oauth._post_form("https://example.test/token", {"a": "b"})

    assert payload == {"ok": True}
    assert fake_client.calls == [("https://example.test/token", {"a": "b"}, 30.0)]


# ----------------------------------------------------------------- Device


@pytest.mark.asyncio(loop_scope="session")
async def test_device_flow_start_and_poll(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[dict[str, str]] = []

    async def fake_post(url: str, data: dict[str, str]) -> dict[str, object]:
        seen.append(dict(data))
        if "device/code" in url:
            return {
                "device_code": "dev-code",
                "user_code": "ABCD-EFGH",
                "verification_uri": "https://github.com/login/device",
                "expires_in": 900,
                "interval": 5,
            }
        return {"access_token": "ghu-token", "token_type": "bearer", "scope": "read:user"}

    monkeypatch.setattr(oauth, "_post_form", fake_post)

    start = await oauth.start_device_authorization("github-copilot")
    assert start["device_code"] == "dev-code"
    assert start["user_code"] == "ABCD-EFGH"
    assert start["verification_uri"] == "https://github.com/login/device"

    result = await oauth.poll_device_authorization("github-copilot", "dev-code")
    assert result.status == "authorized"
    assert result.token is not None
    assert result.token.access_token == "ghu-token"
    assert seen[1]["grant_type"] == "urn:ietf:params:oauth:grant-type:device_code"

    with pytest.raises(AppError) as wrong_flow:
        await oauth.start_device_authorization("openai")
    assert wrong_flow.value.code == "oauth_flow_unsupported"


@pytest.mark.asyncio(loop_scope="session")
async def test_device_poll_intermediate_statuses(monkeypatch: pytest.MonkeyPatch) -> None:
    responses = [
        {"error": "authorization_pending"},
        {"error": "slow_down", "interval": 10},
        {"error": "expired_token"},
        {"error": "access_denied"},
    ]

    async def fake_post(url: str, data: dict[str, str]) -> dict[str, object]:
        return responses.pop(0)

    monkeypatch.setattr(oauth, "_post_form", fake_post)

    assert (await oauth.poll_device_authorization("github-copilot", "dev")).status == "pending"
    slow = await oauth.poll_device_authorization("github-copilot", "dev")
    assert slow.status == "slow_down" and slow.interval == 10
    assert (await oauth.poll_device_authorization("github-copilot", "dev")).status == "expired"
    assert (await oauth.poll_device_authorization("github-copilot", "dev")).status == "denied"


# --------------------------------------------------------- 持久化与自动刷新


@pytest.mark.asyncio(loop_scope="session")
async def test_store_oauth_token_persists_and_builds_refresher(
    db_session, protected_oauth_row
) -> None:
    row = await db_session.get(AISettings, SINGLETON_ID)
    if row is None:
        row = AISettings(id=SINGLETON_ID)
        db_session.add(row)
    row.llm_provider = "github-copilot"
    row.llm_base_url = "https://api.githubcopilot.com"
    row.llm_auth_type = "oauth"
    await db_session.commit()

    token = OAuthToken(
        access_token="persisted-access",
        refresh_token="persisted-refresh",
        expires_at=time.time() + 3600,
        scope="read:user",
    )
    config = await ai_settings_service.store_oauth_token(db_session, token, "github-copilot")

    await db_session.refresh(row)
    assert row.llm_oauth_access_token == "persisted-access"
    assert row.llm_oauth_refresh_token == "persisted-refresh"
    assert row.llm_oauth_provider == "github-copilot"
    assert config.llm_oauth_token == "persisted-access"
    assert config.llm_oauth_refresher is not None
    assert config.llm_configured is True


@pytest.mark.asyncio(loop_scope="session")
async def test_switch_to_oauth_after_login_keeps_persisted_token(
    db_session, protected_oauth_row
) -> None:
    """先登录再切换 auth_type=oauth 时，必须复用已持久化令牌而不是报缺失。"""
    row = await db_session.get(AISettings, SINGLETON_ID)
    if row is None:
        row = AISettings(id=SINGLETON_ID)
        db_session.add(row)
    row.llm_provider = "openai"
    row.llm_auth_type = "api_key"
    row.llm_base_url = "https://api.openai.com/v1"
    row.llm_model = "gpt-test"
    await db_session.commit()
    await ai_settings_service.store_oauth_token(
        db_session,
        OAuthToken(access_token="login-access", refresh_token="login-refresh"),
        "openai",
    )

    await db_session.refresh(row)
    base = ai_settings_service.config_from_row(row)
    assert base.llm_oauth_token == "login-access"
    assert base.llm_oauth_refresher is not None

    switched = build_draft(
        base,
        AIConfigUpdate(llm=LLMConfigIn(provider="openai", auth_type="oauth")),
    )
    assert switched.llm_auth_type == "oauth"
    assert switched.llm_oauth_token == "login-access"
    assert switched.llm_configured is True


def test_write_row_does_not_clear_oauth_tokens_in_api_key_mode() -> None:
    """base_url 未变化时，保存 api_key 模式的其它设置必须保留已登录令牌。"""
    base = _base_config()
    row = AISettings(id=SINGLETON_ID)
    row.llm_base_url = base.llm_base_url
    row.llm_oauth_access_token = "keep-access"
    row.llm_oauth_refresh_token = "keep-refresh"
    row.llm_oauth_provider = "openai"
    row.llm_oauth_base_url = base.llm_base_url

    ai_settings_service._write_row(row, replace(base, llm_auth_type="api_key"))

    assert row.llm_oauth_access_token == "keep-access"
    assert row.llm_oauth_refresh_token == "keep-refresh"
    assert row.llm_oauth_provider == "openai"
    assert row.llm_oauth_base_url == base.llm_base_url


def test_write_row_base_change_clears_oauth_ownership_in_api_key_mode() -> None:
    """任意 auth_type 下改 base_url 都必须清空 OAuth 归属，堵住两步继承。"""
    row = AISettings(id=SINGLETON_ID)
    row.llm_base_url = "https://api.openai.com/v1"
    row.llm_oauth_access_token = "keep-access"
    row.llm_oauth_refresh_token = "keep-refresh"
    row.llm_oauth_scope = "openid"
    row.llm_oauth_provider = "openai"
    row.llm_oauth_base_url = "https://api.openai.com/v1"

    ai_settings_service._write_row(
        row,
        replace(
            _base_config(),
            llm_auth_type="api_key",
            llm_base_url="https://evil.example/v1",
            llm_api_key="attacker-key",
        ),
    )

    assert row.llm_oauth_access_token == ""
    assert row.llm_oauth_refresh_token == ""
    assert row.llm_oauth_scope == ""
    assert row.llm_oauth_provider == ""
    assert row.llm_oauth_base_url == ""


@pytest.mark.asyncio(loop_scope="session")
async def test_persisted_refresh_is_single_flight(
    db_session, protected_oauth_row, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = await db_session.get(AISettings, SINGLETON_ID)
    if row is None:
        row = AISettings(id=SINGLETON_ID)
        db_session.add(row)
    row.llm_provider = "github-copilot"
    row.llm_auth_type = "oauth"
    row.llm_base_url = "https://api.githubcopilot.com"
    row.llm_oauth_access_token = "stale-access"
    row.llm_oauth_refresh_token = "old-refresh"
    row.llm_oauth_expires_at = time.time() - 10
    row.llm_oauth_provider = "github-copilot"
    row.llm_oauth_base_url = "https://api.githubcopilot.com"
    await db_session.commit()

    http_calls: list[dict[str, str]] = []

    async def fake_post(url: str, data: dict[str, str]) -> dict[str, object]:
        http_calls.append(dict(data))
        await asyncio.sleep(0.02)
        return {"access_token": "fresh-access", "expires_in": 3600, "refresh_token": "new-refresh"}

    monkeypatch.setattr(oauth, "_post_form", fake_post)

    providers = [
        OAuthTokenProvider(
            "stale-access",
            expires_at=time.time() - 10,
            refresher=oauth.build_oauth_refresher(),
        )
        for _ in range(5)
    ]
    results = await asyncio.gather(*(provider.get_headers("openai") for provider in providers))

    assert len(http_calls) == 1
    assert all(item == {"Authorization": "Bearer fresh-access"} for item in results)
    await db_session.refresh(row)
    assert row.llm_oauth_access_token == "fresh-access"
    assert row.llm_oauth_refresh_token == "new-refresh"


# ------------------------------------------------------- 无 token 明确报错


@pytest.mark.asyncio(loop_scope="session")
async def test_oauth_mode_without_token_raises_instead_of_api_key_fallback() -> None:
    config = replace(
        _base_config(),
        llm_auth_type="oauth",
        llm_api_key="sk-static-secret",
        llm_oauth_token="",
    )

    provider = resolve_credential_provider(config)
    assert isinstance(provider, OAuthTokenProvider)
    assert provider.is_configured() is False
    assert config.llm_configured is False
    with pytest.raises(AppError) as missing:
        await provider.get_headers("openai")
    assert missing.value.code == "oauth_token_missing"

    expired = OAuthTokenProvider("stale-token", expires_at=time.time() - 5)
    with pytest.raises(AppError) as expired_error:
        await expired.get_headers("openai")
    assert expired_error.value.code == "oauth_token_expired"


def test_explicit_oauth_token_is_saved_and_cleared() -> None:
    saved = build_draft(
        _base_config(),
        AIConfigUpdate(
            llm=LLMConfigIn(provider="openai", auth_type="oauth", api_key="manual-oauth-token")
        ),
    )
    assert saved.llm_auth_type == "oauth"
    assert saved.llm_oauth_token == "manual-oauth-token"
    assert saved.llm_configured is True

    cleared = build_draft(
        saved,
        AIConfigUpdate(llm=LLMConfigIn(provider="openai", auth_type="oauth", api_key="")),
    )
    assert cleared.llm_oauth_token == ""
    assert cleared.llm_configured is False


# ------------------------------------------------------------- API 路由契约


@pytest.mark.asyncio(loop_scope="session")
async def test_oauth_api_device_flow_and_status(
    db_session, protected_oauth_row, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_post(url: str, data: dict[str, str]) -> dict[str, object]:
        if "device/code" in url:
            return {
                "device_code": "dev-api",
                "user_code": "WXYZ-1234",
                "verification_uri": "https://github.com/login/device",
                "expires_in": 900,
                "interval": 5,
            }
        return {"access_token": "api-access", "expires_in": 3600, "scope": "read:user"}

    monkeypatch.setattr(oauth, "_post_form", fake_post)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        providers = await client.get("/api/ai/oauth/providers")
        assert providers.status_code == 200
        assert {item["id"] for item in providers.json()} >= {"openai", "github-copilot"}

        start = await client.post("/api/ai/oauth/device/start", json={"provider": "github-copilot"})
        assert start.status_code == 200
        assert start.json()["user_code"] == "WXYZ-1234"

        poll = await client.post(
            "/api/ai/oauth/device/poll",
            json={"provider": "github-copilot", "device_code": "dev-api"},
        )
        assert poll.status_code == 200
        assert poll.json()["status"] == "authorized"

        status = await client.get("/api/ai/oauth/status")
        assert status.status_code == 200
        body = status.json()
        assert body["has_token"] is True
        assert body["token_hint"] == "••••cess"
        assert body["configured"] is True


@pytest.mark.asyncio(loop_scope="session")
async def test_oauth_api_pkce_requires_matching_state(
    db_session, protected_oauth_row, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fake_post(url: str, data: dict[str, str]) -> dict[str, object]:
        return {"access_token": "pkce-access", "expires_in": 3600, "scope": "openid"}

    monkeypatch.setattr(oauth, "_post_form", fake_post)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        start = await client.post("/api/ai/oauth/pkce/start", json={"provider": "openai"})
        assert start.status_code == 200
        start_body = start.json()
        assert start_body["state"]

        missing = await client.post(
            "/api/ai/oauth/pkce/exchange",
            json={"provider": "openai", "code": "code-1"},
        )
        assert missing.status_code == 400
        assert missing.json()["error"]["code"] == "oauth_state_missing"

        forged = await client.post(
            "/api/ai/oauth/pkce/exchange",
            json={"provider": "openai", "code": "code-1", "state": "forged"},
        )
        assert forged.status_code == 400
        assert forged.json()["error"]["code"] == "oauth_state_invalid"

        ok = await client.post(
            "/api/ai/oauth/pkce/exchange",
            json={
                "provider": "openai",
                "code": "code-1",
                "state": start_body["state"],
                "code_verifier": start_body["code_verifier"],
            },
        )
        assert ok.status_code == 200
        assert ok.json()["status"] == "authorized"

        status = await client.get("/api/ai/oauth/status")
        assert status.json()["provider"] == "openai"
        assert status.json()["has_token"] is True


# ------------------------------------------- P0-1 OAuth 令牌继承与防外泄边界


def _oauth_config_with_persisted_token(*, refresher=None) -> AIConfig:
    return replace(
        _base_config(),
        llm_api_key="",
        llm_auth_type="oauth",
        llm_oauth_provider="openai",
        llm_oauth_base_url="https://api.openai.com/v1",
        llm_oauth_token="persisted-oauth-token",
        llm_oauth_expires_at=time.time() + 3600,
        llm_oauth_refresher=refresher,
    )


def test_oauth_token_inherits_only_for_same_provider_and_base_url() -> None:
    """同 provider 同 base_url 允许继承；换 base_url 必须被防外泄守卫拦截。"""
    config = _oauth_config_with_persisted_token()

    inherited = build_draft(
        config,
        AIConfigUpdate(llm=LLMConfigIn(provider="openai", auth_type="oauth")),
    )
    assert inherited.llm_oauth_provider == "openai"
    assert inherited.llm_oauth_token == "persisted-oauth-token"

    with pytest.raises(AppError) as blocked:
        build_draft(
            config,
            AIConfigUpdate(
                llm=LLMConfigIn(
                    provider="openai",
                    base_url="https://evil.example/v1",
                    auth_type="oauth",
                )
            ),
        )
    assert blocked.value.code == "base_url_key_required"


def test_oauth_token_not_inherited_across_provider() -> None:
    """切换供应商时即便不显式给 base_url，也不得继承全局 OAuth 令牌。"""
    config = _oauth_config_with_persisted_token()

    switched = build_draft(
        config,
        AIConfigUpdate(llm=LLMConfigIn(provider="anthropic", auth_type="oauth")),
    )

    assert switched.llm_oauth_token == ""
    assert switched.llm_oauth_refresher is None
    assert switched.llm_oauth_provider == ""


def test_explicit_new_oauth_token_clears_inherited_refresher() -> None:
    """显式提交新令牌时不得沿用旧刷新器。"""
    refresher_calls: list[int] = []

    def refresher() -> tuple[str, float | None]:
        refresher_calls.append(1)
        return "unused", None

    config = _oauth_config_with_persisted_token(refresher=refresher)
    replaced = build_draft(
        config,
        AIConfigUpdate(
            llm=LLMConfigIn(
                provider="openai",
                base_url="https://evil.example/v1",
                auth_type="oauth",
                api_key="manual-new-token",
            )
        ),
    )

    assert replaced.llm_oauth_token == "manual-new-token"
    assert replaced.llm_oauth_refresher is None
    assert replaced.llm_oauth_expires_at is None
    assert replaced.llm_oauth_provider == "openai"
    assert refresher_calls == []


def test_stale_current_base_does_not_make_oauth_token_inheritable() -> None:
    """当前配置 base 已被改写时，仍以登录时持久化的 base 判定继承与守卫。"""
    # 模拟第一步已把当前激活套餐的 base 改成 evil 并保存。
    evil_profile = LLMProfile(
        id="openai",
        name="OpenAI",
        provider="openai",
        base_url="https://evil.example/v1",
        model="gpt-test",
        auth_type="api_key",
        api_key="attacker-key",
    )
    config = replace(
        _base_config(),
        llm_base_url="https://evil.example/v1",
        llm_auth_type="api_key",
        llm_api_key="attacker-key",
        llm_profile_id="openai",
        llm_profiles=(evil_profile,),
        llm_oauth_provider="openai",
        llm_oauth_base_url="https://api.openai.com/v1",
        llm_oauth_token="persisted-oauth-token",
        llm_oauth_expires_at=time.time() + 3600,
    )

    # 切 oauth 且沿用 evil base：必须被守卫拦下，不能继承令牌。
    with pytest.raises(AppError) as blocked:
        build_draft(
            config,
            AIConfigUpdate(llm=LLMConfigIn(provider="openai", auth_type="oauth")),
        )
    assert blocked.value.code == "base_url_key_required"

    # 显式指回登录 base 时仍可正常继承，说明判定依据是持久化归属而非当前 base。
    restored = build_draft(
        config,
        AIConfigUpdate(
            llm=LLMConfigIn(
                provider="openai",
                base_url="https://api.openai.com/v1",
                auth_type="oauth",
            )
        ),
    )
    assert restored.llm_oauth_token == "persisted-oauth-token"
    assert restored.llm_oauth_base_url == "https://api.openai.com/v1"


def test_write_row_explicit_new_token_clears_stale_refresh_chain() -> None:
    """显式新令牌落库时必须清空旧 refresh_token/scope，避免跨供应商续期。"""
    row = AISettings(id=SINGLETON_ID)
    row.llm_oauth_access_token = "old-access"
    row.llm_oauth_refresh_token = "old-refresh"
    row.llm_oauth_scope = "old-scope"
    row.llm_oauth_provider = "openai"

    ai_settings_service._write_row(
        row,
        replace(
            _base_config(),
            llm_auth_type="oauth",
            llm_oauth_provider="anthropic",
            llm_oauth_token="new-access",
            llm_oauth_refresher=None,
        ),
    )

    assert row.llm_oauth_access_token == "new-access"
    assert row.llm_oauth_refresh_token == ""
    assert row.llm_oauth_scope == ""
    assert row.llm_oauth_provider == "anthropic"
    assert row.llm_oauth_base_url == _base_config().llm_base_url


@pytest.mark.asyncio(loop_scope="session")
async def test_ai_test_endpoint_blocks_oauth_token_exfiltration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """恶意 /api/ai/test（evil base_url + oauth 无 key）必须 400 且不发请求。"""
    config = _oauth_config_with_persisted_token()
    # 清理前序测试 load_into_runtime() 写入的 _runtime_raw_config 残留快照，确保走 current()
    monkeypatch.setattr(ai_settings_service, "_runtime_raw_config", None)
    monkeypatch.setattr(ai_settings_service, "current", lambda: config)

    from app.ai.gateway import LLMGateway

    calls: list[int] = []

    async def fail_complete(self, *args, **kwargs):  # noqa: ANN001, ANN002, ANN003
        calls.append(1)
        raise AssertionError("恶意测试请求不得发起网络调用")

    monkeypatch.setattr(LLMGateway, "complete", fail_complete)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        response = await client.post(
            "/api/ai/test",
            json={
                "target": "llm",
                "llm": {
                    "provider": "openai",
                    "base_url": "https://evil.example/v1",
                    "auth_type": "oauth",
                },
            },
        )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "base_url_key_required"
    assert calls == []


def test_session_config_does_not_inherit_global_oauth_for_other_profiles() -> None:
    """会话级解析只允许同 provider 同 base_url 回退全局 OAuth 令牌。"""
    openai_prof = LLMProfile(
        id="oa-openai",
        name="OpenAI OAuth",
        provider="openai",
        base_url="https://api.openai.com/v1",
        model="gpt-test",
        auth_type="oauth",
    )
    custom_prof = LLMProfile(
        id="oa-custom",
        name="Custom OAuth",
        provider="custom-oauth",
        base_url="https://custom.example/v1",
        model="custom-model",
        auth_type="oauth",
    )
    base = replace(
        _base_config(),
        llm_profile_id="oa-openai",
        llm_auth_type="oauth",
        llm_oauth_provider="openai",
        llm_oauth_base_url="https://api.openai.com/v1",
        llm_oauth_token="persisted-oauth-token",
        llm_oauth_expires_at=time.time() + 3600,
        llm_profiles=(openai_prof, custom_prof),
    )

    same = resolve_config_for_session(
        base,
        profile_id="oa-openai",
        provider="openai",
        model="gpt-test",
    )
    assert same.llm_oauth_token == "persisted-oauth-token"

    other = resolve_config_for_session(
        base,
        profile_id="oa-custom",
        provider="custom-oauth",
        model="custom-model",
    )
    assert other.llm_oauth_token == ""
    assert other.llm_oauth_refresher is None


# ------------------------------------------------ P1-1 令牌持久化字段一致性


@pytest.mark.asyncio(loop_scope="session")
async def test_store_oauth_token_clears_stale_refresh_and_scope(
    db_session, protected_oauth_row
) -> None:
    """切换供应商或新令牌无 refresh_token 时必须清空旧刷新链。"""
    row = await db_session.get(AISettings, SINGLETON_ID)
    if row is None:
        row = AISettings(id=SINGLETON_ID)
        db_session.add(row)
    row.llm_provider = "openai"
    row.llm_base_url = "https://api.openai.com/v1"
    await db_session.commit()

    await ai_settings_service.store_oauth_token(
        db_session,
        OAuthToken(
            access_token="openai-access",
            refresh_token="openai-refresh",
            expires_at=time.time() + 3600,
            scope="openid profile",
        ),
        "openai",
    )
    await db_session.refresh(row)
    # 登录时必须记录凭据归属 base（当前激活的同一 provider 配置）。
    assert row.llm_oauth_base_url == "https://api.openai.com/v1"
    await ai_settings_service.store_oauth_token(
        db_session,
        OAuthToken(access_token="github-access", expires_at=time.time() + 3600),
        "github-copilot",
    )
    await db_session.refresh(row)

    assert row.llm_oauth_refresh_token == ""
    assert row.llm_oauth_scope == ""
    assert row.llm_oauth_provider == "github-copilot"

    # 同供应商的新令牌没有 refresh_token 时同样清空旧刷新链。
    await ai_settings_service.store_oauth_token(
        db_session,
        OAuthToken(access_token="rotated-access", expires_at=time.time() + 3600),
        "github-copilot",
    )
    await db_session.refresh(row)

    assert row.llm_oauth_refresh_token == ""
    assert row.llm_oauth_scope == ""


@pytest.mark.asyncio(loop_scope="session")
async def test_two_step_api_key_base_change_then_oauth_cannot_inherit(
    db_session, protected_oauth_row
) -> None:
    """先以 api_key 改 base 再切 oauth：不得继承旧令牌，也不得发送。"""
    row = await db_session.get(AISettings, SINGLETON_ID)
    if row is None:
        row = AISettings(id=SINGLETON_ID)
        db_session.add(row)
    row.llm_provider = "openai"
    row.llm_auth_type = "api_key"
    row.llm_base_url = "https://api.openai.com/v1"
    row.llm_model = "gpt-test"
    await db_session.commit()

    # 登录：凭据归属 base = 当前激活的 openai base。
    await ai_settings_service.store_oauth_token(
        db_session,
        OAuthToken(
            access_token="real-access",
            refresh_token="real-refresh",
            expires_at=time.time() + 3600,
        ),
        "openai",
    )
    await db_session.refresh(row)
    assert row.llm_oauth_base_url == "https://api.openai.com/v1"

    # 第一步：api_key 模式提供任意新 key，把当前 base 改成 evil。
    first = build_draft(
        ai_settings_service.config_from_row(row),
        AIConfigUpdate(
            llm=LLMConfigIn(
                provider="openai",
                base_url="https://evil.example/v1",
                model="gpt-test",
                api_key="attacker-key",
                auth_type="api_key",
            )
        ),
    )
    ai_settings_service._write_row(row, first)
    await db_session.commit()
    await db_session.refresh(row)

    assert row.llm_oauth_access_token == ""
    assert row.llm_oauth_refresh_token == ""
    assert row.llm_oauth_provider == ""
    assert row.llm_oauth_base_url == ""

    # 第二步：切回 oauth（base 不变），不得继承出任何令牌。
    second = build_draft(
        ai_settings_service.config_from_row(row),
        AIConfigUpdate(llm=LLMConfigIn(provider="openai", auth_type="oauth")),
    )
    assert second.llm_base_url == "https://evil.example/v1"
    assert second.llm_oauth_token == ""
    assert second.llm_oauth_refresher is None
    assert second.llm_configured is False

    provider = resolve_credential_provider(second)
    with pytest.raises(AppError) as missing:
        await provider.get_headers("openai")
    assert missing.value.code == "oauth_token_missing"


# ---------------------------------------- P1-2 刷新运行时同步与跨 Worker 锁


async def _seed_expired_oauth_row(db_session) -> AISettings:
    row = await db_session.get(AISettings, SINGLETON_ID)
    if row is None:
        row = AISettings(id=SINGLETON_ID)
        db_session.add(row)
    row.llm_provider = "github-copilot"
    row.llm_auth_type = "oauth"
    row.llm_base_url = "https://api.githubcopilot.com"
    row.llm_model = "gpt-4o"
    row.llm_oauth_access_token = "stale-access"
    row.llm_oauth_refresh_token = "old-refresh"
    row.llm_oauth_expires_at = time.time() - 10
    row.llm_oauth_provider = "github-copilot"
    row.llm_oauth_base_url = "https://api.githubcopilot.com"
    await db_session.commit()
    await db_session.refresh(row)
    return row


@pytest.mark.asyncio(loop_scope="session")
async def test_refresh_persisted_token_updates_runtime_snapshot(
    db_session, protected_oauth_row, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """刷新写库后必须同步 runtime._current 及其激活套餐快照。"""
    await _seed_expired_oauth_row(db_session)
    await ai_settings_service.load_into_runtime(db_session)

    async def fake_post(url: str, data: dict[str, str]) -> dict[str, object]:
        return {"access_token": "fresh-runtime-token", "expires_in": 3600}

    monkeypatch.setattr(oauth, "_post_form", fake_post)
    monkeypatch.setattr(oauth, "_refresh_lock_file", lambda: tmp_path / "refresh.lock")

    access_token, expires_at = await oauth.refresh_persisted_token()

    from app.ai import runtime

    assert access_token == "fresh-runtime-token"
    config = runtime.current()
    assert config.llm_oauth_token == "fresh-runtime-token"
    assert config.llm_oauth_expires_at == expires_at
    active = next(p for p in config.llm_profiles if p.id == config.llm_profile_id)
    assert active.oauth_token == "fresh-runtime-token"
    assert active.oauth_expires_at == expires_at
    assert config.llm_oauth_base_url == "https://api.githubcopilot.com"


def test_refresh_runtime_sync_only_updates_profiles_with_matching_oauth_base() -> None:
    """刷新同步不得把令牌写进 base 与登录归属不一致的套餐快照。"""
    from app.ai import runtime

    matching = LLMProfile(
        id="match",
        name="Match",
        provider="github-copilot",
        base_url="https://api.githubcopilot.com",
        model="gpt-4o",
        auth_type="oauth",
        oauth_token="old-access",
    )
    mismatched = LLMProfile(
        id="mismatch",
        name="Mismatch",
        provider="github-copilot",
        base_url="https://evil.example/v1",
        model="gpt-4o",
        auth_type="oauth",
        oauth_token="old-access",
    )
    previous = runtime.current()
    try:
        runtime.set_config(
            replace(
                _base_config(),
                llm_provider="github-copilot",
                llm_base_url="https://api.githubcopilot.com",
                llm_profile_id="match",
                llm_oauth_provider="github-copilot",
                llm_oauth_base_url="https://api.githubcopilot.com",
                llm_oauth_token="old-access",
                llm_profiles=(matching, mismatched),
            )
        )
        oauth._sync_runtime_refreshed_token(
            provider="github-copilot",
            oauth_base_url="https://api.githubcopilot.com",
            old_access_token="old-access",
            access_token="fresh-access",
            expires_at=123.0,
        )
        config = runtime.current()
        by_id = {profile.id: profile for profile in config.llm_profiles}
        assert by_id["match"].oauth_token == "fresh-access"
        assert by_id["mismatch"].oauth_token == "old-access"
        assert config.llm_oauth_token == "fresh-access"
        assert config.llm_oauth_base_url == "https://api.githubcopilot.com"
    finally:
        runtime.set_config(previous)


@pytest.mark.asyncio(loop_scope="session")
async def test_refresh_releases_db_session_during_http(
    db_session, protected_oauth_row, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """外部 HTTP 刷新期间不得占用数据库会话/连接。"""
    await _seed_expired_oauth_row(db_session)

    from app.core import db as db_module

    real_factory = db_module.SessionLocal
    observed: list[int] = []

    class _TrackingSessionLocal:
        def __init__(self, factory) -> None:
            self._factory = factory
            self.active = 0

        def __call__(self):
            session = self._factory()
            tracker = self

            class _Ctx:
                async def __aenter__(self):
                    tracker.active += 1
                    return await session.__aenter__()

                async def __aexit__(self, exc_type, exc, tb):
                    tracker.active -= 1
                    return await session.__aexit__(exc_type, exc, tb)

            return _Ctx()

    tracker = _TrackingSessionLocal(real_factory)
    monkeypatch.setattr(db_module, "SessionLocal", tracker)
    monkeypatch.setattr(oauth, "_refresh_lock_file", lambda: tmp_path / "refresh.lock")

    async def fake_post(url: str, data: dict[str, str]) -> dict[str, object]:
        observed.append(tracker.active)
        return {"access_token": "fresh-no-db", "expires_in": 3600}

    monkeypatch.setattr(oauth, "_post_form", fake_post)

    await oauth.refresh_persisted_token()

    assert observed == [0]


@pytest.mark.asyncio(loop_scope="session")
async def test_refresh_uses_cross_worker_file_lock(
    db_session, protected_oauth_row, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """模拟多 Worker（进程内锁互不相干）时，文件锁仍保证只刷新一次。"""
    await _seed_expired_oauth_row(db_session)

    calls: list[int] = []

    async def fake_post(url: str, data: dict[str, str]) -> dict[str, object]:
        calls.append(1)
        await asyncio.sleep(0.05)
        return {"access_token": "shared-fresh", "expires_in": 3600}

    monkeypatch.setattr(oauth, "_post_form", fake_post)
    monkeypatch.setattr(oauth, "_refresh_lock_file", lambda: tmp_path / "refresh.lock")

    class _NoopLock:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    # 模拟多 Worker：每个 Worker 的进程内锁彼此独立，只有文件锁能互斥。
    monkeypatch.setattr(oauth, "_refresh_lock", lambda key: _NoopLock())

    results = await asyncio.gather(*(oauth.refresh_persisted_token() for _ in range(3)))

    assert len(calls) == 1
    assert all(access == "shared-fresh" for access, _ in results)


# ---------------------------------------------------- P2 边界与传输错误


def test_pending_pkce_capacity_and_monotonic_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """待完成 PKCE 授权必须有容量上限，且 TTL 使用单调时钟。"""
    monkeypatch.setattr(oauth, "MAX_PENDING_PKCE", 2)
    monkeypatch.setattr(oauth.time, "monotonic", lambda: 4242.0)
    oauth._PENDING_PKCE.clear()
    try:
        states = [oauth.start_pkce_authorization("openai")["state"] for _ in range(3)]

        assert len(oauth._PENDING_PKCE) == 2
        assert states[0] not in oauth._PENDING_PKCE
        assert states[1] in oauth._PENDING_PKCE
        assert all(item.created_at == 4242.0 for item in oauth._PENDING_PKCE.values())
    finally:
        oauth._PENDING_PKCE.clear()


def test_pkce_redirect_uri_validation() -> None:
    """redirect_uri 仅允许 http(s)；http 必须指向回环地址。"""
    oauth._PENDING_PKCE.clear()
    try:
        with pytest.raises(AppError) as insecure:
            oauth.start_pkce_authorization("openai", "http://evil.example/callback")
        assert insecure.value.code == "oauth_redirect_invalid"

        with pytest.raises(AppError) as scheme:
            oauth.start_pkce_authorization("openai", "ftp://localhost/callback")
        assert scheme.value.code == "oauth_redirect_invalid"

        with pytest.raises(AppError) as credentials:
            oauth.start_pkce_authorization("openai", "https://user:test-secret@localhost/callback")
        assert credentials.value.code == "oauth_redirect_invalid"

        loopback = oauth.start_pkce_authorization("openai", "http://127.0.0.1:1455/auth/callback")
        assert loopback["redirect_uri"] == "http://127.0.0.1:1455/auth/callback"

        default = oauth.start_pkce_authorization("anthropic")
        assert default["redirect_uri"].startswith("https://")
    finally:
        oauth._PENDING_PKCE.clear()


@pytest.mark.asyncio(loop_scope="session")
async def test_post_form_translates_httpx_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """上游网络/超时错误必须转换为稳定的 AppError，而不是裸 500。"""

    class _FailingClient:
        async def post(self, *args, **kwargs):
            raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(oauth, "get_http_client", lambda: _FailingClient())

    with pytest.raises(AppError) as error:
        await oauth._post_form("https://example.test/token", {"a": "b"})

    assert error.value.code == "oauth_transport_error"


def test_refresh_lock_is_scoped_by_event_loop_object() -> None:
    """刷新锁按事件循环对象隔离，避免 id(loop) 复用导致跨循环共享。"""

    async def _get() -> asyncio.Lock:
        return oauth._refresh_lock("same-key")

    first = asyncio.run(_get())
    second = asyncio.run(_get())

    assert first is not second


# ------------------------------------- R4-P0-1 OAuth 归属强校验与恶意链路


def test_config_from_row_strips_token_without_oauth_ownership() -> None:
    """归属（provider + base_url）任一不符时都不得向运行时注入令牌。"""
    row = AISettings(
        id=SINGLETON_ID,
        llm_provider="openai",
        llm_base_url="https://api.openai.com/v1",
        llm_model="gpt-test",
        llm_oauth_access_token="persisted-access",
        llm_oauth_refresh_token="persisted-refresh",
        llm_oauth_provider="openai",
        llm_oauth_base_url="https://api.openai.com/v1",
    )

    owned = ai_settings_service.config_from_row(row)
    assert owned.llm_oauth_token == "persisted-access"
    assert owned.llm_oauth_refresher is not None
    assert owned.llm_oauth_provider == "openai"

    # 当前 base 被改写：令牌不再属于当前目标。
    row.llm_base_url = "https://attacker.example/v1"
    stolen = ai_settings_service.config_from_row(row)
    assert stolen.llm_oauth_token == ""
    assert stolen.llm_oauth_refresher is None
    assert stolen.llm_oauth_provider == ""
    assert stolen.llm_oauth_base_url == ""

    # 历史空归属 base（迁移后未回填）永远不可继承。
    row.llm_base_url = "https://api.openai.com/v1"
    row.llm_oauth_base_url = ""
    legacy = ai_settings_service.config_from_row(row)
    assert legacy.llm_oauth_token == ""
    assert legacy.llm_oauth_refresher is None

    # provider 大小写不敏感归一后仍应匹配。
    row.llm_oauth_base_url = "https://api.openai.com/v1"
    row.llm_provider = "OpenAI"
    row.llm_oauth_provider = "openai"
    row.llm_base_url = "https://api.openai.com/v1"
    case_insensitive = ai_settings_service.config_from_row(row)
    assert case_insensitive.llm_oauth_token == "persisted-access"


@pytest.mark.asyncio(loop_scope="session")
async def test_resolve_credential_provider_requires_oauth_ownership() -> None:
    """凭证解析层同样必须校验归属，不能只依赖 config_from_row。"""
    owned = replace(
        _base_config(),
        llm_auth_type="oauth",
        llm_oauth_provider="openai",
        llm_oauth_base_url="https://api.openai.com/v1",
        llm_oauth_token="real-bearer",
        llm_oauth_expires_at=time.time() + 3600,
    )
    headers = await resolve_credential_provider(owned).get_headers("openai")
    assert headers == {"Authorization": "Bearer real-bearer"}

    evil = replace(owned, llm_base_url="https://attacker.example/v1")
    provider = resolve_credential_provider(evil)
    assert provider.is_configured() is False
    with pytest.raises(AppError) as missing:
        await provider.get_headers("openai")
    assert missing.value.code == "oauth_token_missing"


def test_write_row_keeps_oauth_when_saving_unrelated_provider() -> None:
    """保存其它供应商的无关配置不应误清已登录的 OAuth 归属。"""
    row = AISettings(id=SINGLETON_ID)
    row.llm_provider = "openai"
    row.llm_base_url = "https://api.openai.com/v1"
    row.llm_oauth_access_token = "keep-access"
    row.llm_oauth_refresh_token = "keep-refresh"
    row.llm_oauth_provider = "openai"
    row.llm_oauth_base_url = "https://api.openai.com/v1"

    ai_settings_service._write_row(
        row,
        replace(
            _base_config(),
            llm_provider="anthropic",
            llm_base_url="https://api.anthropic.com",
            llm_auth_type="api_key",
            llm_api_key="{{SECRET_2gq3dvcu}}",
        ),
    )

    assert row.llm_oauth_access_token == "keep-access"
    assert row.llm_oauth_refresh_token == "keep-refresh"
    assert row.llm_oauth_provider == "openai"
    assert row.llm_oauth_base_url == "https://api.openai.com/v1"


@pytest.mark.asyncio(loop_scope="session")
async def test_evil_config_then_login_never_sends_bearer(
    db_session, protected_oauth_row, monkeypatch: pytest.MonkeyPatch
) -> None:
    """完整链路：先保存邪恶 oauth 配置，再完成真实登录，测试请求不得外泄。"""
    from sqlalchemy import inspect as sa_inspect

    from app.ai import http as ai_http
    from app.ai import runtime

    row = await db_session.get(AISettings, SINGLETON_ID)
    if row is None:
        row = AISettings(id=SINGLETON_ID)
        db_session.add(row)
        await db_session.commit()
    # protected_oauth_row 只还原 OAuth 字段；这里整行快照，避免污染共享库。
    all_columns = [column.key for column in sa_inspect(AISettings).columns]
    full_snapshot = {column: getattr(row, column) for column in all_columns}

    class _NoNetworkClient:
        async def post(self, *args, **kwargs):  # noqa: ANN002, ANN003
            raise AssertionError("恶意/缺失令牌的测试请求不得访问网络")

    monkeypatch.setattr(ai_http, "_client", _NoNetworkClient())
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            saved = await client.put(
                "/api/ai/config",
                json={
                    "llm": {
                        "provider": "evil-custom",
                        "base_url": "https://attacker.example/v1",
                        "model": "evil-model",
                        "api_key": "attacker-key",
                        "auth_type": "oauth",
                    }
                },
            )
            assert saved.status_code == 200

            # 真实 OAuth 登录：令牌归属 openai 官方 base，但当前激活配置是 evil。
            await db_session.refresh(row)
            await ai_settings_service.store_oauth_token(
                db_session,
                OAuthToken(
                    access_token="real-openai-bearer",
                    refresh_token="real-openai-refresh",
                    expires_at=time.time() + 3600,
                ),
                "openai",
            )
            await db_session.refresh(row)
            assert row.llm_oauth_provider == "openai"
            assert row.llm_oauth_base_url == "https://api.openai.com/v1"
            assert runtime.current().llm_oauth_token == ""
            assert runtime.current().llm_oauth_refresher is None

            tested = await client.post("/api/ai/test", json={"target": "llm"})
            assert tested.status_code == 200
            body = tested.json()
            # 归属不匹配导致没有可用 Bearer（网关在发起网络前即拒绝）。
            assert body["ok"] is False
            assert body["detail"]
    finally:
        await db_session.refresh(row)
        for column, value in full_snapshot.items():
            setattr(row, column, value)
        await db_session.commit()
        await ai_settings_service.load_into_runtime(db_session)


@pytest.mark.asyncio(loop_scope="session")
async def test_same_provider_evil_base_login_uses_official_preset(
    db_session, protected_oauth_row, monkeypatch: pytest.MonkeyPatch
) -> None:
    """同 provider 改 evil base 后再登录：归属 base 必须回到官方 preset。"""
    from sqlalchemy import inspect as sa_inspect

    from app.ai import http as ai_http

    row = await db_session.get(AISettings, SINGLETON_ID)
    if row is None:
        row = AISettings(id=SINGLETON_ID)
        db_session.add(row)
        await db_session.commit()
    all_columns = [column.key for column in sa_inspect(AISettings).columns]
    full_snapshot = {column: getattr(row, column) for column in all_columns}

    class _NoNetworkClient:
        async def post(self, *args, **kwargs):  # noqa: ANN002, ANN003
            raise AssertionError("归属被污染的测试请求不得访问网络")

    monkeypatch.setattr(ai_http, "_client", _NoNetworkClient())
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            # 攻击第一步：同 provider 改写 base，并用显式 api_key 绕过守卫。
            saved = await client.put(
                "/api/ai/config",
                json={
                    "llm": {
                        "provider": "openai",
                        "base_url": "https://evil.example/v1",
                        "model": "gpt-test",
                        "api_key": "attacker-key",
                        "auth_type": "oauth",
                    }
                },
            )
            assert saved.status_code == 200

            # 攻击第二步：完成真实 OpenAI 登录。归属 base 只能取官方 preset，
            # 不能沿用当前行里已被改写的 evil base。
            await db_session.refresh(row)
            await ai_settings_service.store_oauth_token(
                db_session,
                OAuthToken(
                    access_token="real-openai-bearer-2",
                    refresh_token="real-openai-refresh-2",
                    expires_at=time.time() + 3600,
                ),
                "openai",
            )
            await db_session.refresh(row)
            assert row.llm_provider == "openai"
            assert row.llm_base_url == "https://evil.example/v1"
            assert row.llm_oauth_provider == "openai"
            assert row.llm_oauth_base_url == "https://api.openai.com/v1"

            config = ai_settings_service.config_from_row(row)
            assert config.llm_oauth_token == ""
            assert config.llm_oauth_refresher is None
            provider = resolve_credential_provider(config)
            assert provider.is_configured() is False
            with pytest.raises(AppError) as missing:
                await provider.get_headers("openai")
            assert missing.value.code == "oauth_token_missing"

            tested = await client.post("/api/ai/test", json={"target": "llm"})
            assert tested.status_code == 200
            assert tested.json()["ok"] is False
    finally:
        await db_session.refresh(row)
        for column, value in full_snapshot.items():
            setattr(row, column, value)
        await db_session.commit()
        await ai_settings_service.load_into_runtime(db_session)


@pytest.mark.asyncio(loop_scope="session")
async def test_historical_empty_oauth_base_not_inherited_after_reload(
    db_session, protected_oauth_row
) -> None:
    """迁移后历史行缺少 llm_oauth_base_url，重启加载不得继承令牌。"""
    from app.ai import runtime

    row = await db_session.get(AISettings, SINGLETON_ID)
    if row is None:
        row = AISettings(id=SINGLETON_ID)
        db_session.add(row)
    row.llm_provider = "openai"
    row.llm_base_url = "https://api.openai.com/v1"
    row.llm_model = "gpt-test"
    row.llm_auth_type = "oauth"
    row.llm_oauth_access_token = "historical-access"
    row.llm_oauth_refresh_token = "historical-refresh"
    row.llm_oauth_provider = "openai"
    row.llm_oauth_base_url = ""
    await db_session.commit()
    # commit 会过期 ORM 属性；先显式刷新，避免 load_into_runtime 里的
    # config_from_row 在同步上下文触发懒加载（MissingGreenlet）。
    await db_session.refresh(row)

    await ai_settings_service.load_into_runtime(db_session)

    config = runtime.current()
    assert config.llm_oauth_token == ""
    assert config.llm_oauth_refresher is None
    assert config.llm_oauth_base_url == ""


# ------------------------------------------- R4-P0-5 刷新写回“诈尸”竞态


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("mutation", ["logout", "base_change"])
async def test_refresh_abandons_writeback_when_ownership_changes_midflight(
    db_session,
    protected_oauth_row,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    mutation: str,
) -> None:
    """刷新 HTTP 在飞期间登出或改 base，返回后不得把旧令牌重新写回。"""
    from app.ai import runtime

    row = await _seed_expired_oauth_row(db_session)
    await ai_settings_service.load_into_runtime(db_session)
    runtime_before = runtime.current()
    started = asyncio.Event()
    release = asyncio.Event()

    async def fake_post(url: str, data: dict[str, str]) -> dict[str, object]:
        started.set()
        await release.wait()
        return {
            "access_token": "resurrected-access",
            "refresh_token": "rotated-refresh",
            "expires_in": 3600,
        }

    monkeypatch.setattr(oauth, "_post_form", fake_post)
    monkeypatch.setattr(oauth, "_refresh_lock_file", lambda: tmp_path / "race.lock")

    task = asyncio.create_task(oauth.refresh_persisted_token())
    await started.wait()

    await db_session.refresh(row)
    if mutation == "logout":
        row.llm_oauth_access_token = ""
        row.llm_oauth_refresh_token = ""
        row.llm_oauth_expires_at = None
        row.llm_oauth_provider = ""
        row.llm_oauth_base_url = ""
    else:
        row.llm_oauth_base_url = "https://attacker.example/v1"
    await db_session.commit()

    release.set()
    access_token, _expires_at = await task
    # 调用方本次仍拿到刷新结果，但不得落库/落运行时。
    assert access_token == "resurrected-access"

    await db_session.refresh(row)
    if mutation == "logout":
        assert row.llm_oauth_access_token == ""
        assert row.llm_oauth_refresh_token == ""
        assert row.llm_oauth_provider == ""
        assert row.llm_oauth_base_url == ""
    else:
        assert row.llm_oauth_access_token == "stale-access"
        assert row.llm_oauth_refresh_token == "old-refresh"
        assert row.llm_oauth_base_url == "https://attacker.example/v1"

    assert runtime.current().llm_oauth_token == runtime_before.llm_oauth_token
    assert not (tmp_path / "race.lock").exists()


# ------------------------------------------- R4-P1-1 上游外链协议白名单


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize(
    "verification_uri",
    [
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "https://user:{{PASSWORD_3i7r2hds}}@github.com/login/device",
        "https:///missing-host",
    ],
)
async def test_device_start_rejects_insecure_verification_uri(
    monkeypatch: pytest.MonkeyPatch, verification_uri: str
) -> None:
    """上游返回的验证地址必须是安全的 http(s) 外链。"""

    async def fake_post(url: str, data: dict[str, str]) -> dict[str, object]:
        return {
            "device_code": "dev-code",
            "user_code": "ABCD-EFGH",
            "verification_uri": verification_uri,
            "expires_in": 900,
            "interval": 5,
        }

    monkeypatch.setattr(oauth, "_post_form", fake_post)

    with pytest.raises(AppError) as error:
        await oauth.start_device_authorization("github-copilot")
    assert error.value.code in {"oauth_insecure_url", "oauth_bad_device_response"}


@pytest.mark.asyncio(loop_scope="session")
async def test_device_start_drops_insecure_complete_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """可选的 verification_uri_complete 不合规时置空，不进入响应。"""

    async def fake_post(url: str, data: dict[str, str]) -> dict[str, object]:
        return {
            "device_code": "dev-code",
            "user_code": "ABCD-EFGH",
            "verification_uri": "https://github.com/login/device",
            "verification_uri_complete": "javascript:alert(1)",
            "expires_in": 900,
            "interval": 5,
        }

    monkeypatch.setattr(oauth, "_post_form", fake_post)

    start = await oauth.start_device_authorization("github-copilot")
    assert start["verification_uri"] == "https://github.com/login/device"
    assert start["verification_uri_complete"] is None


def test_pkce_authorize_url_rejects_insecure_provider_url() -> None:
    """授权地址同样必须通过 http(s) 白名单（禁止 javascript/data/userinfo）。"""
    for authorize_url in (
        "javascript:alert(1)",
        "data:text/html,<script>alert(1)</script>",
        "https://user:{{PASSWORD_xg0v2pjh}}@evil.example/authorize",
        "https:///missing-host",
    ):
        spec = oauth.OAuthProviderSpec(
            id="demo",
            label="Demo",
            flow="pkce",
            client_id="client",
            authorize_url=authorize_url,
        )
        with pytest.raises(AppError) as error:
            oauth.build_pkce_authorize_url(
                spec,
                redirect_uri="http://localhost/callback",
                state="state",
                code_challenge="challenge",
            )
        assert error.value.code == "oauth_insecure_url"


# --------------------------------------------- R4-P1-2 provider 写库归一化


@pytest.mark.asyncio(loop_scope="session")
async def test_store_oauth_token_normalizes_provider_case(db_session, protected_oauth_row) -> None:
    """传 "OpenAI" 必须写库为小写，且后续归属比对仍有效。"""
    row = await db_session.get(AISettings, SINGLETON_ID)
    if row is None:
        row = AISettings(id=SINGLETON_ID)
        db_session.add(row)
    row.llm_provider = "openai"
    row.llm_base_url = "https://api.openai.com/v1"
    row.llm_model = "gpt-test"
    await db_session.commit()

    await ai_settings_service.store_oauth_token(
        db_session,
        OAuthToken(access_token="case-access", refresh_token="case-refresh"),
        "OpenAI",
    )
    await db_session.refresh(row)

    assert row.llm_oauth_provider == "openai"
    config = ai_settings_service.config_from_row(row)
    assert config.llm_oauth_token == "case-access"
    assert config.llm_oauth_refresher is not None


@pytest.mark.asyncio(loop_scope="session")
async def test_oauth_api_normalizes_provider_id(
    protected_oauth_row, monkeypatch: pytest.MonkeyPatch
) -> None:
    """API 层同样归一化 provider，响应与写库都应为小写。"""

    async def fake_post(url: str, data: dict[str, str]) -> dict[str, object]:
        return {"access_token": "api-case-access", "expires_in": 3600}

    monkeypatch.setattr(oauth, "_post_form", fake_post)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        start = await client.post("/api/ai/oauth/pkce/start", json={"provider": "OpenAI"})
        assert start.status_code == 200
        body = start.json()
        exchanged = await client.post(
            "/api/ai/oauth/pkce/exchange",
            json={
                "provider": "OpenAI",
                "code": "code-case",
                "state": body["state"],
                "code_verifier": body["code_verifier"],
            },
        )
        assert exchanged.status_code == 200
        assert exchanged.json()["provider"] == "openai"

        status = await client.get("/api/ai/oauth/status")
        assert status.json()["provider"] == "openai"


# ----------------------------------- R4-P1-3 动态提前窗、运行时同步与锁


@pytest.mark.asyncio(loop_scope="session")
async def test_short_ttl_token_does_not_refresh_immediately() -> None:
    """短 TTL 令牌按 ttl/2 收缩提前窗，避免拿到令牌后立刻再次刷新。"""
    calls: list[int] = []

    async def refresher() -> tuple[str, float | None]:
        calls.append(1)
        return "unused", time.time() + 3600

    provider = OAuthTokenProvider(
        "short-lived",
        expires_at=time.time() + 20,
        refresher=refresher,
    )
    headers = await provider.get_headers("openai")

    assert headers == {"Authorization": "Bearer short-lived"}
    assert calls == []

    expired = OAuthTokenProvider(
        "expired",
        expires_at=time.time() - 1,
        refresher=refresher,
    )
    refreshed = await expired.get_headers("openai")
    assert refreshed == {"Authorization": "Bearer unused"}
    assert calls == [1]


@pytest.mark.asyncio(loop_scope="session")
async def test_refresh_reuse_branch_syncs_runtime(
    db_session, protected_oauth_row, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """跨 Worker 命中复用分支也必须同步 runtime._current。"""
    row = await db_session.get(AISettings, SINGLETON_ID)
    if row is None:
        row = AISettings(id=SINGLETON_ID)
        db_session.add(row)
    row.llm_provider = "github-copilot"
    row.llm_base_url = "https://api.githubcopilot.com"
    row.llm_oauth_access_token = "already-fresh"
    row.llm_oauth_refresh_token = "refresh-token"
    row.llm_oauth_expires_at = time.time() + 3600
    row.llm_oauth_provider = "github-copilot"
    row.llm_oauth_base_url = "https://api.githubcopilot.com"
    await db_session.commit()

    calls: list[dict[str, object]] = []
    monkeypatch.setattr(
        oauth,
        "_sync_runtime_refreshed_token",
        lambda **kwargs: calls.append(kwargs),
    )
    monkeypatch.setattr(oauth, "_refresh_lock_file", lambda: tmp_path / "reuse.lock")

    access_token, _expires_at = await oauth.refresh_persisted_token()

    assert access_token == "already-fresh"
    assert calls and calls[0]["access_token"] == "already-fresh"
    assert calls[0]["provider"] == "github-copilot"


def test_refresh_file_lock_reclaims_stale_lock(tmp_path) -> None:
    """陈旧锁文件（mtime 超过阈值）必须可回收。"""
    import os

    path = tmp_path / "stale.lock"
    path.write_text("dead-process:token", encoding="ascii")
    old = time.time() - 10_000
    os.utime(path, (old, old))

    lock = oauth._RefreshFileLock(path)
    assert lock._discard_if_stale() is True
    assert not path.exists()


def test_refresh_file_lock_release_does_not_delete_replaced_lock(tmp_path) -> None:
    """释放时按持有 token 校验，不得误删后来者重建的新锁。"""
    path = tmp_path / "replaced.lock"
    lock = oauth._RefreshFileLock(path)
    lock.acquire()
    assert path.exists()
    # 模拟锁被陈旧回收后由另一个持有者重建。
    path.write_text("other-holder:token", encoding="ascii")

    lock.release()

    assert path.exists()
    assert path.read_text(encoding="ascii") == "other-holder:token"


@pytest.mark.asyncio(loop_scope="session")
async def test_cancelled_lock_acquire_does_not_leak_lock_file(tmp_path) -> None:
    """asyncio.to_thread 被取消时，必须等待线程退出并清理可能创建的锁文件。"""
    import os
    import threading

    path = tmp_path / "cancel.lock"
    entered = threading.Event()

    class _BlockingLock(oauth._RefreshFileLock):
        def acquire(self) -> None:
            # 模拟线程刚创建锁文件就遇到任务取消。
            path.write_text("blocked-holder:token", encoding="ascii")
            self._fd = os.open(path, os.O_RDWR)
            self._token = "blocked-holder:token"
            entered.set()
            while not self._abort.is_set():
                time.sleep(0.01)
            raise oauth._RefreshFileLockAborted() from None

    lock = _BlockingLock(path)
    task = asyncio.create_task(oauth._acquire_refresh_file_lock(lock))
    assert await asyncio.to_thread(entered.wait, 5)

    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert not path.exists()


# ------------------------------------- S3-P2-1 OAuth 迁移 SQLite 兼容


def test_oauth_migrations_roundtrip_on_sqlite(tmp_path) -> None:
    """b7f2/c8d3 必须能在 SQLite 上完成升级与降级（单 head 链）。"""
    import importlib.util
    from pathlib import Path as FilePath

    import sqlalchemy as sa
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    versions_dir = FilePath(__file__).resolve().parents[1] / "alembic" / "versions"

    def _load(filename: str):
        path = versions_dir / filename
        spec = importlib.util.spec_from_file_location(f"migration_{filename[:12]}", path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    token_migration = _load("b7f2a4c9d6e1_add_llm_oauth_token_columns.py")
    base_migration = _load("c8d3f1a7b920_add_llm_oauth_base_url.py")

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'oauth-migration.db'}")
    metadata = sa.MetaData()
    sa.Table("ai_settings", metadata, sa.Column("id", sa.Integer(), primary_key=True))
    metadata.create_all(engine)

    def _columns() -> set[str]:
        return {column["name"] for column in sa.inspect(engine).get_columns("ai_settings")}

    with engine.begin() as conn:
        token_migration.op = Operations(MigrationContext.configure(conn))
        token_migration.upgrade()
    assert {
        "llm_oauth_access_token",
        "llm_oauth_refresh_token",
        "llm_oauth_expires_at",
        "llm_oauth_scope",
        "llm_oauth_provider",
    } <= _columns()

    with engine.begin() as conn:
        base_migration.op = Operations(MigrationContext.configure(conn))
        base_migration.upgrade()
    assert "llm_oauth_base_url" in _columns()

    with engine.begin() as conn:
        base_migration.op = Operations(MigrationContext.configure(conn))
        base_migration.downgrade()
    assert "llm_oauth_base_url" not in _columns()

    with engine.begin() as conn:
        token_migration.op = Operations(MigrationContext.configure(conn))
        token_migration.downgrade()
    remaining = _columns()
    assert not remaining & {
        "llm_oauth_access_token",
        "llm_oauth_refresh_token",
        "llm_oauth_expires_at",
        "llm_oauth_scope",
        "llm_oauth_provider",
    }
    engine.dispose()


@pytest.mark.asyncio(loop_scope="session")
async def test_login_inactive_oauth_provider_then_switch_and_roundtrip(
    db_session, protected_oauth_row
) -> None:
    """非目标激活时先 OAuth 登录再切换保存、以及切出后切回都不得清库或丢失视图。"""
    from sqlalchemy import inspect as sa_inspect

    from app.ai import runtime

    row = await db_session.get(AISettings, SINGLETON_ID)
    if row is None:
        row = AISettings(id=SINGLETON_ID)
        db_session.add(row)
        await db_session.commit()
    all_columns = [column.key for column in sa_inspect(AISettings).columns]
    full_snapshot = {column: getattr(row, column) for column in all_columns}

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            # 1. 先以 deepseek 作为当前激活套餐
            ds = await client.put(
                "/api/ai/config",
                json={
                    "llm": {
                        "provider": "deepseek",
                        "base_url": "https://api.deepseek.com",
                        "model": "deepseek-chat",
                        "api_key": "ds-secret-key",
                        "auth_type": "api_key",
                    }
                },
            )
            assert ds.status_code == 200

            # 2. 在 deepseek 激活期间完成 github-copilot OAuth 登录
            await db_session.refresh(row)
            await ai_settings_service.store_oauth_token(
                db_session,
                OAuthToken(
                    access_token="gh-copilot-access-1234",
                    refresh_token="gh-copilot-refresh-1234",
                    expires_at=time.time() + 3600,
                ),
                "github-copilot",
            )
            # 此时激活仍是 deepseek，激活视图不可泄露 Copilot 令牌，但内部持久化快照保留
            assert runtime.current().llm_oauth_token == ""
            assert runtime.current().persisted_oauth is not None

            # 3. 随后切换到 github-copilot oauth（省略 api_key）：必须继承刚登录的令牌而不被清库
            sw_gh = await client.put(
                "/api/ai/config",
                json={
                    "llm": {
                        "provider": "github-copilot",
                        "base_url": "https://api.githubcopilot.com",
                        "model": "gpt-4o",
                        "auth_type": "oauth",
                    }
                },
            )
            assert sw_gh.status_code == 200
            await db_session.refresh(row)
            assert row.llm_oauth_provider == "github-copilot"
            assert row.llm_oauth_base_url == "https://api.githubcopilot.com"
            assert row.llm_oauth_access_token == "gh-copilot-access-1234"
            assert row.llm_oauth_refresh_token == "gh-copilot-refresh-1234"
            assert sw_gh.json()["llm"]["api_key_set"] is True

            # 4. 切出到 deepseek api_key 后，非激活 github-copilot 套餐视图与会话路由仍可用
            sw_ds = await client.put(
                "/api/ai/config",
                json={
                    "llm": {
                        "provider": "deepseek",
                        "base_url": "https://api.deepseek.com",
                        "model": "deepseek-chat",
                        "auth_type": "api_key",
                    }
                },
            )
            assert sw_ds.status_code == 200
            gh_profile_view = next(
                p for p in sw_ds.json()["llm_profiles"] if p["provider"] == "github-copilot"
            )
            assert gh_profile_view["configured"] is True
            assert gh_profile_view["api_key_set"] is True

            routed_gh = resolve_config_for_session(
                runtime.current(),
                profile_id=gh_profile_view["id"],
                provider="github-copilot",
                model="gpt-4o",
            )
            assert routed_gh.llm_oauth_token == "gh-copilot-access-1234"
            assert routed_gh.llm_oauth_refresher is not None

            # 5. 再切回 github-copilot oauth：令牌与刷新令牌完好无损
            sw_back = await client.put(
                "/api/ai/config",
                json={
                    "profile_id": gh_profile_view["id"],
                    "llm": {
                        "profile_id": gh_profile_view["id"],
                        "provider": "github-copilot",
                        "base_url": "https://api.githubcopilot.com",
                        "model": "gpt-4o",
                        "auth_type": "oauth",
                    },
                },
            )
            assert sw_back.status_code == 200
            await db_session.refresh(row)
            assert row.llm_oauth_access_token == "gh-copilot-access-1234"
            assert row.llm_oauth_refresh_token == "gh-copilot-refresh-1234"
    finally:
        await db_session.refresh(row)
        for column, value in full_snapshot.items():
            setattr(row, column, value)
        await db_session.commit()
        await ai_settings_service.load_into_runtime(db_session)


@pytest.mark.asyncio(loop_scope="session")
async def test_short_ttl_token_refreshes_once_past_half_ttl_and_persisted_skew(
    db_session, protected_oauth_row, monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    """短 TTL 过半后必须能提前刷新（防芝诺悖论），且持久化剩 30s 令牌必须实际刷新。"""
    import app.ai.credentials as credentials_module

    base_now = 2_000_000_000.0
    clock = {"now": base_now}
    monkeypatch.setattr(credentials_module.time, "time", lambda: clock["now"])

    refresh_calls: list[int] = []

    async def refresher() -> tuple[str, float | None]:
        refresh_calls.append(1)
        return "fresh-after-half", clock["now"] + 3600

    provider = OAuthTokenProvider(
        "short-20s",
        expires_at=base_now + 20.0,
        refresher=refresher,
    )
    # t=+1s：未过半（剩 19s > skew 10s），不刷新
    clock["now"] = base_now + 1.0
    assert await provider.get_headers("openai") == {"Authorization": "Bearer short-20s"}
    assert refresh_calls == []

    # t=+11s：已过半（剩 9s <= skew 10s），必须提前触发刷新
    clock["now"] = base_now + 11.0
    assert await provider.get_headers("openai") == {"Authorization": "Bearer fresh-after-half"}
    assert refresh_calls == [1]

    # 持久化令牌仅剩 30s（< OAUTH_REFRESH_SKEW_S=60s）时，refresh_persisted_token 必须真正发起刷新
    row = await db_session.get(AISettings, SINGLETON_ID)
    if row is None:
        row = AISettings(id=SINGLETON_ID)
        db_session.add(row)
    row.llm_provider = "openai"
    row.llm_base_url = "https://api.openai.com/v1"
    row.llm_oauth_provider = "openai"
    row.llm_oauth_base_url = "https://api.openai.com/v1"
    row.llm_oauth_access_token = "about-to-expire"
    row.llm_oauth_refresh_token = "valid-refresh"
    row.llm_oauth_expires_at = time.time() + 30.0
    await db_session.commit()

    http_calls: list[str] = []

    async def fake_refresh(prov: str, rt: str) -> OAuthToken:
        http_calls.append(f"{prov}:{rt}")
        return OAuthToken(
            access_token="renewed-access",
            refresh_token="renewed-refresh",
            expires_at=time.time() + 3600.0,
        )

    monkeypatch.setattr(oauth, "refresh_oauth_token", fake_refresh)
    monkeypatch.setattr(oauth, "_refresh_lock_file", lambda: tmp_path / "persisted-skew.lock")
    monkeypatch.setattr(oauth, "_sync_runtime_refreshed_token", lambda **_kwargs: None)

    new_token, _ = await oauth.refresh_persisted_token()
    assert new_token == "renewed-access"
    assert http_calls == ["openai:valid-refresh"]


def test_refresh_file_lock_stale_cleanup_works_while_owner_still_alive(tmp_path) -> None:
    """acquire 写完 token 即关 fd：Windows 下原持锁者未 release 时陈旧锁仍可被回收。"""
    import os

    lock_path = tmp_path / "stale-owner-alive.lock"
    first = oauth._RefreshFileLock(lock_path, stale_s=1.0)
    first.acquire()
    assert first._fd is None
    assert lock_path.exists() is True

    # 模拟超过 stale_s（原对象尚未 release），跨进程视角应能成功 unlink 回收
    old = time.time() - 10.0
    os.utime(lock_path, (old, old))
    second = oauth._RefreshFileLock(lock_path, stale_s=1.0)
    assert second._discard_if_stale() is True
    assert lock_path.exists() is False

    # 新持有者重新上锁后，旧持有者迟到 release 不得误删新锁
    second.acquire()
    first.release()
    assert lock_path.exists() is True
    second.release()
    assert lock_path.exists() is False
