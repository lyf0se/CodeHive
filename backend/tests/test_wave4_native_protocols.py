"""Wave 4 #21 原生多云协议（Gemini / Vertex / Bedrock / Azure）专项测试。"""

from __future__ import annotations

import json

from dataclasses import replace

import httpx
import pytest

from app.ai.catalog import get_llm_provider
from app.ai.credentials import StaticApiKeyProvider
from app.ai.model_directory import _entry_protocol
from app.ai.native_protocols import (
    decode_aws_eventstream_frames,
    encode_aws_eventstream_frame,
    serialize_wire_json,
    sign_aws_sigv4,
)
from app.ai.protocols import (
    PROTOCOLS,
    build_request,
    normalize_protocol,
    parse_response,
    parse_stream_event,
)
from app.ai.runtime import AIConfig, current as current_ai_config
from app.ai.stream import HttpModelProvider, build_wire_request
from app.ai.structured_output import OutputConstraint, build_constraint_payload
from app.ai.types import LLMMessage, TextDelta, ThinkingDelta, ToolCallEnd
from app.core.errors import AppError
from app.models.ai_models import AIModelEntry


def _clean_ai_config(**overrides: object) -> AIConfig:
    return replace(
        current_ai_config(),
        llm_auth_type="api_key",
        llm_profile_id="",
        llm_profiles=(),
        llm_custom_headers={},
        llm_provider_headers={},
        llm_thinking_level="off",
        role_models={},
        model_route_rules={},
        model_route_fallback={},
        llm_oauth_provider="",
        llm_oauth_base_url="",
        llm_oauth_token="",
        llm_oauth_expires_at=None,
        llm_oauth_refresher=None,
        persisted_oauth=None,
        **overrides,  # type: ignore[arg-type]
    )


def test_protocol_registry_and_catalog_presets() -> None:
    for proto in ("gemini", "vertex", "bedrock", "azure"):
        assert proto in PROTOCOLS
    assert normalize_protocol("google_gemini") == "gemini"
    assert normalize_protocol("vertex_ai") == "vertex"
    assert normalize_protocol("aws_bedrock") == "bedrock"
    assert normalize_protocol("azure_openai") == "azure"

    assert get_llm_provider("google_gemini") is not None
    assert get_llm_provider("vertex_ai") is not None
    assert get_llm_provider("aws_bedrock") is not None
    assert get_llm_provider("azure_openai") is not None


def test_gemini_wire_and_responses_keep_key_out_of_url() -> None:
    wire = build_request(
        "gemini",
        base_url="https://generativelanguage.googleapis.com",
        api_key="gem-secret-123",
        model="gemini-2.5-pro",
        messages=[
            {"role": "system", "content": "你是代码助手"},
            {"role": "user", "content": "读取 README"},
        ],
        temperature=0.2,
        max_tokens=1024,
        stream=True,
        tools=[
            {
                "type": "function",
                "function": {
                    "name": "read_file",
                    "description": "读取文件",
                    "parameters": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {"path": {"type": ["string", "null"]}},
                        "required": ["path"],
                    },
                },
            }
        ],
        tool_choice="required",
    )
    assert wire.url.endswith("/v1beta/models/gemini-2.5-pro:streamGenerateContent?alt=sse")
    assert "gem-secret-123" not in wire.url
    assert wire.headers.get("x-goog-api-key") == "gem-secret-123"
    assert wire.payload["systemInstruction"]["parts"][0]["text"] == "你是代码助手"
    decls = wire.payload["tools"][0]["functionDeclarations"]
    assert decls[0]["name"] == "read_file"
    # Gemini 不接受 additionalProperties 且 nullable 展开
    assert "additionalProperties" not in decls[0]["parameters"]
    assert decls[0]["parameters"]["properties"]["path"] == {"type": "string", "nullable": True}
    assert wire.payload["toolConfig"]["functionCallingConfig"]["mode"] == "ANY"

    parsed = parse_response(
        "gemini",
        {
            "candidates": [
                {
                    "content": {
                        "parts": [
                            {"thought": True, "text": "先分析路径"},
                            {"text": "准备读取"},
                            {"functionCall": {"name": "read_file", "args": {"path": "README.md"}}},
                        ]
                    }
                }
            ],
            "usageMetadata": {
                "promptTokenCount": 120,
                "cachedContentTokenCount": 20,
                "candidatesTokenCount": 30,
                "thoughtsTokenCount": 10,
            },
        },
    )
    assert parsed.reasoning == "先分析路径"
    assert parsed.content == "准备读取"
    assert len(parsed.tool_calls) == 1
    assert parsed.tool_calls[0]["name"] == "read_file"
    assert json.loads(parsed.tool_calls[0]["arguments"]) == {"path": "README.md"}
    assert parsed.tokens_in == 100
    assert parsed.tokens_out == 40


