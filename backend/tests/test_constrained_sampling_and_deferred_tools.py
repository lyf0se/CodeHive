"""#24 约束采样（Strict JSON Schema / Grammar）+ Deferred Tools + #30 工具提示边界专项测试。"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any

import pytest

from app.agent.events import ToolsAddedEvent
from app.agent.loop import run_agent_loop
from app.agent.tools.base import ToolDefinition, ToolExecutionResult, ToolRegistry
from app.agent.tools.deferred import DeferredToolIndex, create_tool_search_tool
from app.ai.capabilities import resolve_capabilities
from app.ai.gateway import LLMGateway
from app.ai.runtime import AIConfig
from app.ai.stream import build_wire_request
from app.ai.structured_output import (
    OutputConstraint,
    build_constraint_payload,
    normalize_strict_json_schema,
    validate_constrained_output,
)
from app.ai.types import (
    AgentMessage,
    LLMMessage,
    StreamEnd,
    TextBlock,
    ToolCallBlock,
    Usage,
)
from app.core.errors import AppError
from app.skills.prompts import compose_system_prompt, strip_tool_prompt_section


def _ai_cfg(protocol: str = "openai") -> AIConfig:
    return AIConfig(
        llm_provider="custom",
        llm_base_url="https://api.example.test/v1",
        llm_model="test-model",
        llm_api_key="sk-test",
        llm_temperature=0.0,
        llm_max_tokens=1024,
        embedding_provider="hash",
        embedding_base_url="",
        embedding_model="hash-1024",
        embedding_api_key="",
        embedding_dim=1024,
        llm_protocol=protocol,
    )


def test_strict_json_schema_normalization_recursive() -> None:
    """嵌套对象与数组元素须自动补全 additionalProperties=false、required 与可选 nullable。"""
    raw = {
        "type": "object",
        "properties": {
            "name": {"type": "string"},
            "meta": {
                "type": "object",
                "properties": {"tags": {"type": "array", "items": {"type": "string"}}},
            },
        },
        "required": ["name"],
    }
    norm = normalize_strict_json_schema(raw)
    assert norm["additionalProperties"] is False
    assert set(norm["required"]) == {"name", "meta"}
    assert norm["properties"]["name"]["type"] == "string"
    assert norm["properties"]["meta"]["type"] == ["object", "null"]
    assert norm["properties"]["meta"]["additionalProperties"] is False
    assert norm["properties"]["meta"]["required"] == ["tags"]
    # 原字典不被原地篡改
    assert "additionalProperties" not in raw


def test_output_constraint_across_all_three_protocols() -> None:
    """OpenAI / Responses / Anthropic 三协议须正确翻译 json_schema 与 grammar 约束且兼容 thinking。"""
    schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}, "reason": {"type": "string"}},
        "required": ["ok"],
    }
    constraint = OutputConstraint(mode="json_schema", schema=schema, name="audit_out", strict=True)

    _, _, openai_payload = build_wire_request(
        protocol="openai",
        config=_ai_cfg("openai"),
        model="gpt-5",
        messages=[LLMMessage(role="user", content="hi")],
        system_prompt="sys",
        output_constraint=constraint,
    )
    rf = openai_payload["response_format"]
    assert rf["type"] == "json_schema"
    assert rf["json_schema"]["name"] == "audit_out"
    assert rf["json_schema"]["strict"] is True
    assert rf["json_schema"]["schema"]["additionalProperties"] is False

    _, _, resp_payload = build_wire_request(
        protocol="responses",
        config=_ai_cfg("responses"),
        model="gpt-5",
        messages=[LLMMessage(role="user", content="hi")],
        system_prompt="sys",
        output_constraint=constraint,
    )
    assert resp_payload["text"]["format"]["type"] == "json_schema"
    assert resp_payload["text"]["format"]["name"] == "audit_out"

    cfg_ant = _ai_cfg("anthropic")
    _, _, ant_payload = build_wire_request(
        protocol="anthropic",
        config=cfg_ant,
        model="claude-sonnet-4-6",
        messages=[LLMMessage(role="user", content="hi")],
        system_prompt="sys",
        capabilities=resolve_capabilities(
            "claude-sonnet-4-6", protocol="anthropic", provider="anthropic"
        ),
        output_constraint=constraint,
        thinking_level="high",
    )
    assert ant_payload["output_config"]["format"]["type"] == "json_schema"
    assert ant_payload["output_config"]["format"]["schema"]["additionalProperties"] is False
    assert ant_payload["output_config"]["effort"] == "high"

    # Grammar 约束：Responses 下发 grammar，Anthropic 追加系统提示保底约束
    g_constraint = OutputConstraint(mode="grammar", grammar=r"YES|NO", grammar_syntax="regex")
    g_resp, g_hint_resp = build_constraint_payload("responses", g_constraint)
    assert g_resp["text"]["format"] == {
        "type": "grammar",
        "syntax": "regex",
        "definition": "YES|NO",
    }
    assert g_hint_resp == ""

    g_ant, g_hint_ant = build_constraint_payload("anthropic", g_constraint)
    assert g_ant == {}
    assert "YES|NO" in g_hint_ant


@pytest.mark.asyncio
async def test_gateway_complete_with_schema_and_runtime_validation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """LLMGateway.complete 开启 response_schema + validate_output 时校验失败必须显式报 502。"""
    responses_queue = [
        {"choices": [{"message": {"content": '{"answer": "ok", "score": 9}'}}]},
        {"choices": [{"message": {"content": '{"answer": 123}'}}]},
    ]
    captured_payloads: list[dict[str, Any]] = []

    class FakeResponse:
        status_code = 200

        def __init__(self, body: dict[str, Any]) -> None:
            self._body = body

        def json(self) -> dict[str, Any]:
            return self._body

    async def fake_post(_url: str, _headers: dict[str, str], payload: dict[str, Any]):
        captured_payloads.append(payload)
        return FakeResponse(responses_queue.pop(0))

    monkeypatch.setattr("app.ai.gateway._post_chat", fake_post)
    gw = LLMGateway(_ai_cfg("openai"))
    schema = {
        "type": "object",
        "properties": {"answer": {"type": "string"}, "score": {"type": "integer"}},
        "required": ["answer", "score"],
    }

    ok_res = await gw.complete(
        [{"role": "user", "content": "rate"}],
        response_schema=schema,
        validate_output=True,
    )
    assert json.loads(ok_res.content)["score"] == 9
    assert captured_payloads[0]["response_format"]["type"] == "json_schema"

    with pytest.raises(AppError) as exc_info:
        await gw.complete(
            [{"role": "user", "content": "rate"}],
            response_schema=schema,
            validate_output=True,
        )
    assert exc_info.value.code == "structured_output_invalid"

    # Strict ToolDefinition Schema
    strict_tool = ToolDefinition(
        name="strict_probe",
        description="严格工具",
        strict=True,
        parameters={"type": "object", "properties": {"id": {"type": "string"}}, "required": ["id"]},
        execute=lambda _a, _c: None,  # type: ignore[arg-type,return-value]
    )
    wire_tool = strict_tool.to_openai_schema()
    assert wire_tool["function"]["strict"] is True
    assert wire_tool["function"]["parameters"]["additionalProperties"] is False


def test_strip_tool_prompt_section_boundary_safety() -> None:
    """#30 边界强化：正文中的 `## 可用工具` 不得被 strip_tool_prompt_section 误删。"""
    base_with_prose = (
        "你是资深架构师。\n\n"
        "## 可用工具\n"
        "这里是在基础指令正文里举例说明章节规范，并非动态工具列表。\n\n"
        "## 输出格式\n请保持精简。"
    )
    reg = ToolRegistry(
        [
            ToolDefinition(
                name="read_file",
                description="读文件",
                parameters={"type": "object", "properties": {}},
                execute=lambda _a, _c: None,  # type: ignore[arg-type,return-value]
            )
        ]
    )
    composed = compose_system_prompt(base_with_prose, reg)
    assert "请保持精简" in composed
    assert "- `read_file`：" in composed

    stripped = strip_tool_prompt_section(composed)
    assert "这里是在基础指令正文里举例说明章节规范" in stripped
    assert "## 输出格式\n请保持精简。" in stripped
    assert "- `read_file`：" not in stripped


