"""审计 #28：虚拟模型与按请求动态路由的真实行为测试。

覆盖四类 reason 的模型选择、retry 降级/恢复、可解释元数据、会话隔离、
同轮模型固定与既有 role_models 兼容性。
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Sequence
from dataclasses import replace
from typing import Any

import httpx
import pytest

from app.ai.gateway import LLMGateway
from app.ai.runtime import (
    AIConfig,
    LLMProfile,
    normalize_model_route_fallback,
    normalize_model_route_rules,
    parse_model_route_fallback,
    parse_model_route_rules,
    parse_role_models,
    record_route_failure,
    reset_route_state,
    resolve_route,
    route_state_session_key,
    route_state_snapshot,
    serialize_route_config,
)
from app.ai.stream import HttpModelProvider, ModelProvider
from app.ai.types import (
    AgentMessage,
    LLMMessage,
    StreamEnd,
    StreamError,
    StreamStart,
    TextDelta,
    Usage,
)
from app.agent.cache.provider import CacheWarmingProvider
from app.agent.cache.warmer import SessionCacheManager
from app.agent.compaction.compaction import summarize
from app.agent.loop import run_agent_loop
from app.agent.tools.base import ToolRegistry


def _config(**overrides: Any) -> AIConfig:
    """构造最小可用 AIConfig；额外字段通过 overrides 覆盖。"""
    defaults: dict[str, Any] = dict(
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
        role_models={"chat": "chat-model", "compaction": "compact-model"},
    )
    defaults.update(overrides)
    return AIConfig(**defaults)


@pytest.fixture(autouse=True)
def _clean_route_state() -> None:
    reset_route_state()
    yield
    reset_route_state()


def test_route_rules_select_models_for_all_reasons() -> None:
    cfg = _config(
        model_route_rules={
            "user": "user-model",
            "tool_continuation": "tool-model",
            "retry": "retry-model",
            "compaction": "summary-model",
        }
    )
    expected = {
        "user": "user-model",
        "tool_continuation": "tool-model",
        "retry": "retry-model",
        "compaction": "summary-model",
    }
    for reason, model in expected.items():
        selected, metadata = resolve_route(cfg, role="chat", reason=reason)
        assert selected == model
        assert metadata == {
            "route_reason": reason,
            "routed_model": model,
            "fallback_used": False,
        }


def test_without_rules_is_fully_backward_compatible() -> None:
    cfg = _config()
    for reason in (None, "user", "tool_continuation", "retry", "compaction"):
        selected, metadata = resolve_route(cfg, role="chat", reason=reason)
        assert selected == "chat-model"
        assert metadata["fallback_used"] is False
    assert resolve_route(cfg, role=None, reason="user")[0] == "base-model"
    assert resolve_route(cfg, role="missing", reason="user")[0] == "base-model"


def test_normalize_route_configs_filter_invalid_entries() -> None:
    assert normalize_model_route_rules(
        {" user ": " u-model ", "bogus": "x", "retry": "", "compaction": " c-model "}
    ) == {"user": "u-model", "compaction": "c-model"}
    assert normalize_model_route_fallback({"retry": "fallback-model", "user": "should-drop"}) == {
        "retry": "fallback-model"
    }


def test_parse_and_serialize_roundtrip_in_single_json_column() -> None:
    raw = serialize_route_config(
        {"chat": "chat-model"},
        {"retry": "retry-model"},
        {"retry": "fallback-model"},
    )
    payload = json.loads(raw)
    assert payload["role_models"] == {"chat": "chat-model"}
    assert payload["model_route_rules"] == {"retry": "retry-model"}
    assert payload["model_route_fallback"] == {"retry": "fallback-model"}
    assert parse_role_models(raw) == {"chat": "chat-model"}
    assert parse_model_route_rules(raw) == {"retry": "retry-model"}
    assert parse_model_route_fallback(raw) == {"retry": "fallback-model"}
    # 旧格式（纯 role_models）保持原样，无路由字段。
    old_raw = serialize_route_config({"chat": "chat-model"}, {}, {})
    assert json.loads(old_raw) == {"chat": "chat-model"}
    assert parse_model_route_rules(old_raw) == {}


def test_gateway_model_for_keeps_old_signature_and_supports_reason() -> None:
    cfg = _config(model_route_rules={"retry": "retry-model"})
    gateway = LLMGateway(cfg)
    # 旧签名完全兼容：即使传 reason=None 也走 role_models。
    assert gateway.model_for("chat") == "chat-model"
    assert gateway.model_for("chat", reason="retry") == "retry-model"
    model, metadata = gateway.route_for("chat", reason="retry")
    assert model == "retry-model"
    assert metadata["route_reason"] == "retry"


def test_stream_provider_model_for_keeps_old_signature_and_supports_reason() -> None:
    cfg = _config(model_route_rules={"compaction": "summary-model"})
    provider = HttpModelProvider(cfg)
    assert provider.model_for("chat") == "chat-model"
    assert provider.model_for("chat", reason="compaction") == "summary-model"
    model, metadata = provider.route_for("chat", reason="compaction")
    assert model == "summary-model"
    assert metadata["fallback_used"] is False


def test_retry_failure_switches_next_request_to_fallback() -> None:
    cfg = _config(model_route_fallback={"retry": "fallback-model"})
    key = route_state_session_key("conv-a")

    # 第一次 retry 仍用主模型，失败后登记状态。
    model, metadata = resolve_route(
        cfg, role="chat", reason="retry", session_id="conv-a", round_index=1
    )
    assert model == "chat-model"
    assert metadata["fallback_used"] is False
    record_route_failure(key)

    # 下一次 retry 走降级模型，并标记 fallback_used。
    model, metadata = resolve_route(
        cfg, role="chat", reason="retry", session_id="conv-a", round_index=1
    )
    assert model == "fallback-model"
    assert metadata["fallback_used"] is True
    assert metadata["routed_model"] == "fallback-model"


def test_threshold_requires_multiple_failures_before_fallback() -> None:
    cfg = _config(
        model_route_fallback={"retry": "fallback-model"},
        model_route_fallback_threshold=2,
    )
    key = route_state_session_key("conv-threshold")
    record_route_failure(key)
    assert (
        resolve_route(cfg, role="chat", reason="retry", session_id="conv-threshold", round_index=1)[
            0
        ]
        == "chat-model"
    )
    record_route_failure(key)
    selected, metadata = resolve_route(
        cfg, role="chat", reason="retry", session_id="conv-threshold", round_index=1
    )
    assert selected == "fallback-model"
    assert metadata["fallback_used"] is True


def test_user_message_resets_fallback_after_success() -> None:
    cfg = _config(model_route_fallback={"retry": "fallback-model"})
    key = route_state_session_key("conv-b")
    record_route_failure(key)
    assert (
        resolve_route(cfg, role="chat", reason="retry", session_id="conv-b", round_index=1)[0]
        == "fallback-model"
    )
    # 网关成功的用户消息会清理会话路由状态，后续 retry 恢复主模型。
    from app.ai.runtime import record_route_success

    record_route_success(key)
    assert (
        resolve_route(cfg, role="chat", reason="retry", session_id="conv-b", round_index=1)[0]
        == "chat-model"
    )


def test_concurrent_sessions_do_not_share_route_state() -> None:
    cfg = _config(model_route_fallback={"retry": "fallback-model"})
    key_a = route_state_session_key("session-a")
    key_b = route_state_session_key("session-b")
    record_route_failure(key_a)

    async def resolve(session: str) -> str:
        return resolve_route(cfg, role="chat", reason="retry", session_id=session, round_index=1)[0]

    async def run() -> tuple[str, str]:
        return await asyncio.gather(resolve("session-a"), resolve("session-b"))

    model_a, model_b = asyncio.run(run())
    assert model_a == "fallback-model"
    assert model_b == "chat-model"
    assert key_a != key_b


def test_each_call_resolves_independently_without_global_pin() -> None:
    """每次调用独立解析：pin 是纯函数，不再跨调用串模型。"""
    cfg = _config(
        model_route_rules={"user": "user-model", "retry": "retry-model"},
        model_route_fallback={"retry": "fallback-model"},
    )
    from app.ai.runtime import pin_route, unpin_route

    first, meta = resolve_route(cfg, role="chat", reason="user", session_id="pin-s", round_index=1)
    pinned = pin_route(meta, session_id="pin-s", round_index=1)
    assert pinned == first == "user-model"

    # 同 session/round 的后续调用按自身 reason 重新解析，不被前一次调用固定。
    second, meta2 = resolve_route(
        cfg, role="chat", reason="retry", session_id="pin-s", round_index=1
    )
    assert pin_route(meta2, session_id="pin-s", round_index=1) == "retry-model"
    assert meta2["routed_model"] == "retry-model"

    # unpin 保持兼容但不再需要：解析结果不受影响。
    unpin_route(session_id="pin-s", round_index=1)
    third, meta3 = resolve_route(
        cfg, role="chat", reason="retry", session_id="pin-s", round_index=2
    )
    assert third == "retry-model"
    assert meta3["route_reason"] == "retry"


@pytest.mark.asyncio
async def test_gateway_complete_metadata_has_no_secret(monkeypatch: pytest.MonkeyPatch) -> None:
    """真实走一次 complete，确认 route_metadata 落在结果中且无密钥。"""
    captured: dict[str, Any] = {}

    class FakeResponse:
        status_code = 200

        def json(self) -> dict[str, Any]:
            return {
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 3, "completion_tokens": 1},
                "model": "user-model",
            }

    async def fake_post(url: str, headers: dict[str, str], payload: dict[str, Any]):
        captured["payload"] = payload
        return FakeResponse()

    monkeypatch.setattr("app.ai.gateway._post_chat", fake_post)
    cfg = _config(
        model_route_rules={"user": "user-model"},
        llm_api_key="super-secret-key",
    )
    result = await LLMGateway(cfg).complete(
        [{"role": "user", "content": "hi"}],
        role="chat",
        reason="user",
        session_id="secret-s",
    )
    assert captured["payload"]["model"] == "user-model"
    assert result.route_metadata == {
        "route_reason": "user",
        "routed_model": "user-model",
        "fallback_used": False,
    }
    assert "super-secret-key" not in json.dumps(result.route_metadata)


@pytest.mark.asyncio
async def test_gateway_retry_records_failure_and_uses_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """主模型第一次 retry 失败后，下一次 retry 真实走降级模型。"""
    attempts: list[str] = []

    class FailResponse:
        status_code = 429
        text = '{"error": {"message": "rate limited"}}'

    class OkResponse:
        status_code = 200
        text = ""

        def json(self) -> dict[str, Any]:
            return {
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                "model": "fallback-model",
            }

    async def fake_post(url: str, headers: dict[str, str], payload: dict[str, Any]):
        attempts.append(payload["model"])
        return FailResponse() if len(attempts) == 1 else OkResponse()

    monkeypatch.setattr("app.ai.gateway._post_chat", fake_post)
    cfg = _config(model_route_fallback={"retry": "fallback-model"})
    gateway = LLMGateway(cfg)

    with pytest.raises(Exception):
        await gateway.complete(
            [{"role": "user", "content": "hi"}],
            role="chat",
            reason="retry",
            session_id="retry-s",
        )
    # 同一 session/round 的下一次 retry 也能降级：不再依赖 round_index 变化。
    result = await gateway.complete(
        [{"role": "user", "content": "hi"}],
        role="chat",
        reason="retry",
        session_id="retry-s",
        round_index=1,
    )
    assert attempts == ["chat-model", "fallback-model"]
    assert result.route_metadata["fallback_used"] is True
    assert result.route_metadata["routed_model"] == "fallback-model"


def test_threshold_and_upgrade_roundtrip_in_route_config() -> None:
    """复审 P1：阈值与升级开关必须能写入并从同一 JSON 列读回。"""
    from app.ai.runtime import parse_model_route_threshold, parse_upgrade_on_success

    raw = serialize_route_config(
        {"chat": "chat-model"},
        {},
        {"retry": "fallback-model"},
        fallback_threshold=3,
        upgrade_on_success=True,
    )
    payload = json.loads(raw)
    assert payload["model_route_fallback_threshold"] == 3
    assert payload["upgrade_on_success"] is True
    assert parse_model_route_threshold(raw) == 3
    assert parse_upgrade_on_success(raw) is True
    # 旧格式无这两个键时回退默认。
    old_raw = serialize_route_config({"chat": "chat-model"}, {}, {})
    assert parse_model_route_threshold(old_raw) == 1
    assert parse_upgrade_on_success(old_raw) is False


def test_replace_preserves_new_route_fields_on_config_clone() -> None:
    cfg = _config(
        model_route_rules={"user": "u"},
        model_route_fallback={"retry": "f"},
    )
    clone = replace(cfg, llm_model="other")
    assert clone.model_route_rules == {"user": "u"}
    assert clone.model_route_fallback == {"retry": "f"}


@pytest.mark.asyncio
async def test_stream_provider_puts_route_metadata_in_stream_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """真实走 SSE 流，确认 StreamEnd.message.metadata 记录路由信息且无密钥。"""

    class _FakeStreamResponse:
        status_code = 200
        headers: dict[str, str] = {}

        def __init__(self, lines: list[str]) -> None:
            self._lines = lines

        async def aread(self) -> bytes:
            return b""

        def aiter_lines(self):
            async def _iter():
                for line in self._lines:
                    yield line

            return _iter()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

    class _FakeClient:
        def stream(self, *_args: object, **_kwargs: object) -> _FakeStreamResponse:
            lines = [
                "data: " + json.dumps({"choices": [{"delta": {"content": "hi"}}]}),
                "data: [DONE]",
            ]
            return _FakeStreamResponse(lines)

    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _FakeClient())
    cfg = _config(
        model_route_rules={"tool_continuation": "tool-model"},
        llm_api_key="stream-secret",
    )
    events = [
        ev
        async for ev in HttpModelProvider(cfg).stream(
            [LLMMessage(role="user", content="hi")],
            role="chat",
            reason="tool_continuation",
            session_id="stream-s",
        )
    ]
    end = [e for e in events if isinstance(e, StreamEnd)][0]
    assert end.message.metadata["route_reason"] == "tool_continuation"
    assert end.message.metadata["routed_model"] == "tool-model"
    assert end.message.metadata["fallback_used"] is False
    assert "stream-secret" not in json.dumps(end.message.metadata)


@pytest.mark.asyncio
async def test_cross_gateway_without_session_does_not_share_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """复审 P0-1：无 session_id 的两个网关连续 complete 必须各用自己的模型。"""
    captured: list[str] = []

    class FakeResponse:
        status_code = 200

        def json(self) -> dict[str, Any]:
            return {
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
                "model": "ignored",
            }

    async def fake_post(url: str, headers: dict[str, str], payload: dict[str, Any]):
        captured.append(payload["model"])
        return FakeResponse()

    monkeypatch.setattr("app.ai.gateway._post_chat", fake_post)
    for model in ("model-A", "model-B"):
        cfg = _config(llm_model=model, role_models={"chat": model})
        result = await LLMGateway(cfg).complete([{"role": "user", "content": "hi"}], role="chat")
        assert result.model == "ignored"  # 上游回传优先，不影响路由断言
    assert captured == ["model-A", "model-B"]


@pytest.mark.asyncio
async def test_real_loop_retry_uses_fallback_model(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """复审 P0-2：真实 agent loop 的同 Turn retry 必须发出降级模型，且元数据一致。"""
    monkeypatch.setattr("app.agent.loop.retry_delay_seconds", lambda *a, **k: 0.0)
    cfg = _config(
        model_route_fallback={"retry": "fallback-model"}, role_models={"chat": "chat-model"}
    )
    payload_models: list[str] = []

    class FakeResponse:
        headers: dict[str, str] = {}

        def __init__(self, status_code: int, lines: list[str]) -> None:
            self.status_code = status_code
            self._lines = lines

        async def aread(self) -> bytes:
            return b'{"error":{"message":"rate limited"}}'

        def aiter_lines(self):
            async def _iter():
                for line in self._lines:
                    yield line

            return _iter()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

    class FakeContext:
        def __init__(self, response: FakeResponse) -> None:
            self._response = response

        async def __aenter__(self):
            return self._response

        async def __aexit__(self, *_args: object) -> None:
            return None

    class FakeClient:
        def stream(self, method: str, url: str, headers: dict, json: dict):
            payload_models.append(json["model"])
            if len(payload_models) == 1:
                return FakeContext(FakeResponse(429, []))
            return FakeContext(FakeResponse(200, ["data: [DONE]"]))

    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: FakeClient())
    async for _ in run_agent_loop(
        messages=[AgentMessage.user("hi")],
        provider=HttpModelProvider(cfg),
        registry=ToolRegistry(),
        session_id="loop-retry-s",
    ):
        pass
    # 第一次请求主模型失败 429，loop 自动重试后第二次请求走降级模型。
    assert payload_models == ["chat-model", "fallback-model"]


def test_reason_none_does_not_override_role_models() -> None:
    """S4-P1-12：reason=None 时不得套用 model_route_rules/fallback，保持 role_models 向后兼容。"""
    cfg = _config(
        role_models={
            "chat": "chat-model",
            "compaction": "compact-model",
            "memory_extract": "mem-model",
            "test_generation": "test-model",
        },
        model_route_rules={
            "user": "user-override",
            "retry": "retry-override",
        },
        model_route_fallback={"retry": "fallback-model"},
    )
    key = route_state_session_key("legacy-s")
    record_route_failure(key)

    for role, expected in (
        ("memory_extract", "mem-model"),
        ("compaction", "compact-model"),
        ("test_generation", "test-model"),
    ):
        model, meta = resolve_route(cfg, role=role, reason=None, session_id="legacy-s")
        assert model == expected
        assert meta == {
            "route_reason": "",
            "routed_model": expected,
            "fallback_used": False,
        }
        assert LLMGateway(cfg).model_for(role) == expected
        assert HttpModelProvider(cfg).model_for(role) == expected


def test_cross_provider_and_cross_profile_targets_are_rejected() -> None:
    """S4-P0-9：跨 Provider/Profile 路由目标必须回退并标记元数据，防止错用凭据与协议。"""
    p_deepseek = LLMProfile(
        id="p-ds",
        name="DeepSeek",
        provider="deepseek",
        base_url="https://api.deepseek.com",
        model="deepseek-chat",
        models=("deepseek-chat", "deepseek-reasoner"),
    )
    p_anthropic = LLMProfile(
        id="p-ant",
        name="Anthropic",
        provider="anthropic",
        base_url="https://api.anthropic.com",
        model="claude-sonnet-4-20250514",
        models=("claude-sonnet-4-20250514", "claude-3-5-haiku-20241022"),
        protocol="anthropic",
    )
    cfg = _config(
        llm_provider="deepseek",
        llm_base_url="https://api.deepseek.com",
        llm_model="deepseek-chat",
        llm_profile_id="p-ds",
        llm_profiles=(p_deepseek, p_anthropic),
        role_models={"chat": "deepseek-chat"},
        model_route_rules={
            "user": "claude-sonnet-4-20250514",
            "tool_continuation": "p-ant::claude-3-5-haiku-20241022",
            "compaction": "p-ds::deepseek-reasoner",
        },
        model_route_fallback={"retry": "claude-sonnet-4-20250514"},
    )

    # 跨 provider 模型与跨 profile 前缀均被拒绝并回退到当前活跃模型。
    m_user, meta_user = resolve_route(cfg, role="chat", reason="user", session_id="s-own")
    assert m_user == "deepseek-chat"
    assert meta_user["route_rejected"] is True
    assert meta_user["rejected_model"] == "claude-sonnet-4-20250514"

    m_tool, meta_tool = resolve_route(
        cfg, role="chat", reason="tool_continuation", session_id="s-own"
    )
    assert m_tool == "deepseek-chat"
    assert meta_tool["route_rejected"] is True
    assert meta_tool["rejected_model"] == "p-ant::claude-3-5-haiku-20241022"

    # 同 profile 前缀剥离后允许使用归属模型，且不产生拒绝标记。
    m_compact, meta_compact = resolve_route(
        cfg, role="chat", reason="compaction", session_id="s-own"
    )
    assert m_compact == "deepseek-reasoner"
    assert "route_rejected" not in meta_compact

    # 跨 provider 的 retry 降级目标同样被拒绝。
    record_route_failure(route_state_session_key("s-own"))
    m_retry, meta_retry = resolve_route(cfg, role="chat", reason="retry", session_id="s-own")
    assert m_retry == "deepseek-chat"
    assert meta_retry["fallback_used"] is False
    assert meta_retry["route_rejected"] is True

    # 无多套餐时，已知预设 provider（如 anthropic）也不允许路由到跨预设模型。
    ant_only = _config(
        llm_provider="anthropic",
        llm_base_url="https://api.anthropic.com",
        llm_model="claude-sonnet-4-20250514",
        llm_protocol="anthropic",
        role_models={},
        model_route_rules={"user": "gpt-4o"},
    )
    m_ant, meta_ant = resolve_route(ant_only, role="chat", reason="user")
    assert m_ant == "claude-sonnet-4-20250514"
    assert meta_ant["route_rejected"] is True


def test_boolean_fallback_flag_does_not_shadow_updated_config() -> None:
    """S4-P1-13：_route_fallbacks 仅存布尔激活位，配置更换新降级模型后立即生效。"""
    key = route_state_session_key("cfg-refresh")
    record_route_failure(key)

    cfg_v1 = _config(model_route_fallback={"retry": "fallback-v1"})
    m1, meta1 = resolve_route(cfg_v1, role="chat", reason="retry", session_id="cfg-refresh")
    assert m1 == "fallback-v1"
    assert meta1["fallback_used"] is True

    cfg_v2 = _config(model_route_fallback={"retry": "fallback-v2"})
    m2, meta2 = resolve_route(cfg_v2, role="chat", reason="retry", session_id="cfg-refresh")
    assert m2 == "fallback-v2"
    assert meta2["fallback_used"] is True


@pytest.mark.asyncio
async def test_empty_session_id_does_not_share_or_persist_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S4-P1-13：空 session_id 不得共享 session:default，也不累积跨请求状态。"""
    assert route_state_session_key("") == ""
    assert route_state_session_key("   ") == ""
    record_route_failure(route_state_session_key(""))
    assert route_state_snapshot("") == (0, False)

    class Fail429:
        status_code = 429
        text = '{"error":{"message":"rate limited"}}'

    class Ok200:
        status_code = 200
        text = ""

        def json(self) -> dict[str, Any]:
            return {
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 1, "completion_tokens": 1},
            }

    seen_models: list[str] = []

    async def fake_post(url: str, headers: dict[str, str], payload: dict[str, Any]):
        seen_models.append(payload["model"])
        return Fail429() if len(seen_models) == 1 else Ok200()

    monkeypatch.setattr("app.ai.gateway._post_chat", fake_post)
    cfg = _config(model_route_fallback={"retry": "fallback-model"})
    gw = LLMGateway(cfg)

    with pytest.raises(Exception):
        await gw.complete([{"role": "user", "content": "hi"}], role="chat", reason="retry")
    res = await gw.complete([{"role": "user", "content": "hi"}], role="chat", reason="retry")
    # 空 session_id 的两次独立请求互不影响，第二次仍使用主模型。
    assert seen_models == ["chat-model", "chat-model"]
    assert res.route_metadata["fallback_used"] is False