def test_vertex_and_azure_wire_and_constraints() -> None:
    vertex_wire = build_request(
        "vertex",
        base_url="https://us-central1-aiplatform.googleapis.com/v1/projects/p/locations/us-central1",
        api_key="ya29.adc-token",
        model="gemini-2.5-flash",
        messages=[{"role": "user", "content": "hello"}],
        temperature=0.0,
        max_tokens=512,
        stream=False,
    )
    assert "/publishers/google/models/gemini-2.5-flash:generateContent" in vertex_wire.url
    assert vertex_wire.headers.get("Authorization") == "Bearer ya29.adc-token"

    azure_wire = build_request(
        "azure",
        base_url="https://my-res.openai.azure.com",
        api_key="az-key-99",
        model="gpt-4o",
        messages=[{"role": "user", "content": "hi"}],
        temperature=0.1,
        max_tokens=256,
        stream=False,
        extra_body={"api_version": "2024-12-01-preview"},
    )
    assert azure_wire.url == (
        "https://my-res.openai.azure.com/openai/deployments/gpt-4o/chat/completions"
        "?api-version=2024-12-01-preview"
    )
    assert azure_wire.headers.get("api-key") == "az-key-99"
    assert "api_version" not in azure_wire.payload

    extra_gem, hint_gem = build_constraint_payload(
        "gemini",
        OutputConstraint(mode="json_schema", schema={"type": "object", "properties": {"a": {"type": "string"}}}),
    )
    assert hint_gem == ""
    assert extra_gem["generationConfig"]["responseMimeType"] == "application/json"
    assert "additionalProperties" not in extra_gem["generationConfig"]["responseSchema"]


def test_aws_sigv4_determinism_and_httpx_body_match() -> None:
    payload = {"messages": [{"role": "user", "content": [{"text": "你好，Bedrock"}]}]}
    wire_bytes = serialize_wire_json(payload)
    httpx_req = httpx.Request("POST", "https://bedrock-runtime.us-west-2.amazonaws.com/model/m/converse", json=payload)
    assert wire_bytes == httpx_req.content

    signed1 = sign_aws_sigv4(
        "POST",
        "https://bedrock-runtime.us-west-2.amazonaws.com/model/anthropic.claude-sonnet/converse",
        {"content-type": "application/json"},
        wire_bytes,
        access_key="AKIAIOSFODNN7EXAMPLE",
        secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="us-west-2",
        session_token="TOKEN123",
        amz_date="20261207T120000Z",
    )
    signed2 = sign_aws_sigv4(
        "POST",
        "https://bedrock-runtime.us-west-2.amazonaws.com/model/anthropic.claude-sonnet/converse",
        {"content-type": "application/json"},
        wire_bytes,
        access_key="AKIAIOSFODNN7EXAMPLE",
        secret_key="wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        region="us-west-2",
        session_token="TOKEN123",
        amz_date="20261207T120000Z",
    )
    assert signed1["Authorization"] == signed2["Authorization"]
    assert signed1["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20261207/us-west-2/bedrock/aws4_request,")
    assert signed1["x-amz-date"] == "20261207T120000Z"
    assert signed1["x-amz-security-token"] == "TOKEN123"
    assert len(signed1["x-amz-content-sha256"]) == 64