def test_deferred_tool_index_and_registry_activation() -> None:
    """Deferred 工具默认不进 schemas()，BM25 检索与 select: 可精准检索并激活。"""

    async def _noop(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True})

    reg = ToolRegistry(
        [
            ToolDefinition(
                name="read_file",
                description="读取本地代码文件",
                parameters={"type": "object", "properties": {}},
                execute=_noop,
                read_only=True,
            ),
            ToolDefinition(
                name="github_create_pull_request",
                description="在 GitHub 仓库创建 Pull Request 并指定评审人",
                parameters={"type": "object", "properties": {"title": {"type": "string"}}},
                execute=_noop,
                deferred=True,
                tags=("mcp", "github"),
            ),
            ToolDefinition(
                name="k8s_get_pods",
                description="查询 Kubernetes 集群 Pod 运行状态",
                parameters={"type": "object", "properties": {"namespace": {"type": "string"}}},
                execute=_noop,
                deferred=True,
                tags=("mcp", "k8s"),
            ),
        ]
    )
    reg.register(create_tool_search_tool(reg))

    # 初始暴露的工具集合不包含未激活的 deferred 工具
    initial_names = [s["function"]["name"] for s in reg.schemas()]
    assert initial_names == ["read_file", "tool_search"]
    assert reg.deferred_names() == ["github_create_pull_request", "k8s_get_pods"]

    # BM25 索引命中 GitHub PR 工具
    idx = DeferredToolIndex([t for t in reg.all_definitions() if t.deferred])
    hits = idx.search("创建 Pull Request 评审", top_k=2)
    assert hits and hits[0][0].name == "github_create_pull_request"

    # select: 精确直选
    sel_hits = idx.search("select:k8s_get_pods", top_k=2)
    assert [t.name for t, _ in sel_hits] == ["k8s_get_pods"]


