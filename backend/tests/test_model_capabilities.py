"""Coding Agent Phase 1：模型能力画像、鉴权凭证层与网关协议集成测试。"""

from __future__ import annotations

import asyncio
import time
from dataclasses import replace

import pytest

from app.ai.gateway import LLMGateway
from app.ai.capabilities import (
    ModelCapabilities,
    ModelPricing,
    build_thinking_level_map,
    calculate_usage_cost,
    clamp_thinking_level,
    get_supported_thinking_levels,
    parse_model_pricing,
    resolve_capabilities,
)
from app.ai.credentials import (
    CredentialProvider,
    NoAuthProvider,
    OAuthTokenProvider,
    StaticApiKeyProvider,
    resolve_credential_provider,
)
from app.ai.protocols import build_request
from app.ai.runtime import AIConfig, env_config
from app.core.config import Settings


def _base_config(**overrides) -> AIConfig:
    cfg = AIConfig(
        llm_provider="deepseek",
        llm_base_url="https://api.deepseek.com/v1",
        llm_model="deepseek-chat",
        llm_api_key="sk-test",
        llm_temperature=0.2,
        llm_max_tokens=2048,
        embedding_provider="hash",
        embedding_base_url="",
        embedding_model="hash-1024",
        embedding_api_key="",
        embedding_dim=1024,
    )
    return replace(cfg, **overrides)


# ---------------------------------------------------------------- credentials


@pytest.mark.asyncio
async def test_static_api_key_provider_protocols_and_custom_headers() -> None:
    provider = StaticApiKeyProvider("sk-abc")
    assert isinstance(provider, CredentialProvider)
    assert provider.is_configured() is True
    assert await provider.get_headers("openai") == {"Authorization": "Bearer sk-abc"}
    assert await provider.get_headers("responses") == {"Authorization": "Bearer sk-abc"}
    assert await provider.get_headers("anthropic") == {"x-api-key": "sk-abc"}

    custom_header = StaticApiKeyProvider("az-key", header_name="api-key")
    assert await custom_header.get_headers("openai") == {"api-key": "az-key"}
    assert await custom_header.get_headers("anthropic") == {"api-key": "az-key"}

    custom_prefix = StaticApiKeyProvider("tok-1", header_name="Authorization", prefix="Token ")
    assert await custom_prefix.get_headers("anthropic") == {"Authorization": "Token tok-1"}

    empty = StaticApiKeyProvider("   ")
    assert empty.is_configured() is False
    assert await empty.get_headers("openai") == {}


@pytest.mark.asyncio
async def test_no_auth_provider() -> None:
    provider = NoAuthProvider()
    assert provider.is_configured() is True
    for protocol in ("openai", "responses", "anthropic"):
        assert await provider.get_headers(protocol) == {}


@pytest.mark.asyncio
async def test_oauth_provider_sync_refresh_when_empty_or_expiring() -> None:
    calls = 0

    def refresher() -> tuple[str, float]:
        nonlocal calls
        calls += 1
        return f"tok-{calls}", time.time() + 3600

    provider = OAuthTokenProvider("", refresher=refresher)
    assert provider.is_configured() is True
    assert await provider.get_headers("openai") == {"Authorization": "Bearer tok-1"}
    # 未到刷新窗口前应直接复用缓存令牌。
    assert await provider.get_headers("anthropic") == {"Authorization": "Bearer tok-1"}
    assert calls == 1

    # 临近过期（剩余 10s < refresh_skew_s=60s）应触发自动刷新。
    expiring = OAuthTokenProvider(
        "old-tok",
        expires_at=time.time() + 10,
        refresher=refresher,
        refresh_skew_s=60.0,
    )
    assert await expiring.get_headers("openai") == {"Authorization": "Bearer tok-2"}
    assert calls == 2

    # 已过期且无 refresher 时应报告未配置。
    expired_no_refresher = OAuthTokenProvider("stale", expires_at=time.time() - 5, refresher=None)
    assert expired_no_refresher.is_configured() is False


@pytest.mark.asyncio
async def test_oauth_provider_async_refresh_concurrency_safe() -> None:
    refresh_count = 0

    async def async_refresher() -> tuple[str, float]:
        nonlocal refresh_count
        await asyncio.sleep(0.02)
        refresh_count += 1
        return f"async-tok-{refresh_count}", time.time() + 3600

    provider = OAuthTokenProvider("", refresher=async_refresher)
    results = await asyncio.gather(
        provider.get_headers("openai"),
        provider.get_headers("anthropic"),
        provider.get_headers("responses"),
    )
    assert refresh_count == 1
    assert all(item == {"Authorization": "Bearer async-tok-1"} for item in results)


