"""二次深度复查发现的 8 项后端 P0/P1 Bug 专项回归测试套件。"""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import select

from app.agent.agent import AgentRuntime
from app.agent.bridge.chat_adapter import (
    _resolve_initial_session_messages,
    build_chat_runtime,
    stream_chat_events,
)
from app.agent.bridge.session_runner import (
    _RUNS,
    SessionRun,
    clear_runs,
    follow_up_run,
)
from app.agent.events import ErrorEvent, TurnEndEvent
from app.agent.extensions.api import ExtensionContext, ToolCallDecision
from app.agent.loop import run_agent_loop
from app.agent.sandbox.sandbox import SubprocessSandbox
from app.agent.session.store import JsonlSessionStore, default_session_file
from app.agent.tools.base import ToolDefinition, ToolExecutionResult, ToolRegistry
from app.agent.tools.core_tools import _exec_read_file
from app.ai.catalog import get_llm_provider
from app.ai.runtime import env_config
from app.ai.stream import HttpModelProvider, ModelProvider
from app.ai.types import (
    AgentMessage,
    LLMMessage,
    StreamEnd,
    StreamError,
    StreamEvent,
    StreamStart,
    TextDelta,
    ToolCallBlock,
    Usage,
)
from app.models.chat import Conversation, Message
from app.models.enums import MessageRole
from app.services.chat.extras import compact_conversation
from app.services.chat.fork import fork_conversation
from app.services.chat.persist import follow_up, trim_history
from app.services.chat.types import PreparedChat

pytestmark = pytest.mark.asyncio(loop_scope="session")


class _NoopProvider(ModelProvider):
    async def stream(self, messages, **kwargs):
        yield StreamStart(model="noop")
        yield StreamEnd(message=AgentMessage.assistant(text="noop"), usage=Usage(), model="noop")