@pytest.mark.asyncio
async def test_gateway_upgrade_on_success_restores_primary_after_retry_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """开启 upgrade_on_success 后，retry 降级请求成功须立即清除降级状态恢复主模型；关闭时则维持降级。"""
    from app.ai.runtime import route_state_snapshot

    class FakeResponse:
        status_code = 200

        def json(self) -> dict[str, Any]:
            return {
                "choices": [{"message": {"content": "ok"}}],
                "usage": {"prompt_tokens": 2, "completion_tokens": 1},
                "model": "fallback-model",
            }

    async def fake_post(_url: str, _headers: dict[str, str], _payload: dict[str, Any]):
        return FakeResponse()

    monkeypatch.setattr("app.ai.gateway._post_chat", fake_post)

    # 1. upgrade_on_success=False 时：retry 降级成功后仍保留已激活降级，下次 retry 继续走 fallback。
    cfg_keep = _config(model_route_fallback={"retry": "fallback-model"}, upgrade_on_success=False)
    key_keep = route_state_session_key("s-keep")
    record_route_failure(key_keep)
    res_keep = await LLMGateway(cfg_keep).complete(
        [{"role": "user", "content": "hi"}], role="chat", reason="retry", session_id="s-keep"
    )
    assert res_keep.route_metadata["fallback_used"] is True
    assert res_keep.route_metadata.get("upgraded_on_success") is None
    assert (
        resolve_route(cfg_keep, role="chat", reason="retry", session_id="s-keep")[0]
        == "fallback-model"
    )

    # 2. upgrade_on_success=True 时：retry 降级请求一旦成功立即恢复主模型。
    cfg_up = _config(model_route_fallback={"retry": "fallback-model"}, upgrade_on_success=True)
    key_up = route_state_session_key("s-upgrade")
    record_route_failure(key_up)
    res_up = await LLMGateway(cfg_up).complete(
        [{"role": "user", "content": "hi"}], role="chat", reason="retry", session_id="s-upgrade"
    )
    assert res_up.route_metadata["fallback_used"] is True
    assert res_up.route_metadata["upgraded_on_success"] is True
    assert route_state_snapshot(key_up) == (0, False)
    assert (
        resolve_route(cfg_up, role="chat", reason="retry", session_id="s-upgrade")[0]
        == "chat-model"
    )


