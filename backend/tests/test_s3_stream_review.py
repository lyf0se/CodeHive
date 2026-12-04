"""S3 二次审查回归：推理回放、跨协议载荷、鉴权头、1h 缓存 beta 与 SSE 边界。"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace

import httpx
import pytest

from app.agent.pipeline import convert_to_llm
from app.ai.capabilities import ModelCapabilities
from app.ai.runtime import AIConfig
from app.ai.stream import (
    HttpModelProvider,
    _to_anthropic_messages,
    _to_openai_messages,
    _to_responses_input,
    build_wire_request,
    redact_url_credentials,
)
from app.ai.types import (
    AgentMessage,
    LLMMessage,
    StreamEnd,
    StreamError,
    TextBlock,
    ThinkingBlock,
)


def _sample_config(
    protocol: str = "openai",
    model: str = "gpt-5",
    **overrides: object,
) -> AIConfig:
    config = AIConfig(
        llm_provider="anthropic" if protocol == "anthropic" else "openai",
        llm_base_url="https://api.example.com/v1",
        llm_model=model,
        llm_api_key="test-key",
        llm_protocol=protocol,
        llm_temperature=0.1,
        llm_max_tokens=4096,
        embedding_provider="hash",
        embedding_base_url="",
        embedding_model="hash-1024",
        embedding_api_key="",
        embedding_dim=1024,
    )
    return replace(config, **overrides)


def _caps(
    *,
    reasoning: bool = True,
    cache: bool = True,
    long_ttl: int = 0,
    thinking_map: dict[str, str | None] | None = None,
    supported_levels: tuple[str, ...] | None = None,
) -> ModelCapabilities:
    return ModelCapabilities(
        context_window=200_000,
        max_output_tokens=16_384,
        supports_prompt_cache=cache,
        is_reasoning_model=reasoning,
        supports_parallel_tool_calls=True,
        supported_thinking_levels=supported_levels
        or ("off", "minimal", "low", "medium", "high", "max"),
        thinking_level_map=thinking_map,
        prompt_cache_ttl_short_s=300 if cache else 0,
        prompt_cache_ttl_long_s=long_ttl,
    )


class _FakeStreamResponse:
    def __init__(self, lines: list[str], status_code: int = 200) -> None:
        self._lines = lines
        self.status_code = status_code
        self.headers: dict[str, str] = {}

    async def __aenter__(self) -> _FakeStreamResponse:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def aread(self) -> bytes:
        return b""

    async def aiter_lines(self):
        for line in self._lines:
            yield line


class _FakeClient:
    def __init__(self, lines: list[str]) -> None:
        self._lines = lines

    def stream(self, *_args: object, **_kwargs: object) -> _FakeStreamResponse:
        return _FakeStreamResponse(self._lines)


def _sse(*events: dict[str, object]) -> list[str]:
    return ["data: " + json.dumps(event, ensure_ascii=False) for event in events]


async def _collect(config: AIConfig, monkeypatch: pytest.MonkeyPatch, *, lines, **kwargs):
    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _FakeClient(lines))
    provider = HttpModelProvider(config)
    return [
        event
        async for event in provider.stream(
            [LLMMessage(role="user", content="hi")], system_prompt="SYS", **kwargs
        )
    ]


# ----------------------------------------------------------------- P0-2 Responses 推理回放


def test_responses_reasoning_item_summary_always_present() -> None:
    """reasoning 项即使没有可读摘要也必须显式下发 summary=[]，否则上游 400。"""
    encrypted_only = ThinkingBlock(thinking="", encrypted_content="enc-blob", reasoning_id="rs_1")
    items = _to_responses_input(
        [LLMMessage(role="assistant", content="", thinking_blocks=(encrypted_only,))]
    )

    assert items == [
        {
            "type": "reasoning",
            "id": "rs_1",
            "encrypted_content": "enc-blob",
            "summary": [],
        }
    ]

    with_summary = _to_responses_input(
        [
            LLMMessage(
                role="assistant",
                content="",
                thinking_blocks=(ThinkingBlock(thinking="摘要", encrypted_content="enc"),),
            )
        ]
    )
    assert with_summary[0]["summary"] == [{"type": "summary_text", "text": "摘要"}]


def test_responses_request_is_stateless_and_asks_for_encrypted_reasoning() -> None:
    cfg = _sample_config("responses", "gpt-5")
    _url, _headers, payload = build_wire_request(
        protocol="responses",
        config=cfg,
        model="gpt-5",
        messages=[LLMMessage(role="user", content="hi")],
        system_prompt="SYS",
        capabilities=_caps(),
        thinking_level="high",
    )

    assert payload["store"] is False
    assert payload["include"] == ["reasoning.encrypted_content"]


def test_responses_include_when_model_cannot_disable_thinking() -> None:
    """clamped=off 但映射到具体档位（不可关闭思考）时仍必须索取加密推理。"""
    caps = _caps(
        supported_levels=("off", "low", "high"),
        thinking_map={"off": "low", "low": "low", "high": "high"},
    )
    _url, _headers, payload = build_wire_request(
        protocol="responses",
        config=_sample_config("responses", "gpt-5"),
        model="gpt-5",
        messages=[LLMMessage(role="user", content="hi")],
        system_prompt="SYS",
        capabilities=caps,
        thinking_level="off",
    )

    assert payload["reasoning"]["effort"] == "low"
    assert payload["include"] == ["reasoning.encrypted_content"]


def test_responses_include_absent_when_mapped_thinking_is_none() -> None:
    caps = _caps(
        supported_levels=("off", "high"),
        thinking_map={"off": "none", "high": "high"},
    )
    _url, _headers, payload = build_wire_request(
        protocol="responses",
        config=_sample_config("responses", "gpt-5"),
        model="gpt-5",
        messages=[LLMMessage(role="user", content="hi")],
        system_prompt="SYS",
        capabilities=caps,
        thinking_level="off",
    )

    assert payload["reasoning"] == {"effort": "none"}
    assert "include" not in payload


# ----------------------------------------------------------------- P0-3 跨协议推理载荷


def test_pipeline_missing_protocol_metadata_strips_reasoning_conservatively() -> None:
    """源消息缺少 protocol 元数据时无法确认可回放性，必须按跨模型剥离。"""
    message = AgentMessage(
        role="assistant",
        blocks=[
            ThinkingBlock(thinking="秘密思维", signature="sig-old"),
            TextBlock(text="答案"),
        ],
        metadata={"provider": "deepseek", "model": "deepseek-reasoner"},
    )

    converted = convert_to_llm(
        [message],
        target_provider="deepseek",
        target_model="deepseek-reasoner",
        target_protocol="openai",
    )

    assistant = converted[0]
    assert assistant.reasoning_content == ""
    assert assistant.thinking_blocks == ()
    assert assistant.thinking_signature == ""
    assert assistant.content == "答案"

    # 仅含思考文本且无 protocol 的历史消息：降级为可见正文，不丢上下文。
    thinking_only = AgentMessage(
        role="assistant",
        blocks=[ThinkingBlock(thinking="只有思考", signature="sig-old")],
        metadata={"provider": "deepseek", "model": "deepseek-reasoner"},
    )
    fallback = convert_to_llm(
        [thinking_only],
        target_provider="deepseek",
        target_model="deepseek-reasoner",
        target_protocol="openai",
    )
    assert fallback[0].content == "只有思考"
    assert fallback[0].reasoning_content == ""


def test_pipeline_cross_protocol_strips_incompatible_payloads() -> None:
    redacted = ThinkingBlock(thinking="", redacted=True, redacted_data="opaque")
    encrypted = ThinkingBlock(thinking="摘要", encrypted_content="enc", reasoning_id="rs_1")
    message = AgentMessage(
        role="assistant",
        blocks=[redacted, encrypted, TextBlock(text="答案")],
        metadata={
            "provider": "anthropic",
            "model": "claude-sonnet-4-5",
            "protocol": "anthropic",
        },
    )

    # Anthropic -> OpenAI Chat：redacted/signature/encrypted 全部不属于目标协议。
    openai_converted = convert_to_llm(
        [message],
        target_provider="anthropic",
        target_model="claude-sonnet-4-5",
        target_protocol="openai",
    )
    assert openai_converted[0].thinking_blocks == ()
    assert openai_converted[0].content == "答案"


def test_redacted_only_assistant_never_becomes_empty_openai_message() -> None:
    """仅含 redacted_thinking 的 assistant 不得变成 content=None 的空消息。"""
    message = AgentMessage(
        role="assistant",
        blocks=[ThinkingBlock(thinking="", redacted=True, redacted_data="opaque")],
        metadata={
            "provider": "anthropic",
            "model": "claude-sonnet-4-5",
            "protocol": "anthropic",
        },
    )

    converted = convert_to_llm(
        [message],
        target_provider="openai",
        target_model="gpt-4o",
        target_protocol="openai",
    )
    assert converted == []

    # 直接构造 LLMMessage 时，编码层也必须拒绝空 assistant 消息。
    wire = _to_openai_messages(
        [
            LLMMessage(
                role="assistant",
                content="",
                thinking_blocks=(
                    ThinkingBlock(thinking="", redacted=True, redacted_data="opaque"),
                ),
            )
        ],
        system_prompt="",
    )
    assert wire == []


def test_anthropic_thinking_blocks_are_strictly_prefixed() -> None:
    """同一 assistant 消息内 thinking 必须全部位于 text 之前。"""
    converted = _to_anthropic_messages(
        [
            LLMMessage(role="user", content="问"),
            LLMMessage(
                role="assistant",
                content="答案",
                thinking_blocks=(
                    ThinkingBlock(thinking="无签名思考"),
                    ThinkingBlock(thinking="有签名思考", signature="sig-1"),
                ),
            ),
        ]
    )

    blocks = converted[1]["content"]
    assert [block["type"] for block in blocks] == ["thinking", "text", "text"]
    assert blocks[0] == {"type": "thinking", "thinking": "有签名思考", "signature": "sig-1"}
    assert blocks[1]["text"].startswith("<thinking>")


@pytest.mark.asyncio
async def test_stream_end_metadata_records_protocol(monkeypatch: pytest.MonkeyPatch) -> None:
    lines = _sse(
        {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "答"}},
        {"type": "message_delta", "delta": {"stop_reason": "end_turn"}},
    )
    events = await _collect(
        _sample_config("anthropic", "claude-sonnet-4-5"), monkeypatch, lines=lines
    )

    end = next(event for event in events if isinstance(event, StreamEnd))
    assert end.message.metadata["protocol"] == "anthropic"


# ----------------------------------------------------------------- P1-11 鉴权头合并


def test_credential_headers_clear_conflicting_custom_auth_headers() -> None:
    cfg = _sample_config(
        llm_api_key="configured-key",
        llm_custom_headers={
            "Authorization": "Bearer custom",
            "x-api-key": "custom-key",
            "X-Keep": "1",
        },
    )

    _url, headers, _payload = build_wire_request(
        protocol="anthropic",
        config=cfg,
        model="claude-sonnet-4-5",
        messages=[LLMMessage(role="user", content="hi")],
        system_prompt="SYS",
        auth_headers={"Authorization": "Bearer oauth-token"},
    )
    assert headers["Authorization"] == "Bearer oauth-token"
    assert "x-api-key" not in headers  # 自定义 x-api-key 必须在合并真实凭证前清理
    assert headers["X-Keep"] == "1"

    # 静态 api_key 模式同样清理自定义鉴权头，避免两套鉴权并存。
    _url, static_headers, _payload = build_wire_request(
        protocol="anthropic",
        config=cfg,
        model="claude-sonnet-4-5",
        messages=[LLMMessage(role="user", content="hi")],
        system_prompt="SYS",
    )
    assert static_headers["x-api-key"] == "configured-key"
    assert "Authorization" not in static_headers


@pytest.mark.parametrize("protocol", ["openai", "responses", "anthropic"])
def test_auth_type_none_strips_custom_auth_headers(protocol: str) -> None:
    cfg = _sample_config(
        protocol,
        llm_auth_type="none",
        llm_api_key="static-should-not-be-sent",
        llm_custom_headers={
            "Authorization": "Bearer custom",
            "x-api-key": "custom-key",
        },
    )
    _url, headers, _payload = build_wire_request(
        protocol=protocol,
        config=cfg,
        model="gpt-4o" if protocol != "anthropic" else "claude-sonnet-4-5",
        messages=[LLMMessage(role="user", content="hi")],
        system_prompt="SYS",
    )

    assert "Authorization" not in headers
    assert "authorization" not in headers
    assert "x-api-key" not in headers


@pytest.mark.parametrize("protocol", ["openai", "responses"])
def test_oauth_without_auth_headers_never_sends_static_key(protocol: str) -> None:
    """OAuth 模式下凭证提供器未给出 auth_headers 时，不得回退发送静态 Key。"""
    cfg = _sample_config(
        protocol,
        llm_auth_type="oauth",
        llm_api_key="static-should-not-be-sent",
    )
    _url, headers, _payload = build_wire_request(
        protocol=protocol,
        config=cfg,
        model="gpt-5",
        messages=[LLMMessage(role="user", content="hi")],
        system_prompt="SYS",
        auth_headers={},
    )

    assert "Authorization" not in headers
    assert "x-api-key" not in headers


# ----------------------------------------------------------------- P1-9 1h 缓存 beta


def _long_cache_cfg(base_url: str) -> AIConfig:
    return _sample_config(
        "anthropic",
        "claude-sonnet-4-5",
        llm_base_url=base_url,
        llm_cache_retention="long",
    )


def test_anthropic_one_hour_ttl_adds_beta_only_for_official_endpoint() -> None:
    caps = _caps(long_ttl=3600)
    messages = [LLMMessage(role="user", content="hi", cache_breakpoint=True)]

    _url, official_headers, payload = build_wire_request(
        protocol="anthropic",
        config=_long_cache_cfg("https://api.anthropic.com"),
        model="claude-sonnet-4-5",
        messages=messages,
        system_prompt="SYS",
        capabilities=caps,
        tool_choice=None,
    )
    assert payload["messages"][0]["content"][-1]["cache_control"]["ttl"] == "1h"
    assert official_headers["anthropic-beta"] == "extended-cache-ttl-2025-04-11"

    # 第三方兼容代理：即使同样下发 ttl=1h，也不加官方 beta 标记。
    _url, proxy_headers, proxy_payload = build_wire_request(
        protocol="anthropic",
        config=_long_cache_cfg("https://proxy.example.com/anthropic"),
        model="claude-sonnet-4-5",
        messages=messages,
        system_prompt="SYS",
        capabilities=caps,
        tool_choice=None,
    )
    assert proxy_payload["messages"][0]["content"][-1]["cache_control"]["ttl"] == "1h"
    assert "anthropic-beta" not in proxy_headers

    # short 档未下发 1h TTL：官方端点也不加 beta。
    _url, short_headers, _payload = build_wire_request(
        protocol="anthropic",
        config=_sample_config("anthropic", "claude-sonnet-4-5"),
        model="claude-sonnet-4-5",
        messages=messages,
        system_prompt="SYS",
        capabilities=caps,
        tool_choice=None,
    )
    assert "anthropic-beta" not in short_headers


def test_anthropic_beta_preserves_existing_custom_beta_values() -> None:
    cfg = _long_cache_cfg("https://api.anthropic.com")
    cfg = replace(cfg, llm_custom_headers={"anthropic-beta": "other-beta"})
    _url, headers, _payload = build_wire_request(
        protocol="anthropic",
        config=cfg,
        model="claude-sonnet-4-5",
        messages=[LLMMessage(role="user", content="hi", cache_breakpoint=True)],
        system_prompt="SYS",
        capabilities=_caps(long_ttl=3600),
        tool_choice=None,
    )

    assert headers["anthropic-beta"] == "other-beta,extended-cache-ttl-2025-04-11"


# ----------------------------------------------------------------- P2 SSE 边界


@pytest.mark.asyncio
async def test_anthropic_content_block_start_initial_values_and_signature_only_block(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lines = _sse(
        {
            "type": "message_start",
            "message": {"model": "claude-sonnet-4-5", "usage": {"input_tokens": 10}},
        },
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {
                "type": "thinking",
                "thinking": "初始思考",
                "signature": "sig-initial",
            },
        },
        {
            "type": "content_block_delta",
            "index": 0,
            "delta": {"type": "thinking_delta", "thinking": "续写"},
        },
        {
            "type": "content_block_start",
            "index": 1,
            "content_block": {"type": "text", "text": "初始正文"},
        },
        {
            "type": "content_block_delta",
            "index": 1,
            "delta": {"type": "text_delta", "text": "续写正文"},
        },
        {
            "type": "content_block_start",
            "index": 2,
            "content_block": {"type": "text", "text": "", "signature": "sig-only"},
        },
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 5},
        },
    )
    events = await _collect(
        _sample_config("anthropic", "claude-sonnet-4-5"), monkeypatch, lines=lines
    )

    thinking_deltas = [
        event.delta for event in events if getattr(event, "kind", "") == "thinking_delta"
    ]
    assert thinking_deltas == ["初始思考", "续写"]

    end = next(event for event in events if isinstance(event, StreamEnd))
    blocks = end.message.blocks
    assert isinstance(blocks[0], ThinkingBlock)
    assert blocks[0].thinking == "初始思考续写"
    assert blocks[0].signature == "sig-initial"
    # 空文本 + 签名块不得被丢弃。
    assert isinstance(blocks[1], ThinkingBlock)
    assert blocks[1].thinking == ""
    assert blocks[1].signature == "sig-only"
    assert isinstance(blocks[2], TextBlock)
    assert blocks[2].text == "初始正文续写正文"


@pytest.mark.asyncio
async def test_signature_only_thinking_roundtrips_from_stream_to_anthropic_replay(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """端到端：流式解析出的空文本 + signature 块必须能原样回放到 Anthropic。"""
    lines = _sse(
        {
            "type": "message_start",
            "message": {"model": "claude-sonnet-4-5", "usage": {"input_tokens": 5}},
        },
        {
            "type": "content_block_start",
            "index": 0,
            "content_block": {"type": "text", "text": "", "signature": "sig-only"},
        },
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 0},
        },
    )
    events = await _collect(
        _sample_config("anthropic", "claude-sonnet-4-5"), monkeypatch, lines=lines
    )
    end = next(event for event in events if isinstance(event, StreamEnd))
    assert [(block.thinking, block.signature) for block in end.message.blocks] == [("", "sig-only")]

    llm_messages = convert_to_llm(
        [AgentMessage.user("问"), end.message],
        target_provider="anthropic",
        target_model="claude-sonnet-4-5",
        target_protocol="anthropic",
    )
    # Anthropic 目标下 signature-only 块必须保留，不能被 _filter_thinking_block 丢弃。
    assistant = llm_messages[-1]
    assert [(block.thinking, block.signature) for block in assistant.thinking_blocks] == [
        ("", "sig-only")
    ]

    replay = _to_anthropic_messages(llm_messages)
    assert replay[1]["content"] == [{"type": "thinking", "thinking": "", "signature": "sig-only"}]


class _TrackingLineIterator:
    """首行后长期无数据，并记录 aclose 是否被显式调用的行迭代器。"""

    def __init__(self, first_line: str) -> None:
        self._first_line = first_line
        self._served = False
        self.closed = False

    def __aiter__(self) -> _TrackingLineIterator:
        return self

    async def __anext__(self) -> str:
        if not self._served:
            self._served = True
            return self._first_line
        await asyncio.sleep(30)
        raise StopAsyncIteration

    async def aclose(self) -> None:
        self.closed = True


class _TrackingResponse:
    status_code = 200
    headers: dict[str, str] = {}

    def __init__(self, iterator: _TrackingLineIterator) -> None:
        self._iterator = iterator

    async def __aenter__(self) -> _TrackingResponse:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def aread(self) -> bytes:
        return b""

    def aiter_lines(self) -> _TrackingLineIterator:
        return self._iterator


class _TrackingClient:
    def __init__(self, response: _TrackingResponse) -> None:
        self._response = response

    def stream(self, *_args: object, **_kwargs: object) -> _TrackingResponse:
        return self._response


@pytest.mark.asyncio
async def test_stream_idle_timeout_explicitly_closes_line_iterator(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    first = "data: " + json.dumps({"choices": [{"delta": {"content": "先"}}]})
    iterator = _TrackingLineIterator(first)
    monkeypatch.setattr(
        "app.ai.stream.get_http_client", lambda: _TrackingClient(_TrackingResponse(iterator))
    )
    provider = HttpModelProvider(_sample_config(llm_stream_idle_timeout_s=0.05))

    events = [
        event
        async for event in provider.stream(
            [LLMMessage(role="user", content="hi")], system_prompt="SYS"
        )
    ]

    errors = [event for event in events if isinstance(event, StreamError)]
    assert errors and "idle" in errors[0].error
    assert iterator.closed is True


# ----------------------------------------------------------------- P1-12 脱敏与 header 兜底


def test_redact_url_credentials_masks_userinfo() -> None:
    text = (
        "proxy connect failed: http://alice:{{PASSWORD_9w1jz5kq}}@127.0.0.1:7890 "
        "and socks5://bob@proxy.local:1080; plain https://api.example.com/v1"
    )
    cleaned = redact_url_credentials(text)

    assert "alice" not in cleaned
    assert "{{PASSWORD_9w1jz5kq}}" not in cleaned
    assert "bob" not in cleaned
    assert "http://***@127.0.0.1:7890" in cleaned
    assert "socks5://***@proxy.local:1080" in cleaned
    assert "https://api.example.com/v1" in cleaned


class _FailingTransportClient:
    def stream(self, *_args: object, **_kwargs: object) -> None:
        raise httpx.ConnectError(
            "proxy error: http://alice:{{PASSWORD_9w1jz5kq}}@127.0.0.1:7890 refused"
        )


@pytest.mark.asyncio
async def test_transport_error_message_does_not_leak_proxy_credentials(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _FailingTransportClient())
    provider = HttpModelProvider(_sample_config())

    events = [
        event
        async for event in provider.stream(
            [LLMMessage(role="user", content="hi")], system_prompt="SYS"
        )
    ]

    errors = [event for event in events if isinstance(event, StreamError)]
    assert errors and errors[0].retryable is True
    assert "alice" not in errors[0].error
    assert "{{PASSWORD_9w1jz5kq}}" not in errors[0].error
    assert "***@" in errors[0].error


def test_build_wire_request_headers_are_ascii_encodable() -> None:
    """孤立代理对/非 ASCII 自定义头不得让 httpx 在编码请求头时崩溃。"""
    cfg = _sample_config(
        llm_custom_headers={
            "X-Bad": "bad\ud800header",
            "X-Cn": "中文",
        }
    )
    _url, headers, _payload = build_wire_request(
        protocol="openai",
        config=cfg,
        model="gpt-4o",
        messages=[LLMMessage(role="user", content="hi")],
        system_prompt="",
    )

    for key, value in headers.items():
        assert key.encode("ascii")
        assert value.encode("ascii")
    assert "\ud800" not in headers["X-Bad"]
    assert headers["X-Bad"].startswith("bad")
    assert "?" in headers["X-Bad"]
    # 真正交给 httpx 时也不应抛 UnicodeEncodeError。
    assert httpx.Headers(headers)["x-bad"].startswith("bad")


def test_protocols_build_request_headers_are_ascii_encodable() -> None:
    """protocols 构建器复用同一 ASCII 兜底，避免孤立代理对打到 httpx。"""
    from app.ai.protocols import build_request

    wire = build_request(
        "openai",
        base_url="https://api.example.com/v1",
        api_key="sk-test",
        model="gpt-4o",
        messages=[{"role": "user", "content": "hi"}],
        temperature=0.0,
        max_tokens=128,
        stream=True,
        custom_headers={"X-Bad": "bad\ud800header"},
    )

    assert "\ud800" not in wire.headers["X-Bad"]
    for key, value in wire.headers.items():
        assert key.encode("ascii")
        assert value.encode("ascii")
    assert httpx.Headers(wire.headers)["x-bad"].startswith("bad")
