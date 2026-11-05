from __future__ import annotations

import json
from dataclasses import replace
from typing import Any

import pytest

from app.agents.gateway import LLMGateway
from app.ai.runtime import env_config
from app.api.chat import format_sse


def test_format_sse_frame_is_single_line_json() -> None:
    frame = format_sse("delta", {"text": "第一行\n第二行"})

    assert frame.startswith("event: delta\n")
    assert frame.endswith("\n\n")
    header, data = frame.strip().split("\n", 1)
    assert header == "event: delta"
    assert json.loads(data[len("data: ") :]) == {"text": "第一行\n第二行"}


@pytest.mark.asyncio
async def test_stream_yields_content_deltas(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, Any] = {}

    class FakeResponse:
        status_code = 200

        async def aiter_lines(self):
            for line in [
                'data: {"choices":[{"delta":{"content":"你"}}]}',
                'data: {"choices":[{"delta":{"content":"好"}}]}',
                "",
                'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}',
                "data: [DONE]",
                'data: {"choices":[{"delta":{"content":"ignored"}}]}',
            ]:
                yield line

        async def aread(self) -> bytes:
            return b""

    class FakeStreamContext:
        def __init__(self, response: FakeResponse) -> None:
            self.response = response

        async def __aenter__(self) -> FakeResponse:
            return self.response

        async def __aexit__(self, *args) -> None:
            return None

    class FakeClient:
        is_closed = False

        def __init__(self, **kwargs) -> None:
            pass

        async def aclose(self) -> None:
            return None

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def stream(self, method, url, headers, json):
            captured.update({"url": url, "payload": json})
            return FakeStreamContext(FakeResponse())

    from app.ai import http as _ai_http
    monkeypatch.setattr(_ai_http, "_client", FakeClient())
    config = replace(env_config(), llm_api_key="sk-test", llm_model="test-model")

    chunks = [
        chunk
        async for chunk in LLMGateway(config).stream([{"role": "user", "content": "hi"}])
    ]

    # 新协议：(kind, text)，kind 区分思考过程与正式回答
    assert chunks == [("content", "你"), ("content", "好")]
    assert captured["payload"]["stream"] is True
    assert captured["payload"]["model"] == "test-model"
    assert captured["url"].endswith("/chat/completions")


@pytest.mark.asyncio
async def test_stream_raises_on_http_error(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeResponse:
        status_code = 401

        async def aread(self) -> bytes:
            return b'{"error":"bad key"}'

        async def aiter_lines(self):
            yield ""

    class FakeStreamContext:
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

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return None

        def stream(self, method, url, headers, json):
            return FakeStreamContext()

    from app.ai import http as _ai_http
    monkeypatch.setattr(_ai_http, "_client", FakeClient())
    config = replace(env_config(), llm_api_key="sk-test", llm_model="test-model")

    with pytest.raises(Exception) as excinfo:
        async for _ in LLMGateway(config).stream([{"role": "user", "content": "hi"}]):
            pass

    # 错误信息现在直接带上游原因（401 → 密钥无效提示 + 上游 message）。
    message = str(excinfo.value)
    assert "401" in message
    assert "bad key" in message
    assert "llm_error" in getattr(excinfo.value, "code", "")


@pytest.mark.asyncio
async def test_stream_parses_reasoning_content(monkeypatch: pytest.MonkeyPatch) -> None:
    """推理模型的 reasoning_content 作为独立事件产出（前端折叠展示思考过程）。"""

    class FakeResponse:
        status_code = 200

        async def aiter_lines(self):
            for line in [
                'data: {"choices":[{"delta":{"reasoning_content":"先想一下"}}]}',
                'data: {"choices":[{"delta":{"reasoning_content":"再想一下"}}]}',
                'data: {"choices":[{"delta":{"content":"答案"}}]}',
                "data: [DONE]",
            ]:
                yield line

        async def aread(self) -> bytes:
            return b""

    class FakeStreamContext:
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
            return FakeStreamContext()

    from app.ai import http as _ai_http

    monkeypatch.setattr(_ai_http, "_client", FakeClient())
    config = replace(env_config(), llm_api_key="sk-test", llm_model="test-model")

    events = [
        item
        async for item in LLMGateway(config).stream([{"role": "user", "content": "hi"}])
    ]

    assert events == [
        ("reasoning", "先想一下"),
        ("reasoning", "再想一下"),
        ("content", "答案"),
    ]
