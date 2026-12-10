"""多 Provider 模型注册表、跨供应商消息转换与思考强度档位测试。"""

from __future__ import annotations

from dataclasses import replace

import pytest

from app.agent.agent import AgentRuntime
from app.agent.pipeline import convert_to_llm, normalize_tool_call_id
from app.ai.capabilities import ModelCapabilities, clamp_thinking_level, resolve_capabilities
from app.ai.registry import ModelRegistry
from app.ai.runtime import AIConfig, LLMProfile, env_config
from app.ai.stream import ModelProvider, build_wire_request
from app.ai.types import AgentMessage, StreamEnd, StreamStart, ThinkingBlock, ToolCallBlock
from app.core.db import get_db
from app.main import app as fastapi_app

pytestmark = pytest.mark.asyncio(loop_scope="session")


def _base_config() -> AIConfig:
    cfg = env_config()
    return replace(
        cfg,
        llm_provider="deepseek",
        llm_base_url="https://api.deepseek.com/v1",
        llm_model="deepseek-reasoner",
        llm_api_key="sk-ds-12345678",
        llm_protocol="openai",
        llm_thinking_level="medium",
        llm_profile_id="plan-ds",
        llm_profiles=(
            LLMProfile(
                id="plan-ds",
                name="DeepSeek 主力",
                provider="deepseek",
                base_url="https://api.deepseek.com/v1",
                model="deepseek-reasoner",
                models=("deepseek-reasoner", "deepseek-chat"),
                api_key="sk-ds-12345678",
                protocol="openai",
                thinking_level="medium",
            ),
            LLMProfile(
                id="plan-ollama",
                name="本地 Ollama",
                provider="ollama",
                base_url="http://127.0.0.1:11434/v1",
                model="qwen2.5-coder:7b",
                models=("qwen2.5-coder:7b",),
                auth_type="none",
                protocol="openai",
            ),
        ),
    )


def test_registry_merges_profiles_and_env_providers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "sk-openai-env-9999")
    registry = ModelRegistry.from_config(_base_config())
    groups = registry.groups()
    group_ids = [g.profile_id for g in groups]

    assert "plan-ds" in group_ids
    assert "plan-ollama" in group_ids
    assert "openai" in group_ids  # 来自环境变量自动发现

    env_openai = next(g for g in groups if g.profile_id == "openai")
    assert env_openai.source == "env"
    assert env_openai.configured is True
    assert env_openai.api_key_hint == "••••9999"

    nxt = registry.cycle_next("plan-ds", "deepseek-reasoner")
    assert nxt is not None and nxt.model_id == "deepseek-chat"


