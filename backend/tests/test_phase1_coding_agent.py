# ruff: noqa: E402
"""Coding Agent Phase 1（阶段 B）综合验收单测。

覆盖范围：
1. 静态前缀稳定性与动态归档记忆下沉到本轮 user 消息（Prompt Cache 友好）；
2. 默认关闭前置 hybrid_search，显式 auto_retrieve=True 开启，且 @file 始终生效；
3. context_budget.prune_tool_observations 重复读去重、低水位保护、高水位语义裁剪；
4. context_budget.compact_loop_messages 高水位工程交接单压缩与 tool_calls/tool 配对完整性；
5. _resolve_context_window 防御性回退与 _run_tool_loop 长程循环集成；
6. edit_file 四级容错、完整诊断报错保留，以及 run_command/run_tests 的 log_path 与 risk_level。
"""

from __future__ import annotations

import pytest

pytest.skip('基线验收测试：待 M2-M4 对应扩展迁回后解除跳过', allow_module_level=True)


import json
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.memory import memory_store
from app.agents import context_budget
from app.agents.chat_tools import run_builtin, tool_message_content
from app.ai.gateway import ToolCall, ToolLLMResult
from app.memory.memory import MemoryDraft
from app.ai.capabilities import ModelCapabilities
from app.models.enums import IndexStatus
from app.models.index import IndexJob
from app.schemas.chat import ChatRequest
from app.services.chat import prepare as chat_prepare
from app.services.chat.tools import _resolve_context_window, _run_tool_loop
from app.services.chat.types import PreparedChat


async def _setup_active_index(db_session, workspace) -> IndexJob:
    job = IndexJob(workspace_id=workspace.id, status=IndexStatus.COMPLETED.value)
    db_session.add(job)
    await db_session.flush()
    workspace.active_index_job_id = job.id
    await db_session.commit()
    return job


def _tool_call(call_id: str, name: str, **kwargs) -> dict:
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(kwargs, ensure_ascii=False),
        },
    }


def _assert_tool_pairing_valid(messages: list[dict]) -> None:
    """校验历史消息里所有 tool_calls 与 role=tool 配对完整，且无孤立 tool 消息。"""
    expected_ids: list[str] = []
    for idx, msg in enumerate(messages):
        role = msg.get("role")
        if role == "tool":
            assert expected_ids, f"孤立的 role=tool 出现在索引 {idx}"
            call_id = msg.get("tool_call_id")
            assert call_id in expected_ids, f"tool_call_id={call_id} 未匹配到前面的 assistant"
            expected_ids.remove(call_id)
        else:
            assert not expected_ids, f"在索引 {idx} 前存在未消费的 tool_calls: {expected_ids}"
            if role == "assistant" and msg.get("tool_calls"):
                expected_ids = [str(c.get("id")) for c in msg["tool_calls"]]
    assert not expected_ids


# ----------------------------------------------------------------- prepare_chat


@pytest.mark.asyncio(loop_scope="session")
async def test_prepare_chat_static_prefix_stability_and_dynamic_memory_in_user_message(
    db_session, workspace
) -> None:
    await _setup_active_index(db_session, workspace)
    await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(
            kind="decision",
            title="统一使用 SSE 接口",
            content="聊天接口统一使用 SSE 推送事件流。",
            files=["backend/app/api/chat.py"],
        ),
        source="auto",
    )
    await db_session.commit()

    prepared_first = await chat_prepare.prepare_chat(
        db_session,
        workspace,
        ChatRequest(message="接口流式推送用什么方案？"),
    )

    # 1. 验证系统提示词已切换为 Coding Agent，并移除“三步内能回答就不要继续调用工具”限制
    system_msgs = [m for m in prepared_first.messages if m.get("role") == "system"]
    assert system_msgs
    assert "CodeHive Coding Agent" in system_msgs[0]["content"]
    assert "三步内能回答就不要继续调用工具" not in system_msgs[0]["content"]

    # 2. 动态检索到的记忆不能混入静态 systems，而应并入本轮 user 消息
    assert all("相关长期记忆" not in m["content"] for m in system_msgs)
    assert all("统一使用 SSE 接口" not in m["content"] for m in system_msgs)

    user_msg = prepared_first.messages[-1]
    assert user_msg["role"] == "user"
    assert "相关长期记忆（可能过时，引用前先核实）" in user_msg["content"]
    assert "统一使用 SSE 接口" in user_msg["content"]
    assert prepared_first.memory_ids
    assert prepared_first.context_stats["memory_retrieved"] > 0

    # 3. 追加另一条记忆并开启新会话提问，前缀 system 消息必须逐字一致（可命中 Prompt Cache）
    await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(
            kind="preference",
            title="运行后端测试命令",
            content="始终使用 uv run pytest 运行后端单测。",
            files=["backend/tests/test_phase1_coding_agent.py"],
        ),
        source="auto",
    )
    await db_session.commit()

    prepared_second = await chat_prepare.prepare_chat(
        db_session,
        workspace,
        ChatRequest(message="后端测试命令是什么？"),
    )
    second_systems = [m for m in prepared_second.messages if m.get("role") == "system"]
    assert second_systems == system_msgs


