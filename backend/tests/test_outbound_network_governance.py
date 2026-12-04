"""审计 #12 出站网络治理测试：代理、空闲超时、自定义请求头与孤立代理对清洗。"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from dataclasses import replace

import httpx
import pytest

from app.ai.credentials import NoAuthProvider
from app.ai.gateway import LLMGateway
from app.ai.http import (
    get_http_client,
    merge_headers,
    redact_url_credentials,
    resolve_custom_headers,
    sanitize_lone_surrogates,
    sanitize_outbound_text,
)
from app.core.errors import AppError
from app.ai.runtime import (
    AIConfig,
    env_config,
    normalize_cache_retention,
    parse_custom_headers,
    parse_provider_headers,
)
from app.ai.stream import HttpModelProvider, build_wire_request
from app.ai.types import (
    LLMMessage,
    StreamEnd,
    StreamError,
    ToolCallBlock,
)
from app.core.config import settings


def _sample_config(**overrides: object) -> AIConfig:
    config = AIConfig(
        llm_provider="openai",
        llm_base_url="https://api.example.com/v1",
        llm_model="gpt-4o",
        llm_api_key="test-key",
        llm_temperature=0.1,
        llm_max_tokens=4096,
        embedding_provider="hash",
        embedding_base_url="",
        embedding_model="hash-1024",
        embedding_api_key="",
        embedding_dim=1024,
    )
    return replace(config, **overrides)


class _RecordingClient:
    """记录构造参数的假 httpx 客户端。"""

    instances: list[_RecordingClient] = []

    def __init__(self, **kwargs: object) -> None:
        self.kwargs = dict(kwargs)
        self.is_closed = False
        type(self).instances.append(self)

    async def aclose(self) -> None:
        self.is_closed = True


def test_global_client_applies_proxy_trust_env_and_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """代理、trust_env 与超时来自 Settings 并作用到全局客户端。"""
    from app.ai import http as ai_http

    _RecordingClient.instances.clear()
    monkeypatch.setattr(settings, "llm_proxy_url", "http://127.0.0.1:7890")
    monkeypatch.setattr(settings, "llm_trust_env_proxy", False)
    monkeypatch.setattr(settings, "llm_http_timeout_s", 42.0)
    monkeypatch.setattr(ai_http.httpx, "AsyncClient", _RecordingClient)

    client = get_http_client()

    assert client.kwargs["proxy"] == "http://127.0.0.1:7890"
    assert client.kwargs["trust_env"] is False
    assert client.kwargs["timeout"] == 42.0


def test_global_client_defaults_trust_env_and_has_no_explicit_proxy(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.ai import http as ai_http

    _RecordingClient.instances.clear()
    monkeypatch.setattr(settings, "llm_proxy_url", "")
    monkeypatch.setattr(settings, "llm_trust_env_proxy", True)
    monkeypatch.setattr(settings, "llm_http_timeout_s", 120.0)
    monkeypatch.setattr(ai_http.httpx, "AsyncClient", _RecordingClient)

    client = get_http_client()

    assert client.kwargs["proxy"] is None
    assert client.kwargs["trust_env"] is True
    assert client.kwargs["timeout"] == 120.0


class _SlowStreamResponse:
    """先给一条数据、随后长时间无数据的假 SSE 响应。"""

    def __init__(self, lines: list[str], stall_s: float = 0.3) -> None:
        self._lines = lines
        self._stall_s = stall_s
        self.status_code = 200
        self.headers: dict[str, str] = {}

    async def __aenter__(self) -> _SlowStreamResponse:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def aread(self) -> bytes:
        return b""

    async def aiter_lines(self):
        yield self._lines[0]
        await asyncio.sleep(self._stall_s)
        for line in self._lines[1:]:
            yield line


class _SlowStreamClient:
    def __init__(self, response: _SlowStreamResponse) -> None:
        self._response = response

    def stream(self, *_args: object, **_kwargs: object) -> _SlowStreamResponse:
        return self._response


@pytest.mark.asyncio
async def test_stream_idle_timeout_interrupts_with_retryable_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """流式读取超过 idle 阈值即中断，并归类为可重试错误。"""
    first = "data: " + json.dumps({"choices": [{"delta": {"content": "先"}}]})
    response = _SlowStreamResponse([first, "data: [DONE]"], stall_s=0.3)
    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _SlowStreamClient(response))
    provider = HttpModelProvider(_sample_config(llm_stream_idle_timeout_s=0.05))

    events = [
        ev
        async for ev in provider.stream(
            [LLMMessage(role="user", content="hi")],
            system_prompt="SYS",
        )
    ]

    errors = [ev for ev in events if isinstance(ev, StreamError)]
    assert errors, "空闲超时应产生 StreamError"
    assert errors[0].retryable is True
    assert "idle" in errors[0].error
    assert not any(isinstance(ev, StreamEnd) for ev in events)


@pytest.mark.asyncio
async def test_stream_idle_timeout_disabled_keeps_long_pauses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """idle=0 时不启用独立看门狗，慢流仍能正常结束。"""
    first = "data: " + json.dumps({"choices": [{"delta": {"content": "先"}}]})
    response = _SlowStreamResponse([first, "data: [DONE]"], stall_s=0.05)
    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _SlowStreamClient(response))
    provider = HttpModelProvider(_sample_config(llm_stream_idle_timeout_s=0.0))

    events = [
        ev
        async for ev in provider.stream(
            [LLMMessage(role="user", content="hi")], system_prompt="SYS"
        )
    ]

    assert any(isinstance(ev, StreamEnd) for ev in events)
    assert not any(isinstance(ev, StreamError) for ev in events)


def test_merge_headers_is_case_insensitive_and_last_wins() -> None:
    merged = merge_headers(
        {"Authorization": "Bearer preset", "X-Keep": "1"},
        {"authorization": "Bearer user"},
        {"X-Provider": "p"},
    )
    assert merged["authorization"] == "Bearer user"
    assert "Authorization" not in merged
    assert merged["X-Keep"] == "1"
    assert merged["X-Provider"] == "p"


def test_custom_headers_merge_order_preset_user_auth() -> None:
    """合并顺序：预设 < 全局 < provider < profile < 鉴权头。"""
    cfg = _sample_config(
        llm_provider="nvidia",
        llm_custom_headers={
            "X-Global": "global",
            "X-Override": "global",
            "authorization": "Bearer custom",
        },
        llm_provider_headers={
            "nvidia": {"X-Provider": "provider", "X-Override": "provider"},
            "profile-1": {"X-Profile": "profile", "X-Override": "profile"},
        },
        llm_profile_id="profile-1",
    )

    _url, headers, _payload = build_wire_request(
        protocol="openai",
        config=cfg,
        model=cfg.llm_model,
        messages=[LLMMessage(role="user", content="hi")],
        system_prompt="SYS",
        auth_headers={"Authorization": "Bearer auth"},
    )

    assert headers["NVCF-POLL-SECONDS"] == "3600"  # 供应商预设
    assert headers["X-Global"] == "global"
    assert headers["X-Provider"] == "provider"
    assert headers["X-Profile"] == "profile"
    assert headers["X-Override"] == "profile"  # profile 级最具体
    assert headers["Authorization"] == "Bearer auth"  # 鉴权头最后合并
    assert "authorization" not in headers


def test_resolve_custom_headers_handles_missing_config_attrs() -> None:
    assert resolve_custom_headers(object()) == {}
    cfg = _sample_config(llm_custom_headers={"X-A": "1"})
    assert resolve_custom_headers(cfg) == {"X-A": "1"}


def test_parse_custom_headers_filters_unsafe_entries() -> None:
    parsed = parse_custom_headers(
        json.dumps(
            {
                "X-Ok": "1",
                "bad name": "x",
                "Host": "evil",
                "Content-Length": "10",
                "X-Newline": "a\nb",
                "X-Empty": "   ",
            }
        )
    )
    assert parsed == {"X-Ok": "1"}
    assert parse_custom_headers("not json") == {}
    assert parse_custom_headers("[]") == {}


def test_parse_provider_headers_ignores_invalid_values() -> None:
    parsed = parse_provider_headers(
        json.dumps({"p1": {"X-A": "1"}, "p2": "nope", "": {"X-B": "2"}})
    )
    assert parsed == {"p1": {"X-A": "1"}}


def test_normalize_cache_retention() -> None:
    assert normalize_cache_retention("LONG") == "long"
    assert normalize_cache_retention("1h") == "short"
    assert normalize_cache_retention(None) == "short"


def test_env_config_reads_outbound_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "llm_stream_idle_timeout_s", 12.5)
    monkeypatch.setattr(settings, "llm_custom_headers", '{"X-A": "1"}')
    monkeypatch.setattr(settings, "llm_provider_headers", '{"p1": {"X-B": "2"}}')
    monkeypatch.setattr(settings, "llm_cache_retention", "long")

    cfg = env_config()

    assert cfg.llm_stream_idle_timeout_s == 12.5
    assert cfg.llm_custom_headers == {"X-A": "1"}
    assert cfg.llm_provider_headers == {"p1": {"X-B": "2"}}
    assert cfg.llm_cache_retention == "long"


def test_sanitize_lone_surrogates_replaces_unpaired_units() -> None:
    assert sanitize_lone_surrogates("a\ud800b") == "a�b"
    assert sanitize_lone_surrogates("a\udc00b") == "a�b"
    assert sanitize_lone_surrogates("\ud800\ud800") == "��"
    # 合法代理对折叠为对应 Unicode 码点。
    assert sanitize_lone_surrogates("😀") == "\U0001f600"
    assert sanitize_lone_surrogates("正常文本") == "正常文本"


def test_sanitize_outbound_text_walks_nested_payload() -> None:
    payload = {
        "system": "sys\ud800",
        "messages": [
            {"role": "user", "content": "u\udc00"},
            {"tool": {"arguments": '{"path": "a\ud800.py"}'}},
        ],
        "count": 3,
    }
    cleaned = sanitize_outbound_text(payload)
    assert cleaned["system"] == "sys�"
    assert cleaned["messages"][0]["content"] == "u�"
    assert "\ud800" not in cleaned["messages"][1]["tool"]["arguments"]
    assert cleaned["count"] == 3


def test_build_wire_request_sanitizes_system_messages_and_tool_arguments() -> None:
    surrogate_id = "call_\ud800"
    tool = ToolCallBlock(
        id=surrogate_id,
        name="write_file",
        arguments={"path": "a\ud800.py"},
        raw_arguments='{"path": "a\ud800.py"}',
    )
    messages = [
        LLMMessage(role="user", content="hi\udc00"),
        LLMMessage(role="assistant", content="", tool_calls=(tool,)),
    ]

    _url, _headers, payload = build_wire_request(
        protocol="openai",
        config=_sample_config(),
        model="gpt-4o",
        messages=messages,
        system_prompt="sys\ud800",
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "write_file",
                    "description": "desc\ud800",
                    "parameters": {"type": "object"},
                },
            }
        ],
    )

    assert payload["messages"][0]["content"] == "sys�"
    assert payload["messages"][1]["content"] == "hi�"
    call = payload["messages"][2]["tool_calls"][0]
    assert "\ud800" not in call["id"]
    assert "\ud800" not in call["function"]["arguments"]
    assert payload["tools"][0]["function"]["description"] == "desc�"


def test_protocols_build_request_sanitizes_and_merges_custom_headers() -> None:
    from app.ai.protocols import build_request

    wire = build_request(
        "openai",
        base_url="https://api.example.com/v1",
        api_key="test-key",
        model="gpt-4o",
        messages=[{"role": "user", "content": "hi\ud800"}],
        temperature=0.0,
        max_tokens=128,
        stream=True,
        auth_headers={"Authorization": "Bearer auth"},
        custom_headers={"X-Custom": "1", "Authorization": "Bearer custom"},
    )

    assert wire.headers["X-Custom"] == "1"
    assert wire.headers["Authorization"] == "Bearer auth"
    assert "authorization" not in wire.headers
    assert wire.payload["messages"][0]["content"] == "hi�"


def test_anthropic_configured_auth_is_not_suppressed_by_custom_headers() -> None:
    """用户自定义鉴权头不得抑制配置中的密钥；凭证头仍最高优先。"""
    cfg = _sample_config(
        llm_provider="anthropic",
        llm_protocol="anthropic",
        llm_api_key="configured-key",
        llm_custom_headers={
            "x-api-key": "custom-key",
            "Authorization": "Bearer custom",
        },
    )

    _url, headers, _payload = build_wire_request(
        protocol="anthropic",
        config=cfg,
        model="claude-sonnet-4-5",
        messages=[LLMMessage(role="user", content="hi")],
        system_prompt="SYS",
    )
    assert headers["x-api-key"] == "configured-key"

    _url, oauth_headers, _payload = build_wire_request(
        protocol="anthropic",
        config=cfg,
        model="claude-sonnet-4-5",
        messages=[LLMMessage(role="user", content="hi")],
        system_prompt="SYS",
        auth_headers={"x-api-key": "credential-key"},
    )
    assert oauth_headers["x-api-key"] == "credential-key"


def test_redact_url_credentials_masks_userinfo() -> None:
    raw = "proxy error: http://alice:secret@proxy.local:8080 refused"
    redacted = redact_url_credentials(raw)
    assert "alice" not in redacted
    assert "dummy-pw" not in redacted
    assert "http://***@proxy.local:8080" in redacted
    # 无账密的 URL 原样保留。
    assert redact_url_credentials("http://127.0.0.1:7890") == "http://127.0.0.1:7890"


def test_redact_url_credentials_masks_empty_username_userinfo() -> None:
    """用户名可空的 userinfo（http://:dummy-pw@host）与无密码账号同样脱敏。"""
    redacted = redact_url_credentials("proxy error: http://:dummy-pw@proxy.local:8080 refused")
    assert "dummy-pw" not in redacted
    assert "http://***@proxy.local:8080" in redacted
    assert (
        redact_url_credentials("socks5://bob@proxy.local:1080") == "socks5://***@proxy.local:1080"
    )


