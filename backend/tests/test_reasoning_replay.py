"""审计 #18 推理回放与缓存 TTL 测试：Responses 加密推理、Anthropic redacted_thinking、1h 缓存。"""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from app.agent.pipeline import convert_to_llm
from app.agent.session.tree import deserialize_block, serialize_block
from app.ai.capabilities import ModelCapabilities
from app.ai.runtime import AIConfig
from app.ai.stream import (
    HttpModelProvider,
    _to_anthropic_messages,
    _to_responses_input,
    build_wire_request,
)
from app.ai.types import (
    AgentMessage,
    LLMMessage,
    StreamEnd,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
)


def _sample_config(
    protocol: str = "responses", model: str = "gpt-5", **overrides: object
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
    model: str = "gpt-5",
    reasoning: bool = True,
    cache: bool = True,
    long_ttl: int = 0,
) -> ModelCapabilities:
    del model
    return ModelCapabilities(
        context_window=200_000,
        max_output_tokens=16_384,
        supports_prompt_cache=cache,
        is_reasoning_model=reasoning,
        supports_parallel_tool_calls=True,
        supported_thinking_levels=("off", "low", "medium", "high", "max"),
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


# ---------------------------------------------------------------- Responses #18.1


def test_responses_request_asks_for_encrypted_reasoning_and_summary() -> None:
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

    assert payload["include"] == ["reasoning.encrypted_content"]
    assert payload["reasoning"] == {"effort": "high", "summary": "auto"}


def test_responses_input_replays_encrypted_reasoning_before_tool_call() -> None:
    thinking = ThinkingBlock(
        thinking="摘要",
        encrypted_content="enc-blob",
        reasoning_id="rs_1",
    )
    call = ToolCallBlock(
        id="call_1",
        name="read_file",
        arguments={"path": "a.py"},
        raw_arguments='{"path": "a.py"}',
    )
    items = _to_responses_input(
        [LLMMessage(role="assistant", content="", tool_calls=(call,), thinking_blocks=(thinking,))]
    )

    assert items[0] == {
        "type": "reasoning",
        "id": "rs_1",
        "encrypted_content": "enc-blob",
        "summary": [{"type": "summary_text", "text": "摘要"}],
    }
    assert items[1]["type"] == "function_call"


def test_responses_input_skips_reasoning_without_encrypted_content() -> None:
    items = _to_responses_input(
        [LLMMessage(role="assistant", content="ok", thinking_blocks=(ThinkingBlock("仅摘要"),))]
    )
    assert [item["type"] if item.get("type") else item["role"] for item in items] == ["assistant"]


@pytest.mark.asyncio
async def test_responses_stream_captures_reasoning_item_with_encrypted_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    lines = _sse(
        {
            "type": "response.output_item.added",
            "item": {"type": "reasoning", "id": "rs_1", "summary": []},
        },
        {"type": "response.reasoning_summary_text.delta", "delta": "先想"},
        {
            "type": "response.output_item.done",
            "item": {
                "type": "reasoning",
                "id": "rs_1",
                "summary": [{"type": "summary_text", "text": "先想"}],
                "encrypted_content": "enc-blob",
            },
        },
        {"type": "response.output_text.delta", "delta": "答"},
        {
            "type": "response.completed",
            "response": {"usage": {"input_tokens": 10, "output_tokens": 2}},
        },
    )
    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _FakeClient(lines))

    provider = HttpModelProvider(_sample_config("responses", "gpt-5"))
    events = [
        ev
        async for ev in provider.stream(
            [LLMMessage(role="user", content="hi")],
            system_prompt="SYS",
            thinking_level="high",
        )
    ]

    end = next(ev for ev in events if isinstance(ev, StreamEnd))
    blocks = end.message.blocks
    assert isinstance(blocks[0], ThinkingBlock)
    assert blocks[0].thinking == "先想"
    assert blocks[0].encrypted_content == "enc-blob"
    assert blocks[0].reasoning_id == "rs_1"
    assert isinstance(blocks[1], TextBlock)
    assert blocks[1].text == "答"