@pytest.mark.asyncio(loop_scope="session")
async def test_prepare_chat_auto_retrieve_default_off_explicit_on_and_mentions_work(
    db_session, workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _setup_active_index(db_session, workspace)
    root = Path(workspace.root_path)
    (root / "app").mkdir(parents=True, exist_ok=True)
    (root / "app" / "demo.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")

    search_calls = 0

    async def fake_hybrid_search(*args, **kwargs):
        nonlocal search_calls
        search_calls += 1
        return [
            SimpleNamespace(
                path="app/demo.py",
                start_line=1,
                end_line=2,
                score=0.95,
                symbol_name="greet",
                content="def greet():\n    return 'hi'",
                sources=["vector"],
                content_hash="abc123",
            )
        ]

    monkeypatch.setattr(chat_prepare, "hybrid_search", fake_hybrid_search)

    # 默认 auto_retrieve=None -> 回落 settings.chat_auto_rag_enabled=False，不触发前置 hybrid_search；
    # 但显式 @app/demo.py 仍正常加载进上下文和 citations。
    default_prepared = await chat_prepare.prepare_chat(
        db_session,
        workspace,
        ChatRequest(message="请分析 @app/demo.py 的返回值"),
    )
    assert search_calls == 0
    assert default_prepared.hits == []
    assert any(c.path == "app/demo.py" for c in default_prepared.citations)
    assert "return 'hi'" in default_prepared.messages[-1]["content"]

    # 显式传入 auto_retrieve=True 时触发前置 hybrid_search
    enabled_prepared = await chat_prepare.prepare_chat(
        db_session,
        workspace,
        ChatRequest(message="greet 在哪定义？", auto_retrieve=True),
    )
    assert search_calls == 1
    assert len(enabled_prepared.hits) == 1
    assert enabled_prepared.hits[0].path == "app/demo.py"


@pytest.mark.asyncio
async def test_prepare_chat_unit_static_prefix_and_auto_retrieve_without_db(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """无 Postgres 环境下通过内存桩验证 prepare_chat 静态前缀、记忆下沉与 auto_retrieve 开关。"""
    (tmp_path / "app").mkdir(parents=True, exist_ok=True)
    (tmp_path / "app" / "router.py").write_text("def route():\n    return 'ok'\n", encoding="utf-8")

    class _FakeScalarResult:
        def scalars(self):
            return []

    class _FakeDB:
        async def execute(self, *args, **kwargs):
            return _FakeScalarResult()

        async def scalar(self, *args, **kwargs):
            return 0

        async def get(self, model, pk):
            return None

        def add(self, obj):
            if getattr(obj, "id", None) is None:
                obj.id = uuid.uuid4()

        async def flush(self):
            return None

        async def commit(self):
            return None

    fake_mem_id = uuid.uuid4()

    async def fake_retrieve_memories(db, workspace_id, query, **kwargs):
        entry = SimpleNamespace(
            id=fake_mem_id,
            kind="decision",
            title="路由规范",
            content="所有接口遵循 REST 规范",
            files=["app/router.py"],
        )
        return [SimpleNamespace(entry=entry)]

    monkeypatch.setattr(chat_prepare.archival_memory, "retrieve_memories", fake_retrieve_memories)
    monkeypatch.setattr(
        chat_prepare.archival_memory,
        "render_memory_index",
        lambda entries, max_chars=1200: "\n".join(f"- {e.title}: {e.content}" for e in entries),
    )

    search_calls = 0

    async def fake_hybrid_search(*args, **kwargs):
        nonlocal search_calls
        search_calls += 1
        return [
            SimpleNamespace(
                path="app/router.py",
                start_line=1,
                end_line=2,
                score=0.9,
                symbol_name="route",
                content="def route():\n    return 'ok'",
                sources=["vector"],
                content_hash="h1",
            )
        ]

    monkeypatch.setattr(chat_prepare, "hybrid_search", fake_hybrid_search)

    fake_ws = SimpleNamespace(
        id=uuid.uuid4(),
        root_path=str(tmp_path),
        active_index_job_id=uuid.uuid4(),
    )
    db = _FakeDB()

    p1 = await chat_prepare.prepare_chat(
        db,  # type: ignore[arg-type]
        fake_ws,  # type: ignore[arg-type]
        ChatRequest(message="分析 @app/router.py 的路由"),
    )
    assert search_calls == 0
    assert p1.hits == []
    assert any(c.path == "app/router.py" for c in p1.citations)
    assert p1.memory_ids == [fake_mem_id]
    assert p1.context_stats["memory_retrieved"] > 0

    sys_msgs_1 = [m for m in p1.messages if m.get("role") == "system"]
    assert "CodeHive Coding Agent" in sys_msgs_1[0]["content"]
    assert "三步内能回答就不要继续调用工具" not in sys_msgs_1[0]["content"]
    assert all("相关长期记忆" not in m["content"] for m in sys_msgs_1)
    assert all("路由规范" not in m["content"] for m in sys_msgs_1)

    user_msg_1 = p1.messages[-1]
    assert "相关长期记忆（可能过时，引用前先核实）" in user_msg_1["content"]
    assert "路由规范" in user_msg_1["content"]
    assert "return 'ok'" in user_msg_1["content"]

    # 更换问题并开启 auto_retrieve=True：静态 system 前缀必须保持逐字不变
    p2 = await chat_prepare.prepare_chat(
        db,  # type: ignore[arg-type]
        fake_ws,  # type: ignore[arg-type]
        ChatRequest(message="如何优化接口？", auto_retrieve=True),
    )
    assert search_calls == 1
    assert len(p2.hits) == 1
    sys_msgs_2 = [m for m in p2.messages if m.get("role") == "system"]
    assert sys_msgs_2 == sys_msgs_1


# -------------------------------------------------------------- context_budget


def test_prune_tool_observations_deduplicates_rereads_even_below_low_watermark() -> None:
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "修复 main.py"},
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [_tool_call("c1", "read_file", path="src/main.py")],
        },
        {
            "role": "tool",
            "tool_call_id": "c1",
            "content": json.dumps({"ok": True, "path": "src/main.py", "content": "old code " * 40}),
        },
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [_tool_call("c2", "edit_file", path="src/main.py")],
        },
        {
            "role": "tool",
            "tool_call_id": "c2",
            "content": json.dumps({"ok": True, "paths": ["src/main.py"]}),
        },
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [_tool_call("c3", "read_file", path="src/other.py")],
        },
        {
            "role": "tool",
            "tool_call_id": "c3",
            "content": json.dumps(
                {"ok": True, "path": "src/other.py", "content": "unique active code " * 30}
            ),
        },
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [_tool_call("c4", "read_file", path="src/fail.py")],
        },
        {
            "role": "tool",
            "tool_call_id": "c4",
            "content": json.dumps(
                {"ok": True, "path": "src/fail.py", "content": "should stay because edit failed"}
            ),
        },
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [_tool_call("c5", "edit_file", path="src/fail.py")],
        },
        {
            "role": "tool",
            "tool_call_id": "c5",
            "content": json.dumps({"ok": False, "error": "edit failed"}),
        },
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [_tool_call("c6", "list_dir", path=".")],
        },
        {"role": "tool", "tool_call_id": "c6", "content": json.dumps({"ok": True, "entries": []})},
    ]

    folded = context_budget.prune_tool_observations(
        messages, context_window=128_000, keep_recent_rounds=2
    )
    assert folded == 1

    c1_data = json.loads(messages[3]["content"])
    assert c1_data["_masked"] is True
    assert "superseded" in c1_data["summary"]
    assert "src/main.py" in c1_data["summary"]

    # 未被后续覆盖的唯一活跃源码与失败 edit 前的读保持原样
    assert "unique active code" in messages[7]["content"]
    assert "should stay because edit failed" in messages[9]["content"]


