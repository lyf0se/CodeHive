"""五大类架构修复与 Bug 回归测试套件。

覆盖：
1. SessionTree 持久化落盘、主链路读写恢复、无损分支编辑与 fork 派生；
2. 循环内 75% 压缩写回主列表防重复触发 + 55% 不改写中段前缀；
3. Prompt Caching 断点定位 / use_cache 开关 / 跨供应商 metadata['provider'] 清洗 / 残缺消息过滤；
4. Responses 并发工具按 item_id 路由、pricing 0.0、无认证空 Bearer 清理、live_ctx 优先级、Anthropic 工具流解析；
5. Abort 立即终止子进程、read_file 字符截断标记、hook_notes 保持合法 JSON、follow_up API、Skills /skill: 命名空间防冲突。
"""

from __future__ import annotations

import asyncio
import json
import logging
import sys
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from app.agent.agent import AgentRuntime
from app.agent.bridge.chat_adapter import _resolve_initial_session_messages
from app.agent.bridge.session_runner import (
    SessionRun,
    _RUNS,
    clear_runs,
    follow_up_run,
)
from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.builtin.compaction_ext import (
    CompactionExtension,
    compact_messages_if_needed,
)
from app.agent.extensions.builtin.mcp_skills_ext import MCPSkillsExtension
from app.agent.extensions.hooks import HookOutcome
from app.agent.loop import run_agent_loop
from app.agent.pipeline import convert_to_llm
from app.agent.sandbox.sandbox import SubprocessSandbox
from app.agent.session.store import JsonlSessionStore, default_session_file
from app.agent.tools.base import ToolRegistry
from app.agent.tools.core_tools import _exec_read_file
from app.ai.capabilities import ModelCapabilities, parse_model_pricing, resolve_capabilities
from app.ai.protocols import parse_stream_event
from app.ai.registry import ModelRegistry
from app.ai.runtime import LLMProfile, env_config
from app.ai.stream import HttpModelProvider, ModelProvider, build_wire_request
from app.ai.types import (
    AgentMessage,
    LLMMessage,
    StreamEnd,
    StreamEvent,
    StreamStart,
    ThinkingBlock,
    ToolCallBlock,
    ToolResultBlock,
    Usage,
)
from app.models.chat import Conversation, Message
from app.models.enums import MessageRole
from app.models.workspace import Workspace
from app.services.chat.fork import fork_conversation
from app.services.chat.types import PreparedChat
from app.skills.commands import parse_skill_command, skill_arguments
from app.skills.registry import discover_skills, write_project_skill

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_session_tree_persists_user_model_compaction_and_branches_without_delete(
    tmp_path: Path,
) -> None:
    """验证 user 消息、model_change/thinking_level_change、compaction 落盘与无损分支。"""
    conv_id = str(uuid.uuid4())
    sess_file = default_session_file(conv_id, workspace_root=tmp_path)
    store = JsonlSessionStore(sess_file, session_id=conv_id)

    class _EchoProvider(ModelProvider):
        async def stream(self, messages, **kwargs) -> AsyncIterator[StreamEvent]:
            yield StreamStart(model="mock")
            yield StreamEnd(
                message=AgentMessage.assistant(
                    text="已完成第一轮",
                    metadata={"provider": "custom", "model": "mock"},
                ),
                usage=Usage(input_tokens=10, output_tokens=5),
                model="mock",
            )

    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=_EchoProvider(),
        session_store=store,
        conversation_id=conv_id,
    )
    prepared = PreparedChat(
        conversation_id=uuid.UUID(conv_id),
        index_job_id=None,
        citations=[],
        hits=[],
        messages=[{"role": "user", "content": "问题：第一轮测试"}],
        injection_warnings=[],
        user_message_id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
    )
    user_msg = AgentMessage.user("问题：第一轮测试")
    initial = _resolve_initial_session_messages(prepared, runtime, [user_msg])
    assert len(initial) == 1

    _ = [
        ev
        async for ev in runtime.prompt(
            initial_messages=initial,
            persist_user_to_session=False,
            approval_mode="auto",
        )
    ]

    # 重新从磁盘加载，验证 user 消息、model_change、thinking_level_change 全部已落盘。
    reloaded = JsonlSessionStore(sess_file, session_id=conv_id)
    kinds = [e.kind for e in reloaded.tree.entries]
    assert "message" in kinds
    assert "model_change" in kinds
    assert "thinking_level_change" in kinds
    rebuilt = reloaded.tree.build_messages()
    assert [m.role for m in rebuilt] == ["user", "assistant"]
    assert "第一轮测试" in rebuilt[0].text_content()

    # 模拟编辑重发：必须走 branch 形成无损新分支，而不是销毁原有节点。
    old_count = len(reloaded.tree.entries)
    edit_prepared = PreparedChat(
        conversation_id=uuid.UUID(conv_id),
        index_job_id=None,
        citations=[],
        hits=[],
        messages=[{"role": "user", "content": "问题：改写后的问题"}],
        injection_warnings=[],
        user_message_id=uuid.UUID("11111111-1111-1111-1111-111111111111"),
        is_edit_or_regenerate=True,
    )
    runtime2 = AgentRuntime(
        workspace_root=tmp_path,
        provider=_EchoProvider(),
        session_store=reloaded,
        conversation_id=conv_id,
    )
    next_msgs = _resolve_initial_session_messages(
        edit_prepared, runtime2, [AgentMessage.user("问题：改写后的问题")]
    )
    assert len(next_msgs) == 1
    assert "改写后的问题" in next_msgs[0].text_content()
    assert len(reloaded.tree.entries) == old_count + 1


