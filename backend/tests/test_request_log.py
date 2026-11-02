from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.request_log import log_requests


def _client() -> TestClient:
    app = FastAPI()
    app.middleware("http")(log_requests)

    @app.get("/api/ping")
    async def ping() -> dict[str, str]:
        return {"ok": "yes"}

    return TestClient(app)


def test_request_id_is_echoed() -> None:
    response = _client().get("/api/ping", headers={"X-Request-ID": "trace-1"})

    assert response.status_code == 200
    assert response.headers["X-Request-ID"] == "trace-1"


def test_request_id_is_generated() -> None:
    response = _client().get("/api/ping")

    assert len(response.headers["X-Request-ID"]) == 12
