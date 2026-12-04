"""模型传输层测试：多协议载荷构建、Prompt Cache 断点、流解析与 XML 工具兜底。"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from app.ai.capabilities import ModelCapabilities
from app.ai.runtime import AIConfig
from app.ai.stream import (
    HttpModelProvider,
    _extract_xml_tool_calls,
    build_wire_request,
    clamp_max_tokens_to_context,
)
from app.ai.types import (
    LLMMessage,
    StreamEnd,
    StreamError,
    StreamStart,
    TextDelta,
    ThinkingDelta,
    ToolCallBlock,
    ToolCallEnd,
)


def _sample_config(protocol: str = "openai", model: str = "gpt-4o") -> AIConfig:
    return AIConfig(
        llm_provider="openai" if protocol != "anthropic" else "anthropic",
        llm_base_url="https://api.example.com/v1",
        llm_api_key="sk-test-123",
        llm_model=model,
        llm_protocol=protocol,
        llm_temperature=0.1,
        llm_max_tokens=4096,
        embedding_provider="hash",
        embedding_base_url="",
        embedding_model="hash-1024",
        embedding_api_key="",
        embedding_dim=1024,
    )


def test_explicit_small_max_tokens_passed_through_build_wire_request() -> None:
    """显式小正整数（缓存预热 max_tokens=1）不被 64 下限抬高。"""
    cfg = _sample_config("anthropic", "claude-sonnet-4-5")
    caps = ModelCapabilities(
        context_window=200_000,
        max_output_tokens=16384,
        supports_prompt_cache=True,
        is_reasoning_model=False,
        supports_parallel_tool_calls=True,
    )
    _url, _headers, payload = build_wire_request(
        protocol="anthropic",
        config=cfg,
        model=cfg.llm_model,
        messages=[LLMMessage(role="user", content="hi")],
        system_prompt="SYS",
        capabilities=caps,
        max_tokens=1,
    )
    assert payload["max_tokens"] == 1
    assert "thinking" not in payload

    caps_openai = ModelCapabilities(
        context_window=200_000,
        max_output_tokens=16384,
        supports_prompt_cache=True,
        is_reasoning_model=False,
        supports_parallel_tool_calls=True,
    )
    _url2, _headers2, payload2 = build_wire_request(
        protocol="openai",
        config=cfg,
        model=cfg.llm_model,
        messages=[LLMMessage(role="user", content="hi")],
        system_prompt="SYS",
        capabilities=caps_openai,
        max_tokens=1,
    )
    assert payload2["max_tokens"] == 1


def test_clamp_max_tokens_to_context_preserves_explicit_small_positive() -> None:
    assert clamp_max_tokens_to_context(200_000, 199_000, 1) == 1
    assert clamp_max_tokens_to_context(0, 0, 1) == 1
    # 自动解析的上限仍受 256 下限钳制（available <= 0 时取 min(requested, 256)）。
    assert clamp_max_tokens_to_context(200_000, 199_000, 512) == 256


def test_resolved_max_output_tokens_preserves_small_positive() -> None:
    cfg = _sample_config()
    provider = HttpModelProvider(cfg)
    caps = ModelCapabilities(
        context_window=200_000,
        max_output_tokens=8192,
        supports_prompt_cache=False,
        is_reasoning_model=False,
        supports_parallel_tool_calls=True,
    )
    assert provider._resolved_max_output_tokens(cfg, cfg.llm_model, caps, explicit=1) == 1
    assert provider._resolved_max_output_tokens(cfg, cfg.llm_model, caps, explicit=63) == 63
    assert provider._resolved_max_output_tokens(cfg, cfg.llm_model, caps, explicit=64) == 64
    assert provider._resolved_max_output_tokens(cfg, cfg.llm_model, caps) >= 64


def test_build_wire_request_anthropic_multi_cache_breakpoints() -> None:
    cfg = _sample_config("anthropic", "claude-sonnet-4-5")
    caps = ModelCapabilities(
        context_window=200_000,
        max_output_tokens=16384,
        supports_prompt_cache=True,
        is_reasoning_model=False,
        supports_parallel_tool_calls=True,
    )
    tools = [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "read",
                "parameters": {"type": "object"},
            },
        },
        {
            "type": "function",
            "function": {
                "name": "edit_file",
                "description": "edit",
                "parameters": {"type": "object"},
            },
        },
    ]
    msgs = [
        LLMMessage(role="user", content="u1", cache_breakpoint=True),
        LLMMessage(role="assistant", content="a1"),
        LLMMessage(role="user", content="u2"),
    ]
    url, headers, payload = build_wire_request(
        protocol="anthropic",
        config=cfg,
        model=cfg.llm_model,
        messages=msgs,
        system_prompt="SYS",
        tools=tools,
        capabilities=caps,
        temperature=0.0,
    )
    assert url == "https://api.example.com/v1/messages"
    assert headers["x-api-key"] == "sk-test-123"
    assert payload["system"][0]["cache_control"] == {"type": "ephemeral"}
    assert payload["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "cache_control" not in payload["tools"][0]
    assert payload["messages"][0]["content"][0]["cache_control"] == {"type": "ephemeral"}


def test_build_wire_request_strips_temperature_for_reasoning_model() -> None:
    cfg = _sample_config("openai", "deepseek-reasoner")
    caps = ModelCapabilities(
        context_window=128_000,
        max_output_tokens=16384,
        supports_prompt_cache=True,
        is_reasoning_model=True,
        supports_parallel_tool_calls=True,
    )
    url, _headers, payload = build_wire_request(
        protocol="openai",
        config=cfg,
        model=cfg.llm_model,
        messages=[LLMMessage(role="user", content="hi")],
        system_prompt="SYS",
        capabilities=caps,
        temperature=0.2,
    )
    assert url == "https://api.example.com/v1/chat/completions"
    assert "temperature" not in payload
    assert payload["stream_options"] == {"include_usage": True}


def test_build_wire_request_responses_protocol() -> None:
    cfg = _sample_config("responses", "gpt-5")
    url, _headers, payload = build_wire_request(
        protocol="responses",
        config=cfg,
        model=cfg.llm_model,
        messages=[
            LLMMessage(
                role="assistant",
                content="",
                tool_calls=(ToolCallBlock(id="c1", name="read_file", arguments={"path": "a.py"}),),
            ),
            LLMMessage(role="tool", tool_call_id="c1", tool_name="read_file", content="ok"),
        ],
        system_prompt="SYS",
    )
    assert url == "https://api.example.com/v1/responses"
    assert payload["instructions"] == "SYS"
    assert payload["input"][0]["type"] == "function_call"
    assert payload["input"][1]["type"] == "function_call_output"


def test_extract_xml_tool_calls_fallback() -> None:
    raw = '先读文件<tool_call name="read_file"><parameter name="path">app/main.py</parameter></tool_call>'
    cleaned, calls = _extract_xml_tool_calls(raw)
    assert cleaned == "先读文件"
    assert len(calls) == 1
    assert calls[0].name == "read_file"
    assert calls[0].arguments == {"path": "app/main.py"}


class _FakeStreamResponse:
    def __init__(
        self,
        lines: list[str],
        status_code: int = 200,
        headers: dict[str, str] | None = None,
    ) -> None:
        self._lines = lines
        self.status_code = status_code
        self.headers: dict[str, str] = dict(headers or {})

    async def __aenter__(self) -> _FakeStreamResponse:
        return self

    async def __aexit__(self, *args: object) -> None:
        return None

    async def aread(self) -> bytes:
        return b"error"

    async def aiter_lines(self):
        for line in self._lines:
            yield line


class _FakeAsyncClient:
    def __init__(self, lines: list[str]) -> None:
        self._lines = lines

    def stream(self, *_args: object, **_kwargs: object) -> _FakeStreamResponse:
        return _FakeStreamResponse(self._lines)


@pytest.mark.asyncio
async def test_http_model_provider_streams_openai_thinking_text_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sse_lines = [
        "data: " + json.dumps({"choices": [{"delta": {"reasoning_content": "先想"}}]}),
        "data: " + json.dumps({"choices": [{"delta": {"content": "你好"}}]}),
        "data: "
        + json.dumps(
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [
                                {
                                    "index": 0,
                                    "id": "call_1",
                                    "function": {"name": "read_file", "arguments": '{"path":'},
                                }
                            ]
                        }
                    }
                ]
            }
        ),
        "data: "
        + json.dumps(
            {
                "choices": [
                    {
                        "delta": {
                            "tool_calls": [{"index": 0, "function": {"arguments": '"a.py"}'}}]
                        },
                        "finish_reason": "tool_calls",
                    }
                ]
            }
        ),
        "data: "
        + json.dumps(
            {
                "choices": [],
                "usage": {
                    "prompt_tokens": 120,
                    "completion_tokens": 30,
                    "prompt_tokens_details": {"cached_tokens": 80},
                },
            }
        ),
        "data: [DONE]",
    ]
    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _FakeAsyncClient(sse_lines))

    provider = HttpModelProvider(_sample_config())
    events = [
        ev
        async for ev in provider.stream(
            [LLMMessage(role="user", content="hi")],
            system_prompt="SYS",
        )
    ]

    assert any(isinstance(e, StreamStart) for e in events)
    assert any(isinstance(e, ThinkingDelta) and e.delta == "先想" for e in events)
    assert any(isinstance(e, TextDelta) and e.delta == "你好" for e in events)
    assert any(isinstance(e, ToolCallEnd) and e.call.arguments == {"path": "a.py"} for e in events)
    end = [e for e in events if isinstance(e, StreamEnd)][0]
    assert end.usage.input_tokens == 40
    assert end.usage.cache_read_tokens == 80
    assert end.message.tool_calls()[0].name == "read_file"


def test_http_model_provider_max_output_tokens_matches_request_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = replace(
        _sample_config("openai", "gpt-4o"),
        llm_max_tokens=8192,
        llm_max_output_tokens=4096,
    )
    provider = HttpModelProvider(cfg)
    monkeypatch.setattr(provider, "model_for", lambda role=None: "gpt-4o")
    monkeypatch.setattr(
        provider,
        "capabilities_for",
        lambda role=None: ModelCapabilities(
            context_window=128_000,
            max_output_tokens=8192,
            supports_prompt_cache=True,
            is_reasoning_model=False,
            supports_parallel_tool_calls=True,
        ),
    )

    # provider 实际发送 min(max(8192, 8192), 4096) = 4096；loop 必须取到同一值。
    assert provider.max_output_tokens("chat") == 4096


@pytest.mark.asyncio
async def test_http_model_provider_reports_retryable_pre_stream_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """传输层不再 sleep 重试，而是返回带 retry_after 的可重试错误交给循环层。"""
    attempts = 0

    class _FailingClient:
        def stream(self, *_args: object, **_kwargs: object) -> _FakeStreamResponse:
            nonlocal attempts
            attempts += 1
            return _FakeStreamResponse(
                [],
                status_code=503,
                headers={"Retry-After-Ms": "1500"},
            )

    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _FailingClient())

    provider = HttpModelProvider(_sample_config())
    events = [ev async for ev in provider.stream([LLMMessage(role="user", content="ping")])]

    assert attempts == 1
    error = [e for e in events if isinstance(e, StreamError)][0]
    assert error.status_code == 503
    assert error.retryable is True
    assert error.retry_after_s == 1.5


@pytest.mark.asyncio
async def test_anthropic_mid_stream_error_is_classified_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """HTTP 200 的 Anthropic SSE 流内 overloaded_error 必须可进入自动重试。"""
    sse_lines = [
        "data: " + json.dumps({"type": "message_start", "message": {"usage": {}}}),
        "data: "
        + json.dumps(
            {
                "type": "error",
                "error": {"type": "overloaded_error", "message": "Overloaded"},
            }
        ),
    ]
    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _FakeAsyncClient(sse_lines))

    provider = HttpModelProvider(_sample_config("anthropic", "claude-sonnet-4-5"))
    events = [
        ev
        async for ev in provider.stream(
            [LLMMessage(role="user", content="hi")],
            system_prompt="SYS",
        )
    ]

    errors = [event for event in events if isinstance(event, StreamError)]
    assert len(errors) == 1
    # message 为泛化文案时必须拼入 error.type，避免丢失瞬态分类信息。
    assert "overloaded_error" in errors[0].error
    assert "Overloaded" in errors[0].error
    assert errors[0].retryable is True


@pytest.mark.asyncio
async def test_anthropic_stream_reads_one_hour_cache_creation_tokens(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Anthropic 的 ephemeral_1h_input_tokens 必须进入 Usage，供 2× 计价使用。"""
    sse_lines = [
        "data: "
        + json.dumps(
            {
                "type": "message_start",
                "message": {
                    "service_tier": "priority",
                    "usage": {
                        "input_tokens": 100,
                        "output_tokens": 1,
                        "cache_read_input_tokens": 20,
                        "cache_creation_input_tokens": 30,
                        "cache_creation": {"ephemeral_1h_input_tokens": 10},
                    },
                },
            }
        ),
        "data: "
        + json.dumps(
            {
                "type": "content_block_delta",
                "index": 0,
                "delta": {"type": "text_delta", "text": "hi"},
            }
        ),
        "data: "
        + json.dumps(
            {
                "type": "message_delta",
                "delta": {"stop_reason": "end_turn"},
                "usage": {"output_tokens": 5},
            }
        ),
    ]
    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _FakeAsyncClient(sse_lines))

    provider = HttpModelProvider(_sample_config("anthropic", "claude-sonnet-4-5"))
    events = [
        ev
        async for ev in provider.stream(
            [LLMMessage(role="user", content="hi")],
            system_prompt="SYS",
        )
    ]

    end = [event for event in events if isinstance(event, StreamEnd)][0]
    assert end.usage.cache_write_tokens == 30
    assert end.usage.cache_write_1h_tokens == 10
    assert end.usage.cache_read_tokens == 20
    assert end.usage.service_tier == "priority"