def test_resolve_credential_provider_factory() -> None:
    static_p = resolve_credential_provider(_base_config(llm_api_key="sk-1"))
    assert isinstance(static_p, StaticApiKeyProvider)
    assert static_p.is_configured() is True

    unconfigured_p = resolve_credential_provider(_base_config(llm_api_key=""))
    assert isinstance(unconfigured_p, StaticApiKeyProvider)
    assert unconfigured_p.is_configured() is False

    custom_p = resolve_credential_provider(_base_config(llm_provider="custom", llm_api_key=""))
    assert isinstance(custom_p, NoAuthProvider)
    assert custom_p.is_configured() is True


# --------------------------------------------------------------- capabilities


@pytest.mark.parametrize(
    "model",
    [
        "o1",
        "o1-mini",
        "o1-preview",
        "o3",
        "o3-mini",
        "o4-mini",
        "deepseek-reasoner",
        "deepseek-ai/DeepSeek-R1",
        "qwq-plus",
        "claude-3-7-sonnet-thinking",
    ],
)
def test_resolve_capabilities_identifies_reasoning_models(model: str) -> None:
    caps = resolve_capabilities(model)
    assert caps.is_reasoning_model is True
    assert caps.max_output_tokens >= 8_192


@pytest.mark.parametrize(
    "model",
    [
        "gpt-4o",
        "gpt-4o-mini",
        "gpt-4.1",
        "deepseek-chat",
        "deepseek-v3.2",
        "claude-3-5-sonnet-20241022",
        "qwen-plus",
        "llama3.1:8b",
    ],
)
def test_resolve_capabilities_does_not_misclassify_regular_models(model: str) -> None:
    caps = resolve_capabilities(model)
    assert caps.is_reasoning_model is False


def test_resolve_capabilities_prompt_cache_and_parallel_tools() -> None:
    assert resolve_capabilities("anything", protocol="anthropic").supports_prompt_cache is True
    assert resolve_capabilities("claude-sonnet-4").supports_prompt_cache is True
    assert resolve_capabilities("gpt-4.1").supports_prompt_cache is True
    assert resolve_capabilities("deepseek-chat").supports_prompt_cache is True
    assert resolve_capabilities("gemini-2.5-pro").supports_prompt_cache is True
    assert (
        resolve_capabilities(
            "llama3.1:8b", provider="ollama", protocol="openai"
        ).supports_prompt_cache
        is False
    )

    assert resolve_capabilities("o1-mini").supports_parallel_tool_calls is False
    assert resolve_capabilities("o3-mini").supports_parallel_tool_calls is True
    assert resolve_capabilities("gpt-4o").supports_parallel_tool_calls is True


def test_resolve_capabilities_limits_and_catalog_override() -> None:
    unknown = resolve_capabilities("unknown-coding-model")
    assert unknown.context_window >= 128_000
    assert unknown.max_output_tokens >= 8_192

    o4_mini = resolve_capabilities("o4-mini")
    assert o4_mini.context_window >= 128_000
    assert 8_192 <= o4_mini.max_output_tokens <= 16_384

    claude = resolve_capabilities("claude-sonnet-4", protocol="anthropic")
    assert 8_192 <= claude.max_output_tokens <= 16_384

    small_window = resolve_capabilities("moonshot-v1-32k")
    assert small_window.context_window == 32_768

    overridden = resolve_capabilities(
        "custom-model", catalog_context=262_144, catalog_max_output=4_096
    )
    assert overridden.context_window == 262_144
    assert overridden.max_output_tokens == 4_096


