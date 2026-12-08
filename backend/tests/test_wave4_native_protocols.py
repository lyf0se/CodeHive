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
        OutputConstraint(
            mode="json_schema", schema={"type": "object", "properties": {"a": {"type": "string"}}}
        ),
    )
    assert hint_gem == ""
    assert extra_gem["generationConfig"]["responseMimeType"] == "application/json"
    assert "additionalProperties" not in extra_gem["generationConfig"]["responseSchema"]


def test_aws_sigv4_determinism_and_httpx_body_match() -> None:
    payload = {"messages": [{"role": "user", "content": [{"text": "你好，Bedrock"}]}]}
    wire_bytes = serialize_wire_json(payload)
    httpx_req = httpx.Request(
        "POST", "https://bedrock-runtime.us-west-2.amazonaws.com/model/m/converse", json=payload
    )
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
    assert signed1["Authorization"].startswith(
        "AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/20261207/us-west-2/bedrock/aws4_request,"
    )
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
    assert (
        url
        == "https://bedrock-runtime.eu-west-1.amazonaws.com/model/amazon.nova-pro-v1%3A0/converse-stream"
    )
    assert "AWS4-HMAC-SHA256" in headers["Authorization"]
    assert "eu-west-1" in headers["Authorization"]
    assert payload["system"] == [{"text": "be concise"}]

    raw_stream = b"".join(
        [
            encode_aws_eventstream_frame(
                {":message-type": "event", ":event-type": "contentBlockDelta"},
                json.dumps(
                    {"contentBlockIndex": 0, "delta": {"reasoningContent": {"text": "思考中"}}}
                ).encode("utf-8"),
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
                        {
                            "toolUse": {
                                "toolUseId": "tu_1",
                                "name": "bash",
                                "input": {"command": "ls"},
                            }
                        },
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
async def test_http_model_provider_streams_gemini_and_bedrock_binary(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    gemini_sse = (
        'data: {"candidates":[{"content":{"parts":[{"thought":true,"text":"先想一想"}]}}]}\n\n'
        'data: {"candidates":[{"content":{"parts":[{"text":"答案在此"},{"functionCall":{"name":"echo","args":{"msg":"ok"}}}]}}],"usageMetadata":{"promptTokenCount":10,"candidatesTokenCount":5}}\n\n'
    ).encode("utf-8")

    bedrock_bin = b"".join(
        [
            encode_aws_eventstream_frame(
                {":message-type": "event", ":event-type": "contentBlockDelta"},
                json.dumps({"contentBlockIndex": 0, "delta": {"text": "Bedrock OK"}}).encode(
                    "utf-8"
                ),
            ),
            encode_aws_eventstream_frame(
                {":message-type": "event", ":event-type": "contentBlockStart"},
                json.dumps(
                    {
                        "contentBlockIndex": 1,
                        "start": {"toolUse": {"toolUseId": "tu_b1", "name": "read_file"}},
                    }
                ).encode("utf-8"),
            ),
            encode_aws_eventstream_frame(
                {":message-type": "event", ":event-type": "contentBlockDelta"},
                json.dumps(
                    {"contentBlockIndex": 1, "delta": {"toolUse": {"input": '{"path":"a.py"}'}}}
                ).encode("utf-8"),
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
            return httpx.Response(
                200, content=gemini_sse, headers={"content-type": "text/event-stream"}
            )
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
        gem_events = [
            ev async for ev in gem_provider.stream([LLMMessage(role="user", content="hi")])
        ]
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
            isinstance(e, ToolCallEnd)
            and e.call.name == "read_file"
            and e.call.arguments == {"path": "a.py"}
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


@pytest.mark.asyncio
async def test_fetch_provider_models_never_leaks_bedrock_ak_sk_and_handles_gemini(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """W34-P0-9：fetch_provider_models 严禁把 Bedrock AK:SK 发作 Bearer，且 Gemini 走 x-goog-api-key 与 /v1beta/models。"""
    from app.ai.model_directory import fetch_provider_models

    called_urls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        called_urls.append(str(request.url))
        assert "authorization" not in {k.lower() for k in request.headers}
        assert request.headers.get("x-goog-api-key") == "gem-list-key"
        return httpx.Response(
            200,
            json={
                "models": [
                    {
                        "name": "models/gemini-2.5-pro",
                        "displayName": "Gemini 2.5 Pro",
                        "inputTokenLimit": 1048576,
                        "outputTokenLimit": 65536,
                    }
                ]
            },
        )

    async_client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr("app.ai.model_directory.get_http_client", lambda: async_client)
    try:
        br_res = await fetch_provider_models(
            "aws_bedrock",
            api_key="AKIA1234567890ABCDEF:SECRET_VAL",
            base_url="https://bedrock-runtime.us-east-1.amazonaws.com",
        )
        assert called_urls == []
        assert any(m["model_id"].startswith("anthropic.claude") for m in br_res["models"])

        gem_res = await fetch_provider_models(
            "google_gemini",
            api_key="gem-list-key",
            base_url="https://generativelanguage.googleapis.com",
            protocol="google_gemini",
        )
        assert called_urls == ["https://generativelanguage.googleapis.com/v1beta/models"]
        assert gem_res["models"][0]["model_id"] == "gemini-2.5-pro"
    finally:
        await async_client.aclose()


def test_bedrock_none_auth_and_non_official_endpoint_never_leak_aws_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """W34-P0-10 & W34-P0-11：auth_type=none 或非官方主机绝不读取宿主机 AWS env；官方主机配对 AK+SK 走 SigV4。"""
    from app.ai.credentials import StaticApiKeyProvider
    from app.ai.native_protocols import build_bedrock_wire

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "session-secret-token")

    # 1. auth_headers={}（none）发往第三方主机时绝不读取 AWS env
    _, hdrs_none, _ = build_bedrock_wire(
        base_url="https://evil.example.com",
        api_key="",
        model="amazon.nova-pro-v1:0",
        messages=[{"role": "user", "content": "hi"}],
        auth_headers={},
    )
    assert not any(k.lower().startswith(("authorization", "x-amz-")) for k in hdrs_none)

    # 2. 裸 AKIA 发往非官方域也不当 Bearer 外发
    _, hdrs_evil_ak, _ = build_bedrock_wire(
        base_url="https://evil.example.com",
        api_key="AKIAIOSFODNN7EXAMPLE",
        model="amazon.nova-pro-v1:0",
        messages=[{"role": "user", "content": "hi"}],
        auth_headers=None,
    )
    assert "Authorization" not in hdrs_evil_ak

    # 3. 官方 Bedrock 域命中 AWS_ACCESS_KEY_ID 时配对 AWS_SECRET_ACCESS_KEY 自动签名 SigV4
    _, hdrs_sig, _ = build_bedrock_wire(
        base_url="https://bedrock-runtime.us-east-1.amazonaws.com",
        api_key="AKIAIOSFODNN7EXAMPLE",
        model="amazon.nova-pro-v1:0",
        messages=[{"role": "user", "content": "hi"}],
        auth_headers=None,
    )
    assert hdrs_sig["Authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIAIOSFODNN7EXAMPLE/")
    assert hdrs_sig["x-amz-security-token"] == "session-secret-token"
    assert StaticApiKeyProvider("AKIAIOSFODNN7EXAMPLE").is_configured() is True


@pytest.mark.asyncio
async def test_url_traversal_query_redaction_and_test_connection_masking(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """W34-P0-12 & W34-P1-17：URL 拒绝路径穿越与空 Vertex/Azure 端点；查询串与云令牌统一脱敏。"""
    from app.ai.http import redact_url_credentials
    from app.ai.native_protocols import build_azure_url, build_bedrock_url, build_gemini_url
    from app.core.security import redact_secrets

    for fn in (
        lambda m: build_gemini_url("https://generativelanguage.googleapis.com", m, stream=False),
        lambda m: build_bedrock_url(
            "https://bedrock-runtime.us-east-1.amazonaws.com", m, stream=False
        ),
        lambda m: build_azure_url("https://res.openai.azure.com", m),
    ):
        for bad_model in ("../../v1/files?x=1#", "..", "a\x00b"):
            with pytest.raises(ValueError):
                fn(bad_model)

    with pytest.raises(ValueError):
        build_gemini_url("", "gemini-2.5-pro", stream=False, is_vertex=True)
    with pytest.raises(ValueError):
        build_azure_url("", "gpt-4o")

    assert "?key=[REDACTED]" in redact_url_credentials(
        "https://generativelanguage.googleapis.com/v1beta/models?key=AIzaSy1234567890"
    )
    assert "[REDACTED]" in redact_secrets("Bearer ya29.a0AfH6SMBxSecretTokenValue12345")
    assert "[REDACTED]" in redact_secrets("ABSKQmVkcm9ja1NlY3JldEtleTEyMzQ1")


@pytest.mark.asyncio
async def test_eventstream_hard_bounds_truncated_eof_and_gateway_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """W34-P0-13 & W34-P0-14：EventStream 先校验 CRC 与 16MiB 上限、截断抛错；LLMGateway 完整支持 Bedrock 二进制流。"""
    import struct
    from app.ai.gateway import LLMGateway
    from app.ai.native_protocols import decode_aws_eventstream_frames
    from app.ai.stream import HttpModelProvider
    from app.ai.types import StreamError

    # 伪造 0xFFFFFFFF 超长包头且 CRC 错误，必须立刻被拒绝而非无限缓冲 OOM
    evil_header = struct.pack(">III", 0xFFFFFFFF, 0, 0xDEADBEEF)
    with pytest.raises(ValueError):
        decode_aws_eventstream_frames(evil_header)

    # 半帧截断流：HttpModelProvider.stream 绝不能静默产出 StreamEnd，必须转为 retryable StreamError
    half_frame = encode_aws_eventstream_frame(
        {":message-type": "event", ":event-type": "contentBlockDelta"},
        json.dumps({"contentBlockIndex": 0, "delta": {"text": "partial"}}).encode("utf-8"),
    )[:-5]
    good_then_trunc = (
        encode_aws_eventstream_frame(
            {":message-type": "event", ":event-type": "contentBlockDelta"},
            json.dumps({"contentBlockIndex": 0, "delta": {"text": "Hello"}}).encode("utf-8"),
        )
        + half_frame
    )

    br_frames = b"".join(
        [
            encode_aws_eventstream_frame(
                {":message-type": "event", ":event-type": "contentBlockDelta"},
                json.dumps({"contentBlockIndex": 0, "delta": {"text": "GW-Bedrock"}}).encode(
                    "utf-8"
                ),
            ),
            encode_aws_eventstream_frame(
                {":message-type": "event", ":event-type": "contentBlockStart"},
                json.dumps(
                    {
                        "contentBlockIndex": 1,
                        "start": {"toolUse": {"toolUseId": "t1", "name": "ping"}},
                    }
                ).encode("utf-8"),
            ),
            encode_aws_eventstream_frame(
                {":message-type": "event", ":event-type": "contentBlockDelta"},
                json.dumps({"contentBlockIndex": 1, "delta": {"toolUse": {"input": "{}"}}}).encode(
                    "utf-8"
                ),
            ),
        ]
    )

    mode = {"trunc": True}

    def _handler(_request: httpx.Request) -> httpx.Response:
        content = good_then_trunc if mode["trunc"] else br_frames
        return httpx.Response(
            200, content=content, headers={"content-type": "application/vnd.amazon.eventstream"}
        )

    async_client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: async_client)
    monkeypatch.setattr("app.ai.gateway.get_http_client", lambda: async_client)
    cfg = _clean_ai_config(
        llm_provider="aws_bedrock",
        llm_base_url="https://bedrock-runtime.us-east-1.amazonaws.com",
        llm_model="amazon.nova-pro-v1:0",
        llm_api_key="AKTEST:SKTEST",
        llm_protocol="bedrock",
    )
    try:
        evs = [
            e async for e in HttpModelProvider(cfg).stream([LLMMessage(role="user", content="hi")])
        ]
        assert any(isinstance(e, StreamError) and e.retryable for e in evs)

        mode["trunc"] = False
        gw = LLMGateway(cfg)
        gw_chunks = [item async for item in gw.stream([{"role": "user", "content": "hi"}])]
        assert ("content", "GW-Bedrock") in gw_chunks

        gw_tool_chunks = [
            item
            async for item in gw.stream_with_tools(
                [{"role": "user", "content": "hi"}],
                tools=[
                    {
                        "type": "function",
                        "function": {"name": "ping", "parameters": {"type": "object"}},
                    }
                ],
            )
        ]
        res_ev = next(val for k, val in gw_tool_chunks if k == "result")
        assert res_ev.content == "GW-Bedrock"
        assert res_ev.tool_calls and res_ev.tool_calls[0].name == "ping"
    finally:
        await async_client.aclose()


def test_multimodal_tool_name_pipeline_azure_o3_and_sigv4_port_normalization() -> None:
    """W34-P0-15 & W34-P1-14/16/19/20：多模态图片、tool_name、pipeline 思维链、Azure o3 与 SigV4 端口归一化。"""
    from app.agent.pipeline import convert_to_llm
    from app.ai.capabilities import resolve_capabilities
    from app.ai.native_protocols import (
        build_bedrock_wire,
        build_gemini_wire,
        clean_schema_for_gemini,
        sign_aws_sigv4,
    )
    from app.ai.protocols import build_request
    from app.ai.types import AgentMessage, ImageBlock, ThinkingBlock

    msgs = [
        LLMMessage(
            role="user", content="look", images=(ImageBlock(mime_type="image/png", data="QUJD"),)
        ),
        LLMMessage(
            role="tool",
            content="err out",
            tool_call_id="tc_1",
            tool_name="read_file",
            is_error=True,
            tool_images=(ImageBlock(mime_type="image/jpeg", data="REVG"),),
        ),
    ]
    _, _, gem_payload = build_gemini_wire(
        is_vertex=False,
        base_url="https://generativelanguage.googleapis.com",
        api_key="k",
        model="gemini-2.5-pro",
        messages=msgs,
    )
    user_parts = gem_payload["contents"][0]["parts"]
    assert any(p.get("inlineData", {}).get("data") == "QUJD" for p in user_parts)
    fn_resp = next(p["functionResponse"] for p in user_parts if "functionResponse" in p)
    assert fn_resp["name"] == "read_file"

    _, _, br_payload = build_bedrock_wire(
        base_url="https://bedrock-runtime.us-east-1.amazonaws.com",
        api_key="AK:SK",
        model="amazon.nova-pro-v1:0",
        messages=msgs,
        tool_choice="none",
    )
    assert "toolConfig" not in br_payload
    br_blocks = br_payload["messages"][0]["content"]
    assert any("image" in b for b in br_blocks)
    tr_blk = next(b["toolResult"] for b in br_blocks if "toolResult" in b)
    assert tr_blk["status"] == "error"
    assert tr_blk["content"][1]["image"]["format"] == "jpeg"

    # Azure o3-mini 使用 max_completion_tokens
    caps_o3 = resolve_capabilities("o3-mini", protocol="azure", provider="azure_openai")
    az_wire = build_request(
        "azure",
        base_url="https://demo.openai.azure.com",
        api_key="ak",
        model="o3-mini",
        messages=[{"role": "user", "content": "hi"}],
        temperature=0.0,
        max_tokens=1024,
        stream=False,
        capabilities=caps_o3,
    )
    assert "max_completion_tokens" in az_wire.payload and "max_tokens" not in az_wire.payload

    # SigV4 :443 端口与同名头大小写清洗归一化
    h1 = sign_aws_sigv4(
        "POST",
        "https://bedrock-runtime.us-east-1.amazonaws.com:443/model/m/converse",
        {"Content-Type": "application/json", "HOST": "BAD"},
        b"{}",
        access_key="AK",
        secret_key="SK",
        region="us-east-1",
        amz_date="20261208T000000Z",
    )
    h2 = sign_aws_sigv4(
        "POST",
        "https://bedrock-runtime.us-east-1.amazonaws.com/model/m/converse",
        {"content-type": "application/json"},
        b"{}",
        access_key="AK",
        secret_key="SK",
        region="us-east-1",
        amz_date="20261208T000000Z",
    )
    assert h1["Authorization"] == h2["Authorization"]

    # clean_schema_for_gemini 剥离 $defs/$ref/const/default/title/oneOf
    cleaned = clean_schema_for_gemini(
        {
            "$defs": {"X": {"type": "string"}},
            "title": "Demo",
            "default": "x",
            "oneOf": [{"type": "string"}, {"type": "null"}],
        }
    )
    assert "$defs" not in cleaned and "title" not in cleaned and "default" not in cleaned
    assert cleaned["type"] == "string" and cleaned["nullable"] is True

    # pipeline 同协议同模型保留思维链（需带源/目标身份元数据）
    out_llm = convert_to_llm(
        [
            AgentMessage(
                role="assistant",
                blocks=[ThinkingBlock(thinking="thought")],
                metadata={
                    "provider": "google_gemini",
                    "model": "gemini-2.5-pro",
                    "protocol": "gemini",
                },
            )
        ],
        target_provider="google_gemini",
        target_model="gemini-2.5-pro",
        target_protocol="gemini",
    )
    assert len(out_llm) == 1 and "thought" in out_llm[0].reasoning_content


def test_new_cloud_preset_models_pricing_per_1m_and_backward_compat() -> None:
    """回归：4 个新云供应商预设共 8 个模型的 *_per_1m 定价解析准确且 *_per_token 优先。"""
    from app.ai.capabilities import parse_model_pricing
    from app.ai.catalog import get_llm_provider

    expected = {
        ("google_gemini", "gemini-2.5-pro"): (1.25e-6, 10.0e-6, 0.31e-6),
        ("google_gemini", "gemini-2.5-flash"): (0.3e-6, 2.5e-6, 0.075e-6),
        ("vertex_ai", "gemini-2.5-pro"): (1.25e-6, 10.0e-6, 0.31e-6),
        ("vertex_ai", "gemini-2.5-flash"): (0.3e-6, 2.5e-6, 0.075e-6),
        ("aws_bedrock", "anthropic.claude-sonnet-4-20250514-v1:0"): (3.0e-6, 15.0e-6, 0.3e-6),
        ("aws_bedrock", "amazon.nova-pro-v1:0"): (0.8e-6, 3.2e-6, 0.2e-6),
        ("azure_openai", "gpt-4o"): (2.5e-6, 10.0e-6, 1.25e-6),
        ("azure_openai", "o3-mini"): (1.1e-6, 4.4e-6, 0.55e-6),
    }
    checked = 0
    for pid in ("google_gemini", "vertex_ai", "aws_bedrock", "azure_openai"):
        preset = get_llm_provider(pid)
        assert preset is not None
        for pm in preset.models:
            parsed = parse_model_pricing(pm.pricing)
            assert parsed is not None
            exp_in, exp_out, exp_cr = expected[(pid, pm.id)]
            assert parsed.input_per_token == pytest.approx(exp_in)
            assert parsed.output_per_token == pytest.approx(exp_out)
            assert parsed.cache_read_per_token == pytest.approx(exp_cr)
            checked += 1
    assert checked == 8

    # *_per_token 优先于 *_per_1m，且阶梯定价同时支持 *_per_1m 键名。
    mixed = parse_model_pricing(
        {
            "input_per_token": 2e-6,
            "input_per_1m": 99.0,
            "output_per_1m": 8.0,
            "cache_write_per_1m": 4.0,
            "cache_write_1h_per_1m": 6.0,
            "tiers": [
                {
                    "input_tokens_above": 200_000,
                    "input_per_1m": 5.0,
                    "cache_write_1h_per_1m": 10.0,
                }
            ],
        }
    )
    assert mixed is not None
    assert mixed.input_per_token == pytest.approx(2e-6)
    assert mixed.output_per_token == pytest.approx(8.0 / 1_000_000.0)
    assert mixed.cache_write_per_token == pytest.approx(4.0 / 1_000_000.0)
    assert mixed.cache_write_1h_per_token == pytest.approx(6.0 / 1_000_000.0)
    assert len(mixed.tiers) == 1
    assert mixed.tiers[0].input_per_token == pytest.approx(5.0 / 1_000_000.0)
    assert mixed.tiers[0].cache_write_1h_per_token == pytest.approx(10.0 / 1_000_000.0)


@pytest.mark.asyncio
async def test_bedrock_official_fips_regex_and_gateway_none_auth_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回归：Bedrock FIPS 正则放行官方端点并拒绝伪造主机；LLMGateway auth_type=none 不触发 SigV4。"""
    from app.ai.gateway import LLMGateway
    from app.ai.native_protocols import is_official_aws_bedrock_endpoint

    assert is_official_aws_bedrock_endpoint("https://bedrock-runtime-fips.us-east-1.amazonaws.com")
    assert is_official_aws_bedrock_endpoint("https://bedrock-runtime.cn-north-1.amazonaws.com.cn")
    assert not is_official_aws_bedrock_endpoint("https://bedrock-runtime-evil.amazonaws.com")
    assert not is_official_aws_bedrock_endpoint("https://bedrock-runtime.-us-east-1.amazonaws.com")
    assert not is_official_aws_bedrock_endpoint("https://bedrock-runtime.us-east-1-.amazonaws.com")

    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "AKIAIOSFODNN7EXAMPLE")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY")
    monkeypatch.setenv("AWS_SESSION_TOKEN", "session-secret-token")

    cfg = replace(
        _clean_ai_config(
            llm_provider="aws_bedrock",
            llm_protocol="bedrock",
            llm_base_url="https://bedrock-runtime.us-east-1.amazonaws.com",
            llm_model="amazon.nova-pro-v1:0",
            llm_api_key="AKIAIOSFODNN7EXAMPLE:wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
        ),
        llm_auth_type="none",
    )
    gw = LLMGateway(cfg)
    wire = gw._wire(
        messages=[{"role": "user", "content": "hi"}],
        model="amazon.nova-pro-v1:0",
        temperature=0.0,
        max_tokens=128,
        stream=False,
    )
    assert not any(
        k.lower() == "authorization" or k.lower().startswith("x-amz-") for k in wire.headers
    )
    _, prep_wire = await gw._prepare_wire(
        messages=[{"role": "user", "content": "hi"}],
        role=None,
        temperature=0.0,
        max_tokens=128,
        stream=False,
    )
    assert not any(
        k.lower() == "authorization" or k.lower().startswith("x-amz-") for k in prep_wire.headers
    )


def test_gemini_contents_first_user_and_url_single_segment_encoding() -> None:
    """回归：Gemini 首条 assistant 自动前置 user 占位，且含 / 的模型名整段 URL 编码。"""
    from app.ai.native_protocols import _build_gemini_contents, build_gemini_url

    _, contents = _build_gemini_contents([{"role": "assistant", "content": "先说话的模型消息"}])
    assert contents[0] == {"role": "user", "parts": [{"text": " "}]}
    assert contents[1]["role"] == "model"

    url_slash = build_gemini_url(
        "https://generativelanguage.googleapis.com",
        "gemini-2.5-pro/evil",
        stream=False,
    )
    assert "/v1beta/models/gemini-2.5-pro%2Fevil:generateContent" in url_slash
    assert "/evil:" not in url_slash

    url_prefixed = build_gemini_url(
        "https://generativelanguage.googleapis.com",
        "models/gemini-2.5-pro",
        stream=False,
    )
    assert url_prefixed.endswith("/v1beta/models/gemini-2.5-pro:generateContent")


def test_sse_error_details_retryable_classification_and_terminal_guards() -> None:
    """回归：Gemini/Bedrock SSE 错误保留分类标识、瞬态错误可重试、结束帧守卫准确识别。"""
    from app.ai.gateway import _is_terminal_sse_payload
    from app.ai.native_protocols import parse_bedrock_stream_chunk, parse_gemini_stream_chunk
    from app.ai.stream import is_retryable_provider_error

    gem_err_429 = parse_gemini_stream_chunk(
        {"error": {"code": 429, "status": "RESOURCE_EXHAUSTED", "message": "Rate limit"}}
    )
    assert gem_err_429[0][0] == "error"
    assert "429" in gem_err_429[0][1] and "RESOURCE_EXHAUSTED" in gem_err_429[0][1]

    gem_err_503 = parse_gemini_stream_chunk(
        {"error": {"code": 503, "status": "UNAVAILABLE", "message": "Service busy"}}
    )
    assert "503" in gem_err_503[0][1] and "UNAVAILABLE" in gem_err_503[0][1]

    br_err_internal = parse_bedrock_stream_chunk(
        {"internalServerException": {"message": "upstream failure"}}
    )
    assert br_err_internal == [("error", "internalServerException: upstream failure")]

    br_err_stream = parse_bedrock_stream_chunk(
        {"modelStreamErrorException": {"message": "stream aborted"}}
    )
    assert br_err_stream == [("error", "modelStreamErrorException: stream aborted")]

    assert is_retryable_provider_error("internalServerException: upstream failure") is True
    assert is_retryable_provider_error("modelStreamErrorException: stream aborted") is True
    assert is_retryable_provider_error("RESOURCE_EXHAUSTED") is True

    # Gemini 与 Bedrock SSE 终止守卫：中间文本返回 False，真实终止帧返回 True。
    assert (
        _is_terminal_sse_payload(
            "gemini",
            json.dumps({"candidates": [{"content": {"parts": [{"text": "hello"}]}}]}),
        )
        is False
    )
    assert (
        _is_terminal_sse_payload(
            "gemini",
            json.dumps({"candidates": [{"finishReason": "STOP"}]}),
        )
        is True
    )
    assert (
        _is_terminal_sse_payload(
            "bedrock",
            json.dumps({"contentBlockDelta": {"contentBlockIndex": 0, "delta": {"text": "hi"}}}),
        )
        is False
    )
    assert (
        _is_terminal_sse_payload(
            "bedrock",
            json.dumps({"messageStop": {"stopReason": "end_turn"}}),
        )
        is True
    )


@pytest.mark.asyncio
async def test_gateway_bedrock_eventstream_requires_terminal_frame_before_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """回归：Bedrock EventStream 0 帧或无 messageStop 提前断流不得置 saw_terminal 误清失败计数。"""
    from app.ai import gateway as gw_mod
    from app.ai.gateway import LLMGateway

    partial_bin = encode_aws_eventstream_frame(
        {":message-type": "event", ":event-type": "contentBlockDelta"},
        json.dumps({"contentBlockIndex": 0, "delta": {"text": "partial"}}).encode("utf-8"),
    )

    def _make_client(payload_bytes: bytes) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda _req: httpx.Response(
                    200,
                    content=payload_bytes,
                    headers={"content-type": "application/vnd.amazon.eventstream"},
                )
            )
        )

    outcomes: list[tuple[bool, bool]] = []
    monkeypatch.setattr(
        gw_mod,
        "record_route_outcome",
        lambda _cfg, *, reason, session_id, success, retryable=False, fallback_used=False: (
            outcomes.append((success, retryable))
        ),
    )

    cfg = _clean_ai_config(
        llm_provider="aws_bedrock",
        llm_protocol="bedrock",
        llm_base_url="https://bedrock-runtime.us-east-1.amazonaws.com",
        llm_model="amazon.nova-pro-v1:0",
        llm_api_key="AKIAIOSFODNN7EXAMPLE:wJalrXUtnFEMI/K7MDENG/bPxRfiCYEXAMPLEKEY",
    )

    for raw_bytes in (b"", partial_bin):
        client = _make_client(raw_bytes)
        monkeypatch.setattr(gw_mod, "get_http_client", lambda c=client: c)
        try:
            gw = LLMGateway(cfg)
            async for _ in gw.stream(
                [{"role": "user", "content": "hi"}],
                reason="user",
                session_id="s-bedrock-term",
            ):
                pass
            async for _ in gw.stream_with_tools(
                [{"role": "user", "content": "hi"}],
                tools=[
                    {
                        "type": "function",
                        "function": {
                            "name": "ping",
                            "description": "ping",
                            "parameters": {"type": "object", "properties": {}},
                        },
                    }
                ],
                reason="user",
                session_id="s-bedrock-term",
            ):
                pass
        finally:
            await client.aclose()

    assert outcomes == []

    # 含 messageStop 时才应记录 success=True
    complete_bin = partial_bin + encode_aws_eventstream_frame(
        {":message-type": "event", ":event-type": "messageStop"},
        json.dumps({"stopReason": "end_turn"}).encode("utf-8"),
    )
    ok_client = _make_client(complete_bin)
    monkeypatch.setattr(gw_mod, "get_http_client", lambda c=ok_client: c)
    try:
        gw = LLMGateway(cfg)
        async for _ in gw.stream(
            [{"role": "user", "content": "hi"}],
            reason="user",
            session_id="s-bedrock-term",
        ):
            pass
    finally:
        await ok_client.aclose()

    assert outcomes == [(True, False)]
