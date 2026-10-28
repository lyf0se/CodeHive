from __future__ import annotations

from app.ai.catalog import RERANK_PROVIDERS
from app.ai.runtime import AIConfig
from app.schemas.ai import AIConfigUpdate, RerankConfigIn
from app.services.ai_settings_service import build_draft, view_of


def _base() -> AIConfig:
    return AIConfig(
        llm_provider="qwen",
        llm_base_url="https://example.com/v1",
        llm_model="qwen3.7-plus",
        llm_api_key="sk-llm-secret",
        llm_temperature=0.1,
        llm_max_tokens=2048,
        embedding_provider="qwen",
        embedding_base_url="https://example.com/v1",
        embedding_model="qwen3.7-text-embedding",
        embedding_api_key="sk-embed-secret",
        embedding_dim=1024,
    )


def test_rerank_defaults_off() -> None:
    config = _base()
    assert config.rerank_enabled is False
    assert config.rerank_configured is False


def test_apply_rerank_preset_fills_url_and_model() -> None:
    config = build_draft(
        _base(),
        AIConfigUpdate(rerank=RerankConfigIn(provider="dashscope-rerank", api_key="sk-rr", enabled=True)),
    )

    assert config.rerank_provider == "dashscope-rerank"
    assert config.rerank_base_url.endswith("/text-rerank/text-rerank")
    assert config.rerank_model == "qwen3-rerank"
    assert config.rerank_api_key == "sk-rr"
    assert config.rerank_enabled is True
    assert config.rerank_configured is True
    assert config.rerank_api_style == "dashscope"


def test_apply_rerank_keeps_stored_key_when_omitted() -> None:
    current = build_draft(
        _base(),
        AIConfigUpdate(rerank=RerankConfigIn(provider="dashscope-rerank", api_key="sk-rr", enabled=True)),
    )
    updated = build_draft(
        current,
        AIConfigUpdate(rerank=RerankConfigIn(provider="siliconflow-rerank", enabled=False)),
    )

    assert updated.rerank_api_key == "sk-rr"
    assert updated.rerank_enabled is False
    assert updated.rerank_api_style == "openai"


def test_view_masks_rerank_key_and_lists_catalog() -> None:
    config = build_draft(
        _base(),
        AIConfigUpdate(rerank=RerankConfigIn(provider="dashscope-rerank", api_key="sk-1234567890", enabled=True)),
    )
    view = view_of(config)

    assert view.rerank.enabled is True
    assert view.rerank.configured is True
    assert view.rerank.api_key_set is True
    assert view.rerank.api_key_hint == "••••7890"
    assert "sk-1234567890" not in view.model_dump_json()
    assert [item.id for item in view.catalog["rerank"]] == [item.id for item in RERANK_PROVIDERS]


def test_unknown_rerank_provider_is_rejected() -> None:
    import pytest

    from app.core.errors import AppError

    with pytest.raises(AppError):
        build_draft(_base(), AIConfigUpdate(rerank=RerankConfigIn(provider="nope")))