@pytest.mark.asyncio
async def test_stream_upgrade_on_success_only_on_clean_stream_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """流式模式下仅当 retry 降级完整产出 StreamEnd（未中断）且开启 upgrade_on_success 时升级回主模型。"""

    class FakeStreamResponse:
        status_code = 200
        headers: dict[str, str] = {}

        def aiter_lines(self):
            async def _iter():
                yield 'data: {"choices":[{"delta":{"content":"done"},"finish_reason":"stop"}]}'
                yield "data: [DONE]"

            return _iter()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

    class FakeClient:
        def stream(self, *_args: Any, **_kwargs: Any):
            return FakeStreamResponse()

    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: FakeClient())
    cfg = _config(model_route_fallback={"retry": "fallback-model"}, upgrade_on_success=True)
    key = route_state_session_key("s-stream-up")
    record_route_failure(key)

    events = [
        ev
        async for ev in HttpModelProvider(cfg).stream(
            [LLMMessage(role="user", content="hi")],
            reason="retry",
            session_id="s-stream-up",
        )
    ]
    end_ev = next(ev for ev in events if ev.kind == "stream_end")
    assert end_ev.message.metadata.get("upgraded_on_success") is True
    assert (
        resolve_route(cfg, role="chat", reason="retry", session_id="s-stream-up")[0] == "chat-model"
    )