def test_clamp_thinking_level_and_wire_request_injection() -> None:
    ds_caps = resolve_capabilities("deepseek-reasoner", provider="deepseek")
    assert ds_caps.is_reasoning_model is True
    assert clamp_thinking_level(ds_caps, "high") == "high"

    legacy_caps = resolve_capabilities("gpt-4o", provider="openai")
    assert legacy_caps.is_reasoning_model is False
    assert legacy_caps.supported_thinking_levels == ("off",)
    assert clamp_thinking_level(legacy_caps, "high") == "off"

    locked_caps = ModelCapabilities(
        context_window=128000,
        max_output_tokens=8192,
        supports_prompt_cache=False,
        is_reasoning_model=False,
        supports_parallel_tool_calls=True,
        supported_thinking_levels=("off",),
    )
    assert clamp_thinking_level(locked_caps, "high") == "off"

    cfg = _base_config()
    msg = [AgentMessage.user("你好").to_llm_message() if False else None]
    del msg
    llm_msgs = convert_to_llm([AgentMessage.user("测试推理参数")])

    _, _, openai_payload = build_wire_request(
        protocol="openai",
        config=cfg,
        model="deepseek-reasoner",
        messages=llm_msgs,
        system_prompt="SYS",
        capabilities=ds_caps,
        thinking_level="high",
    )
    assert openai_payload["reasoning_effort"] == "high"

    _, _, resp_payload = build_wire_request(
        protocol="responses",
        config=cfg,
        model="o3-mini",
        messages=llm_msgs,
        system_prompt="SYS",
        capabilities=resolve_capabilities("o3-mini", provider="openai"),
        thinking_level="medium",
    )
    # 审计 #18：推理请求同时索取摘要与可回放的加密推理载荷。
    assert resp_payload["reasoning"] == {"effort": "medium", "summary": "auto"}
    assert resp_payload["include"] == ["reasoning.encrypted_content"]

    _, _, ant_payload = build_wire_request(
        protocol="anthropic",
        config=cfg,
        model="claude-sonnet-4-5",
        messages=llm_msgs,
        system_prompt="SYS",
        capabilities=resolve_capabilities(
            "claude-sonnet-4-5", provider="anthropic", protocol="anthropic"
        ),
        thinking_level="low",
    )
    assert ant_payload["thinking"] == {"type": "enabled", "budget_tokens": 2048}
    assert "temperature" not in ant_payload

    # thinking_level_map 映射：off -> "none" 时显式下发 reasoning_effort="none"；
    # off -> None 时则强制向上收敛到 "high"。
    ds_mapped_caps = resolve_capabilities(
        "workbuddy/deepseek-v4.1-flash",
        provider="custom",
        catalog_reasoning=True,
        catalog_reasoning_levels=["none", "low", "high", "max"],
    )
    _, _, ds_off_payload = build_wire_request(
        protocol="openai",
        config=cfg,
        model="workbuddy/deepseek-v4.1-flash",
        messages=llm_msgs,
        system_prompt="SYS",
        capabilities=ds_mapped_caps,
        thinking_level="off",
    )
    assert ds_off_payload["reasoning_effort"] == "none"

    _, _, ds_max_payload = build_wire_request(
        protocol="openai",
        config=cfg,
        model="workbuddy/deepseek-v4.1-flash",
        messages=llm_msgs,
        system_prompt="SYS",
        capabilities=ds_mapped_caps,
        thinking_level="max",
    )
    assert ds_max_payload["reasoning_effort"] == "max"

    hy_mapped_caps = resolve_capabilities(
        "workbuddy/hy4flash-free",
        provider="custom",
        catalog_reasoning=True,
        catalog_reasoning_levels=["high"],
    )
    _, _, hy_payload = build_wire_request(
        protocol="openai",
        config=cfg,
        model="workbuddy/hy4flash-free",
        messages=llm_msgs,
        system_prompt="SYS",
        capabilities=hy_mapped_caps,
        thinking_level="off",
    )
    assert hy_payload["reasoning_effort"] == "high"

    # 缓存预热以 max_tokens=1 重放且显式关闭思考时，不得被抬档到模型最低推理档。
    _, _, hy_warm_payload = build_wire_request(
        protocol="openai",
        config=cfg,
        model="workbuddy/hy4flash-free",
        messages=llm_msgs,
        system_prompt="SYS",
        capabilities=hy_mapped_caps,
        thinking_level="off",
        max_tokens=1,
    )
    assert "reasoning_effort" not in hy_warm_payload


def test_cross_provider_convert_to_llm_normalizes_tool_ids_and_thinking() -> None:
    long_pipe_id = "call_12345|fc_" + ("x" * 60)
    norm_id = normalize_tool_call_id(long_pipe_id, protocol="openai")
    assert len(norm_id) <= 40
    assert "|" not in norm_id

    # 短合法 ID 保持不变
    assert normalize_tool_call_id("call-1") == "call-1"

    history = [
        AgentMessage.user("分析代码"),
        AgentMessage(
            role="assistant",
            blocks=[
                ThinkingBlock(thinking="来自 Anthropic 的秘密推演", signature="sig_anthropic_xyz"),
                ToolCallBlock(id=long_pipe_id, name="read_file", arguments={"path": "app.py"}),
            ],
            metadata={"provider": "anthropic", "model": "claude-sonnet-4-5"},
        ),
        AgentMessage.tool_result(
            tool_call_id=long_pipe_id,
            tool_name="read_file",
            content='{"ok": true}',
        ),
        AgentMessage(
            role="assistant",
            blocks=[ThinkingBlock(thinking="历史纯思考结论", signature="sig_old")],
            metadata={"provider": "anthropic", "model": "claude-sonnet-4-5"},
        ),
    ]

    llm_msgs = convert_to_llm(
        history,
        target_provider="openai",
        target_model="gpt-4o",
        target_protocol="openai",
    )
    assistant_call_msg = next(m for m in llm_msgs if m.role == "assistant" and m.tool_calls)
    tool_msg = next(m for m in llm_msgs if m.role == "tool")
    assert assistant_call_msg.tool_calls[0].id == norm_id
    assert tool_msg.tool_call_id == norm_id
    # 跨模型纯思考消息转换为普通文本，不丢上下文也不带原厂签名
    assert any(m.role == "assistant" and m.content == "历史纯思考结论" for m in llm_msgs)


