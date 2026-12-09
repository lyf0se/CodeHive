from __future__ import annotations

from dataclasses import replace
from typing import Any

import httpx
import pytest

from app.ai.runtime import env_config
from app.services.web_fetch import execute_web_fetch


@pytest.fixture(autouse=True)
def _clear_fetch_env_keys(monkeypatch: pytest.MonkeyPatch) -> None:
    """隔离宿主机环境变量中的抓取/DeepSeek 密钥，避免干扰无 Key 默认路径测试。"""
    monkeypatch.delenv("WEB_FETCH_API_KEY", raising=False)
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)


@pytest.mark.asyncio
async def test_web_fetch_direct_html_without_api_key(monkeypatch: pytest.MonkeyPatch) -> None:
    """未配置 API Key 时默认走免费内置直连抓取，并清洗 HTML 为 Markdown。"""

    class _FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

        async def get(self, url: str, *, headers: dict[str, str]) -> httpx.Response:
            assert url == "https://docs.example.com/guide"
            html = (
                "<html><head><title>Quick Guide</title>"
                "<script>window.__secret = 1;</script></head>"
                "<body><nav>Menu</nav><h1>Getting Started</h1>"
                "<p>Use <code>codehive</code> to index repositories cleanly and quickly "
                "across Python, TypeScript, and Java workspaces without external costs.</p>"
                "<footer>Copyright</footer></body></html>"
            )
            return httpx.Response(200, text=html, headers={"content-type": "text/html"})

    monkeypatch.setattr("app.services.web_fetch.httpx.AsyncClient", _FakeClient)
    cfg = replace(env_config(), web_fetch_api_key="", llm_provider="openai", llm_api_key="")
    res = await execute_web_fetch("https://docs.example.com/guide", config=cfg)

    assert res["ok"] is True
    assert res["source"] == "direct"
    assert res["title"] == "Quick Guide"
    assert "# Getting Started" in res["content"]
    assert "`codehive`" in res["content"]
    assert "window.__secret" not in res["content"]
    assert "Menu" not in res["content"]
    assert "Copyright" not in res["content"]


@pytest.mark.asyncio
async def test_web_fetch_falls_back_to_jina_on_thin_spa_or_http_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """直连返回空壳 SPA 或 403 时自动回退免费 Jina Reader。"""
    requested: list[str] = []

    class _FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

        async def get(self, url: str, *, headers: dict[str, str]) -> httpx.Response:
            requested.append(url)
            if url == "https://spa.example.com/app":
                return httpx.Response(
                    200,
                    text="<html><body><div id='root'></div></body></html>",
                    headers={"content-type": "text/html"},
                )
            assert url == "https://r.jina.ai/https://spa.example.com/app"
            return httpx.Response(
                200,
                text="Title: SPA Docs\n\nMarkdown Content:\n# Real Content\n\nLoaded via reader.",
            )

    monkeypatch.setattr("app.services.web_fetch.httpx.AsyncClient", _FakeClient)
    cfg = replace(env_config(), web_fetch_api_key="", llm_provider="openai", llm_api_key="")
    res = await execute_web_fetch("https://spa.example.com/app", config=cfg)

    assert res["ok"] is True
    assert res["source"] == "jina_reader"
    assert res["title"] == "SPA Docs"
    assert "# Real Content" in res["content"]
    assert requested == [
        "https://spa.example.com/app",
        "https://r.jina.ai/https://spa.example.com/app",
    ]


@pytest.mark.asyncio
async def test_web_fetch_blocks_ssrf_redirect_targets(monkeypatch: pytest.MonkeyPatch) -> None:
    """公网入口 302 跳转到回环/内网地址时必须阻断且禁止继续外呼 Jina。"""
    called: list[str] = []

    class _FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

        async def get(self, url: str, *, headers: dict[str, str]) -> httpx.Response:
            called.append(url)
            return httpx.Response(302, headers={"location": "http://127.0.0.1:8000/api/ai/config"})

    monkeypatch.setattr("app.services.web_fetch.httpx.AsyncClient", _FakeClient)
    cfg = replace(env_config(), web_fetch_api_key="", llm_provider="openai", llm_api_key="")
    res = await execute_web_fetch("https://public.example.com/redirect", config=cfg)

    assert res["ok"] is False
    assert "blocked redirect target" in res["error"]
    assert called == ["https://public.example.com/redirect"]


@pytest.mark.asyncio
async def test_web_fetch_api_error_degrades_to_free_direct(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """配置了自定义抓取 API 但接口返回 402/5xx 时自动降级到免费直连抓取。"""

    class _FakeClient:
        def __init__(self, **kwargs: Any) -> None:
            self.kwargs = kwargs

        async def __aenter__(self) -> _FakeClient:
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

        async def post(
            self, url: str, *, headers: dict[str, str], json: dict[str, Any]
        ) -> httpx.Response:
            return httpx.Response(402, json={"error": {"message": "Insufficient Balance"}})

        async def get(self, url: str, *, headers: dict[str, str]) -> httpx.Response:
            return httpx.Response(
                200,
                text=(
                    "<html><head><title>Fallback Ok</title></head><body><p>"
                    + ("Free direct markdown content. " * 4)
                    + "</p></body></html>"
                ),
                headers={"content-type": "text/html"},
            )

    monkeypatch.setattr("app.services.web_fetch.httpx.AsyncClient", _FakeClient)
    cfg = replace(env_config(), web_fetch_api_key="sk-empty-balance")
    res = await execute_web_fetch("https://blog.example.com/post", config=cfg)

    assert res["ok"] is True
    assert res["source"] == "direct"
    assert res["title"] == "Fallback Ok"
    assert "Free direct markdown content." in res["content"]
