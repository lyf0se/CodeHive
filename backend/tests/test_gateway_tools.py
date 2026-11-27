from __future__ import annotations

from dataclasses import replace

import pytest

from app.agents.gateway import LLMGateway
from app.ai.runtime import env_config


@pytest.mark.asyncio
async def test_complete_with_tools_parses_tool_calls(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict = {}

    class FakeResponse:
        status_code = 200

        def json(self) -> dict:
            return {
                "model": "test-model",
                "choices": [
                    {
                        "message": {
                            "content": "",
                            "tool_calls": [
                                {
                                    "id": "call-1",
                                    "type": "function",
                                    "function": {
                                        "name": "search_code",
                                        "arguments": '{"query": "order"}',
                                    },
                                },
                                {
                                    "id": "call-2",
                                    "type": "function",
                                    "function": {
                                        "name": "finish",
                                        "arguments": {"answer": "done"},
                                    },
                                },
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 12, "completion_tokens": 7},
            }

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

        async def post(self, url, headers, json):
            captured.update({"url": url, "headers": headers, "payload": json})
            return FakeResponse()

    from app.ai import http as _ai_http

    monkeypatch.setattr(_ai_http, "_client", FakeClient())
    config = replace(env_config(), llm_api_key="sk-test", llm_model="test-model")
    tools = [{"type": "function", "function": {"name": "search_code"}}]

    result = await LLMGateway(config).complete_with_tools(
        [{"role": "user", "content": "go"}], tools, tool_choice="auto"
    )

    assert captured["payload"]["tools"] == tools
    assert captured["payload"]["tool_choice"] == "auto"
    assert result.tokens_in == 12
    assert result.tokens_out == 7
    assert [(call.id, call.name) for call in result.tool_calls or []] == [
        ("call-1", "search_code"),
        ("call-2", "finish"),
    ]
    # dict arguments 也会被序列化成字符串
    assert result.tool_calls[1].arguments == '{"answer": "done"}'