@pytest.mark.asyncio
async def test_runtime_records_model_and_thinking_changes_in_session_tree(tmp_path) -> None:
    class _SpyProvider(ModelProvider):
        def __init__(self) -> None:
            self.seen_thinking: list[str | None] = []

        async def stream(self, messages, *, thinking_level: str | None = None, **kwargs):
            del messages, kwargs
            self.seen_thinking.append(thinking_level)
            yield StreamStart(model="spy")
            yield StreamEnd(message=AgentMessage.assistant(text="ok"))

    spy = _SpyProvider()
    rt = AgentRuntime(workspace_root=tmp_path, provider=spy, conversation_id="conv-tree")
    _ = [ev async for ev in rt.prompt("第一轮", thinking_level="low")]
    _ = [ev async for ev in rt.prompt("第二轮", thinking_level="high")]

    assert spy.seen_thinking == ["low", "high"]
    kinds = [e.kind for e in rt.session.get_branch()]
    assert "model_change" in kinds
    assert kinds.count("thinking_level_change") == 2


@pytest.mark.asyncio
async def test_api_registry_and_switch_endpoint(monkeypatch: pytest.MonkeyPatch) -> None:
    import httpx
    from app.ai.runtime import set_config
    from app.services import ai_settings_service

    set_config(_base_config())

    class _FakeSession:
        def __init__(self) -> None:
            self._rows: dict[tuple[type, object], object] = {}

        async def get(self, model_cls, key):
            return self._rows.get((model_cls, key))

        def add(self, obj) -> None:
            pk = getattr(obj, "id", "default")
            self._rows[(type(obj), pk)] = obj

        async def commit(self) -> None:
            return None

        async def refresh(self, obj, *args, **kwargs) -> None:
            del args, kwargs
            if getattr(obj, "updated_at", None) is None:
                from datetime import datetime, timezone

                obj.updated_at = datetime.now(timezone.utc)
            return None

    fake_session = _FakeSession()

    async def _noop_apply_directory(session, cfg):
        del session
        return cfg

    monkeypatch.setattr(ai_settings_service, "_apply_model_directory", _noop_apply_directory)

    async def _override_db():
        yield fake_session

    fastapi_app.dependency_overrides[get_db] = _override_db
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fastapi_app),
            base_url="http://test",
        ) as client:
            reg_resp = await client.get("/api/ai/registry")
            assert reg_resp.status_code == 200
            reg_data = reg_resp.json()
            assert reg_data["active_model"] == "deepseek-reasoner"
            assert reg_data["active_thinking_level"] == "medium"

            sw_resp = await client.post(
                "/api/ai/switch",
                json={
                    "profile_id": "plan-ds",
                    "provider": "deepseek",
                    "model": "deepseek-chat",
                    "thinking_level": "low",
                },
            )
            assert sw_resp.status_code == 200
            sw_data = sw_resp.json()
            assert sw_data["llm"]["model"] == "deepseek-chat"
            # 非推理模型不支持开启思考，提交 low 时自动收敛为 off
            assert sw_data["llm"]["thinking_level"] == "off"

            # 仅修改未激活模型的思考强度（activate=False），不应改变当前激活模型
            bg_resp = await client.post(
                "/api/ai/switch",
                json={
                    "profile_id": "plan-ds",
                    "provider": "deepseek",
                    "model": "deepseek-reasoner",
                    "thinking_level": "high",
                    "activate": False,
                },
            )
            assert bg_resp.status_code == 200
            bg_data = bg_resp.json()
            assert bg_data["llm"]["model"] == "deepseek-chat"
            assert bg_data["llm"]["thinking_level"] == "off"

            # 切回 deepseek-reasoner 且不传 thinking_level 时，自动恢复之前为该模型保存的 high
            back_resp = await client.post(
                "/api/ai/switch",
                json={
                    "profile_id": "plan-ds",
                    "provider": "deepseek",
                    "model": "deepseek-reasoner",
                },
            )
            assert back_resp.status_code == 200
            back_data = back_resp.json()
            assert back_data["llm"]["model"] == "deepseek-reasoner"
            assert back_data["llm"]["thinking_level"] == "high"
    finally:
        fastapi_app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_registry_refresh_endpoint_and_provider_compat_wire(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import httpx
    from app.ai import model_directory
    from app.ai.capabilities import resolve_capabilities
    from app.ai.runtime import set_config
    from app.ai.stream import build_wire_request

    set_config(_base_config())

    class _FakeResp:
        status_code = 200
        text = ""

        def __init__(self, data: dict) -> None:
            self._data = data

        def json(self) -> dict:
            return self._data

    class _FakeClient:
        async def get(self, url, headers=None):
            del headers
            if "openrouter" in url:
                return _FakeResp({"data": [{"id": "live/openrouter-model"}]})
            if "deepseek" in url:
                return _FakeResp({"data": [{"id": "deepseek-chat"}, {"id": "deepseek-reasoner"}]})
            return _FakeResp({"data": []})

    monkeypatch.setenv("OPENROUTER_API_KEY", "sk-or-test")
    monkeypatch.setattr(model_directory, "get_http_client", lambda: _FakeClient())
    model_directory.clear_live_models_cache()

    class _FakeSession:
        def __init__(self) -> None:
            self._rows: dict[tuple[type, object], object] = {}

        async def get(self, model_cls, key):
            return self._rows.get((model_cls, key))

        def add(self, obj) -> None:
            pk = getattr(obj, "id", "default")
            self._rows[(type(obj), pk)] = obj

        async def commit(self) -> None:
            return None

        async def refresh(self, obj, *args, **kwargs) -> None:
            del args, kwargs
            if getattr(obj, "updated_at", None) is None:
                from datetime import datetime, timezone

                obj.updated_at = datetime.now(timezone.utc)
            return None

    fake_session = _FakeSession()

    async def _override_db():
        yield fake_session

    fastapi_app.dependency_overrides[get_db] = _override_db
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fastapi_app),
            base_url="http://test",
        ) as client:
            resp = await client.post("/api/ai/registry/refresh", json={"force": True})
            assert resp.status_code == 200
            data = resp.json()
            or_group = next(g for g in data["groups"] if g["provider"] == "openrouter")
            assert or_group["live_synced"] is True
            # env 分组实时拉取非空时直接替换预设列表，不再混入未返回模型
            assert [m["model_id"] for m in or_group["models"]] == ["live/openrouter-model"]

            # 切换聊天选择器可见性并持久化
            vis_resp = await client.post(
                "/api/ai/picker-visibility",
                json={"profile_id": "plan-ds", "model_id": "deepseek-chat", "visible": False},
            )
            assert vis_resp.status_code == 200
            vis_data = vis_resp.json()
            assert "plan-ds::deepseek-chat" in vis_data["hidden_picker_models"]
            ds_group = next(g for g in vis_data["groups"] if g["profile_id"] == "plan-ds")
            ds_chat = next(m for m in ds_group["models"] if m["model_id"] == "deepseek-chat")
            assert ds_chat["visible_in_picker"] is False
    finally:
        fastapi_app.dependency_overrides.clear()
        model_directory.clear_live_models_cache()

    # 验证供应商 compat 与静态 header 注入
    from dataclasses import replace

    base = _base_config()
    zai_cfg = replace(
        base,
        llm_provider="zai",
        llm_base_url="https://api.z.ai/api/coding/paas/v4",
        llm_model="glm-5.2",
        llm_api_key="sk-zai",
        llm_thinking_level="medium",
    )
    caps = resolve_capabilities("glm-5.2", provider="zai")
    _, _, zai_payload = build_wire_request(
        protocol="openai",
        config=zai_cfg,
        model="glm-5.2",
        messages=[],
        system_prompt="hi",
        capabilities=caps,
        thinking_level="medium",
    )
    assert zai_payload.get("thinking") == {"type": "enabled", "clear_thinking": False}

    nv_cfg = replace(
        base,
        llm_provider="nvidia",
        llm_base_url="https://integrate.api.nvidia.com/v1",
        llm_model="deepseek-ai/deepseek-r1",
        llm_api_key="sk-nv",
    )
    _, nv_headers, _ = build_wire_request(
        protocol="openai",
        config=nv_cfg,
        model="deepseek-ai/deepseek-r1",
        messages=[],
        system_prompt="hi",
    )
    assert nv_headers.get("NVCF-POLL-SECONDS") == "3600"