async def test_follow_up_multiturn_persists_separate_assistants_with_ordered_timestamps(
    db_session, workspace, tmp_path: Path
) -> None:
    """Bug 1: follow_up 多 Turn（含 Turn 2 工具调用）应分别落库、不清空 Turn 1、且 DB 与 JSONL ID 对齐。"""
    clear_runs()
    conv = Conversation(workspace_id=workspace.id, title="follow-up-round2")
    db_session.add(conv)
    await db_session.flush()
    user1 = Message(
        conversation_id=conv.id,
        role=MessageRole.USER.value,
        content="第一条问题",
    )
    db_session.add(user1)
    await db_session.commit()
    await db_session.refresh(user1)

    turn1_started = asyncio.Event()
    allow_turn1_finish = asyncio.Event()

    class _FollowUpMultiTurnProvider(ModelProvider):
        def __init__(self) -> None:
            self.call_idx = 0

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
        ) -> AsyncIterator[StreamEvent]:
            self.call_idx += 1
            yield StreamStart(model="mock")
            if self.call_idx == 1:
                turn1_started.set()
                await allow_turn1_finish.wait()
                msg = AgentMessage.assistant(text="Turn1 完整回答")
                yield TextDelta(delta="Turn1 完整回答")
                yield StreamEnd(
                    message=msg, usage=Usage(input_tokens=10, output_tokens=5), model="mock"
                )
            elif self.call_idx == 2:
                # Turn 2 先发工具调用，验证 chat_adapter 清空逻辑只作用于 Turn 2 而不抹掉 Turn 1。
                msg = AgentMessage.assistant(
                    text="准备读文件",
                    tool_calls=[ToolCallBlock(id="tc-fu-1", name="echo_tool", arguments={"x": 1})],
                )
                yield TextDelta(delta="准备读文件")
                yield StreamEnd(
                    message=msg, usage=Usage(input_tokens=15, output_tokens=6), model="mock"
                )
            else:
                msg = AgentMessage.assistant(text="Turn2 最终回答")
                yield TextDelta(delta="Turn2 最终回答")
                yield StreamEnd(
                    message=msg, usage=Usage(input_tokens=20, output_tokens=8), model="mock"
                )

    async def _echo_tool(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True, "output": "done"})

    registry = ToolRegistry(
        [ToolDefinition("echo_tool", "echo", {"type": "object"}, _echo_tool, read_only=True)]
    )
    sess_path = default_session_file(str(conv.id), workspace_root=tmp_path)
    store = JsonlSessionStore(sess_path, session_id=str(conv.id))
    provider = _FollowUpMultiTurnProvider()
    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=provider,
        session_store=store,
        registry=registry,
        conversation_id=str(conv.id),
        workspace_id=str(workspace.id),
    )

    dummy_task = asyncio.create_task(asyncio.sleep(0))
    _RUNS[str(conv.id)] = SessionRun(conversation_id=str(conv.id), task=dummy_task, runtime=runtime)
    prepared = PreparedChat(
        conversation_id=conv.id,
        index_job_id=None,  # type: ignore[arg-type]
        citations=[],
        hits=[],
        messages=[{"role": "user", "content": "第一条问题", "message_id": str(user1.id)}],
        injection_warnings=[],
        root=str(tmp_path),
        workspace_id=workspace.id,
        question="第一条问题",
        user_message_id=str(user1.id),
    )

    events: list[tuple[str, dict[str, Any]]] = []

    async def _collect() -> None:
        async for item in stream_chat_events(prepared, runtime=runtime, provider=provider):
            events.append(item)

    try:
        collector = asyncio.create_task(_collect())
        await asyncio.wait_for(turn1_started.wait(), timeout=5.0)

        # Turn 1 执行期间写入 follow_up
        user2 = await follow_up(db_session, workspace, conv.id, "第二条追问")
        allow_turn1_finish.set()
        await asyncio.wait_for(collector, timeout=5.0)
    finally:
        if not dummy_task.done():
            dummy_task.cancel()
        clear_runs()

    turn_done_evs = [p for ev, p in events if ev == "turn_done"]
    turn_start_evs = [p for ev, p in events if ev == "turn_start"]
    done_evs = [p for ev, p in events if ev == "done"]
    assert len(turn_done_evs) == 1
    assert turn_done_evs[0]["content"] == "Turn1 完整回答"
    assert len(turn_start_evs) == 1
    assert turn_start_evs[0]["turn_index"] == 2
    assert turn_start_evs[0]["user_message_ids"] == [str(user2.id)]
    assert len(done_evs) == 1
    assert done_evs[0]["content"] == "Turn2 最终回答"

    # 验证 Postgres 行严格按照 user1 -> assistant1 -> user2 -> assistant2 排序
    rows = list(
        (
            await db_session.execute(
                select(Message)
                .where(Message.conversation_id == conv.id)
                .order_by(Message.created_at, Message.id)
            )
        ).scalars()
    )
    assert [(r.role, r.content) for r in rows] == [
        ("user", "第一条问题"),
        ("assistant", "Turn1 完整回答"),
        ("user", "第二条追问"),
        ("assistant", "Turn2 最终回答"),
    ]

    # 验证 JSONL 会话树可通过 DB ID 定位到全部 4 条消息（含 assistant 与 follow_up）
    reloaded = JsonlSessionStore(sess_path, session_id=str(conv.id))
    for r in rows:
        assert reloaded.tree.find_entry_for_db_message(str(r.id)) is not None