def test_thinking_level_map_and_upward_clamping() -> None:
    # 1) 真实支持 none/low/high/max 的模型：不包含 medium 与 minimal/xhigh，允许 off。
    ds_map = build_thinking_level_map(["none", "low", "high", "max"])
    assert ds_map == {
        "off": "none",
        "minimal": None,
        "low": "low",
        "medium": None,
        "high": "high",
        "xhigh": None,
        "max": "max",
    }
    ds_caps = resolve_capabilities(
        "workbuddy/deepseek-v4.1-flash",
        catalog_reasoning=True,
        catalog_thinking_level_map=ds_map,
    )
    assert ds_caps.supported_thinking_levels == ("off", "low", "high", "max")
    assert clamp_thinking_level(ds_caps, "medium") == "high"
    assert clamp_thinking_level(ds_caps, "xhigh") == "max"
    assert clamp_thinking_level(ds_caps, "off") == "off"

    # 2) 仅支持 high 的强制思考模型：禁止关闭，off 会向上收敛到 high。
    hy_map = build_thinking_level_map(["high"])
    assert hy_map is not None and hy_map["off"] is None
    hy_caps = resolve_capabilities(
        "workbuddy/hy4flash-free",
        catalog_reasoning=True,
        catalog_thinking_level_map=hy_map,
    )
    assert hy_caps.supported_thinking_levels == ("high",)
    assert clamp_thinking_level(hy_caps, "off") == "high"
    assert clamp_thinking_level(hy_caps, "low") == "high"
    assert clamp_thinking_level(hy_caps, "max") == "high"

    # 3) 非推理模型固定仅支持 off。
    assert get_supported_thinking_levels(False, ds_map) == ("off",)
    plain_caps = resolve_capabilities("gpt-4o")
    assert plain_caps.supported_thinking_levels == ("off",)
    assert clamp_thinking_level(plain_caps, "high") == "off"


# ------------------------------------------------------------------ protocols


def test_build_request_auth_headers_override_and_empty_removal() -> None:
    messages = [{"role": "user", "content": "hi"}]

    # OAuth 覆盖 Anthropic 请求头时，必须移除空 x-api-key 并保留版本头。
    wire_anthropic = build_request(
        "anthropic",
        base_url="https://api.anthropic.com",
        api_key="",
        model="claude-sonnet-4",
        messages=messages,
        temperature=0.2,
        max_tokens=1024,
        stream=False,
        auth_headers={"Authorization": "Bearer oauth-xyz"},
    )
    assert "x-api-key" not in wire_anthropic.headers
    assert wire_anthropic.headers["Authorization"] == "Bearer oauth-xyz"
    assert wire_anthropic.headers["anthropic-version"] == "2023-06-01"

    # NoAuthProvider 传入 {} 时，应移除空 Authorization 头。
    wire_noauth = build_request(
        "openai",
        base_url="http://127.0.0.1:11434/v1",
        api_key="",
        model="llama3.1:8b",
        messages=messages,
        temperature=0.2,
        max_tokens=1024,
        stream=False,
        auth_headers={},
    )
    assert "Authorization" not in wire_noauth.headers
    assert wire_noauth.headers["content-type"] == "application/json"

    # 未传入新参数时保持既有向后兼容行为。
    wire_compat = build_request(
        "openai",
        base_url="https://api.deepseek.com/v1",
        api_key="sk-legacy",
        model="deepseek-chat",
        messages=messages,
        temperature=0.2,
        max_tokens=512,
        stream=False,
    )
    assert wire_compat.headers["Authorization"] == "Bearer sk-legacy"
    assert wire_compat.payload["temperature"] == 0.2


@pytest.mark.parametrize("protocol", ["openai", "responses", "anthropic"])
def test_build_request_strips_temperature_for_reasoning_models(protocol: str) -> None:
    reasoning_caps = ModelCapabilities(
        context_window=128_000,
        max_output_tokens=16_384,
        supports_prompt_cache=True,
        is_reasoning_model=True,
        supports_parallel_tool_calls=True,
    )
    wire = build_request(
        protocol,  # type: ignore[arg-type]
        base_url="https://example.test/v1",
        api_key="sk-x",
        model="o3-mini",
        messages=[{"role": "user", "content": "solve"}],
        temperature=0.7,
        max_tokens=4096,
        stream=False,
        capabilities=reasoning_caps,
    )
    assert "temperature" not in wire.payload


def test_build_request_anthropic_prompt_cache_control() -> None:
    messages = [
        {"role": "system", "content": "第一段指令"},
        {"role": "system", "content": "第二段指令"},
        {"role": "user", "content": "hello"},
    ]
    cached_caps = resolve_capabilities("claude-sonnet-4", protocol="anthropic")
    wire_cached = build_request(
        "anthropic",
        base_url="https://api.anthropic.com",
        api_key="sk-ant",
        model="claude-sonnet-4",
        messages=messages,
        temperature=0.2,
        max_tokens=4096,
        stream=False,
        capabilities=cached_caps,
    )
    assert wire_cached.payload["system"] == [
        {
            "type": "text",
            "text": "第一段指令\n\n第二段指令",
            "cache_control": {"type": "ephemeral"},
        }
    ]

    # capabilities=None 或不支持缓存时保持纯字符串向后兼容。
    wire_plain = build_request(
        "anthropic",
        base_url="https://api.anthropic.com",
        api_key="sk-ant",
        model="claude-sonnet-4",
        messages=messages,
        temperature=0.2,
        max_tokens=4096,
        stream=False,
    )
    assert wire_plain.payload["system"] == "第一段指令\n\n第二段指令"