def test_multiturn_reasoning_replay_dynamic_clamping_and_budgets() -> None:
    from app.ai.stream import (
        _to_anthropic_messages,
        _to_openai_messages,
        clamp_max_tokens_to_context,
        estimate_messages_tokens,
    )
    from app.ai.types import AgentMessage, LLMMessage, ThinkingBlock, ToolCallBlock

    # 1) 同模型对话保留 reasoning_content 与 thinking_signature；跨模型切换时剥离
    history = [
        AgentMessage.user("推理一步"),
        AgentMessage(
            role="assistant",
            blocks=[
                ThinkingBlock(thinking="中间思维步骤", signature="sig_ds_001"),
                ToolCallBlock(id="call_a", name="read_file", arguments={"path": "a.py"}),
            ],
            metadata={
                "provider": "deepseek",
                "model": "deepseek-reasoner",
                "protocol": "openai",
            },
        ),
        AgentMessage.tool_result(tool_call_id="call_a", tool_name="read_file", content="ok"),
    ]
    same_msgs = convert_to_llm(
        history,
        target_provider="deepseek",
        target_model="deepseek-reasoner",
        target_protocol="openai",
    )
    same_assistant = next(m for m in same_msgs if m.role == "assistant")
    assert same_assistant.reasoning_content == "中间思维步骤"
    # 目标协议是 OpenAI Chat：Anthropic 专用签名属于不兼容推理字段，必须剔除。
    assert same_assistant.thinking_signature == ""

    wire_ds = _to_openai_messages(
        same_msgs,
        system_prompt="SYS",
        requires_reasoning_content=True,
    )
    assert wire_ds[2]["reasoning_content"] == "中间思维步骤"

    cross_msgs = convert_to_llm(
        history,
        target_provider="openai",
        target_model="gpt-4o",
        target_protocol="openai",
    )
    cross_assistant = next(m for m in cross_msgs if m.role == "assistant")
    assert cross_assistant.reasoning_content == ""
    assert cross_assistant.thinking_signature == ""

    # 2) Anthropic 协议还原带 signature 的 thinking 内容块（直接构造 LLMMessage，
    # 不经过目标协议过滤，验证编码层本身的原样回放能力）。
    anth_msgs = _to_anthropic_messages(
        [
            LLMMessage(role="user", content="推理一步"),
            LLMMessage(
                role="assistant",
                content="",
                reasoning_content="中间思维步骤",
                thinking_signature="sig_ds_001",
            ),
        ]
    )
    assert anth_msgs[1]["content"][0] == {
        "type": "thinking",
        "thinking": "中间思维步骤",
        "signature": "sig_ds_001",
    }

    # 3) ZAI clear_thinking=False 与自定义 thinking_budgets 透传
    base = replace(_base_config(), thinking_budgets={"high": 12345})
    zai_cfg = replace(
        base,
        llm_provider="zai",
        llm_base_url="https://api.z.ai/api/coding/paas/v4",
        llm_model="glm-5.2",
        llm_api_key="sk-zai",
        llm_thinking_level="high",
    )
    zai_caps = resolve_capabilities("glm-5.2", provider="zai")
    _, _, zai_payload = build_wire_request(
        protocol="openai",
        config=zai_cfg,
        model="glm-5.2",
        messages=[],
        system_prompt="hi",
        capabilities=zai_caps,
        thinking_level="high",
    )
    assert zai_payload["thinking"] == {"type": "enabled", "clear_thinking": False}

    anth_cfg = replace(
        base,
        llm_provider="anthropic",
        llm_base_url="https://api.anthropic.com",
        llm_model="claude-opus-4-6",
        llm_api_key="sk-ant",
        llm_thinking_level="high",
    )
    anth_caps = resolve_capabilities("claude-opus-4-6", protocol="anthropic", provider="anthropic")
    _, _, anth_payload = build_wire_request(
        protocol="anthropic",
        config=anth_cfg,
        model="claude-opus-4-6",
        messages=[],
        system_prompt="hi",
        capabilities=anth_caps,
        thinking_level="high",
    )
    assert anth_payload["thinking"] == {"type": "adaptive"}

    anth_sonnet4_cfg = replace(anth_cfg, llm_model="claude-sonnet-4")
    anth_sonnet4_caps = resolve_capabilities(
        "claude-sonnet-4", protocol="anthropic", provider="anthropic"
    )
    _, _, anth_sonnet4_payload = build_wire_request(
        protocol="anthropic",
        config=anth_sonnet4_cfg,
        model="claude-sonnet-4",
        messages=[],
        system_prompt="hi",
        capabilities=anth_sonnet4_caps,
        thinking_level="high",
    )
    assert anth_sonnet4_payload["thinking"]["type"] == "enabled"

    anth_budget_cfg = replace(
        anth_cfg,
        llm_provider="custom",
        llm_model="claude-3-7-sonnet",
    )
    anth_budget_caps = resolve_capabilities(
        "claude-3-7-sonnet", protocol="anthropic", provider="custom"
    )
    _, _, anth_budget_payload = build_wire_request(
        protocol="anthropic",
        config=anth_budget_cfg,
        model="claude-3-7-sonnet",
        messages=[],
        system_prompt="hi",
        capabilities=anth_budget_caps,
        thinking_level="high",
    )
    assert anth_budget_payload["thinking"] == {"type": "enabled", "budget_tokens": 12345}

    # 4) 动态上下文窗口裁剪 max_tokens
    huge_msgs = [LLMMessage(role="user", content="x" * 4000)]
    est = estimate_messages_tokens(huge_msgs, system_prompt="SYS")
    assert est >= 1000
    clamped = clamp_max_tokens_to_context(10_000, est, 16384)
    assert 256 <= clamped <= 10_000 - est - 4096
    clamped_floor = clamp_max_tokens_to_context(2000, est, 16384)
    assert clamped_floor == 256