def test_redact_url_credentials_long_text_completes_quickly() -> None:
    """长字母串不得触发 O(n²) 回溯：旧正则 128 KB 需十余秒、2 MiB 超过 180s。"""
    blob = "Z" * (1024 * 1024)
    started = time.perf_counter()
    cleaned = redact_url_credentials(blob)
    elapsed = time.perf_counter() - started
    assert cleaned == blob
    # 新实现 2 MiB 约 15ms；阈值放宽到 1s，避免 CI 抖动误报。
    assert elapsed < 1.0


def test_invalid_proxy_url_falls_back_without_leaking_credentials(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """非法代理 URL 不得让 get_http_client 崩溃，告警中的账密必须脱敏。"""
    from app.ai import http as ai_http

    _RecordingClient.instances.clear()
    caplog.set_level(logging.WARNING, logger="app.ai.http")
    monkeypatch.setattr(
        settings,
        "llm_proxy_url",
        "http://alice:secret@[::1",
    )
    monkeypatch.setattr(ai_http.httpx, "AsyncClient", _RecordingClient)

    client = get_http_client()

    assert client.kwargs["proxy"] is None
    assert "dummy-pw" not in caplog.text
    assert "alice" not in caplog.text


def test_proxy_client_construction_failure_falls_back_and_masks(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """httpx 构造期抛错（如缺少 socks 依赖）时回退直连，不泄露代理账密。"""
    from app.ai import http as ai_http

    class _FailingClient:
        def __init__(self, **kwargs: object) -> None:
            if kwargs.get("proxy"):
                raise ValueError(f"cannot init proxy {kwargs['proxy']}")
            self.kwargs = dict(kwargs)
            self.is_closed = False

        async def aclose(self) -> None:
            self.is_closed = True

    caplog.set_level(logging.WARNING, logger="app.ai.http")
    monkeypatch.setattr(
        settings,
        "llm_proxy_url",
        "http://alice:secret@127.0.0.1:7890",
    )
    monkeypatch.setattr(settings, "llm_trust_env_proxy", True)
    monkeypatch.setattr(ai_http.httpx, "AsyncClient", _FailingClient)

    client = get_http_client()

    assert "proxy" not in client.kwargs
    # 代理构造失败往往源于非法 env 代理：回退直连必须忽略环境代理，避免继续 500。
    assert client.kwargs["trust_env"] is False
    assert "dummy-pw" not in caplog.text
    assert "***@127.0.0.1:7890" in caplog.text


@pytest.mark.asyncio
async def test_gateway_stream_error_redacts_proxy_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.ai import http as ai_http

    class _ProxyFailingClient:
        is_closed = False

        def stream(self, *args: object, **kwargs: object):
            raise httpx.ProxyError("proxy http://alice:secret@proxy.local:8080 refused")

    monkeypatch.setattr(ai_http, "_client", _ProxyFailingClient())
    gateway = LLMGateway(_sample_config(), credential_provider=NoAuthProvider())

    with pytest.raises(AppError) as excinfo:
        _ = [event async for event in gateway.stream([{"role": "user", "content": "hi"}])]

    message = excinfo.value.message
    assert "dummy-pw" not in message
    assert "alice" not in message
    assert "http://***@proxy.local:8080" in message


class _GatewaySlowResponse:
    """先产出一条内容，随后长时间无数据的假 SSE 响应。"""

    def __init__(self, stall_s: float = 0.3) -> None:
        self._stall_s = stall_s
        self.status_code = 200
        self.headers: dict[str, str] = {}

    async def __aenter__(self) -> _GatewaySlowResponse:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def aread(self) -> bytes:
        return b""

    async def aiter_lines(self):
        yield 'data: {"choices":[{"delta":{"content":"先"}}]}'
        await asyncio.sleep(self._stall_s)
        yield "data: [DONE]"


class _GatewaySlowClient:
    def __init__(self, response: _GatewaySlowResponse) -> None:
        self._response = response

    def stream(self, *args: object, **kwargs: object) -> _GatewaySlowResponse:
        return self._response


@pytest.mark.asyncio
async def test_gateway_stream_applies_idle_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.ai import http as ai_http

    monkeypatch.setattr(
        ai_http,
        "_client",
        _GatewaySlowClient(_GatewaySlowResponse(stall_s=0.3)),
    )
    gateway = LLMGateway(
        _sample_config(llm_stream_idle_timeout_s=0.05),
        credential_provider=NoAuthProvider(),
    )

    with pytest.raises(AppError) as excinfo:
        _ = [event async for event in gateway.stream([{"role": "user", "content": "hi"}])]

    assert "idle" in excinfo.value.message


@pytest.mark.asyncio
async def test_gateway_stream_with_tools_applies_idle_timeout_after_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.ai import http as ai_http

    monkeypatch.setattr(
        ai_http,
        "_client",
        _GatewaySlowClient(_GatewaySlowResponse(stall_s=0.3)),
    )
    gateway = LLMGateway(
        _sample_config(llm_stream_idle_timeout_s=0.05),
        credential_provider=NoAuthProvider(),
    )

    events: list[tuple[str, object]] = []
    with pytest.raises(AppError) as excinfo:
        async for event in gateway.stream_with_tools(
            [{"role": "user", "content": "run"}],
            tools=[
                {
                    "type": "function",
                    "function": {"name": "list_dir", "parameters": {"type": "object"}},
                }
            ],
        ):
            events.append(event)

    assert events[0] == ("content", "先")
    assert "idle" in excinfo.value.message


def test_custom_headers_from_direct_config_are_validated() -> None:
    """非 env 解析路径构造的 AIConfig 也要过滤非法请求头。"""
    cfg = _sample_config(
        llm_custom_headers={
            "Host": "evil",
            "bad name": "x",
            "X-Newline": "a\nb",
            "X-Ok": "1",
        },
        llm_provider_headers={
            "openai": {"Content-Length": "10", "X-Provider": "2"},
        },
    )
    assert resolve_custom_headers(cfg) == {"X-Ok": "1", "X-Provider": "2"}


def test_protocols_build_request_validates_direct_custom_headers() -> None:
    from app.ai.protocols import build_request

    wire = build_request(
        "openai",
        base_url="https://api.example.com/v1",
        api_key="test-key",
        model="gpt-4o",
        messages=[{"role": "user", "content": "hi"}],
        temperature=0.0,
        max_tokens=64,
        stream=True,
        custom_headers={"Host": "evil", "bad name": "x", "X-Ok": "1"},
    )

    assert wire.headers["X-Ok"] == "1"
    assert "Host" not in wire.headers
    assert "bad name" not in wire.headers


def test_wire_url_is_sanitized_in_both_request_builders() -> None:
    from app.ai.protocols import build_request

    cfg = _sample_config(llm_base_url="https://api.example.com/v1\ud800")

    url, _headers, _payload = build_wire_request(
        protocol="openai",
        config=cfg,
        model="gpt-4o",
        messages=[LLMMessage(role="user", content="hi")],
        system_prompt="SYS",
    )
    assert "\ud800" not in url
    assert "�" in url

    wire = build_request(
        "openai",
        base_url="https://api.example.com/v1\ud800",
        api_key="test-key",
        model="gpt-4o",
        messages=[{"role": "user", "content": "hi"}],
        temperature=0.0,
        max_tokens=128,
        stream=True,
    )
    assert "\ud800" not in wire.url
    assert "�" in wire.url