async def test_session_runner_runtime_uses_session_model_and_matching_billing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Bug 2: build_chat_runtime + stream_chat_events(runtime=...) 应生效会话级模型且计费口径同源。"""
    base_cfg = replace(
        env_config(),
        llm_provider="openai",
        llm_protocol="openai",
        llm_model="gpt-4o",
        llm_api_key="sk-global",
        llm_base_url="https://api.openai.com/v1",
    )
    monkeypatch.setattr("app.agent.bridge.chat_adapter.current_ai_config", lambda: base_cfg)

    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=None,  # type: ignore[arg-type]
        citations=[],
        hits=[],
        messages=[{"role": "user", "content": "hi"}],
        injection_warnings=[],
        root=str(tmp_path),
        workspace_id=uuid.uuid4(),
        question="hi",
        model_provider="anthropic",
        model_id="claude-sonnet-4-6",
        thinking_level="medium",
    )

    runtime = build_chat_runtime(prepared)
    assert runtime.provider.config.llm_model == "claude-sonnet-4-6"  # type: ignore[attr-defined]
    assert runtime.provider.config.llm_provider == "anthropic"  # type: ignore[attr-defined]

    used_models: list[str] = []

    async def _fake_stream(self, messages, **kwargs):
        used_models.append(self.config.llm_model)
        yield StreamStart(model=self.config.llm_model)
        yield StreamEnd(
            message=AgentMessage.assistant(text="ok"),
            usage=Usage(input_tokens=100, output_tokens=50),
            model=self.config.llm_model,
        )

    class _DummySession:
        async def __aenter__(self) -> _DummySession:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

    async def _fake_save(*_args: Any, **_kwargs: Any) -> Any:
        class _Msg:
            id = uuid.uuid4()

        return _Msg()

    monkeypatch.setattr(HttpModelProvider, "stream", _fake_stream)
    monkeypatch.setattr("app.agent.bridge.chat_adapter.SessionLocal", lambda: _DummySession())
    monkeypatch.setattr("app.agent.bridge.chat_adapter._save_assistant_db", _fake_save)

    events = [item async for item in stream_chat_events(prepared, runtime=runtime)]
    assert used_models == ["claude-sonnet-4-6"]
    assert any(ev == "done" for ev, _ in events)


async def test_fork_from_assistant_and_compact_and_edit_root_branch(
    db_session, workspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bug 3 & Bug 5: 从 assistant 分叉保留树与 ID 重映射、手动压缩选定 assistant 保留点、编辑首条回退根不误回填。"""
    conv = Conversation(workspace_id=workspace.id, title="tree-edge")
    db_session.add(conv)
    await db_session.flush()
    t0 = datetime.now(timezone.utc) - timedelta(seconds=10)
    m_u1 = Message(conversation_id=conv.id, role="user", content="u1", created_at=t0)
    m_a1 = Message(
        conversation_id=conv.id,
        role="assistant",
        content="a1",
        created_at=t0 + timedelta(seconds=1),
    )
    m_u2 = Message(
        conversation_id=conv.id,
        role="user",
        content="u2",
        created_at=t0 + timedelta(seconds=2),
    )
    m_a2 = Message(
        conversation_id=conv.id,
        role="assistant",
        content="a2",
        created_at=t0 + timedelta(seconds=3),
    )
    db_session.add_all([m_u1, m_a1, m_u2, m_a2])
    await db_session.commit()
    for m in (m_u1, m_a1, m_u2, m_a2):
        await db_session.refresh(m)

    # 通过 trim_history + db_message_link 写入结构，模拟老消息与新消息混合在 JSONL 树上
    sess_path = default_session_file(str(conv.id), workspace_root=tmp_path)
    store = JsonlSessionStore(sess_path, session_id=str(conv.id))
    e_u1 = store.append_message(AgentMessage.user("u1", metadata={"message_id": str(m_u1.id)}))
    e_a1 = store.append_message(AgentMessage.assistant(text="a1"))
    store.append(
        "custom", {"type": "db_message_link", "entry_id": e_a1.id, "message_id": str(m_a1.id)}
    )
    store.append_message(AgentMessage.user("u2", metadata={"message_id": str(m_u2.id)}))
    e_a2 = store.append_message(AgentMessage.assistant(text="a2"))
    store.append(
        "custom", {"type": "db_message_link", "entry_id": e_a2.id, "message_id": str(m_a2.id)}
    )

    # 1. 从 assistant 消息 m_a1 分叉：应保留 [u1, a1] 并把 JSONL 里的 message_id 重映射为新会话 ID
    forked = await fork_conversation(
        db_session,
        workspace.id,
        conv.id,
        message_id=m_a1.id,
        workspace_root=tmp_path,
    )
    forked_path = default_session_file(str(forked.id), workspace_root=tmp_path)
    assert forked_path.is_file()
    forked_store = JsonlSessionStore(forked_path, session_id=str(forked.id))
    forked_msgs = forked_store.tree.build_messages()
    assert [m.text_content() for m in forked_msgs] == ["u1", "a1"]

    forked_db_rows = list(
        (
            await db_session.execute(
                select(Message)
                .where(Message.conversation_id == forked.id)
                .order_by(Message.created_at, Message.id)
            )
        ).scalars()
    )
    assert len(forked_db_rows) == 2
    for row in forked_db_rows:
        assert forked_store.tree.find_entry_for_db_message(str(row.id)) is not None

    # 2. trim_history 对 ORM 行应附带 message_id，但无 id 的 SimpleNamespace 兼容对象不附带
    trimmed_db = trim_history([m_u1, m_a1])
    assert trimmed_db[0]["message_id"] == str(m_u1.id)
    assert trimmed_db[1]["message_id"] == str(m_a1.id)

    # 3. 手动压缩 keep_recent=3：保留窗口以 assistant(m_a1) 开头，first_kept_entry_id 应精确命中 e_a1
    class _FakeCompactorGateway:
        configured = True

        async def complete(self, *_args: Any, **_kwargs: Any) -> Any:
            return type("Res", (), {"text": "摘要内容", "content": "摘要内容"})()

    monkeypatch.setattr("app.ai.gateway.LLMGateway", lambda: _FakeCompactorGateway())
    await compact_conversation(db_session, workspace.id, conv.id, keep_recent=3)
    comp_store = JsonlSessionStore(sess_path, session_id=str(conv.id))
    comp_entry = next(e for e in reversed(comp_store.tree.get_branch()) if e.kind == "compaction")
    assert comp_entry.payload["first_kept_entry_id"] == e_a1.id

    # 4. Bug 5：编辑首条消息（parent_id=None）回退到根分支时，不得把 db_history 重新写进 JSONL；
    # 同 message_id 重试也不得追加重复 user。
    edit_runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=_NoopProvider(),
        session_store=comp_store,
        conversation_id=str(conv.id),
    )
    edited_prepared = PreparedChat(
        conversation_id=conv.id,
        index_job_id=None,  # type: ignore[arg-type]
        citations=[],
        hits=[],
        messages=[
            {"role": "assistant", "content": "stale-db-hist", "message_id": str(m_a1.id)},
            {"role": "user", "content": "u1-edited", "message_id": str(m_u1.id)},
        ],
        injection_warnings=[],
        root=str(tmp_path),
        workspace_id=workspace.id,
        question="u1-edited",
        user_message_id=str(m_u1.id),
        is_edit_or_regenerate=True,
    )
    resolved_edit = _resolve_initial_session_messages(
        edited_prepared,
        edit_runtime,
        [
            AgentMessage.assistant(text="stale-db-hist"),
            AgentMessage.user("u1-edited", metadata={"message_id": str(m_u1.id)}),
        ],
    )
    assert [m.text_content() for m in resolved_edit] == ["u1-edited"]

    # 模拟上一轮以 u1-edited 失败结尾后用同一 message_id 重试，不得出现两条连续 u1-edited
    retry_prepared = PreparedChat(
        conversation_id=conv.id,
        index_job_id=None,  # type: ignore[arg-type]
        citations=[],
        hits=[],
        messages=[{"role": "user", "content": "u1-edited", "message_id": str(m_u1.id)}],
        injection_warnings=[],
        root=str(tmp_path),
        workspace_id=workspace.id,
        question="u1-edited",
        user_message_id=str(m_u1.id),
        is_edit_or_regenerate=False,
    )
    resolved_retry = _resolve_initial_session_messages(
        retry_prepared,
        edit_runtime,
        [AgentMessage.user("u1-edited", metadata={"message_id": str(m_u1.id)})],
    )
    assert [m.text_content() for m in resolved_retry] == ["u1-edited"]
    assert e_u1.parent_id is None