@pytest.mark.asyncio
async def test_responses_completed_output_fallback_captures_reasoning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """网关省略 output_item.done 时，从 response.completed.output 补齐推理项。"""
    lines = _sse(
        {
            "type": "response.completed",
            "response": {
                "output": [
                    {
                        "type": "reasoning",
                        "id": "rs_fallback",
                        "summary": [{"type": "summary_text", "text": "兜底摘要"}],
                        "encrypted_content": "enc-fallback",
                    }
                ],
                "usage": {"input_tokens": 8, "output_tokens": 1},
            },
        },
    )
    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _FakeClient(lines))

    provider = HttpModelProvider(_sample_config("responses", "gpt-5"))
    events = [
        ev
        async for ev in provider.stream(
            [LLMMessage(role="user", content="hi")], system_prompt="SYS"
        )
    ]

    end = next(ev for ev in events if isinstance(ev, StreamEnd))
    thinking = next(block for block in end.message.blocks if isinstance(block, ThinkingBlock))
    assert thinking.thinking == "兜底摘要"
    assert thinking.encrypted_content == "enc-fallback"
    assert thinking.reasoning_id == "rs_fallback"


# ---------------------------------------------------------------- Anthropic #18.2


def test_anthropic_replays_redacted_thinking_without_cache_control() -> None:
    redacted = ThinkingBlock(thinking="", redacted=True, redacted_data="opaque-data")
    messages = [
        LLMMessage(role="user", content="问"),
        LLMMessage(
            role="assistant",
            content="答",
            thinking_blocks=(redacted,),
            cache_breakpoint=True,
        ),
    ]

    converted = _to_anthropic_messages(messages, use_cache=True)

    assistant = converted[1]
    assert assistant["role"] == "assistant"
    assert assistant["content"][0] == {"type": "redacted_thinking", "data": "opaque-data"}
    assert "cache_control" not in assistant["content"][0]
    # cache_control 落在最后一个非 thinking 块上。
    assert assistant["content"][-1]["cache_control"] == {"type": "ephemeral"}


@pytest.mark.asyncio
async def test_anthropic_stream_parses_redacted_thinking_blocks(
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
            "content_block": {"type": "redacted_thinking", "data": "opaque-data"},
        },
        {
            "type": "content_block_start",
            "index": 1,
            "content_block": {"type": "thinking", "thinking": ""},
        },
        {
            "type": "content_block_delta",
            "index": 1,
            "delta": {"type": "thinking_delta", "thinking": "内部推理"},
        },
        {
            "type": "content_block_delta",
            "index": 1,
            "delta": {"type": "signature_delta", "signature": "sig-1"},
        },
        {
            "type": "content_block_start",
            "index": 2,
            "content_block": {"type": "text", "text": ""},
        },
        {
            "type": "content_block_delta",
            "index": 2,
            "delta": {"type": "text_delta", "text": "答案"},
        },
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 5},
        },
    )
    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _FakeClient(lines))

    provider = HttpModelProvider(_sample_config("anthropic", "claude-sonnet-4-5"))
    events = [
        ev
        async for ev in provider.stream(
            [LLMMessage(role="user", content="hi")], system_prompt="SYS"
        )
    ]

    end = next(ev for ev in events if isinstance(ev, StreamEnd))
    blocks = end.message.blocks
    assert isinstance(blocks[0], ThinkingBlock)
    assert blocks[0].redacted is True
    assert blocks[0].redacted_data == "opaque-data"
    assert blocks[0].thinking == ""
    assert isinstance(blocks[1], ThinkingBlock)
    assert blocks[1].thinking == "内部推理"
    assert blocks[1].signature == "sig-1"
    assert isinstance(blocks[2], TextBlock)


# ---------------------------------------------------------------- #18.3 1h TTL


def test_anthropic_long_retention_emits_one_hour_cache_ttl() -> None:
    # 1h 缓存仅官方端点支持；第三方代理必须退回默认 5 分钟缓存（R4-P0-4）。
    cfg = _sample_config(
        "anthropic",
        "claude-sonnet-4-5",
        llm_base_url="https://api.anthropic.com",
        llm_cache_retention="long",
    )
    caps = _caps(model="claude-sonnet-4-5", long_ttl=3600)
    user = LLMMessage(role="user", content="hi", cache_breakpoint=True)
    tools = [
        {
            "type": "function",
            "function": {
                "name": "read_file",
                "description": "读取文件",
                "parameters": {"type": "object"},
            },
        }
    ]

    _url, _headers, payload = build_wire_request(
        protocol="anthropic",
        config=cfg,
        model="claude-sonnet-4-5",
        messages=[user],
        system_prompt="SYS",
        tools=tools,
        capabilities=caps,
    )

    expected = {"type": "ephemeral", "ttl": "1h"}
    assert payload["system"][0]["cache_control"] == expected
    assert payload["tools"][-1]["cache_control"] == expected
    assert payload["messages"][0]["content"][-1]["cache_control"] == expected