# ----------------------------------------------------------- gateway & config


def test_gateway_capabilities_for_and_default_max_tokens() -> None:
    # 旧配置 llm_max_tokens=2048 不应锁死高输出模型。
    claude_cfg = _base_config(
        llm_model="claude-sonnet-4",
        llm_protocol="anthropic",
        llm_max_tokens=2048,
        llm_max_output_tokens=None,
    )
    gateway = LLMGateway(claude_cfg)
    caps = gateway.capabilities_for()
    assert caps.supports_prompt_cache is True
    assert gateway._default_max_tokens() == 16_384

    # 未知模型也至少放宽到 8192。
    unknown_gw = LLMGateway(
        _base_config(llm_model="unknown-model", llm_max_tokens=2048, llm_max_output_tokens=None)
    )
    assert unknown_gw._default_max_tokens() == 8_192

    # 显式目录上限应约束全局输出上限。
    capped_gw = LLMGateway(
        _base_config(
            llm_model="claude-sonnet-4",
            llm_max_tokens=16_384,
            llm_max_output_tokens=4_096,
        )
    )
    assert capped_gw._default_max_tokens() == 4_096

    # 角色模型路由能力推导与无参调用兼容（同厂商 OpenAI 套餐内路由，符合 s4fix 跨厂商防线）。
    routed_gw = LLMGateway(
        _base_config(
            llm_provider="openai",
            llm_base_url="https://api.openai.com/v1",
            llm_model="gpt-4o",
            role_models={"planner": "o3-mini"},
            llm_max_output_tokens=8_192,
        )
    )
    assert routed_gw.capabilities_for().is_reasoning_model is False
    assert routed_gw.capabilities_for("planner").is_reasoning_model is True
    assert routed_gw._default_max_tokens("planner") == 16_384


@pytest.mark.asyncio
async def test_gateway_complete_and_tools_use_oauth_and_capabilities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: list[dict] = []

    async def refresh_token() -> tuple[str, float]:
        return "fresh-oauth-token", time.time() + 3600

    class FakeResponse:
        status_code = 200

        def json(self):
            return {
                "content": [{"type": "text", "text": "done"}],
                "usage": {"input_tokens": 5, "output_tokens": 3},
            }

    async def fake_post(url: str, headers: dict, payload: dict):
        captured.append({"url": url, "headers": headers, "payload": payload})
        return FakeResponse()

    monkeypatch.setattr("app.ai.gateway._post_chat", fake_post)

    config = replace(
        env_config(),
        llm_provider="custom",
        llm_protocol="anthropic",
        llm_base_url="https://api.anthropic.com",
        llm_model="claude-3-7-sonnet-thinking",
        llm_api_key="",
        llm_temperature=0.5,
        llm_max_tokens=2048,
        llm_max_output_tokens=None,
    )
    oauth = OAuthTokenProvider("", refresher=refresh_token)
    gateway = LLMGateway(config, credential_provider=oauth)
    assert gateway.configured is True

    result = await gateway.complete(
        [
            {"role": "system", "content": "编码规范"},
            {"role": "user", "content": "修 bug"},
        ]
    )
    assert result.content == "done"
    req = captured[0]
    assert req["headers"]["Authorization"] == "Bearer fresh-oauth-token"
    assert "x-api-key" not in req["headers"]
    assert "temperature" not in req["payload"]
    assert req["payload"]["system"] == [
        {
            "type": "text",
            "text": "编码规范",
            "cache_control": {"type": "ephemeral"},
        }
    ]
    assert req["payload"]["max_tokens"] == 16_384

    await gateway.complete_with_tools(
        [{"role": "user", "content": "run"}],
        tools=[
            {
                "type": "function",
                "function": {"name": "read_file", "parameters": {"type": "object"}},
            }
        ],
    )
    assert len(captured) == 2
    assert captured[1]["headers"]["Authorization"] == "Bearer fresh-oauth-token"
    assert "temperature" not in captured[1]["payload"]