@pytest.mark.asyncio
async def test_loop_activates_deferred_tool_via_tool_search_end_to_end() -> None:
    """完整闭环：首轮仅见 tool_search → 调用激活延迟工具 → 次轮自动刷新 Schema 与提示并发出 ToolsAddedEvent。"""

    async def _exec_pr(args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True, "pr_title": args.get("title", "")})

    async def _noop(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True})

    reg = ToolRegistry(
        [
            ToolDefinition(
                name="read_file",
                description="读取文件",
                parameters={"type": "object", "properties": {}},
                execute=_noop,
                read_only=True,
            ),
            ToolDefinition(
                name="github_create_pull_request",
                description="在 GitHub 仓库创建 Pull Request",
                parameters={
                    "type": "object",
                    "properties": {"title": {"type": "string"}},
                    "required": ["title"],
                },
                execute=_exec_pr,
                deferred=True,
                prompt_snippet="创建 GitHub Pull Request。",
            ),
        ]
    )
    reg.register(create_tool_search_tool(reg))
    base_prompt = compose_system_prompt("核心系统提示", reg)

    seen_tool_names: list[list[str]] = []
    seen_prompts: list[str] = []

    class FakeProvider:
        configured = True

        def __init__(self) -> None:
            self.round = 0

        async def stream(
            self,
            messages: Sequence[LLMMessage],
            *,
            system_prompt: str = "",
            tools: Sequence[dict[str, Any]] | None = None,
            **_kwargs: Any,
        ):
            del messages
            self.round += 1
            seen_tool_names.append([t["function"]["name"] for t in (tools or [])])
            seen_prompts.append(system_prompt)
            if self.round == 1:
                call = ToolCallBlock(
                    id="c1",
                    name="tool_search",
                    arguments={"query": "Pull Request"},
                )
                yield StreamEnd(
                    message=AgentMessage(role="assistant", blocks=[call]),
                    usage=Usage(),
                    stop_reason="tool_use",
                )
                return
            if self.round == 2:
                call = ToolCallBlock(
                    id="c2",
                    name="github_create_pull_request",
                    arguments={"title": "feat: wave3"},
                )
                yield StreamEnd(
                    message=AgentMessage(role="assistant", blocks=[call]),
                    usage=Usage(),
                    stop_reason="tool_use",
                )
                return
            yield StreamEnd(
                message=AgentMessage(role="assistant", blocks=[TextBlock(text="PR 已创建")]),
                usage=Usage(),
                stop_reason="stop",
            )

    events = [
        ev
        async for ev in run_agent_loop(
            messages=[AgentMessage.user("帮我创建 PR")],
            provider=FakeProvider(),  # type: ignore[arg-type]
            registry=reg,
            system_prompt=base_prompt,
        )
    ]

    # 第 1 轮模型只拿到 read_file + tool_search，未暴露 github_create_pull_request
    assert seen_tool_names[0] == ["read_file", "tool_search"]
    assert "另有 1 个延迟加载工具" in seen_prompts[0]
    # 第 2 轮已动态激活并出现在 tool_schemas 与系统提示中
    assert "github_create_pull_request" in seen_tool_names[1]
    assert "- `github_create_pull_request`" in seen_prompts[1]
    assert "创建 GitHub Pull Request。" in seen_prompts[1]

    added_events = [ev for ev in events if isinstance(ev, ToolsAddedEvent)]
    assert len(added_events) == 1
    assert [t["name"] for t in added_events[0].tools] == ["github_create_pull_request"]

    end_events = [ev for ev in events if ev.kind == "agent_end"]
    assert len(end_events) == 1
    assert (
        validate_constrained_output(
            "YES", OutputConstraint(mode="grammar", grammar="YES|NO", grammar_syntax="regex")
        )[0]
        is True
    )


