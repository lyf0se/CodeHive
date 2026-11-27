from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core import auth
from app.core.config import settings


def _client(monkeypatch, token: str) -> TestClient:
    monkeypatch.setattr(settings, "api_token", token)
    app = FastAPI()
    app.middleware("http")(auth.require_api_token)

    @app.get("/api/private")
    async def private() -> dict[str, bool]:
        return {"ok": True}

    @app.get("/api/health")
    async def health() -> dict[str, bool]:
        return {"ok": True}

    return TestClient(app)


def test_token_disabled_by_default(monkeypatch) -> None:
    client = _client(monkeypatch, "")

    assert client.get("/api/private").status_code == 200


def test_requires_and_accepts_a_token(monkeypatch) -> None:
    client = _client(monkeypatch, "secret-token")

    assert client.get("/api/private").status_code == 401
    assert (
        client.get("/api/private", headers={"Authorization": "Bearer secret-token"}).status_code
        == 200
    )
    assert client.get("/api/private", headers={"X-API-Token": "secret-token"}).status_code == 200
    assert client.get("/api/private", headers={"X-API-Token": "wrong"}).status_code == 401


def test_health_stays_public(monkeypatch) -> None:
    client = _client(monkeypatch, "secret-token")

    assert client.get("/api/health").status_code == 200