@pytest.mark.asyncio
async def test_upgrade_on_success_restores_primary_after_retry_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S4-P1-13：开启 upgrade_on_success 且 retry 降级成功后，下次请求升回主模型。"""
    sent_models: list[str] = []

    class _FakeResp:
        headers: dict[str, str] = {}

        def __init__(self, status_code: int, lines: list[str]) -> None:
            self.status_code = status_code
            self._lines = lines

        async def aread(self) -> bytes:
            return b'{"error":{"message":"rate limit"}}'

        def aiter_lines(self):
            async def _it():
                for line in self._lines:
                    yield line

            return _it()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

    class _FakeClient:
        def stream(self, _m: str, _u: str, headers: dict, json: dict):
            sent_models.append(json["model"])
            if len(sent_models) == 1:
                return _FakeResp(429, [])
            return _FakeResp(
                200,
                [
                    "data: " + json_dumps_chunk("ok"),
                    "data: [DONE]",
                ],
            )

    def json_dumps_chunk(text: str) -> str:
        return json.dumps({"choices": [{"delta": {"content": text}}]})

    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _FakeClient())
    cfg = _config(
        model_route_fallback={"retry": "fallback-model"},
        upgrade_on_success=True,
    )
    provider = HttpModelProvider(cfg)

    # 第 1 次 retry 429 失败 -> 激活降级。
    evs1 = [
        e
        async for e in provider.stream(
            [LLMMessage(role="user", content="1")],
            role="chat",
            reason="retry",
            session_id="up-s",
        )
    ]
    assert any(isinstance(e, StreamError) and e.retryable for e in evs1)

    # 第 2 次 retry 走降级并完整结束 -> upgrade_on_success 清理降级状态。
    evs2 = [
        e
        async for e in provider.stream(
            [LLMMessage(role="user", content="2")],
            role="chat",
            reason="retry",
            session_id="up-s",
        )
    ]
    assert [e for e in evs2 if isinstance(e, StreamEnd)][0].message.metadata[
        "fallback_used"
    ] is True

    # 第 3 次 retry 升级回主模型。
    evs3 = [
        e
        async for e in provider.stream(
            [LLMMessage(role="user", content="3")],
            role="chat",
            reason="retry",
            session_id="up-s",
        )
    ]
    assert [e for e in evs3 if isinstance(e, StreamEnd)][0].message.metadata[
        "fallback_used"
    ] is False
    assert sent_models == ["chat-model", "fallback-model", "chat-model"]


@pytest.mark.asyncio
async def test_only_retryable_failures_and_complete_streams_update_route_state(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S4-P1-13：非可重试错误不触发降级；流内可重试错误触发降级；中断/错误流不记成功。"""
    import httpx

    scenario = {"mode": "http_400"}

    class _StreamResp:
        headers: dict[str, str] = {}

        def __init__(self, status_code: int, body: bytes, lines: list[str]) -> None:
            self.status_code = status_code
            self._body = body
            self._lines = lines

        async def aread(self) -> bytes:
            return self._body

        def aiter_lines(self):
            async def _it():
                for line in self._lines:
                    yield line

            return _it()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

    class _Client:
        def stream(self, *_args: object, **_kwargs: object):
            mode = scenario["mode"]
            if mode == "http_400":
                return _StreamResp(400, b'{"error":{"message":"bad request"}}', [])
            if mode == "quota_429":
                return _StreamResp(429, b'{"error":{"message":"insufficient_quota"}}', [])
            if mode == "sse_overload":
                return _StreamResp(
                    200,
                    b"",
                    [
                        "data: "
                        + json.dumps(
                            {
                                "type": "error",
                                "error": {
                                    "type": "overloaded_error",
                                    "message": "Overloaded",
                                },
                            }
                        )
                    ],
                )
            if mode == "timeout":
                raise httpx.ReadTimeout("read timed out")
            return _StreamResp(
                200,
                b"",
                [
                    "data: " + json.dumps({"choices": [{"delta": {"content": "hi"}}]}),
                    "data: [DONE]",
                ],
            )

    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _Client())

    # 1) 不可重试 400 与账单配额 429 不得记为路由失败。
    cfg = _config(model_route_fallback={"retry": "fallback-model"})
    provider = HttpModelProvider(cfg)
    for mode in ("http_400", "quota_429"):
        scenario["mode"] = mode
        evs = [
            e
            async for e in provider.stream(
                [LLMMessage(role="user", content="x")],
                role="chat",
                reason="retry",
                session_id="non-retryable-s",
            )
        ]
        assert any(isinstance(e, StreamError) and not e.retryable for e in evs)
        assert route_state_snapshot(route_state_session_key("non-retryable-s")) == (0, False)

    # 2) 流内可重试错误（Anthropic overloaded_error）必须记录失败并激活降级。
    ant_cfg = _config(
        llm_provider="anthropic",
        llm_base_url="https://api.anthropic.com",
        llm_model="claude-sonnet-4-5",
        llm_protocol="anthropic",
        role_models={"chat": "claude-sonnet-4-5"},
        model_route_fallback={"retry": "claude-haiku-4-5"},
    )
    scenario["mode"] = "sse_overload"
    evs_sse = [
        e
        async for e in HttpModelProvider(ant_cfg).stream(
            [LLMMessage(role="user", content="x")],
            role="chat",
            reason="retry",
            session_id="sse-err-s",
        )
    ]
    assert any(isinstance(e, StreamError) and e.retryable for e in evs_sse)
    assert route_state_snapshot(route_state_session_key("sse-err-s")) == (1, True)

    # 3) 中断流（aborted）不得清除已有降级状态；完整正常结束才清除。
    abort_ev = asyncio.Event()
    abort_ev.set()
    scenario["mode"] = "ok"
    evs_abort = [
        e
        async for e in HttpModelProvider(ant_cfg).stream(
            [LLMMessage(role="user", content="x")],
            role="chat",
            reason="user",
            session_id="sse-err-s",
            abort_event=abort_ev,
        )
    ]
    assert [e for e in evs_abort if isinstance(e, StreamEnd)][0].stop_reason == "aborted"
    assert route_state_snapshot(route_state_session_key("sse-err-s")) == (1, True)

    # 4) 传输超时必须记为可重试失败。
    scenario["mode"] = "timeout"
    evs_to = [
        e
        async for e in provider.stream(
            [LLMMessage(role="user", content="x")],
            role="chat",
            reason="retry",
            session_id="timeout-s",
        )
    ]
    assert any(isinstance(e, StreamError) and e.retryable for e in evs_to)
    assert route_state_snapshot(route_state_session_key("timeout-s")) == (1, True)

    # 5) 完整正常 user 流结束才清理状态。
    scenario["mode"] = "ok"
    evs_ok = [
        e
        async for e in provider.stream(
            [LLMMessage(role="user", content="x")],
            role="chat",
            reason="user",
            session_id="timeout-s",
        )
    ]
    assert [e for e in evs_ok if isinstance(e, StreamEnd)][0].stop_reason == "stop"
    assert route_state_snapshot(route_state_session_key("timeout-s")) == (0, False)


