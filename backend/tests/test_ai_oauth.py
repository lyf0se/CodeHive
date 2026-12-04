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
from app.ai.runtime import AIConfig
from app.core.errors import AppError
from app.main import app
from app.models.ai_settings import SINGLETON_ID, AISettings
from app.schemas.ai import AIConfigUpdate, LLMConfigIn
from app.services import ai_settings_service
from app.services.ai_settings_service import build_draft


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
    """保存 api_key 模式的其它设置时，已登录的 OAuth 令牌必须保留。"""
    row = AISettings(id=SINGLETON_ID)
    row.llm_oauth_access_token = "keep-access"
    row.llm_oauth_refresh_token = "keep-refresh"
    row.llm_oauth_provider = "openai"

    ai_settings_service._write_row(row, replace(_base_config(), llm_auth_type="api_key"))

    assert row.llm_oauth_access_token == "keep-access"
    assert row.llm_oauth_refresh_token == "keep-refresh"
    assert row.llm_oauth_provider == "openai"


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
    row.llm_oauth_access_token = "stale-access"
    row.llm_oauth_refresh_token = "old-refresh"
    row.llm_oauth_expires_at = time.time() - 10
    row.llm_oauth_provider = "github-copilot"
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