@pytest.mark.asyncio
async def test_gateway_stream_and_stream_with_tools_use_credentials_and_capabilities(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from app.ai import http as ai_http

    captured: list[dict] = []

    class FakeResponse:
        status_code = 200

        async def aiter_lines(self):
            yield 'data: {"choices":[{"delta":{"content":"ok"}}]}'
            yield "data: [DONE]"

        async def aread(self) -> bytes:
            return b""

    class FakeContext:
        async def __aenter__(self):
            return FakeResponse()

        async def __aexit__(self, *args):
            return None

    class FakeClient:
        is_closed = False

        def stream(self, method, url, headers, json):
            captured.append({"method": method, "url": url, "headers": headers, "payload": json})
            return FakeContext()

    monkeypatch.setattr(ai_http, "_client", FakeClient())

    config = replace(
        env_config(),
        llm_provider="custom",
        llm_protocol="openai",
        llm_base_url="http://127.0.0.1:11434/v1",
        llm_model="deepseek-r1:14b",
        llm_api_key="",
        llm_temperature=0.4,
    )
    gateway = LLMGateway(config)
    assert isinstance(gateway.credential_provider(), NoAuthProvider)
    assert gateway.configured is True

    stream_events = [ev async for ev in gateway.stream([{"role": "user", "content": "hi"}])]
    assert stream_events == [("content", "ok")]
    assert "Authorization" not in captured[0]["headers"]
    assert "temperature" not in captured[0]["payload"]

    tool_events = [
        ev
        async for ev in gateway.stream_with_tools(
            [{"role": "user", "content": "run"}],
            tools=[
                {
                    "type": "function",
                    "function": {"name": "list_dir", "parameters": {"type": "object"}},
                }
            ],
        )
    ]
    assert tool_events[0] == ("content", "ok")
    assert tool_events[-1][0] == "result"
    assert "Authorization" not in captured[1]["headers"]
    assert "temperature" not in captured[1]["payload"]


def test_settings_coding_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for env_key in (
        "LLM_MAX_TOKENS",
        "AGENT_MAX_TOOL_ROUNDS",
        "AGENT_MAX_RETAINED_TOOL_IMAGES",
        "BROWSER_ALLOW_CDN_SUBRESOURCES",
        "CHAT_AUTO_RAG_ENABLED",
    ):
        monkeypatch.delenv(env_key, raising=False)

    assert Settings.model_fields["llm_max_tokens"].default == 8192
    assert Settings.model_fields["agent_max_tool_rounds"].default == 60
    assert Settings.model_fields["agent_max_retained_tool_images"].default == 3
    assert Settings.model_fields["browser_allow_cdn_subresources"].default is True
    assert Settings.model_fields["chat_auto_rag_enabled"].default is False

    fresh = Settings(_env_file=None)
    assert fresh.llm_max_tokens == 8192
    assert fresh.agent_max_tool_rounds == 60
    assert fresh.agent_max_retained_tool_images == 3
    assert fresh.browser_allow_cdn_subresources is True
    assert fresh.chat_auto_rag_enabled is False


def test_model_pricing_vision_and_cost_calculation() -> None:
    pricing = parse_model_pricing(
        {
            "input": 2.5e-6,
            "output": 10.0e-6,
            "cache_read": 0.25e-6,
            "cache_write": 3.0e-6,
        }
    )
    assert isinstance(pricing, ModelPricing)
    assert pricing.input_per_token == pytest.approx(2.5e-6)
    assert pricing.cache_read_per_token == pytest.approx(0.25e-6)

    per_tok = parse_model_pricing({"prompt": "0.000002", "completion": "0.000008"})
    assert per_tok is not None
    assert per_tok.input_per_token == pytest.approx(2e-6)
    assert per_tok.output_per_token == pytest.approx(8e-6)

    caps_vision = resolve_capabilities(
        "custom/live-vision",
        catalog_input_modalities=["text", "image"],
        catalog_pricing=pricing,
    )
    assert caps_vision.supports_vision is True
    assert caps_vision.input_modalities == ("text", "image")

    caps_text = resolve_capabilities("deepseek-chat", catalog_input_modalities=["text"])
    assert caps_text.supports_vision is False

    cost = calculate_usage_cost(
        caps_vision.pricing,
        input_tokens=1_000_000,
        output_tokens=500_000,
        cache_read_tokens=2_000_000,
    )
    # 2.5 + 5.0 + 0.5 = 8.0 USD
    assert cost["total_cost"] == pytest.approx(8.0)