@pytest.mark.asyncio
async def test_cache_warming_provider_end_to_end_dynamic_routing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S4-P0-7：CacheWarmingProvider 包装 HttpModelProvider 端到端透传动态路由与预热模型对齐。"""
    sent_payloads: list[dict[str, Any]] = []

    class _FakeResp:
        status_code = 200
        headers: dict[str, str] = {}

        async def aread(self) -> bytes:
            return b""

        def aiter_lines(self):
            lines = [
                "data: "
                + json.dumps(
                    {
                        "choices": [{"delta": {"content": "ok"}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 2000, "completion_tokens": 5},
                    }
                ),
                "data: [DONE]",
            ]

            async def _it():
                for line in lines:
                    yield line

            return _it()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args: object) -> None:
            return None

    class _FakeClient:
        def stream(self, _m: str, _u: str, headers: dict, json: dict):
            sent_payloads.append(json)
            return _FakeResp()

    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _FakeClient())
    cfg = _config(
        model_route_rules={
            "user": "user-model",
            "tool_continuation": "tool-model",
        }
    )
    inner = HttpModelProvider(cfg)
    manager = SessionCacheManager("cache-route-s")
    recorded: list[Any] = []
    orig_record = manager.record_request

    def capture_record(req: Any, usage: Any) -> None:
        recorded.append(req)
        orig_record(req, usage)

    monkeypatch.setattr(manager, "record_request", capture_record)
    wrapped = CacheWarmingProvider(inner, conversation_id="cache-route-s", manager=manager)

    assert wrapped.model_for("chat", reason="tool_continuation") == "tool-model"
    assert wrapped.route_for("chat", reason="tool_continuation")[0] == "tool-model"
    assert wrapped.capabilities_for("chat", model="tool-model").context_window > 0

    events = [
        ev
        async for ev in wrapped.stream(
            [LLMMessage(role="user", content="hi")],
            role="chat",
            reason="tool_continuation",
            session_id="cache-route-s",
            round_index=2,
        )
    ]
    end = [e for e in events if isinstance(e, StreamEnd)][0]
    assert end.message.metadata["routed_model"] == "tool-model"
    assert sent_payloads[0]["model"] == "tool-model"
    assert len(recorded) == 1
    assert recorded[0].model_key == "custom/tool-model"

    # 预热重放同样必须按实际路由模型请求，而非写死主模型。
    replay_events = [ev async for ev in recorded[0].replay(recorded[0], asyncio.Event())]
    assert any(isinstance(e, StreamEnd) for e in replay_events)
    assert sent_payloads[1]["model"] == "tool-model"
    assert sent_payloads[1]["max_tokens"] == 1


@pytest.mark.asyncio
async def test_cache_warming_provider_fallback_for_legacy_inner_and_compaction_reason() -> None:
    """S4-P0-7 & S4-P0-9：无 route_for 的旧 Provider 回退及 compaction 显式传 reason。"""

    class LegacyProvider(ModelProvider):
        def model_for(self, role: str | None = None) -> str:
            return "legacy-role-model" if role == "chat" else "legacy-default"

        async def stream(
            self,
            messages: Sequence[LLMMessage],
            *,
            system_prompt: str = "",
            tools: Sequence[dict[str, Any]] | None = None,
            tool_choice: str | None = "auto",
            temperature: float | None = 0.0,
            max_tokens: int | None = None,
            role: str | None = "chat",
            abort_event: asyncio.Event | None = None,
            thinking_level: str | None = None,
        ):
            yield StreamStart(model="legacy-role-model")
            yield TextDelta(delta="ok")
            yield StreamEnd(
                message=AgentMessage.assistant(text="ok"),
                usage=Usage(input_tokens=10, output_tokens=2),
                stop_reason="stop",
                model="legacy-role-model",
            )

    wrapped = CacheWarmingProvider(
        LegacyProvider(),
        conversation_id="legacy-wrap",
        manager=SessionCacheManager("legacy-wrap"),
    )
    model, meta = wrapped.route_for("chat", reason="user", session_id="legacy-wrap")
    assert model == "legacy-role-model"
    assert meta == {}
    evs = [
        e
        async for e in wrapped.stream(
            [LLMMessage(role="user", content="hi")],
            role="chat",
            reason="user",
            session_id="legacy-wrap",
        )
    ]
    assert any(isinstance(e, StreamEnd) for e in evs)

    # compaction.summarize 显式传入 reason="compaction"
    captured_complete: dict[str, Any] = {}

    class FakeGateway:
        async def complete(self, messages, **kwargs):
            captured_complete.update(kwargs)
            return type("Res", (), {"content": "summary"})()

    msg = AgentMessage.user("hello world")
    res = await summarize(FakeGateway(), "", [msg], session_id="comp-s")
    assert res.text == "summary"
    assert captured_complete["role"] == "compaction"
    assert captured_complete["reason"] == "compaction"
    assert captured_complete["session_id"] == "comp-s"


@pytest.mark.asyncio
async def test_s4r2_routing_contracts_capabilities_env_replay_and_gateway(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """S4R2-P0-4/5/6/7 + P1：默认能力回退、封闭套餐防预设击穿、自环拦截、4键路由、env解析、预热隔离与流失败语义。"""
    from app.ai import http as ai_http, runtime
    from app.ai.runtime import (
        MODEL_ROUTE_REASONS,
        LLMProfile,
        activate_route_fallback,
        env_config,
        record_route_failure,
        record_route_outcome,
        reset_route_state,
        resolve_route,
        route_state_session_key,
        route_state_snapshot,
    )
    from app.core.config import settings

    reset_route_state()

    # 1) S4R2-P0-4：未覆写 capabilities_for 的 ModelProvider 与 CacheWarmingProvider 默认返回 None
    class BareProvider(ModelProvider):
        async def stream(self, messages, **kwargs):
            yield StreamEnd(message=AgentMessage.assistant(text="ok"), usage=Usage())

    bare = BareProvider()
    assert bare.capabilities_for("chat") is None
    wrapped_bare = CacheWarmingProvider(
        bare, conversation_id="bare-s", manager=SessionCacheManager("bare-s")
    )
    assert wrapped_bare.capabilities_for("chat") is None

    # 2) S4R2-P0-6：MODEL_ROUTE_REASONS 统一为 4 键（不含 classify）
    assert MODEL_ROUTE_REASONS == frozenset({"user", "tool_continuation", "retry", "compaction"})

    # 3) S4R2-P0-5：active_profile.models 封闭白名单不被全量 preset 击穿，且拦截运行时 fallback == selected 自环
    p_closed = LLMProfile(
        id="p-ds-closed",
        name="DeepSeek Closed",
        provider="deepseek",
        base_url="https://api.deepseek.com",
        model="deepseek-chat",
        models=("deepseek-chat",),
    )
    closed_cfg = _config(
        llm_provider="deepseek",
        llm_base_url="https://api.deepseek.com",
        llm_model="deepseek-chat",
        llm_profile_id="p-ds-closed",
        llm_profiles=(p_closed,),
        role_models={},
        model_route_rules={"user": "deepseek-reasoner"},
        model_route_fallback={"retry": "p-ds-closed::deepseek-chat"},
    )
    m_closed, meta_closed = resolve_route(
        closed_cfg, role="chat", reason="user", session_id="closed-s"
    )
    assert m_closed == "deepseek-chat"
    assert meta_closed["route_rejected"] is True
    assert meta_closed["route_rejection_reason"] == "cross_profile"

    # 运行时降级目标等于当前模型时不得激活降级也不得置 fallback_used=True
    self_loop_cfg = replace(closed_cfg, model_route_rules={})
    s_key = route_state_session_key("loop-s")
    record_route_failure(s_key)
    m_loop, meta_loop = resolve_route(
        self_loop_cfg, role="chat", reason="retry", session_id="loop-s"
    )
    assert m_loop == "deepseek-chat"
    assert meta_loop["fallback_used"] is False
    assert meta_loop["route_rejected"] is True
    assert meta_loop["route_rejection_reason"] == "self_loop"

    # 4) S4R2-P0-7 / S4-P1-3：env_config() 与 effective_web_fetch_api_key 受控环境变量解析
    monkeypatch.setenv("S4D_LLM_KEY", "sk-env-resolved-key")
    monkeypatch.setenv("S4D_WF_KEY", "wf-env-resolved-key")
    monkeypatch.setattr(settings, "llm_api_key", "$S4D_LLM_KEY")
    monkeypatch.setattr(settings, "web_fetch_api_key", "$S4D_WF_KEY")
    e_cfg = env_config()
    assert e_cfg.llm_api_key == "sk-env-resolved-key"
    assert e_cfg.web_fetch_api_key == "wf-env-resolved-key"
    manual_cfg = replace(_config(), web_fetch_api_key="")
    assert manual_cfg.effective_web_fetch_api_key == "wf-env-resolved-key"

    # 5) 路由状态机有界容器淘汰 (> 512) 与单锁原子 upgrade_on_success
    reset_route_state()
    for i in range(600):
        activate_route_fallback(route_state_session_key(f"evict-{i}"))
    assert len(runtime._route_states) <= 512
    assert route_state_snapshot(route_state_session_key("evict-0")) == (0, False)

    up_cfg = _config(upgrade_on_success=True, model_route_fallback={"retry": "fb-m"})
    up_key = route_state_session_key("up-atom")
    activate_route_fallback(up_key)
    record_route_outcome(
        up_cfg, reason="retry", session_id="up-atom", success=True, fallback_used=False
    )
    assert route_state_snapshot(up_key) == (0, False)

    # 6) StreamError 在 yield 前提前记录失败（消费端 break 仍被计入）
    # + 后台预热 _replay 隔离 session_id 且直打原 model_override
    sent_streams: list[dict[str, Any]] = []

    class _StreamFakeResp:
        def __init__(self, status_code: int, lines: list[str]) -> None:
            self.status_code = status_code
            self._lines = lines

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def aread(self) -> bytes:
            return b""

        async def aiter_lines(self):
            for ln in self._lines:
                yield ln

    class _ReplayFakeClient:
        def __init__(self) -> None:
            self.call_idx = 0

        def stream(self, method: str, url: str, headers=None, json=None):
            sent_streams.append(dict(json or {}))
            self.call_idx += 1
            if self.call_idx == 1:
                return _StreamFakeResp(
                    200,
                    [
                        'data: {"error":{"type":"overloaded_error","message":"busy"}}',
                    ],
                )
            return _StreamFakeResp(
                200,
                [
                    'data: {"type":"message_start","message":{"usage":{"input_tokens":5,"cache_read_input_tokens":0,"cache_creation_input_tokens":10}}}',
                    'data: {"type":"content_block_delta","delta":{"type":"text_delta","text":"hi"}}',
                    'data: {"type":"message_delta","delta":{"stop_reason":"end_turn"},"usage":{"output_tokens":3}}',
                    'data: {"type":"message_stop"}',
                ],
            )

    fake_cli = _ReplayFakeClient()
    monkeypatch.setattr(ai_http, "get_http_client", lambda: fake_cli)
    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: fake_cli)
    monkeypatch.setattr("app.ai.gateway.get_http_client", lambda: fake_cli)

    ant_cfg = _config(
        llm_provider="anthropic",
        llm_base_url="https://api.anthropic.com",
        llm_model="claude-sonnet-4-5",
        llm_protocol="anthropic",
        role_models={"chat": "claude-sonnet-4-5"},
        model_route_fallback={"retry": "claude-haiku-4-5"},
    )
    break_key = route_state_session_key("break-s")
    async for ev in HttpModelProvider(ant_cfg).stream(
        [LLMMessage(role="user", content="x")],
        role="chat",
        reason="retry",
        session_id="break-s",
    ):
        if isinstance(ev, StreamError):
            assert route_state_snapshot(break_key) == (1, True)
            break

    # _replay 使用 model_override 且传 session_id="" 不污染活跃会话路由状态
    warm_mgr = SessionCacheManager("replay-iso")
    recorded_warm: list[Any] = []
    orig_rec = warm_mgr.record_request

    def _cap(req: Any, usage: Any) -> None:
        recorded_warm.append(req)
        orig_rec(req, usage)

    monkeypatch.setattr(warm_mgr, "record_request", _cap)
    cw_provider = CacheWarmingProvider(
        HttpModelProvider(ant_cfg),
        conversation_id="replay-iso",
        manager=warm_mgr,
    )
    _ = [
        e
        async for e in cw_provider.stream(
            [LLMMessage(role="user", content="hi")],
            role="chat",
            reason="user",
            session_id="replay-iso",
        )
    ]
    assert len(recorded_warm) == 1
    replay_key = route_state_session_key("replay-iso")
    # 人为在活跃会话写失败态，再跑预热重放（若模拟失败）也不污染或清除该会话态，且请求直打记录时的模型
    activate_route_fallback(replay_key)
    replay_evs = [e async for e in recorded_warm[0].replay(recorded_warm[0], asyncio.Event())]
    assert any(isinstance(e, StreamEnd) for e in replay_evs)
    assert sent_streams[-1]["model"] == "claude-sonnet-4-5"
    assert route_state_snapshot(replay_key) == (0, True)

    # 7) gateway.stream 空流静默截断不清空降级态；stream_with_tools 回退走 reason="retry" 且不双倍累计失败
    gw_cfg = _config(
        llm_model="main-m",
        model_route_fallback={"retry": "fb-m"},
        model_route_fallback_threshold=2,
    )
    gw = LLMGateway(gw_cfg)
    trunc_key = route_state_session_key("trunc-s")
    activate_route_fallback(trunc_key)
    monkeypatch.setattr(
        "app.ai.gateway.get_http_client",
        lambda: _StubGatewayClient(_StreamFakeResp(200, [])),
    )
    chunks = [
        c
        async for c in gw.stream(
            [{"role": "user", "content": "hi"}],
            role="chat",
            reason="user",
            session_id="trunc-s",
        )
    ]
    assert chunks == []
    assert route_state_snapshot(trunc_key) == (0, True)

    # stream_with_tools 首块前遇 httpx.HTTPError 回退 complete_with_tools 且不双倍累加失败
    fail_key = route_state_session_key("dedup-fail")

    class _FailTwiceClient:
        def stream(self, *args, **kwargs):
            class _BrokenStream:
                async def __aenter__(self):
                    raise httpx.ConnectError("stream down")

                async def __aexit__(self, *args):
                    return False

            return _BrokenStream()

        async def post(self, *args, **kwargs):
            return type("Resp", (), {"status_code": 503, "text": "busy", "json": lambda self: {}})()

    monkeypatch.setattr("app.ai.gateway.get_http_client", lambda: _FailTwiceClient())
    monkeypatch.setattr(gw, "complete_with_tools", gw.complete_with_tools)

    async def _fake_post(_url, _headers, _payload):
        return type("Resp", (), {"status_code": 503, "text": "busy"})()

    monkeypatch.setattr("app.ai.gateway._post_chat", _fake_post)
    with pytest.raises(Exception):
        _ = [
            ev
            async for ev in gw.stream_with_tools(
                [{"role": "user", "content": "hi"}],
                tools=[],
                role="chat",
                reason="user",
                session_id="dedup-fail",
            )
        ]
    assert route_state_snapshot(fail_key) == (1, False)


class _StubGatewayClient:
    def __init__(self, resp: Any) -> None:
        self._resp = resp

    def stream(self, *args, **kwargs):
        return self._resp