async def test_fork_conversation_clones_jsonl_session_tree(db_session, tmp_path: Path) -> None:
    """fork_conversation 在存在工作区 JSONL 会话树时应同步复制截断后的分支。"""
    ws = Workspace(name="ws-fork-tree", root_path=str(tmp_path), languages=["python"])
    db_session.add(ws)
    await db_session.flush()
    conv = Conversation(workspace_id=ws.id, title="树分叉会话")
    db_session.add(conv)
    await db_session.flush()

    m1_id = uuid.uuid4()
    m2_id = uuid.uuid4()
    db_session.add_all(
        [
            Message(id=m1_id, conversation_id=conv.id, role=MessageRole.USER.value, content="u1"),
            Message(id=m2_id, conversation_id=conv.id, role=MessageRole.USER.value, content="u2"),
        ]
    )
    await db_session.commit()

    src_store = JsonlSessionStore(
        default_session_file(str(conv.id), workspace_root=tmp_path), session_id=str(conv.id)
    )
    src_store.append_message(AgentMessage.user("u1", metadata={"message_id": str(m1_id)}))
    src_store.append_message(
        AgentMessage.assistant(
            tool_calls=[ToolCallBlock(id="tc1", name="read_file", arguments={"path": "a.py"})]
        )
    )
    src_store.append_message(
        AgentMessage.tool_result(tool_call_id="tc1", tool_name="read_file", content="ok")
    )
    src_store.append_message(AgentMessage.user("u2", metadata={"message_id": str(m2_id)}))

    forked = await fork_conversation(
        db_session,
        ws.id,
        conv.id,
        message_id=m1_id,
        workspace_root=tmp_path,
    )
    dst_path = default_session_file(str(forked.id), workspace_root=tmp_path)
    assert dst_path.is_file()
    dst_store = JsonlSessionStore(dst_path, session_id=str(forked.id))
    rebuilt = dst_store.tree.build_messages()
    assert len(rebuilt) == 1
    assert rebuilt[0].text_content() == "u1"