@pytest.mark.asyncio
async def test_openai_chat_stream_reads_service_tier(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """OpenAI Chat Completions 在 chunk 顶层回传 service_tier 时也要记录。"""
    sse_lines = [
        "data: " + json.dumps({"choices": [{"delta": {"content": "hi"}}]}),
        "data: "
        + json.dumps(
            {
                "choices": [],
                "usage": {"prompt_tokens": 10, "completion_tokens": 2},
                "service_tier": "flex",
            }
        ),
    ]
    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _FakeAsyncClient(sse_lines))

    provider = HttpModelProvider(_sample_config("openai", "gpt-4o"))
    events = [
        ev
        async for ev in provider.stream(
            [LLMMessage(role="user", content="hi")],
            system_prompt="SYS",
        )
    ]

    end = [event for event in events if isinstance(event, StreamEnd)][0]
    assert end.usage.service_tier == "flex"
    assert end.usage.input_tokens == 10
    assert end.usage.output_tokens == 2


@pytest.mark.asyncio
async def test_responses_mid_stream_server_error_is_classified_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Responses 流内 response.failed(code=server_error) 同样进入自动重试。"""
    sse_lines = [
        "data: "
        + json.dumps(
            {
                "type": "response.failed",
                "response": {"error": {"code": "server_error", "message": "upstream failed"}},
            }
        ),
    ]
    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _FakeAsyncClient(sse_lines))

    provider = HttpModelProvider(_sample_config("responses", "gpt-5"))
    events = [
        ev
        async for ev in provider.stream(
            [LLMMessage(role="user", content="hi")],
            system_prompt="SYS",
        )
    ]

    errors = [event for event in events if isinstance(event, StreamError)]
    assert len(errors) == 1
    assert "server_error" in errors[0].error
    assert errors[0].retryable is True


@pytest.mark.asyncio
async def test_mid_stream_invalid_request_error_stays_non_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """非瞬态流内错误（参数非法）不得被误升级为自动重试。"""
    sse_lines = [
        "data: "
        + json.dumps(
            {
                "type": "error",
                "error": {"type": "invalid_request_error", "message": "bad request"},
            }
        ),
    ]
    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _FakeAsyncClient(sse_lines))

    provider = HttpModelProvider(_sample_config("anthropic", "claude-sonnet-4-5"))
    events = [
        ev
        async for ev in provider.stream(
            [LLMMessage(role="user", content="hi")],
            system_prompt="SYS",
        )
    ]

    errors = [event for event in events if isinstance(event, StreamError)]
    assert len(errors) == 1
    assert "invalid_request_error" in errors[0].error
    assert errors[0].retryable is False


@pytest.mark.parametrize(
    ("error", "expected"),
    [
        # _describe_stream_error 格式化后的裸 api_error 必须词边界命中（R1-1）。
        ("api_error: upstream crashed", True),
        # JSON 原文形态保持兼容。
        ('{"type": "api_error", "message": "boom"}', True),
        # 相似但非同一 token 的 api_error_v2 不能误判为可重试。
        ("api_error_v2: fatal", False),
        # 泛化 type 仍在，但具体 code 为 server_error 时依旧可重试。
        ("type: server_error: gateway down", True),
    ],
)
def test_bare_api_error_pattern_is_retryable_with_word_boundary(error: str, expected: bool) -> None:
    """裸 ``api_error`` 文案词边界命中；带后缀的相似 token 不误判。"""
    from app.ai.stream import is_retryable_provider_error

    assert is_retryable_provider_error(error) is expected


def test_describe_stream_error_keeps_both_type_and_code() -> None:
    """泛化 type 与具体 code 并存时，去重后的两者都要进入描述串（R1-2）。"""
    from app.ai.stream import _describe_stream_error

    # type 与 code 不同：两者都保留，且 code 不被 type 遮蔽。
    assert (
        _describe_stream_error({"type": "error", "code": "server_error", "message": "gateway down"})
        == "error: server_error: gateway down"
    )
    # 去重：code 与 type 相同时不重复拼接。
    assert (
        _describe_stream_error({"type": "api_error", "code": "api_error", "message": "boom"})
        == "api_error: boom"
    )
    # 无 message 时仅拼类型信息。
    assert _describe_stream_error({"type": "error", "code": "rate_limit"}) == "error: rate_limit"


@pytest.mark.asyncio
async def test_responses_top_level_error_event_extracts_code_and_type(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Responses 顶层 ``event: error`` 无嵌套 error 键时提取 code/type/message（R1-3）。"""
    sse_lines = [
        "data: "
        + json.dumps(
            {
                "type": "error",
                "code": "server_error",
                "message": "upstream overloaded, please retry",
            }
        ),
    ]
    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _FakeAsyncClient(sse_lines))

    provider = HttpModelProvider(_sample_config("responses", "gpt-5"))
    events = [
        ev
        async for ev in provider.stream(
            [LLMMessage(role="user", content="hi")],
            system_prompt="SYS",
        )
    ]

    errors = [event for event in events if isinstance(event, StreamError)]
    assert len(errors) == 1
    # 泛化 type=error 与具体 code=server_error 都进入描述串。
    assert "error" in errors[0].error
    assert "server_error" in errors[0].error
    assert "upstream overloaded" in errors[0].error
    # 顶层 code 保留后 transient 分类生效。
    assert errors[0].retryable is True
