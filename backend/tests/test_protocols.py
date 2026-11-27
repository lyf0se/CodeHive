"""三协议适配层的单元测试：请求构造 / 流式事件 / 非流式响应。"""

from __future__ import annotations

import json

import pytest

from app.ai.protocols import (
    accumulate_tool_deltas,
    build_request,
    normalize_protocol,
    parse_response,
    parse_stream_event,
)

MESSAGES = [
    {"role": "system", "content": "你是助手"},
    {"role": "user", "content": "hi"},
]
TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "读文件",
            "parameters": {"type": "object", "properties": {"path": {"type": "string"}}},
        },
    }
]


def test_normalize_protocol_falls_back_to_openai() -> None:
    assert normalize_protocol("responses") == "responses"
    assert normalize_protocol("Anthropic") == "anthropic"
    assert normalize_protocol("") == "openai"
    assert normalize_protocol("bogus") == "openai"


def test_openai_request_shape() -> None:
    wire = build_request(
        "openai",
        base_url="https://api.deepseek.com/v1",
        api_key="sk-x",
        model="deepseek-chat",
        messages=MESSAGES,
        temperature=0.2,
        max_tokens=512,
        stream=True,
        tools=TOOLS,
    )
    assert wire.url == "https://api.deepseek.com/v1/chat/completions"
    assert wire.headers["Authorization"] == "Bearer sk-x"
    assert wire.payload["max_tokens"] == 512
    assert wire.payload["messages"] == MESSAGES
    assert wire.payload["tools"] == TOOLS


def test_responses_request_shape() -> None:
    wire = build_request(
        "responses",
        base_url="https://api.openai.com/v1",
        api_key="sk-x",
        model="gpt-5",
        messages=MESSAGES,
        temperature=None,
        max_tokens=256,
        stream=True,
        tools=TOOLS,
    )
    assert wire.url == "https://api.openai.com/v1/responses"
    assert wire.payload["max_output_tokens"] == 256
    assert "max_tokens" not in wire.payload
    # 扁平 input：system 作为一条 message item，工具是扁平 function 结构
    assert wire.payload["input"][0] == {"role": "system", "content": "你是助手"}
    assert wire.payload["tools"][0]["name"] == "read_file"
    assert "input_schema" not in wire.payload["tools"][0]


def test_anthropic_request_shape() -> None:
    wire = build_request(
        "anthropic",
        base_url="https://api.deepseek.com/anthropic",
        api_key="sk-x",
        model="claude-x",
        messages=MESSAGES,
        temperature=0.3,
        max_tokens=1024,
        stream=True,
        tools=TOOLS,
    )
    assert wire.url == "https://api.deepseek.com/anthropic/v1/messages"
    assert wire.headers["x-api-key"] == "sk-x"
    assert wire.headers["anthropic-version"] == "2023-06-01"
    assert "Authorization" not in wire.headers
    # system 提到顶层，messages 里不再有 system
    assert wire.payload["system"] == "你是助手"
    assert [m["role"] for m in wire.payload["messages"]] == ["user"]
    assert wire.payload["tools"][0]["input_schema"]["type"] == "object"


def test_anthropic_requires_max_tokens() -> None:
    wire = build_request(
        "anthropic",
        base_url="https://x/v1",
        api_key="k",
        model="m",
        messages=MESSAGES,
        temperature=None,
        max_tokens=None,
        stream=False,
    )
    assert wire.payload["max_tokens"] > 0


@pytest.mark.parametrize(
    ("protocol", "raw", "expected"),
    [
        ("openai", json.dumps({"choices": [{"delta": {"content": "你"}}]}), [("content", "你")]),
        (
            "openai",
            json.dumps({"choices": [{"delta": {"reasoning_content": "想"}}]}),
            [("reasoning", "想")],
        ),
        (
            "responses",
            json.dumps({"type": "response.output_text.delta", "delta": "你"}),
            [("content", "你")],
        ),
        (
            "responses",
            json.dumps({"type": "response.reasoning_summary_text.delta", "delta": "想"}),
            [("reasoning", "想")],
        ),
        (
            "responses",
            json.dumps(
                {
                    "type": "response.output_item.done",
                    "item": {
                        "type": "function_call",
                        "call_id": "c1",
                        "name": "read_file",
                        "arguments": '{"path":"a"}',
                    },
                }
            ),
            [("tool", {"id": "c1", "name": "read_file", "arguments": '{"path":"a"}'})],
        ),
        (
            "anthropic",
            json.dumps(
                {"type": "content_block_delta", "delta": {"type": "text_delta", "text": "你"}}
            ),
            [("content", "你")],
        ),
        (
            "anthropic",
            json.dumps(
                {
                    "type": "content_block_delta",
                    "delta": {"type": "thinking_delta", "thinking": "想"},
                }
            ),
            [("reasoning", "想")],
        ),
        ("openai", "[DONE]", []),
        ("openai", "{bad json", []),
    ],
)
def test_stream_events_normalized(protocol, raw, expected) -> None:
    assert parse_stream_event(protocol, raw) == expected