def test_prune_tool_observations_high_watermark_protects_active_reads_and_unresolved_errors() -> (
    None
):
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "调试并修复测试"},
        # Round 1: 成功的大段 run_command 输出（优先级 0，应裁剪且保留 log_path）
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [_tool_call("c1", "run_command", command="pytest -vv")],
        },
        {
            "role": "tool",
            "tool_call_id": "c1",
            "content": json.dumps(
                {
                    "ok": True,
                    "stdout": "CMD_OK_" + ("X" * 1500),
                    "log_path": ".codehive/cache/cmd_logs/1.log",
                }
            ),
        },
        # Round 2: 成功的大段 grep 输出（优先级 0，应裁剪）
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [_tool_call("c2", "grep", pattern="foo")],
        },
        {
            "role": "tool",
            "tool_call_id": "c2",
            "content": json.dumps({"ok": True, "matches": ["M" * 1500]}),
        },
        # Round 3: 活跃文件最新一次 read_file（保护区，不应裁剪）
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [_tool_call("c3", "read_file", path="app/core.py")],
        },
        {
            "role": "tool",
            "tool_call_id": "c3",
            "content": json.dumps(
                {"ok": True, "path": "app/core.py", "content": "CORE_SOURCE_" + ("Y" * 1400)}
            ),
        },
        # Round 4: 最近未解决的 run_tests 报错（保护区，不应裁剪）
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [_tool_call("c4", "run_tests", command=["pytest"])],
        },
        {
            "role": "tool",
            "tool_call_id": "c4",
            "content": json.dumps({"ok": False, "error": "UNRESOLVED_TRACE_" + ("E" * 1200)}),
        },
        # Round 5: 早期 edit_file 失败，但 Round 6 同一文件 edit_file 成功（已解决，可裁剪）
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [_tool_call("c5", "edit_file", path="app/worker.py")],
        },
        {
            "role": "tool",
            "tool_call_id": "c5",
            "content": json.dumps({"ok": False, "error": "RESOLVED_ERR_" + ("Z" * 1200)}),
        },
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [_tool_call("c6", "edit_file", path="app/worker.py")],
        },
        {
            "role": "tool",
            "tool_call_id": "c6",
            "content": json.dumps({"ok": True, "paths": ["app/worker.py"]}),
        },
        # 最近 2 轮（keep_recent_rounds=2）
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [_tool_call("c7", "list_dir", path=".")],
        },
        {"role": "tool", "tool_call_id": "c7", "content": json.dumps({"ok": True, "entries": []})},
    ]

    folded = context_budget.prune_tool_observations(
        messages,
        context_window=2000,
        keep_recent_rounds=2,
        low_watermark=0.55,
    )
    assert folded >= 2

    # 1. 成功的大段命令和 grep 被折叠
    m1 = json.loads(messages[3]["content"])
    m2 = json.loads(messages[5]["content"])
    assert m1["_masked"] is True
    assert m1.get("log_path") == ".codehive/cache/cmd_logs/1.log"
    assert m2["_masked"] is True

    # 2. 保护区：最新 read_file 与最近未解决 error 完整保留
    assert "CORE_SOURCE_" in messages[7]["content"]
    assert json.loads(messages[7]["content"]).get("_masked") is not True
    assert "UNRESOLVED_TRACE_" in messages[9]["content"]
    assert json.loads(messages[9]["content"]).get("_masked") is not True