async def test_read_file_truncates_oversized_single_line_cleanly(tmp_path: Path) -> None:
    """Bug 4: 单行超过 24,000 字符时 read_file 仍应合法截断为有效 JSON 且 truncated=True。"""
    huge_file = tmp_path / "minified.js"
    huge_file.write_text("x" * 35_000, encoding="utf-8")
    ctx = ExtensionContext(workspace_root=tmp_path, system_prompt="")

    res = await _exec_read_file({"path": "minified.js"}, ctx)
    assert res.is_error is False
    data = json.loads(res.content)
    assert data["ok"] is True
    assert data["truncated"] is True
    assert data["resolved_end" if "resolved_end" in data else "end_line"] == 1
    assert "... [truncated]" in data["content"]
    assert len(data["content"]) <= 24_100


async def test_subprocess_sandbox_large_stdin_no_deadlock_and_abortable(tmp_path: Path) -> None:
    """Bug 6: 大 stdin + 子进程同时写 stdout 时不得触发双管道死锁，且可正常中止。"""
    sb = SubprocessSandbox()
    big_input = ("line-" + ("a" * 200) + "\n") * 1200  # ~250KB 远超 OS 管道缓冲
    script = (
        "import sys\n"
        "for i, line in enumerate(sys.stdin):\n"
        "    if i % 10 == 0:\n"
        "        sys.stdout.write(line)\n"
        "        sys.stdout.flush()\n"
    )
    result = await sb.run_command(
        [sys.executable, "-u", "-c", script],
        cwd=str(tmp_path),
        stdin=big_input,
        timeout_s=10.0,
    )
    assert result.returncode == 0
    assert "line-" in result.stdout

    # 验证长时间阻塞且写入大量 stdin 时 abort_event 仍能瞬间打断
    abort_ev = asyncio.Event()
    blocker_task = asyncio.create_task(
        sb.run_command(
            [sys.executable, "-c", "import time; time.sleep(15)"],
            cwd=str(tmp_path),
            stdin=big_input,
            timeout_s=15.0,
            abort_event=abort_ev,
        )
    )
    await asyncio.sleep(0.25)
    abort_ev.set()
    aborted_res = await asyncio.wait_for(blocker_task, timeout=4.0)
    assert aborted_res.returncode == -1
    assert "aborted" in aborted_res.stderr.lower()