def test_bedrock_wire_response_and_binary_eventstream_codec() -> None:
    cfg = _clean_ai_config(
        llm_provider="aws_bedrock",
        llm_base_url="https://bedrock-runtime.eu-west-1.amazonaws.com",
        llm_model="amazon.nova-pro-v1:0",
        llm_api_key="AKIA_TEST:SECRET_TEST",
        llm_protocol="bedrock",
    )
    url, headers, payload = build_wire_request(
        protocol="bedrock",
        config=cfg,
        model="amazon.nova-pro-v1:0",
        messages=[LLMMessage(role="user", content="check status")],
        system_prompt="be concise",
        stream=True,
    )
    assert url == "https://bedrock-runtime.eu-west-1.amazonaws.com/model/amazon.nova-pro-v1%3A0/converse-stream"
    assert "AWS4-HMAC-SHA256" in headers["Authorization"]
    assert "eu-west-1" in headers["Authorization"]
    assert payload["system"] == [{"text": "be concise"}]

    raw_stream = b"".join(
        [
            encode_aws_eventstream_frame(
                {":message-type": "event", ":event-type": "contentBlockDelta"},
                json.dumps({"contentBlockIndex": 0, "delta": {"reasoningContent": {"text": "思考中"}}}).encode("utf-8"),
            ),
            encode_aws_eventstream_frame(
                {":message-type": "event", ":event-type": "contentBlockDelta"},
                json.dumps({"contentBlockIndex": 0, "delta": {"text": "已完成"}}).encode("utf-8"),
            ),
            encode_aws_eventstream_frame(
                {":message-type": "event", ":event-type": "metadata"},
                json.dumps({"usage": {"inputTokens": 11, "outputTokens": 7}}).encode("utf-8"),
            ),
        ]
    )
    decoded = decode_aws_eventstream_frames(raw_stream)
    assert len(decoded) == 3
    assert decoded[0][0][":event-type"] == "contentBlockDelta"

    sse_events = parse_stream_event(
        "bedrock",
        json.dumps({"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "片段"}}}),
    )
    assert sse_events == [("content", "片段")]

    parsed = parse_response(
        "bedrock",
        {
            "output": {
                "message": {
                    "role": "assistant",
                    "content": [
                        {"reasoningContent": {"reasoningText": {"text": "推理"}}},
                        {"text": "结论"},
                        {"toolUse": {"toolUseId": "tu_1", "name": "bash", "input": {"command": "ls"}}},
                    ],
                }
            },
            "usage": {"inputTokens": 15, "outputTokens": 8},
        },
    )
    assert parsed.reasoning == "推理"
    assert parsed.content == "结论"
    assert parsed.tool_calls == [{"id": "tu_1", "name": "bash", "arguments": '{"command": "ls"}'}]


@pytest.mark.asyncio
async def test_http_model_provider_streams_gemini_and_bedrock_binary(monkeypatch: pytest.MonkeyPatch) -> None:
    gemini_sse = (
        'data: {"candidates":[{"content":{"parts":[{"thought":true,"text":"先想一想"}]}}]}\n\n'
        'data: {"candidates":[{"content":{"parts":[{"text":"答案在此"},{"functionCall":{"name":"echo","args":{"msg":"ok"}}}]}}],"usageMetadata":{"promptTokenCount":10,"candidatesTokenCount":5}}\n\n'
    ).encode("utf-8")

    bedrock_bin = b"".join(
        [
            encode_aws_eventstream_frame(
                {":message-type": "event", ":event-type": "contentBlockDelta"},
                json.dumps({"contentBlockIndex": 0, "delta": {"text": "Bedrock OK"}}).encode("utf-8"),
            ),
            encode_aws_eventstream_frame(
                {":message-type": "event", ":event-type": "contentBlockStart"},
                json.dumps({"contentBlockIndex": 1, "start": {"toolUse": {"toolUseId": "tu_b1", "name": "read_file"}}}).encode("utf-8"),
            ),
            encode_aws_eventstream_frame(
                {":message-type": "event", ":event-type": "contentBlockDelta"},
                json.dumps({"contentBlockIndex": 1, "delta": {"toolUse": {"input": '{"path":"a.py"}'}}}).encode("utf-8"),
            ),
            encode_aws_eventstream_frame(
                {":message-type": "event", ":event-type": "metadata"},
                json.dumps({"usage": {"inputTokens": 12, "outputTokens": 4}}).encode("utf-8"),
            ),
        ]
    )

    def _handler(request: httpx.Request) -> httpx.Response:
        if "generativelanguage.googleapis.com" in str(request.url):
            assert request.headers.get("x-goog-api-key") == "gem-k"
            return httpx.Response(200, content=gemini_sse, headers={"content-type": "text/event-stream"})
        assert "bedrock-runtime" in str(request.url)
        return httpx.Response(
            200,
            content=bedrock_bin,
            headers={"content-type": "application/vnd.amazon.eventstream"},
        )

    async_client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: async_client)

    try:
        gem_provider = HttpModelProvider(
            config=_clean_ai_config(
                llm_provider="google_gemini",
                llm_base_url="https://generativelanguage.googleapis.com",
                llm_model="gemini-2.5-pro",
                llm_api_key="gem-k",
                llm_protocol="gemini",
            )
        )
        gem_events = [ev async for ev in gem_provider.stream([LLMMessage(role="user", content="hi")])]
        assert any(isinstance(e, ThinkingDelta) and e.delta == "先想一想" for e in gem_events)
        assert any(isinstance(e, TextDelta) and e.delta == "答案在此" for e in gem_events)
        assert any(isinstance(e, ToolCallEnd) and e.call.name == "echo" for e in gem_events)

        br_provider = HttpModelProvider(
            config=_clean_ai_config(
                llm_provider="aws_bedrock",
                llm_base_url="https://bedrock-runtime.us-east-1.amazonaws.com",
                llm_model="amazon.nova-pro-v1:0",
                llm_api_key="AKTEST:SKTEST",
                llm_protocol="bedrock",
            )
        )
        br_events = [ev async for ev in br_provider.stream([LLMMessage(role="user", content="hi")])]
        assert any(isinstance(e, TextDelta) and e.delta == "Bedrock OK" for e in br_events)
        assert any(
            isinstance(e, ToolCallEnd) and e.call.name == "read_file" and e.call.arguments == {"path": "a.py"}
            for e in br_events
        )
    finally:
        await async_client.aclose()


@pytest.mark.asyncio
async def test_credentials_and_modality_501_for_new_protocols() -> None:
    assert await StaticApiKeyProvider("gk").get_headers("gemini") == {"x-goog-api-key": "gk"}
    assert await StaticApiKeyProvider("ak").get_headers("azure") == {"api-key": "ak"}
    assert await StaticApiKeyProvider("AK:SK").get_headers("bedrock") == {}
    assert await StaticApiKeyProvider("ABSK-token").get_headers("bedrock") == {
        "Authorization": "Bearer ABSK-token"
    }

    for proto in ("gemini", "vertex", "bedrock", "azure"):
        entry = AIModelEntry(
            provider_id="custom",
            model_id="m",
            modality="classifier",
            meta={"protocol": proto},
        )
        with pytest.raises(AppError) as exc_info:
            _entry_protocol(entry)
        assert exc_info.value.status_code == 501