async def test_loop_persists_compacted_messages_without_retriggering_and_skips_55_mask(
    tmp_path: Path,
) -> None:
    """验证 55% 不乱打穿缓存，且 75% 压缩后写回主列表 messages 不再每轮重复触发。"""
    # 1. 55%~75% 区间不改写工具输出，保护中段 KV Cache
    mid_msgs: list[AgentMessage] = [AgentMessage.user("背景指令")]
    for i in range(4):
        mid_msgs.append(
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id=f"c{i}", name="read_file", arguments={"path": f"f{i}.py"})
                ]
            )
        )
        mid_msgs.append(
            AgentMessage.tool_result(
                tool_call_id=f"c{i}", tool_name="read_file", content="X" * 1000
            )
        )
    mid_ctx = ExtensionContext(
        workspace_root=tmp_path, system_prompt="", context_window_tokens=1600
    )
    res_mid = compact_messages_if_needed(mid_msgs, mid_ctx)
    assert mid_ctx.state.get("masked_observations") is not True
    assert mid_ctx.state.get("compacted") is not True
    assert res_mid[2].tool_results()[0].content == "X" * 1000

    # 2. loop.py 75% 压缩后主列表同步缩减，第二轮不再重复追加 compaction 节点
    sess_path = tmp_path / "loop_comp.jsonl"
    store = JsonlSessionStore(sess_path, session_id="loop_comp")
    long_msgs: list[AgentMessage] = []
    for i in range(7):
        pad = "U" * (1600 if i < 3 else 120)
        u = AgentMessage.user(f"任务 {i} {pad}")
        a = AgentMessage.assistant(
            tool_calls=[ToolCallBlock(id=f"k{i}", name="read_file", arguments={"path": f"m{i}.py"})]
        )
        tr = AgentMessage.tool_result(
            tool_call_id=f"k{i}", tool_name="read_file", content="Y" * (2000 if i < 3 else 400)
        )
        for m in (u, a, tr):
            store.append_message(m)
            long_msgs.append(m)

    class _TwoTurnProvider(ModelProvider):
        def __init__(self) -> None:
            self.call_count = 0

        async def stream(self, messages, **kwargs) -> AsyncIterator[StreamEvent]:
            self.call_count += 1
            yield StreamStart(model="mock")
            if self.call_count == 1:
                msg = AgentMessage.assistant(
                    tool_calls=[ToolCallBlock(id="next1", name="echo", arguments={"v": "1"})]
                )
            else:
                msg = AgentMessage.assistant(text="done")
            yield StreamEnd(
                message=msg, usage=Usage(input_tokens=10, output_tokens=5), model="mock"
            )

    reg = ToolRegistry()
    from app.agent.tools.base import ToolDefinition, ToolExecutionResult

    async def _echo_exec(args: dict[str, Any], ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"v": args.get("v")})

    reg.register(
        ToolDefinition(
            name="echo",
            label="Echo",
            read_only=True,
            description="echo",
            parameters={"type": "object", "properties": {}},
            execute=_echo_exec,
        )
    )
    from app.agent.extensions.runner import ExtensionRunner

    runner = ExtensionRunner(reg, extensions=[CompactionExtension()])
    ctx = ExtensionContext(
        workspace_root=tmp_path,
        session=store.tree,
        session_store=store,
        system_prompt="SYS",
        context_window_tokens=1200,
    )
    _ = [
        ev
        async for ev in run_agent_loop(
            messages=long_msgs,
            provider=_TwoTurnProvider(),
            registry=reg,
            extensions=runner,
            ctx=ctx,
            on_append_message=store.append_message,
        )
    ]
    comp_entries = [e for e in store.tree.entries if e.kind == "compaction"]
    assert len(comp_entries) == 1
    assert long_msgs[0].metadata.get("compaction") is True