def test_anthropic_short_retention_or_missing_capability_keeps_default_ttl() -> None:
    user = LLMMessage(role="user", content="hi", cache_breakpoint=True)
    default = {"type": "ephemeral"}

    short_cfg = _sample_config("anthropic", "claude-sonnet-4-5")
    _url, _headers, short_payload = build_wire_request(
        protocol="anthropic",
        config=short_cfg,
        model="claude-sonnet-4-5",
        messages=[user],
        system_prompt="SYS",
        capabilities=_caps(model="claude-sonnet-4-5", long_ttl=3600),
    )
    assert short_payload["system"][0]["cache_control"] == default

    long_cfg = _sample_config("anthropic", "claude-sonnet-4-5", llm_cache_retention="long")
    _url, _headers, no_cap_payload = build_wire_request(
        protocol="anthropic",
        config=long_cfg,
        model="claude-sonnet-4-5",
        messages=[user],
        system_prompt="SYS",
        capabilities=_caps(model="claude-sonnet-4-5", long_ttl=0),
    )
    assert no_cap_payload["system"][0]["cache_control"] == default


# ---------------------------------------------------------------- 持久化兼容


def test_thinking_block_jsonl_roundtrip_and_legacy_compatibility() -> None:
    legacy = deserialize_block({"kind": "thinking", "thinking": "旧", "signature": "旧签名"})
    assert legacy == ThinkingBlock(thinking="旧", signature="旧签名")
    assert legacy.redacted is False
    assert legacy.encrypted_content == ""

    block = ThinkingBlock(
        thinking="",
        redacted=True,
        redacted_data="opaque",
        encrypted_content="enc",
        reasoning_id="rs_9",
    )
    assert deserialize_block(serialize_block(block)) == block

    # 默认字段不写入 JSONL，保持旧读取端可解析。
    assert serialize_block(ThinkingBlock(thinking="t")) == {
        "kind": "thinking",
        "thinking": "t",
        "signature": "",
    }


def test_pipeline_keeps_redacted_and_encrypted_thinking_blocks() -> None:
    message = AgentMessage(
        role="assistant",
        blocks=[
            ThinkingBlock(thinking="", redacted=True, redacted_data="opaque"),
            ThinkingBlock(thinking="摘要", encrypted_content="enc", reasoning_id="rs_1"),
            TextBlock(text="答案"),
        ],
        metadata={
            "provider": "anthropic",
            "model": "claude-sonnet-4-5",
            "protocol": "anthropic",
        },
    )

    converted = convert_to_llm(
        [message],
        target_provider="anthropic",
        target_model="claude-sonnet-4-5",
        target_protocol="anthropic",
    )

    assistant = converted[-1]
    assert [blk.redacted for blk in assistant.thinking_blocks] == [True, False]
    # Anthropic 目标协议只保留 redacted/signature；Responses 专用加密载荷被剔除，
    # 但可读摘要文本仍以普通思考文本保留。
    assert assistant.thinking_blocks[1].thinking == "摘要"
    assert assistant.thinking_blocks[1].encrypted_content == ""

    responses_converted = convert_to_llm(
        [replace(message, metadata={**message.metadata, "protocol": "responses"})],
        target_provider="anthropic",
        target_model="claude-sonnet-4-5",
        target_protocol="responses",
    )
    # 反向：Responses 目标保留 encrypted_content，Anthropic 专用 redacted 载荷被剔除。
    assert [blk.encrypted_content for blk in responses_converted[-1].thinking_blocks] == ["enc"]
    assert all(not blk.redacted for blk in responses_converted[-1].thinking_blocks)


def test_non_streaming_parse_response_only_exposes_readable_text() -> None:
    """非流式 ParsedResponse 不承载不可回放的加密推理块（仅流式 Agent 路径支持）。"""
    from app.ai.protocols import parse_response

    anthropic = parse_response(
        "anthropic",
        {
            "content": [
                {"type": "redacted_thinking", "data": "opaque"},
                {"type": "thinking", "thinking": "可见思考"},
                {"type": "text", "text": "答案"},
            ],
            "usage": {"input_tokens": 3, "output_tokens": 2},
        },
    )
    assert anthropic.reasoning == "可见思考"
    assert anthropic.content == "答案"

    responses = parse_response(
        "responses",
        {
            "output": [
                {
                    "type": "reasoning",
                    "summary": [{"type": "summary_text", "text": "摘要"}],
                    "encrypted_content": "enc-blob",
                },
                {
                    "type": "message",
                    "content": [{"type": "output_text", "text": "答"}],
                },
            ],
            "usage": {"input_tokens": 3, "output_tokens": 2},
        },
    )
    assert responses.reasoning == "摘要"
    assert responses.content == "答"