async def test_loop_max_rounds_writes_back_compaction_and_forwards_stream_error(
    tmp_path: Path,
) -> None:
    """Bug 7: 最大轮次强制汇总应回写 compacted_this_round 且透传 StreamError。"""

    class _CompactOnRoundExt:
        name = "compact_tracker"

        def __init__(self) -> None:
            self.ctx_calls = 0

        async def emit_before_agent_start(self, messages, _ctx):
            return list(messages)

        async def emit_context(self, messages, ctx):
            self.ctx_calls += 1
            if self.ctx_calls == 2:
                ctx.state["compacted_this_round"] = True
                return [messages[-1]]
            return list(messages)

        async def emit_tool_call(self, _call, _ctx):
            return ToolCallDecision(block=False)

        async def emit_tool_result(self, _call, res, _ctx):
            return res

        async def emit_turn_end(self, _turn_messages, _ctx):
            return None

    class _ErrorOnForceProvider(ModelProvider):
        def __init__(self) -> None:
            self.step = 0

        async def stream(self, messages, *, tool_choice="auto", **kwargs):
            self.step += 1
            yield StreamStart(model="mock")
            if self.step == 1:
                yield StreamEnd(
                    message=AgentMessage.assistant(
                        tool_calls=[ToolCallBlock(id="c1", name="ping", arguments={})]
                    ),
                    usage=Usage(input_tokens=10, output_tokens=5),
                    model="mock",
                )
            else:
                assert tool_choice == "none"
                yield StreamError(error="forced summary failed", status_code=503)

    async def _ping(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True})

    registry = ToolRegistry(
        [ToolDefinition("ping", "ping", {"type": "object"}, _ping, read_only=True)]
    )
    messages = [AgentMessage.user("go")]
    ctx = ExtensionContext(workspace_root=tmp_path, system_prompt="")
    ext = _CompactOnRoundExt()

    events = [
        ev
        async for ev in run_agent_loop(
            messages=messages,
            provider=_ErrorOnForceProvider(),
            registry=registry,  # type: ignore[arg-type]
            extensions=ext,  # type: ignore[arg-type]
            ctx=ctx,
            max_rounds=1,
        )
    ]

    assert ctx.state.get("compacted_this_round") is None
    assert len(messages) == 1
    assert any(isinstance(ev, ErrorEvent) and "forced summary failed" in ev.error for ev in events)
    assert any(isinstance(ev, TurnEndEvent) for ev in events)


