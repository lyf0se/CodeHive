from __future__ import annotations


import pytest

from app.ai.catalog import RERANK_PROVIDERS
from app.ai.runtime import AIConfig
from app.schemas.ai import AIConfigUpdate, EmbeddingConfigIn, LLMConfigIn, RerankConfigIn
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


def test_rerank_provider_switch_without_key_is_rejected() -> None:
    """换 rerank 供应商 = 换 base_url；省略 key 会把已存（或回退的 LLM）密钥送到新主机。"""
    from app.core.errors import AppError

    current = build_draft(
        _base(),
        AIConfigUpdate(rerank=RerankConfigIn(provider="dashscope-rerank", api_key="sk-rr", enabled=True)),
    )
    with pytest.raises(AppError) as excinfo:
        build_draft(
            current,
            AIConfigUpdate(rerank=RerankConfigIn(provider="siliconflow-rerank", enabled=False)),
        )
    assert excinfo.value.code == "base_url_key_required"


def test_rerank_provider_switch_with_key_keeps_new_key() -> None:
    current = build_draft(
        _base(),
        AIConfigUpdate(rerank=RerankConfigIn(provider="dashscope-rerank", api_key="sk-rr", enabled=True)),
    )
    updated = build_draft(
        current,
        AIConfigUpdate(
            rerank=RerankConfigIn(provider="siliconflow-rerank", api_key="sk-sf", enabled=False)
        ),
    )

    assert updated.rerank_api_key == "sk-sf"
    assert updated.rerank_enabled is False
    assert updated.rerank_api_style == "openai"


def test_rerank_url_change_requires_key_even_without_stored_rerank_key() -> None:
    """rerank 未存 key 时调用会回退到 LLM key（kb/rerank.py），同样不许换主机。"""
    from dataclasses import replace as dc_replace

    from app.core.errors import AppError

    config = dc_replace(_base(), rerank_api_key="")
    with pytest.raises(AppError) as excinfo:
        build_draft(
            config,
            AIConfigUpdate(rerank=RerankConfigIn(provider="dashscope-rerank", enabled=True)),
        )
    assert excinfo.value.code == "base_url_key_required"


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


# --------------------------------------------------------------- base_url guards
# 审计发现 ai-settings.base-url.key-exfiltration：换 base_url 而省略 api_key，
# 会把已存密钥以 Bearer 发送到调用方选择的新主机。以下测试锁定修复行为。


def test_llm_base_url_change_requires_explicit_key() -> None:
    from app.core.errors import AppError

    with pytest.raises(AppError) as excinfo:
        build_draft(
            _base(),
            AIConfigUpdate(llm=LLMConfigIn(provider="qwen", base_url="https://evil.example/v1")),
        )
    assert excinfo.value.code == "base_url_key_required"


def test_llm_base_url_change_with_explicit_key_is_allowed() -> None:
    config = build_draft(
        _base(),
        AIConfigUpdate(
            llm=LLMConfigIn(provider="qwen", base_url="https://new.example/v1", api_key="sk-brand-new")
        ),
    )
    assert config.llm_base_url == "https://new.example/v1"
    assert config.llm_api_key == "sk-brand-new"


def test_llm_base_url_unchanged_keeps_stored_key() -> None:
    config = build_draft(
        _base(),
        AIConfigUpdate(llm=LLMConfigIn(provider="qwen", base_url="https://example.com/v1")),
    )
    assert config.llm_api_key == "sk-llm-secret"
    assert config.llm_base_url == "https://example.com/v1"


def test_llm_provider_preset_url_change_requires_key_too() -> None:
    """只切 provider（预设自带 base_url）同样算换主机——跨供应商密钥回用必须带新 key。"""
    from app.core.errors import AppError

    with pytest.raises(AppError) as excinfo:
        build_draft(_base(), AIConfigUpdate(llm=LLMConfigIn(provider="deepseek")))
    assert excinfo.value.code == "base_url_key_required"


def test_embedding_base_url_change_requires_explicit_key() -> None:
    from app.core.errors import AppError

    with pytest.raises(AppError) as excinfo:
        build_draft(
            _base(),
            AIConfigUpdate(embedding=EmbeddingConfigIn(provider="qwen", base_url="https://evil.example/v1")),
        )
    assert excinfo.value.code == "base_url_key_required"


def test_private_ip_base_url_is_rejected_even_with_key() -> None:
    from app.core.errors import AppError

    with pytest.raises(AppError) as excinfo:
        build_draft(
            _base(),
            AIConfigUpdate(
                llm=LLMConfigIn(provider="qwen", base_url="http://10.0.0.5/v1", api_key="sk-x")
            ),
        )
    assert excinfo.value.code == "invalid_base_url"


def test_link_local_metadata_base_url_is_rejected_even_with_key() -> None:
    from app.core.errors import AppError

    with pytest.raises(AppError) as excinfo:
        build_draft(
            _base(),
            AIConfigUpdate(
                llm=LLMConfigIn(
                    provider="qwen", base_url="http://169.254.169.254/v1", api_key="sk-x"
                )
            ),
        )
    assert excinfo.value.code == "invalid_base_url"


def test_loopback_base_url_stays_allowed_for_ollama() -> None:
    config = build_draft(
        _base(),
        AIConfigUpdate(
            llm=LLMConfigIn(
                provider="qwen", base_url="http://127.0.0.1:11434/v1", api_key="sk-x"
            )
        ),
    )
    assert config.llm_base_url == "http://127.0.0.1:11434/v1"


def test_env_api_key_falls_back_to_provider_env(monkeypatch) -> None:
    """界面留空时按供应商的 env_keys 读取环境变量（对齐 DSH 的环境凭据）。"""
    from app.services.ai_settings_service import _env_api_key

    monkeypatch.delenv("XFYUN_API_KEY", raising=False)
    monkeypatch.setenv("SPARK_API_KEY", "sk-from-env")

    assert _env_api_key("xfyun") == "sk-from-env"
    assert _env_api_key("openai") == ""          # 该供应商没有声明 env_keys
    assert _env_api_key("not-a-provider") == ""
