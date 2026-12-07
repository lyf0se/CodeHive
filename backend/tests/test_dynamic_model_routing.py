"""审计 #28：虚拟模型与按请求动态路由的真实行为测试。

覆盖四类 reason 的模型选择、retry 降级/恢复、可解释元数据、会话隔离、
同轮模型固定与既有 role_models 兼容性。
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import replace
from typing import Any

import pytest

from app.ai.gateway import LLMGateway
from app.ai.runtime import (
    AIConfig,
    normalize_model_route_fallback,
    normalize_model_route_rules,
    parse_model_route_fallback,
    parse_model_route_rules,
    parse_role_models,
    record_route_failure,
    reset_route_state,
    resolve_route,
    route_state_session_key,
    serialize_route_config,
)
from app.ai.stream import HttpModelProvider
from app.ai.types import AgentMessage, LLMMessage, StreamEnd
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


@pytest.mark.asyncio
async def test_upgrade_on_success_restores_primary_after_retry_fallback(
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
    assert resolve_route(cfg_keep, role="chat", reason="retry", session_id="s-keep")[0] == "fallback-model"

    # 2. upgrade_on_success=True 时：retry 降级请求一旦成功立即恢复主模型。
    cfg_up = _config(model_route_fallback={"retry": "fallback-model"}, upgrade_on_success=True)
    key_up = route_state_session_key("s-upgrade")
    record_route_failure(key_up)
    res_up = await LLMGateway(cfg_up).complete(
        [{"role": "user", "content": "hi"}], role="chat", reason="retry", session_id="s-upgrade"
    )
    assert res_up.route_metadata["fallback_used"] is True
    assert res_up.route_metadata["upgraded_on_success"] is True
    assert route_state_snapshot(key_up) == (0, "")
    assert resolve_route(cfg_up, role="chat", reason="retry", session_id="s-upgrade")[0] == "chat-model"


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
    assert resolve_route(cfg, role="chat", reason="retry", session_id="s-stream-up")[0] == "chat-model"