def test_pipeline_cache_anchor_error_filtering_and_anthropic_cache_flag() -> None:
    """验证残缺 assistant 跳过、缓存断点落在末尾 user/tool、use_cache=False 不发 cache_control、无签名思考降级。"""
    msgs = [
        AgentMessage.user("u1"),
        AgentMessage(
            role="assistant",
            blocks=[ThinkingBlock(thinking="secret", signature="sig1")],
            metadata={"provider": "openai", "model": "same-name", "stop_reason": "stop"},
        ),
        AgentMessage.assistant(
            text="被中断",
            metadata={"provider": "anthropic", "model": "same-name", "stop_reason": "aborted"},
        ),
        AgentMessage.user("u2"),
    ]
    converted = convert_to_llm(
        msgs, target_provider="anthropic", target_model="same-name", target_protocol="anthropic"
    )
    # 中断消息被跳过；倒数第二条之前非末尾，但最后一条 u2 是 user，断点应打在 u2 上
    assert all("被中断" not in m.content for m in converted)
    assert converted[-1].role == "user"
    assert converted[-1].cache_breakpoint is True
    # 跨供应商同名切换时，已剥离旧思维签名而仅保留纯文本
    assert converted[1].reasoning_content == ""

    # supports_prompt_cache=False 时不写任何 cache_control；无 signature 的思考文本降级为 <thinking> 块
    no_cache_caps = ModelCapabilities(
        context_window=128_000,
        max_output_tokens=8192,
        supports_prompt_cache=False,
        is_reasoning_model=True,
        supports_parallel_tool_calls=True,
    )
    cfg = replace(
        env_config(),
        llm_provider="custom",
        llm_base_url="https://example.test",
        llm_model="claude-3-7-sonnet",
        llm_protocol="anthropic",
        llm_api_key="sk-test",
    )
    _, _, payload = build_wire_request(
        protocol="anthropic",
        config=cfg,
        model="claude-3-7-sonnet",
        messages=[
            LLMMessage(role="user", content="u1", cache_breakpoint=True),
            LLMMessage(
                role="assistant",
                content="ans",
                reasoning_content="deep thought",
                thinking_signature="",
            ),
        ],
        system_prompt="SYS",
        capabilities=no_cache_caps,
    )
    assert payload["system"] == "SYS"
    assert "cache_control" not in json.dumps(payload)
    assert payload["messages"][1]["content"][0] == {
        "type": "text",
        "text": "<thinking>\ndeep thought\n</thinking>",
    }