async def test_capabilities_for_adaptive_role_model_isolation_and_runtime_context_window(
    tmp_path: Path,
) -> None:
    """Bug 8: capabilities_for 透传 adaptive_thinking 且不错套主模型限制；AgentRuntime 使用 provider 上下文窗口。"""
    base = env_config()
    preset_anthropic = get_llm_provider("anthropic")
    assert preset_anthropic is not None
    cfg = replace(
        base,
        llm_provider="anthropic",
        llm_protocol="anthropic",
        llm_model="claude-3-5-haiku-20241022",
        llm_context_tokens=32_000,
        llm_max_output_tokens=2048,
        role_models={"planner": "claude-sonnet-4-6"},
    )
    provider = HttpModelProvider(config=cfg)
    primary_caps = provider.capabilities_for("chat")
    planner_caps = provider.capabilities_for("planner")

    assert primary_caps.context_window == 32_000
    assert primary_caps.supports_adaptive_thinking is False
    # 副角色模型不应继承主模型的 32k 限制，且应正确从目录读取 supports_adaptive_thinking=True
    assert planner_caps.context_window >= 128_000 and planner_caps.context_window != 32_000
    assert planner_caps.supports_adaptive_thinking is True

    # AgentRuntime.prompt 应把 provider.context_window("chat") 写入 ExtensionContext
    seen_windows: list[int] = []

    class _SmallWindowProvider(ModelProvider):
        def context_window(self, role: str | None = None) -> int:
            return 24_576

        async def stream(self, messages, **kwargs):
            yield StreamStart(model="small")
            yield StreamEnd(
                message=AgentMessage.assistant(text="ok"),
                usage=Usage(input_tokens=5, output_tokens=2),
                model="small",
            )

    class _InspectExt:
        name = "inspect_ctx"

        def setup(self, api: Any) -> None:
            async def _on_ctx(messages, ctx: ExtensionContext):
                seen_windows.append(ctx.context_window_tokens)
                return list(messages)

            api.on("context", _on_ctx)

    rt = AgentRuntime(
        workspace_root=tmp_path,
        provider=_SmallWindowProvider(),
        extensions=[_InspectExt()],  # type: ignore[list-item]
    )
    _ = [ev async for ev in rt.prompt("hello")]
    assert seen_windows == [24_576]


async def test_follow_up_run_attaches_message_id_metadata(tmp_path: Path) -> None:
    """确认 session_runner.follow_up_run 将 message_id 写入运行队列消息 metadata。"""
    clear_runs()
    rt = AgentRuntime(
        workspace_root=tmp_path,
        provider=_NoopProvider(),
        conversation_id="conv-meta-test",
    )
    dummy = asyncio.create_task(asyncio.sleep(0))
    _RUNS["conv-meta-test"] = SessionRun(conversation_id="conv-meta-test", task=dummy, runtime=rt)
    try:
        mid = str(uuid.uuid4())
        assert follow_up_run("conv-meta-test", "继续验证", message_id=mid) is True
        queued = rt._follow_up_queue.popleft()
        assert queued.metadata.get("message_id") == mid
        assert queued.metadata.get("delivery") == "follow_up"
    finally:
        if not dummy.done():
            dummy.cancel()
        clear_runs()