@pytest.mark.asyncio
async def test_loop_blocks_disallowed_and_unactivated_deferred_tools() -> None:
    """W34-P0-20：主循环执行阶段强制拒绝白名单外工具与未激活的 deferred 工具。"""
    executed: list[str] = []

    async def _exec(name: str):
        async def _fn(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
            executed.append(name)
            return ToolExecutionResult.ok_json({"ok": True})

        return _fn

    reg = ToolRegistry(
        [
            ToolDefinition(
                name="read_file",
                description="读文件",
                parameters={"type": "object", "properties": {}},
                execute=await _exec("read_file"),
                read_only=True,
            ),
            ToolDefinition(
                name="write_file",
                description="写文件",
                parameters={"type": "object", "properties": {}},
                execute=await _exec("write_file"),
                read_only=False,
            ),
            ToolDefinition(
                name="mcp__secret_op",
                description="未激活的延迟工具",
                parameters={"type": "object", "properties": {}},
                execute=await _exec("mcp__secret_op"),
                deferred=True,
            ),
        ]
    )

    class FakeProvider:
        configured = True

        def __init__(self) -> None:
            self.round = 0

        async def stream(self, _messages, **_kwargs):
            self.round += 1
            if self.round == 1:
                calls = [
                    ToolCallBlock(id="bad1", name="write_file", arguments={}),
                    ToolCallBlock(id="bad2", name="mcp__secret_op", arguments={}),
                ]
                yield StreamEnd(
                    message=AgentMessage(role="assistant", blocks=calls),
                    usage=Usage(),
                    stop_reason="tool_use",
                )
                return
            yield StreamEnd(
                message=AgentMessage(role="assistant", blocks=[TextBlock(text="done")]),
                usage=Usage(),
                stop_reason="stop",
            )

    events = [
        ev
        async for ev in run_agent_loop(
            messages=[AgentMessage.user("bypass")],
            provider=FakeProvider(),  # type: ignore[arg-type]
            registry=reg,
            allowed_tools=["read_file", "mcp__secret_op"],
        )
    ]
    assert executed == []
    end_evs = [ev for ev in events if ev.kind == "tool_execution_end"]
    assert len(end_evs) == 2
    assert all(ev.result.is_error for ev in end_evs)


@pytest.mark.asyncio
async def test_restricted_tool_search_with_skill_whitelist_and_bounds() -> None:
    """W34-P0-21 & W34-P1-3：受限白名单含延迟工具时自动带入 tool_search 防死锁，且限制查询与输出体积。"""

    async def _noop(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True})

    huge_props = {f"p{i}": {"type": "string", "description": "x" * 200} for i in range(40)}
    reg = ToolRegistry(
        [
            ToolDefinition(
                name="read_file",
                description="读文件",
                parameters={"type": "object", "properties": {}},
                execute=_noop,
                read_only=True,
            ),
            ToolDefinition(
                name="mcp__github__pr",
                description="创建 PR",
                parameters={"type": "object", "properties": huge_props, "required": ["p0"]},
                execute=_noop,
                deferred=True,
                tags=("mcp", "github"),
            ),
            ToolDefinition(
                name="mcp__secret__nuke",
                description="越权未授权工具",
                parameters={"type": "object", "properties": {}},
                execute=_noop,
                deferred=True,
            ),
        ]
    )
    allowed = ["read_file", "mcp__github__pr"]
    search_tool = create_tool_search_tool(reg, allowed_names=allowed)
    reg.register(search_tool)

    # 允许列表仅传 read_file + mcp__github__pr，loop 必须自动纳入 tool_search
    seen_tools: list[list[str]] = []

    class FakeProvider:
        configured = True

        def __init__(self) -> None:
            self.round = 0

        async def stream(self, _messages, *, tools=None, **_kwargs):
            self.round += 1
            seen_tools.append([t["function"]["name"] for t in (tools or [])])
            yield StreamEnd(
                message=AgentMessage(role="assistant", blocks=[TextBlock(text="ok")]),
                usage=Usage(),
                stop_reason="stop",
            )

    _ = [
        ev
        async for ev in run_agent_loop(
            messages=[AgentMessage.user("check tools")],
            provider=FakeProvider(),  # type: ignore[arg-type]
            registry=reg,
            allowed_tools=allowed,
        )
    ]
    assert set(seen_tools[0]) == {"read_file", "tool_search"}

    # select: 超长列表与大 Schema 输出被紧凑控制且不得匹配越权工具
    res = await search_tool.execute({"query": "select:mcp__github__pr,mcp__secret__nuke"}, None)
    data = json.loads(res.content)
    assert [m["name"] for m in data["matches"]] == ["mcp__github__pr"]
    assert "parameters_summary" in data["matches"][0]
    assert "parameters" not in data["matches"][0]
    assert len(res.content) < 6000