def test_parse_response_three_protocols() -> None:
    openai_body = {
        "model": "m",
        "choices": [{"message": {"content": "hi", "reasoning_content": "想"}}],
        "usage": {"prompt_tokens": 3, "completion_tokens": 4},
    }
    parsed = parse_response("openai", openai_body)
    assert (parsed.content, parsed.reasoning, parsed.tokens_in, parsed.tokens_out) == (
        "hi",
        "想",
        3,
        4,
    )

    responses_body = {
        "output": [
            {"type": "reasoning", "summary": [{"text": "想"}]},
            {
                "type": "message",
                "content": [{"type": "output_text", "text": "hi"}],
            },
            {
                "type": "function_call",
                "call_id": "c1",
                "name": "read_file",
                "arguments": '{"path":"a"}',
            },
        ],
        "usage": {"input_tokens": 5, "output_tokens": 6},
    }
    parsed = parse_response("responses", responses_body)
    assert parsed.content == "hi"
    assert parsed.reasoning == "想"
    assert parsed.tool_calls[0]["name"] == "read_file"
    assert (parsed.tokens_in, parsed.tokens_out) == (5, 6)

    anthropic_body = {
        "content": [
            {"type": "thinking", "thinking": "想"},
            {"type": "text", "text": "hi"},
            {"type": "tool_use", "id": "t1", "name": "read_file", "input": {"path": "a"}},
        ],
        "usage": {"input_tokens": 7, "output_tokens": 8},
    }
    parsed = parse_response("anthropic", anthropic_body)
    assert parsed.content == "hi"
    assert parsed.reasoning == "想"
    assert json.loads(parsed.tool_calls[0]["arguments"]) == {"path": "a"}
    assert (parsed.tokens_in, parsed.tokens_out) == (7, 8)


def test_accumulate_tool_deltas_merges_by_index() -> None:
    merged = accumulate_tool_deltas(
        [
            {"index": 0, "id": "a", "name": "read_file", "arguments": '{"pa'},
            {"index": 0, "arguments": 'th":"x"}'},
            {"index": 1, "id": "b", "name": "run_tests", "arguments": "{}"},
        ]
    )
    assert merged[0]["id"] == "a"
    assert merged[0]["arguments"] == '{"path":"x"}'
    assert merged[1]["name"] == "run_tests"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("protocol", "path", "raw_event"),
    [
        ("openai", "/chat/completions", 'data: {"choices":[{"delta":{"content":"hi"}}]}'),
        ("responses", "/responses", 'data: {"type":"response.output_text.delta","delta":"hi"}'),
        (
            "anthropic",
            "/messages",
            'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"hi"}}',
        ),
    ],
)
async def test_gateway_dispatches_stream_by_protocol(
    monkeypatch, protocol: str, path: str, raw_event: str
) -> None:
    """网关按配置协议选择端点与解析器（三种协议端到端打通）。"""
    from dataclasses import replace

    from app.agents.gateway import LLMGateway
    from app.ai import http as ai_http
    from app.ai.runtime import env_config

    captured: dict = {}

    class FakeResponse:
        status_code = 200

        async def aiter_lines(self):
            yield raw_event
            yield "data: [DONE]"

        async def aread(self) -> bytes:
            return b""

    class FakeContext:
        async def __aenter__(self):
            return FakeResponse()

        async def __aexit__(self, *args):
            return None

    class FakeClient:
        is_closed = False

        def __init__(self, **kwargs) -> None:
            pass

        async def aclose(self) -> None:
            return None

        def stream(self, method, url, headers, json):
            captured.update(url=url, headers=headers, payload=json)
            return FakeContext()

    monkeypatch.setattr(ai_http, "_client", FakeClient())
    config = replace(
        env_config(),
        llm_api_key="sk-test",
        llm_base_url="https://example.test/v1",
        llm_protocol=protocol,
    )

    events = [
        event async for event in LLMGateway(config).stream([{"role": "user", "content": "hi"}])
    ]

    assert captured["url"].endswith(path)
    assert events == [("content", "hi")]
    if protocol == "anthropic":
        assert captured["headers"]["x-api-key"] == "sk-test"
        assert captured["headers"]["anthropic-version"] == "2023-06-01"
    else:
        assert captured["headers"]["Authorization"] == "Bearer sk-test"