@pytest.mark.asyncio
async def test_compact_loop_messages_triggers_summary_and_preserves_pairing() -> None:
    messages: list[dict] = [
        {"role": "system", "content": "STATIC_SYSTEM_PROMPT"},
        {"role": "system", "content": "STATIC_INSTRUCTIONS"},
        {"role": "user", "content": "帮我重构支付模块并补全测试"},
    ]
    for i in range(1, 7):
        cid = f"call_{i}"
        messages.append(
            {
                "role": "assistant",
                "content": None,
                "tool_calls": [_tool_call(cid, "read_file", path=f"pay/mod_{i}.py")],
            }
        )
        messages.append(
            {
                "role": "tool",
                "tool_call_id": cid,
                "content": json.dumps(
                    {
                        "ok": True,
                        "path": f"pay/mod_{i}.py",
                        "content": f"module_{i} " + ("A" * 800),
                    }
                ),
            }
        )

    # 未达高水位时不压缩
    same, did_compact = await context_budget.compact_loop_messages(
        None, messages, context_window=128_000, high_watermark=0.75, keep_recent_rounds=4
    )
    assert did_compact is False
    assert same is messages

    # 达到高水位时使用 FakeGateway 触发工程交接单压缩
    class FakeCompactionGateway:
        configured = True

        async def complete(self, prompt_messages, **kwargs):
            return SimpleNamespace(
                content=(
                    "1. 【核心目标与约束】：重构支付模块\n"
                    "2. 【Todo 进度与已完成变更】：已完成前两步\n"
                    "3. 【关键文件与符号坐标】：pay/mod_1.py\n"
                    "4. 【排障台账与下一步】：继续修改 pay/mod_3.py"
                )
            )

    compacted, did_compact = await context_budget.compact_loop_messages(
        FakeCompactionGateway(),
        messages,
        context_window=2000,
        high_watermark=0.75,
        keep_recent_rounds=3,
    )
    assert did_compact is True
    assert compacted[0]["content"] == "STATIC_SYSTEM_PROMPT"
    assert compacted[1]["content"] == "STATIC_INSTRUCTIONS"
    assert compacted[2]["role"] == "system"
    assert "重构支付模块" in compacted[2]["content"]
    assert compacted[3]["role"] != "tool"
    _assert_tool_pairing_valid(compacted)

    # 无可用网关或异常时走确定性兜底摘要
    class BrokenGateway:
        configured = True

        async def complete(self, prompt_messages, **kwargs):
            raise RuntimeError("llm down")

    fallback_msgs, did_fallback = await context_budget.compact_loop_messages(
        BrokenGateway(),
        messages,
        context_window=2000,
        high_watermark=0.75,
        keep_recent_rounds=3,
    )
    assert did_fallback is True
    assert "【核心目标与约束】" in fallback_msgs[2]["content"]
    assert "pay/mod_1.py" in fallback_msgs[2]["content"]
    _assert_tool_pairing_valid(fallback_msgs)