async def test_session_scoped_model_binding_and_thinking_budgets_api(db_session) -> None:
    import httpx
    import uuid

    from app.models.chat import Conversation
    from app.models.workspace import Workspace
    from app.services.ai_settings_service import resolve_config_for_session

    # 1) 验证 resolve_config_for_session 独立解析不修改全局 base，且按能力收敛思考档位
    base = _base_config()
    scoped_chat = resolve_config_for_session(
        base,
        profile_id="plan-ds",
        provider="deepseek",
        model="deepseek-chat",
        thinking_level="low",
    )
    assert scoped_chat.llm_model == "deepseek-chat"
    assert scoped_chat.llm_thinking_level == "off"

    scoped_reasoner = resolve_config_for_session(
        base,
        profile_id="plan-ds",
        provider="deepseek",
        model="deepseek-reasoner",
        thinking_level="high",
    )
    assert scoped_reasoner.llm_model == "deepseek-reasoner"
    assert scoped_reasoner.llm_thinking_level == "high"
    assert base.llm_model == "deepseek-reasoner"
    assert base.llm_thinking_level == "medium"

    # 2) 创建测试工作区与两个独立会话，通过 API 分别绑定不同模型并验证持久化隔离
    ws = Workspace(
        name=f"ws-session-{uuid.uuid4().hex[:6]}",
        root_path=f"/tmp/ws-{uuid.uuid4().hex[:6]}",
    )
    db_session.add(ws)
    await db_session.flush()

    c1 = Conversation(workspace_id=ws.id, title="会话一")
    c2 = Conversation(workspace_id=ws.id, title="会话二")
    db_session.add(c1)
    db_session.add(c2)
    await db_session.commit()

    async def _override_db():
        yield db_session

    fastapi_app.dependency_overrides[get_db] = _override_db
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fastapi_app),
            base_url="http://test",
        ) as client:
            r1 = await client.put(
                f"/api/workspaces/{ws.id}/conversations/{c1.id}/model",
                json={
                    "profile_id": "plan-ds",
                    "provider": "deepseek",
                    "model": "deepseek-chat",
                    "thinking_level": "off",
                },
            )
            assert r1.status_code == 200
            d1 = r1.json()
            assert d1["model_id"] == "deepseek-chat"
            assert d1["thinking_level"] == "off"

            r2 = await client.put(
                f"/api/workspaces/{ws.id}/conversations/{c2.id}/model",
                json={
                    "profile_id": "plan-ds",
                    "provider": "deepseek",
                    "model": "deepseek-reasoner",
                    "thinking_level": "high",
                },
            )
            assert r2.status_code == 200
            d2 = r2.json()
            assert d2["model_id"] == "deepseek-reasoner"
            assert d2["thinking_level"] == "high"

            # 列表接口返回的每个会话各自保留绑定模型与思考强度
            listed = await client.get(f"/api/workspaces/{ws.id}/conversations")
            assert listed.status_code == 200
            by_id = {item["id"]: item for item in listed.json()}
            assert by_id[str(c1.id)]["model_id"] == "deepseek-chat"
            assert by_id[str(c1.id)]["thinking_level"] == "off"
            assert by_id[str(c2.id)]["model_id"] == "deepseek-reasoner"
            assert by_id[str(c2.id)]["thinking_level"] == "high"
    finally:
        fastapi_app.dependency_overrides.clear()
        from sqlalchemy import delete as _sa_delete

        await db_session.execute(_sa_delete(Workspace).where(Workspace.id == ws.id))
        await db_session.commit()
