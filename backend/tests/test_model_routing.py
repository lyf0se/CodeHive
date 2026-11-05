from __future__ import annotations

import pytest

from app.agents.gateway import LLMGateway
from app.ai.runtime import AIConfig, parse_role_models


def _config(role_models: dict[str, str] | None = None) -> AIConfig:
    return AIConfig(
        llm_provider="custom",
        llm_base_url="http://localhost:11434/v1",
        llm_model="base-model",
        llm_api_key="test-key",
        llm_temperature=0.1,
        llm_max_tokens=128,
        embedding_provider="hash",
        embedding_base_url="",
        embedding_model="hash-1024",
        embedding_api_key="",
        embedding_dim=1024,
        role_models=role_models or {},
    )


def test_parse_role_models_reads_json_map() -> None:
    assert parse_role_models('{"planner":"strong","coder":"cheap"}') == {
        "planner": "strong",
        "coder": "cheap",
    }


def test_parse_role_models_ignores_invalid_payloads() -> None:
    assert parse_role_models("") == {}
    assert parse_role_models("not-json") == {}
    assert parse_role_models('["planner"]') == {}
    assert parse_role_models('{"planner":""}') == {}


def test_model_for_uses_role_override_and_fallback() -> None:
    gateway = LLMGateway(_config({"planner": "strong-model"}))
    assert gateway.model_for("planner") == "strong-model"
    assert gateway.model_for("coder") == "base-model"
    assert gateway.model_for(None) == "base-model"


@pytest.mark.asyncio
async def test_complete_sends_the_role_model(monkeypatch: pytest.MonkeyPatch) -> None:
    captured: dict[str, object] = {}

    class FakeResponse:
        status_code = 200

        def json(self):
            return {
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1},
                "model": "strong-model",
            }

    async def fake_post(url, headers, payload):
        captured["payload"] = payload
        return FakeResponse()

    monkeypatch.setattr("app.agents.gateway._post_chat", fake_post)

    result = await LLMGateway(_config({"planner": "strong-model"})).complete(
        [{"role": "user", "content": "hi"}],
        role="planner",
    )

    payload = captured["payload"]
    assert isinstance(payload, dict)
    assert payload["model"] == "strong-model"
    assert result.model == "strong-model"