# ----------------------------------------------------------- _run_tool_loop


def test_resolve_context_window_defensive_fallback() -> None:
    mock_gw = MagicMock()
    assert _resolve_context_window(mock_gw) == 128_000
    assert _resolve_context_window(object()) == 128_000

    class BoolCapsGateway:
        def capabilities_for(self, role: str):
            return SimpleNamespace(context_window=True)

    assert _resolve_context_window(BoolCapsGateway()) == 128_000

    class RealCapsGateway:
        def capabilities_for(self, role: str):
            return ModelCapabilities(
                context_window=200_000,
                max_output_tokens=16_384,
                supports_prompt_cache=True,
                is_reasoning_model=False,
                supports_parallel_tool_calls=True,
            )

    assert _resolve_context_window(RealCapsGateway()) == 200_000


@pytest.mark.asyncio
async def test_run_tool_loop_invokes_budget_prune_and_compact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "sample.py").write_text("x = 1\n", encoding="utf-8")

    prune_calls: list[int] = []
    compact_calls: list[int] = []
    orig_prune = context_budget.prune_tool_observations
    orig_compact = context_budget.compact_loop_messages

    def spy_prune(msgs, *, context_window=128_000, **kwargs):
        prune_calls.append(context_window)
        return orig_prune(msgs, context_window=context_window, **kwargs)

    async def spy_compact(gw, msgs, *, context_window, **kwargs):
        compact_calls.append(context_window)
        return await orig_compact(gw, msgs, context_window=context_window, **kwargs)

    monkeypatch.setattr(context_budget, "prune_tool_observations", spy_prune)
    monkeypatch.setattr(context_budget, "compact_loop_messages", spy_compact)

    class LoopGateway:
        def __init__(self) -> None:
            self.turn = 0

        def capabilities_for(self, role: str):
            return SimpleNamespace(context_window=64_000)

        async def complete_with_tools(self, messages, tools, **kwargs):
            self.turn += 1
            if self.turn == 1:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="tc_1",
                            name="read_file",
                            arguments=json.dumps({"path": "sample.py"}),
                        )
                    ],
                )
            return ToolLLMResult(content="已完成检查。")

    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "看看 sample.py"},
        ],
        injection_warnings=[],
        root=str(tmp_path),
        approval_mode="full",
    )
    tools = [
        {
            "type": "function",
            "function": {"name": "read_file", "parameters": {"type": "object"}},
        }
    ]
    events = [
        ev async for ev in _run_tool_loop(LoopGateway(), prepared.messages, tools, {}, prepared, [])
    ]

    assert prune_calls == [64_000, 64_000]
    assert compact_calls == [64_000, 64_000]
    assert prepared.tool_answer == "已完成检查。"
    assert any(e == "delta" for e, _ in events)


# ------------------------------------------------ edit_file & run_command/tests


