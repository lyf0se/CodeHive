from __future__ import annotations


import pytest

from app.ai.runtime import AIConfig
from app.schemas.ai import AIConfigUpdate, EmbeddingConfigIn, LLMConfigIn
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
            llm=LLMConfigIn(
                provider="qwen", base_url="https://new.example/v1", api_key="sk-brand-new"
            )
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


def test_llm_provider_preset_url_change_requires_key_too(monkeypatch: pytest.MonkeyPatch) -> None:
    """跨供应商切预设默认地址不继承旧供应商密钥，修改新预设地址仍需显式提供新 key。"""
    from app.core.errors import AppError

    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    cfg = build_draft(_base(), AIConfigUpdate(llm=LLMConfigIn(provider="deepseek")))
    assert cfg.llm_provider == "deepseek"
    assert cfg.llm_base_url == "https://api.deepseek.com/v1"
    assert cfg.llm_api_key == ""

    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-ds-env")
    with pytest.raises(AppError) as excinfo:
        build_draft(
            _base(),
            AIConfigUpdate(
                llm=LLMConfigIn(provider="deepseek", base_url="https://evil.example/v1")
            ),
        )
    assert excinfo.value.code == "base_url_key_required"


def test_embedding_base_url_change_requires_explicit_key() -> None:
    from app.core.errors import AppError

    with pytest.raises(AppError) as excinfo:
        build_draft(
            _base(),
            AIConfigUpdate(
                embedding=EmbeddingConfigIn(provider="qwen", base_url="https://evil.example/v1")
            ),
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
            llm=LLMConfigIn(provider="qwen", base_url="http://127.0.0.1:11434/v1", api_key="sk-x")
        ),
    )
    assert config.llm_base_url == "http://127.0.0.1:11434/v1"


def test_env_api_key_falls_back_to_provider_env(monkeypatch) -> None:
    """界面留空时按供应商的 env_keys 读取环境变量。"""
    from app.services.ai_settings_service import _env_api_key

    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "sk-from-env")

    assert _env_api_key("anthropic") == "sk-from-env"
    assert _env_api_key("custom") == ""  # 自定义网关没有声明 env_keys
    assert _env_api_key("not-a-provider") == ""


def test_multiple_llm_profiles_preserve_keys_and_switch_models() -> None:
    """多模型套餐：新增第二个套餐不会覆盖第一个套餐的密钥，且可在已保存套餐间无损切换。"""

    # 1. 保存第一套套餐（讯飞星火免费套餐，包含 spark-x2.6 与 spark-lite）
    cfg1 = build_draft(
        _base(),
        AIConfigUpdate(
            llm=LLMConfigIn(
                profile_id="plan-spark",
                profile_name="讯飞星火免费套餐",
                provider="xfyun",
                base_url="https://maas-api.cn-huabei-1.xf-yun.com/v2",
                model="spark-x2.6",
                models=["spark-x2.6", "spark-lite"],
                api_key="sk-spark-free-secret",
            )
        ),
    )
    assert cfg1.llm_profile_id == "plan-spark"
    assert cfg1.llm_model == "spark-x2.6"
    assert len(cfg1.llm_profiles) == 1
    assert cfg1.llm_profiles[0].models == ("spark-x2.6", "spark-lite")

    # 2. 新增第二套套餐（DeepSeek 主力套餐）
    cfg2 = build_draft(
        cfg1,
        AIConfigUpdate(
            llm=LLMConfigIn(
                profile_id="plan-deepseek",
                profile_name="DeepSeek 官方套餐",
                provider="deepseek",
                base_url="https://api.deepseek.com/v1",
                model="deepseek-chat",
                models=["deepseek-chat", "deepseek-reasoner"],
                api_key="sk-deepseek-pro-secret",
            )
        ),
    )
    assert cfg2.llm_profile_id == "plan-deepseek"
    assert cfg2.llm_provider == "deepseek"
    assert cfg2.llm_model == "deepseek-chat"
    assert cfg2.llm_api_key == "sk-deepseek-pro-secret"
    assert len(cfg2.llm_profiles) == 2

    # 3. 从输入框右下角一键切回「讯飞星火免费套餐」下的 spark-lite（无需重新传 api_key）
    cfg3 = build_draft(
        cfg2,
        AIConfigUpdate(
            llm=LLMConfigIn(
                profile_id="plan-spark",
                provider="xfyun",
                model="spark-lite",
            )
        ),
    )
    assert cfg3.llm_profile_id == "plan-spark"
    assert cfg3.llm_provider == "xfyun"
    assert cfg3.llm_model == "spark-lite"
    assert cfg3.llm_api_key == "sk-spark-free-secret"

    # 4. 视图输出包含两个已配置套餐且标记当前激活项
    view = view_of(cfg3)
    assert len(view.llm_profiles) == 2
    by_id = {p.id: p for p in view.llm_profiles}
    assert by_id["plan-spark"].active is True
    assert by_id["plan-spark"].configured is True
    assert by_id["plan-deepseek"].active is False
    assert by_id["plan-deepseek"].configured is True

    # 5. 删除非激活套餐 plan-deepseek
    cfg4 = build_draft(cfg3, AIConfigUpdate(delete_profile_id="plan-deepseek"))
    assert len(cfg4.llm_profiles) == 1
    assert cfg4.llm_profiles[0].id == "plan-spark"