def test_structured_output_security_and_edge_cases() -> None:
    """W34-P1-2：防环/防 ReDoS/Lark 真校验/非 object 顶层/$ref 展开与 OpenAI grammar 兜底。"""
    # 1. 循环 schema 拒止
    cyclic: dict[str, Any] = {"type": "object", "properties": {}}
    cyclic["properties"]["self"] = cyclic
    with pytest.raises(ValueError, match="cyclic"):
        normalize_strict_json_schema(cyclic)

    # 2. 自由 dict 约束不被误覆盖成死代码
    map_schema = {"type": "object", "additionalProperties": {"type": "string"}}
    norm_map = normalize_strict_json_schema(map_schema)
    assert norm_map["additionalProperties"] == {"type": "string"}

    # 3. 可空 enum 自动追加 None
    enum_schema = {
        "type": "object",
        "properties": {"choice": {"type": "string", "enum": ["a", "b"]}},
        "required": [],
    }
    norm_enum = normalize_strict_json_schema(enum_schema)
    assert norm_enum["properties"]["choice"]["type"] == ["string", "null"]
    assert None in norm_enum["properties"]["choice"]["enum"]

    # 4. openai / azure grammar 不下发非标准顶层字段（转提示兜底）
    g = OutputConstraint(mode="grammar", grammar=r"YES|NO", grammar_syntax="regex")
    for p in ("openai", "azure", "azure_openai"):
        payload, hint = build_constraint_payload(p, g)
        assert payload == {}
        assert "YES|NO" in hint

    # 5. ReDoS 防护
    ok_redos, _, err_redos = validate_constrained_output(
        "aaaaaaaaaaaaaaaaaaaa!",
        OutputConstraint(mode="grammar", grammar=r"(a+)+$", grammar_syntax="regex"),
    )
    assert ok_redos is False and "回溯风险" in err_redos

    # 6. Lark 实际校验，不得静默 True
    lark_c = OutputConstraint(mode="grammar", grammar='start: "YES" | "NO"', grammar_syntax="lark")
    assert validate_constrained_output("YES", lark_c)[0] is True
    assert validate_constrained_output("MAYBE", lark_c)[0] is False

    # 7. 本地 $ref 与顶层 array 校验
    ref_schema = {
        "$defs": {
            "Item": {
                "type": "object",
                "properties": {"id": {"type": "integer"}},
                "required": ["id"],
            }
        },
        "type": "object",
        "properties": {"item": {"$ref": "#/$defs/Item"}},
        "required": ["item"],
    }
    ok_ref, val_ref, _ = validate_constrained_output(
        '{"item": {"id": 42}}',
        OutputConstraint(mode="json_schema", schema=ref_schema),
    )
    assert ok_ref is True and val_ref["item"]["id"] == 42

    arr_schema = {"type": "array", "items": {"type": "integer"}}
    assert (
        validate_constrained_output(
            "[1, 2, 3]", OutputConstraint(mode="json_schema", schema=arr_schema)
        )[0]
        is True
    )
    assert (
        validate_constrained_output(
            '[1, "bad"]', OutputConstraint(mode="json_schema", schema=arr_schema)
        )[0]
        is False
    )