@pytest.mark.asyncio
async def test_edit_file_tolerance_and_diagnostics_via_chat_tools(tmp_path: Path) -> None:
    target = tmp_path / "service.py"
    # Windows 下 write_text 默认会二次转义 \n 为 \r\n，使用 write_bytes 精确构造 CRLF 源文件。
    target.write_bytes(
        b"class Worker:\r\n"
        b"    def run(self):\r\n"
        b"        value = compute_total(10)\r\n"
        b"        return value + 1\r\n"
        b"\r\n"
        b"def helper():\r\n"
        b"    flag = True\r\n"
        b"    flag = True\r\n"
    )
    conv_id = uuid.uuid4()

    # 满足 Read-Before-Edit 守卫
    read_res, _ = await run_builtin(
        "read_file",
        {"path": "service.py"},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
        conversation_id=conv_id,
    )
    assert read_res["ok"] is True

    # 1. Level 3 缩进偏差容错：传入 0 缩进 old_string/new_string，自动对齐回写原缩进与 CRLF
    ok_res, _ = await run_builtin(
        "edit_file",
        {
            "path": "service.py",
            "old_string": "def run(self):\n    value = compute_total(10)\n    return value + 1",
            "new_string": "def run(self):\n    value = compute_total(20)\n    return value + 2",
        },
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
        conversation_id=conv_id,
        human_gate_passed=True,
    )
    assert ok_res["ok"] is True
    updated_raw = target.read_bytes()
    assert (
        b"    def run(self):\r\n        value = compute_total(20)\r\n        return value + 2\r\n"
        in updated_raw
    )

    # 2. 多处匹配歧义：保留 disambiguate 与 1-based 行号
    dup_res, _ = await run_builtin(
        "edit_file",
        {
            "path": "service.py",
            "old_string": "    flag = True",
            "new_string": "    flag = False",
        },
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
        conversation_id=conv_id,
        human_gate_passed=True,
    )
    assert dup_res["ok"] is False
    assert "disambiguate" in dup_res["error"]
    assert "lines 7, 8" in dup_res["error"]

    # 3. Level 4 未匹配诊断：保留完整行号与最接近片段，不被截断
    miss_res, _ = await run_builtin(
        "edit_file",
        {
            "path": "service.py",
            "old_string": "def run(self):\n    value = compute_total(999)\n    return value + 999",
            "new_string": "pass",
        },
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
        conversation_id=conv_id,
        human_gate_passed=True,
    )
    assert miss_res["ok"] is False
    assert "Closest match" in miss_res["error"]
    assert "compute_total(20)" in miss_res["error"]
    serialized = tool_message_content("edit_file", miss_res)
    assert "Closest match" in serialized
    assert "compute_total(20)" in serialized


@pytest.mark.asyncio
async def test_run_command_and_run_tests_return_risk_level_log_path_and_windows_quotes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. 只读命令返回 risk_level="read_only"
    ro_res, _ = await run_builtin(
        "run_command",
        {"command": [sys.executable, "--version"]},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    assert ro_res["ok"] is True
    assert ro_res["risk_level"] == "read_only"
    assert "log_path" not in ro_res

    # 2. 超长输出自动落盘，返回 log_path 与 risk_level="standard"
    big_res, _ = await run_builtin(
        "run_command",
        {"command": [sys.executable, "-c", "print('HEAD_' + ('A' * 6000) + '_TAIL')"]},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    assert big_res["ok"] is True
    assert big_res["risk_level"] == "standard"
    assert big_res.get("log_path")
    assert Path(big_res["log_path"]).is_file()

    # 3. 统一使用 ExecutionService.normalize_command 处理带引号的 Windows 路径命令字符串
    monkeypatch.setattr("app.agent.sandbox.execution.os.name", "nt")
    captured_cmds: list[list[str]] = []

    class FakeExecService:
        async def execute(self, req):
            captured_cmds.append(list(req.command))
            return SimpleNamespace(
                ok=True,
                returncode=0,
                stdout="ok",
                stderr="",
                timed_out=False,
                enforcement=SimpleNamespace(value="partial"),
                duration_s=0.01,
                warning=None,
                log_path=None,
                risk_level=SimpleNamespace(value="standard"),
            )

    monkeypatch.setattr("app.agent.sandbox.execution.get_execution_service", lambda: FakeExecService())
    test_res, _ = await run_builtin(
        "run_tests",
        {"command": '"C:\\Program Files\\Python\\python.exe" -m pytest "tests\\my test.py"'},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    assert test_res["ok"] is True
    assert test_res["risk_level"] == "standard"
    assert captured_cmds == [
        [
            "C:\\Program Files\\Python\\python.exe",
            "-m",
            "pytest",
            "tests\\my test.py",
        ]
    ]