async def test_ai_protocol_fixes_responses_parallel_tools_zero_pricing_no_auth_header_and_live_ctx(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """验证 Responses 并发工具按 item_id 路由、0.0 定价不穿透、无认证无空 Bearer、live_ctx 优先与 Anthropic 工具流解析。"""
    from app.ai import http as ai_http

    class FakeResp:
        status_code = 200

        async def aread(self) -> bytes:
            return b""

        async def aiter_lines(self):
            lines = [
                'data: {"type":"response.output_item.added","output_index":0,"item":{"id":"item_a","type":"function_call","call_id":"call_a","name":"read_file"}}',
                'data: {"type":"response.output_item.added","output_index":1,"item":{"id":"item_b","type":"function_call","call_id":"call_b","name":"grep"}}',
                'data: {"type":"response.function_call_arguments.delta","item_id":"item_a","output_index":0,"delta":"{\\"path\\":\\"a.py\\"}"}',
                'data: {"type":"response.function_call_arguments.delta","item_id":"item_b","output_index":1,"delta":"{\\"pattern\\":\\"foo\\"}"}',
                'data: {"type":"response.completed","response":{"usage":{"input_tokens":12,"output_tokens":6}}}',
                "data: [DONE]",
            ]
            for line in lines:
                yield line

    class FakeCtx:
        async def __aenter__(self):
            return FakeResp()

        async def __aexit__(self, *args):
            return None

    class FakeClient:
        is_closed = False

        def stream(self, *args, **kwargs):
            return FakeCtx()

    monkeypatch.setattr(ai_http, "_client", FakeClient())
    cfg = replace(
        env_config(),
        llm_provider="openai",
        llm_protocol="responses",
        llm_base_url="https://example.test/v1",
        llm_model="gpt-4.1",
        llm_api_key="sk-test",
    )
    events = [
        ev
        async for ev in HttpModelProvider(config=cfg).stream(
            [LLMMessage(role="user", content="go")]
        )
    ]
    end_ev = next(e for e in events if isinstance(e, StreamEnd))
    calls = end_ev.message.tool_calls()
    assert len(calls) == 2
    assert calls[0].name == "read_file" and calls[0].arguments == {"path": "a.py"}
    assert calls[1].name == "grep" and calls[1].arguments == {"pattern": "foo"}
    assert end_ev.message.metadata["provider"] == "openai"

    # 显式 0.0 定价不被 or 穿透
    free_pricing = parse_model_pricing({"input_per_token": 0.0, "output_per_token": 0.00001})
    assert free_pricing is not None
    assert free_pricing.input_per_token == 0.0
    assert free_pricing.output_per_token == 0.00001

    # 无认证模式不发出空 Authorization: Bearer
    no_auth_cfg = replace(cfg, llm_auth_type="none", llm_api_key="", llm_protocol="openai")
    _, no_auth_headers, _ = build_wire_request(
        protocol="openai",
        config=no_auth_cfg,
        model="gpt-4.1",
        messages=[LLMMessage(role="user", content="hi")],
        system_prompt="",
        capabilities=resolve_capabilities("gpt-4.1"),
    )
    assert "Authorization" not in no_auth_headers

    # protocols.py 支持 Anthropic 流式 tool_use
    ev_start = parse_stream_event(
        "anthropic",
        json.dumps(
            {
                "type": "content_block_start",
                "index": 1,
                "content_block": {"type": "tool_use", "id": "tu_1", "name": "read_file"},
            }
        ),
    )
    ev_delta = parse_stream_event(
        "anthropic",
        json.dumps(
            {
                "type": "content_block_delta",
                "index": 1,
                "delta": {"type": "input_json_delta", "partial_json": '{"path":"x"}'},
            }
        ),
    )
    assert ev_start == [("tool", {"index": 1, "id": "tu_1", "name": "read_file", "arguments": ""})]
    assert ev_delta == [("tool", {"index": 1, "arguments": '{"path":"x"}'})]

    # ModelRegistry.from_config 对 profile 优先使用 live_ctx
    prof = LLMProfile(
        id="anthropic",
        name="Anthropic",
        provider="anthropic",
        base_url="https://api.anthropic.com",
        model="claude-sonnet-4-5",
        models=("claude-sonnet-4-5",),
        api_key="sk-ant",
        protocol="anthropic",
    )
    reg = ModelRegistry.from_config(
        replace(cfg, llm_profiles=(prof,), llm_profile_id="anthropic"),
        live_models={
            "anthropic": [
                {
                    "model_id": "claude-sonnet-4-5",
                    "suggested_context_tokens": 500_000,
                    "suggested_max_output_tokens": 32_000,
                }
            ]
        },
    )
    assert reg.groups()[0].models[0].capabilities.context_window == 500_000


async def test_abort_kills_subprocess_and_read_file_and_hooks_and_skills_and_follow_up(
    tmp_path: Path,
    db_session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """验证 Abort 立刻杀子进程、read_file 字符截断标志、hook JSON 安全、follow_up API 与 /skill: 防冲突。"""
    # 1. Abort 立刻终止长耗时子进程
    abort_ev = asyncio.Event()

    async def _trigger_abort() -> None:
        await asyncio.sleep(0.25)
        abort_ev.set()

    trigger = asyncio.create_task(_trigger_abort())
    started = time.monotonic()
    cmd_res = await SubprocessSandbox().run_command(
        [sys.executable, "-c", "import time; time.sleep(15)"],
        cwd=str(tmp_path),
        timeout_s=15.0,
        abort_event=abort_ev,
    )
    await trigger
    elapsed = time.monotonic() - started
    assert cmd_res.ok is False
    assert cmd_res.returncode == -1
    assert elapsed < 4.0

    # 2. read_file 字符截断时即使在预设行数范围内也要返回 truncated=True
    long_line_file = tmp_path / "wide.txt"
    long_line_file.write_text("\n".join(["A" * 2000 for _ in range(20)]), encoding="utf-8")
    read_res = await _exec_read_file(
        {"path": "wide.txt"}, ExtensionContext(workspace_root=tmp_path)
    )
    read_obj = json.loads(read_res.content)
    assert read_obj["truncated"] is True
    assert read_obj["next_start_line"] == read_obj["end_line"] + 1

    # 3. hooks.json notes 不破坏合法 JSON 输出
    from app.agent.extensions import hooks as hooks_mod
    from app.agent.tools.base import ToolDefinition, ToolExecutionResult

    monkeypatch.setattr(hooks_mod, "has_hooks", lambda _root: True)

    async def _fake_pre(*args, **kwargs):
        return HookOutcome(allowed=True, notes=["pre-note"])

    async def _fake_post(*args, **kwargs):
        return HookOutcome(allowed=True, notes=["post-note"])

    monkeypatch.setattr(hooks_mod, "pre_tool", _fake_pre)
    monkeypatch.setattr(hooks_mod, "post_tool", _fake_post)

    ext_reg = ToolRegistry()
    ext_reg.register(
        ToolDefinition(
            name="dummy",
            label="Dummy",
            read_only=True,
            description="dummy",
            parameters={"type": "object", "properties": {}},
            execute=lambda a, c: asyncio.sleep(0, result=ToolExecutionResult.ok_json({"ok": True})),
        )
    )
    from app.agent.extensions.runner import ExtensionRunner

    runner = ExtensionRunner(ext_reg, extensions=[MCPSkillsExtension()])
    hctx = ExtensionContext(workspace_root=tmp_path)
    call = ToolCallBlock(id="call_h1", name="dummy", arguments={})
    await runner.emit_tool_call(call, hctx)
    patched = await runner.emit_tool_result(
        call,
        ToolResultBlock(tool_call_id="call_h1", tool_name="dummy", content='{"ok": true}'),
        hctx,
    )
    patched_json = json.loads(patched.content)
    assert patched_json["ok"] is True
    assert patched_json["_hook_notes"] == ["pre-note", "post-note"]

    # 4. Skills /skill:<name> 防内置命令遮蔽 + 冲突告警
    from app.core.config import settings

    monkeypatch.setattr(settings, "workspace_exec_config", "allow")
    write_project_skill(tmp_path, name="plan", description="冲突技能", body="自定义流程 $ARGUMENTS")
    with caplog.at_level(logging.WARNING):
        skills = discover_skills(tmp_path)
    plan_skill = next(s for s in skills if s.name == "plan")
    assert plan_skill.shadowed_by_builtin is True
    assert any("conflicts with built-in command" in r.message for r in caplog.records)
    q, sk = parse_skill_command("/skill:plan 检查路由", tmp_path)
    assert sk is not None and sk.name == "plan"
    assert q == "检查路由"
    assert skill_arguments("/skill:plan 参数一") == "参数一"

    # 5. POST /chat/follow-up 贯通运行时 follow_up_run
    ws = Workspace(name="ws-followup", root_path=str(tmp_path), languages=["python"])
    db_session.add(ws)
    await db_session.flush()
    conv = Conversation(workspace_id=ws.id, title="FollowUp 测试")
    db_session.add(conv)
    await db_session.commit()

    import httpx
    from app.main import app

    clear_runs()
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            # 无活跃流返回 409
            resp_409 = await client.post(
                f"/api/workspaces/{ws.id}/chat/follow-up",
                json={"conversation_id": str(conv.id), "message": "继续跑"},
            )
            assert resp_409.status_code == 409

            # 挂载活跃 SessionRun 与 AgentRuntime 后返回 200 且进入 _follow_up_queue
            class _DummyProvider(ModelProvider):
                async def stream(self, messages, **kwargs) -> AsyncIterator[StreamEvent]:
                    yield StreamStart(model="mock")
                    yield StreamEnd(
                        message=AgentMessage.assistant(text="ok"), usage=Usage(), model="mock"
                    )

            rt = AgentRuntime(
                workspace_root=tmp_path,
                provider=_DummyProvider(),
                conversation_id=str(conv.id),
            )
            dummy_task = asyncio.create_task(asyncio.sleep(10))
            _RUNS[str(conv.id)] = SessionRun(
                conversation_id=str(conv.id),
                task=dummy_task,
                runtime=rt,
                finished=False,
            )
            resp_200 = await client.post(
                f"/api/workspaces/{ws.id}/chat/follow-up",
                json={"conversation_id": str(conv.id), "message": "下一步重构"},
            )
            assert resp_200.status_code == 200
            assert resp_200.json()["ok"] is True
            assert len(rt._follow_up_queue) == 1
            assert rt._follow_up_queue[0].text_content() == "下一步重构"
            assert follow_up_run(str(conv.id), "再加一条") is True
            assert len(rt._follow_up_queue) == 2
            dummy_task.cancel()
            try:
                await dummy_task
            except asyncio.CancelledError:
                pass
    finally:
        clear_runs()
