"""W2-P1-3：轮间热切配置必须克隆安装，禁止原地污染共享 Provider 配置。"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from app.agent.agent import AgentRuntime
from app.agent.queue_mode import TurnConfig
from app.ai.runtime import AIConfig
from app.ai.stream import HttpModelProvider


def _config(**overrides: Any) -> AIConfig:
    base = AIConfig(
        llm_provider="anthropic",
        llm_base_url="https://api.example.com/v1",
        llm_api_key="{{SECRET_testkey0000000000000000000000}}",
        llm_model="m1",
        llm_protocol="anthropic",
        llm_temperature=0.1,
        llm_max_tokens=4096,
        embedding_provider="hash",
        embedding_base_url="",
        embedding_model="hash-1024",
        embedding_api_key="",
        embedding_dim=1024,
    )
    return replace(base, **overrides)


class _ConfigProxy:
    """模拟 CacheWarmingProvider 形态：只读 config property + 向下代理 _inner。"""

    def __init__(self, inner: Any) -> None:
        self._inner = inner

    @property
    def config(self) -> Any:
        return self._inner.config

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def test_apply_turn_config_clones_shared_config_without_mutation(tmp_path: Path) -> None:
    """共享配置对象必须保持不变，仅替换当前 Provider 持有的引用。"""
    shared = _config()
    provider = HttpModelProvider(config=shared)
    sibling = HttpModelProvider(config=shared)
    runtime = AgentRuntime(workspace_root=tmp_path, provider=provider)

    runtime._apply_turn_config(
        TurnConfig(model="m2", thinking_level="high", context_window_tokens=64000)
    )

    # 原共享配置完全未被修改。
    assert shared.llm_model == "m1"
    assert shared.llm_thinking_level == "off"
    assert shared.llm_context_tokens is None
    # 当前 Provider 换成新克隆。
    new_cfg = provider.config
    assert new_cfg is not shared
    assert new_cfg.llm_model == "m2"
    assert new_cfg.role_models.get("chat") == "m2"
    assert new_cfg.llm_thinking_level == "high"
    assert new_cfg.llm_context_tokens == 64000
    # 其他会话仍持有原配置，防止跨会话污染。
    assert sibling.config is shared
    assert sibling.config.llm_model == "m1"


def test_apply_turn_config_unwraps_cache_provider_and_clears_stale_window(
    tmp_path: Path,
) -> None:
    """包装层下也要替换内层配置，且换模型时清空旧模型窗口。"""
    shared = _config(llm_context_tokens=111111, role_models={"chat": "m1"})
    inner = HttpModelProvider(config=shared)
    runtime = AgentRuntime(workspace_root=tmp_path, provider=_ConfigProxy(inner))

    runtime._apply_turn_config(TurnConfig(model="m2", thinking_level="high"))

    assert shared.llm_model == "m1"
    assert shared.role_models == {"chat": "m1"}
    assert shared.llm_context_tokens == 111111
    assert inner.config is not shared
    assert inner.config.llm_model == "m2"
    # role_models 必须克隆，不能与原配置共享同一个 dict。
    assert inner.config.role_models == {"chat": "m2"}
    assert inner.config.role_models is not shared.role_models
    # 未显式指定新窗口时清空旧模型窗口，交由能力画像重新解析。
    assert inner.config.llm_context_tokens is None
    assert inner.config.llm_thinking_level == "high"


def test_apply_turn_config_ignores_unknown_config_shape(tmp_path: Path) -> None:
    """非 dataclass 配置不崩溃、不做原地修改。"""

    class _OpaqueConfig:
        pass

    opaque = _OpaqueConfig()

    class _OpaqueProvider(HttpModelProvider):
        @property
        def config(self) -> Any:
            return opaque

    runtime = AgentRuntime(workspace_root=tmp_path, provider=_OpaqueProvider())
    runtime._apply_turn_config(TurnConfig(model="m2", thinking_level="high"))

    assert not hasattr(opaque, "llm_model")
    assert not hasattr(opaque, "llm_thinking_level")
