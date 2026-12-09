"""Coding Agent Phase 1（阶段 B）综合验收单测（新内核版）。"""

from __future__ import annotations

import asyncio
import json
import sys
import uuid
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.agent.agent import AgentRuntime
from app.agent.events import ToolExecutionEndEvent
from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.builtin import CompactionExtension, GuardExtension
from app.agent.extensions.builtin.compaction_ext import (
    compact_messages_if_needed,
    mask_stale_tool_observations,
)
from app.agent.extensions.builtin.guard_ext import clear_read_records
from app.agent.pipeline import convert_to_llm
from app.agent.tools.base import ToolRegistry
from app.ai.stream import ModelProvider
from app.ai.types import (
    AgentMessage,
    LLMMessage,
    StreamEnd,
    StreamEvent,
    StreamStart,
    TextDelta,
    ToolCallBlock,
    Usage,
)
from app.models.enums import IndexStatus
from app.models.index import IndexJob
from app.schemas.chat import ChatRequest
from app.services.chat import prepare as chat_prepare
from app.services.chat.tools import default_chat_registry, tool_message_content


async def _setup_active_index(db_session: Any, workspace: Any) -> IndexJob:
    job = IndexJob(workspace_id=workspace.id, status=IndexStatus.COMPLETED.value)
    db_session.add(job)
    await db_session.flush()
    workspace.active_index_job_id = job.id
    await db_session.commit()
    return job


def _tool_call(call_id: str, name: str, **kwargs: Any) -> dict[str, Any]:
    return {
        "id": call_id,
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(kwargs, ensure_ascii=False),
        },
    }


def _assert_llm_pairing_valid(messages: Sequence[LLMMessage]) -> None:
    expected_ids: list[str] = []
    for idx, msg in enumerate(messages):
        if msg.role == "tool":
            assert expected_ids, f"孤立 tool 消息出现在索引 {idx}"
            assert msg.tool_call_id in expected_ids
            expected_ids.remove(msg.tool_call_id)
        else:
            assert not expected_ids, f"在索引 {idx} 前存在未消费的 tool_calls: {expected_ids}"
            if msg.role == "assistant" and msg.tool_calls:
                expected_ids = [c.id for c in msg.tool_calls]
    assert not expected_ids


@pytest.fixture(autouse=True)
def _clean_reads() -> Any:
    clear_read_records()
    yield
    clear_read_records()


# ----------------------------------------------------------------- prepare_chat


@pytest.mark.asyncio(loop_scope="session")
async def test_prepare_chat_static_prefix_stability(db_session: Any, workspace: Any) -> None:
    await _setup_active_index(db_session, workspace)

    prepared_first = await chat_prepare.prepare_chat(
        db_session,
        workspace,
        ChatRequest(message="接口流式推送用什么方案？"),
    )
    system_msgs = [m for m in prepared_first.messages if m.get("role") == "system"]
    assert system_msgs
    assert "CodeHive Coding Agent" in system_msgs[0]["content"]
    assert "三步内能回答就不要继续调用工具" not in system_msgs[0]["content"]

    prepared_second = await chat_prepare.prepare_chat(
        db_session,
        workspace,
        ChatRequest(message="后端测试命令是什么？"),
    )
    second_systems = [m for m in prepared_second.messages if m.get("role") == "system"]
    assert second_systems == system_msgs


@pytest.mark.asyncio(loop_scope="session")
async def test_prepare_chat_auto_retrieve_default_off_explicit_on_and_mentions_work(
    db_session: Any, workspace: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    await _setup_active_index(db_session, workspace)
    root = Path(workspace.root_path)
    (root / "app").mkdir(parents=True, exist_ok=True)
    (root / "app" / "demo.py").write_text("def greet():\n    return 'hi'\n", encoding="utf-8")

    search_calls = 0

    async def fake_hybrid_search(*_args: Any, **_kwargs: Any) -> list[Any]:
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

    default_prepared = await chat_prepare.prepare_chat(
        db_session,
        workspace,
        ChatRequest(message="请分析 @app/demo.py 的返回值"),
    )
    assert search_calls == 0
    assert default_prepared.hits == []
    assert any(c.path == "app/demo.py" for c in default_prepared.citations)
    assert "return 'hi'" in default_prepared.messages[-1]["content"]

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
    (tmp_path / "app").mkdir(parents=True, exist_ok=True)
    (tmp_path / "app" / "router.py").write_text("def route():\n    return 'ok'\n", encoding="utf-8")

    class _FakeScalarResult:
        def scalars(self) -> list[Any]:
            return []

    class _FakeDB:
        async def execute(self, *_args: Any, **_kwargs: Any) -> _FakeScalarResult:
            return _FakeScalarResult()

        async def scalar(self, *_args: Any, **_kwargs: Any) -> int:
            return 0

        async def get(self, *_args: Any, **_kwargs: Any) -> None:
            return None

        def add(self, _obj: Any) -> None:
            return None

        async def flush(self) -> None:
            return None

        async def commit(self) -> None:
            return None

    async def fake_hybrid_search(*_args: Any, **_kwargs: Any) -> list[Any]:
        return [
            SimpleNamespace(
                path="app/router.py",
                start_line=1,
                end_line=2,
                score=0.9,
                symbol_name="route",
                content="def route():\n    return 'ok'",
                sources=["vector"],
            )
        ]

    monkeypatch.setattr(chat_prepare, "hybrid_search", fake_hybrid_search)

    workspace = SimpleNamespace(
        id=uuid.uuid4(),
        root_path=str(tmp_path),
        active_index_job_id=uuid.uuid4(),
    )
    conversation = SimpleNamespace(
        id=uuid.uuid4(),
        workspace_id=workspace.id,
        title="新会话",
        summary="",
        summary_count=0,
        context_stats={},
    )

    async def fake_conversation_for(*_args: Any, **_kwargs: Any) -> Any:
        return conversation

    monkeypatch.setattr(chat_prepare, "_conversation_for", fake_conversation_for)

    prepared = await chat_prepare.prepare_chat(
        _FakeDB(),  # type: ignore[arg-type]
        workspace,  # type: ignore[arg-type]
        ChatRequest(message="看看 @app/router.py", auto_retrieve=True),
    )
    assert len(prepared.hits) == 1
    assert any(c.path == "app/router.py" for c in prepared.citations)

    # 无活动索引时也应允许直接进入对话，跳过 RAG 检索并保留实时工具指引
    no_index_ws = SimpleNamespace(
        id=uuid.uuid4(),
        root_path=str(tmp_path),
        active_index_job_id=None,
    )
    no_idx_prepared = await chat_prepare.prepare_chat(
        _FakeDB(),  # type: ignore[arg-type]
        no_index_ws,  # type: ignore[arg-type]
        ChatRequest(message="直接用 grep 帮我找一下 route", auto_retrieve=True),
    )
    assert no_idx_prepared.index_job_id is None
    assert no_idx_prepared.hits == []
    assert "优先使用 `grep`" in no_idx_prepared.messages[0]["content"]


# -------------------------------------------------------------- compaction_ext


def test_mask_stale_tool_observations_protects_recent_and_unresolved_errors() -> None:
    messages: list[AgentMessage] = [
        AgentMessage.user("调试并修复测试"),
        AgentMessage.assistant(
            tool_calls=[ToolCallBlock(id="c1", name="bash", arguments={"command": "pytest -vv"})]
        ),
        AgentMessage.tool_result(
            tool_call_id="c1",
            tool_name="bash",
            content=json.dumps({"ok": True, "stdout": "CMD_OK_" + ("X" * 1500)}),
        ),
        AgentMessage.assistant(
            tool_calls=[ToolCallBlock(id="c2", name="grep", arguments={"pattern": "foo"})]
        ),
        AgentMessage.tool_result(
            tool_call_id="c2",
            tool_name="grep",
            content=json.dumps({"ok": True, "matches": ["M" * 1500]}),
        ),
        AgentMessage.assistant(
            tool_calls=[ToolCallBlock(id="c3", name="read_file", arguments={"path": "app/core.py"})]
        ),
        AgentMessage.tool_result(
            tool_call_id="c3",
            tool_name="read_file",
            content=json.dumps(
                {"ok": True, "path": "app/core.py", "content": "CORE_SOURCE_" + ("Y" * 1400)}
            ),
        ),
        AgentMessage.assistant(
            tool_calls=[ToolCallBlock(id="c4", name="run_tests", arguments={"command": ["pytest"]})]
        ),
        AgentMessage.tool_result(
            tool_call_id="c4",
            tool_name="run_tests",
            content=json.dumps({"ok": False, "error": "UNRESOLVED_TRACE_" + ("E" * 1200)}),
            is_error=True,
        ),
        # 最近两轮
        AgentMessage.assistant(
            tool_calls=[ToolCallBlock(id="c5", name="list_dir", arguments={"path": "."})]
        ),
        AgentMessage.tool_result(
            tool_call_id="c5",
            tool_name="list_dir",
            content=json.dumps({"ok": True, "entries": []}),
        ),
        AgentMessage.assistant(
            tool_calls=[ToolCallBlock(id="c6", name="list_dir", arguments={"path": "app"})]
        ),
        AgentMessage.tool_result(
            tool_call_id="c6",
            tool_name="list_dir",
            content=json.dumps({"ok": True, "entries": []}),
        ),
    ]

    masked = mask_stale_tool_observations(messages, keep_recent_rounds=2, min_chars=800)
    assert json.loads(masked[2].tool_results()[0].content)["_masked"] is True
    assert json.loads(masked[4].tool_results()[0].content)["_masked"] is True
    # 最近活跃读和最近未解决错误完整保留
    assert "CORE_SOURCE_" in masked[6].tool_results()[0].content
    assert "UNRESOLVED_TRACE_" in masked[8].tool_results()[0].content


@pytest.mark.asyncio
async def test_compact_messages_if_needed_triggers_and_preserves_pairing(tmp_path: Path) -> None:
    messages: list[AgentMessage] = [AgentMessage.user("帮我重构支付模块并补全测试")]
    for i in range(1, 9):
        cid = f"call_{i}"
        messages.append(
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id=cid, name="read_file", arguments={"path": f"pay/mod_{i}.py"})
                ]
            )
        )
        messages.append(
            AgentMessage.tool_result(
                tool_call_id=cid,
                tool_name="read_file",
                content=json.dumps(
                    {
                        "ok": True,
                        "path": f"pay/mod_{i}.py",
                        "content": f"module_{i} " + ("A" * 1600),
                    }
                ),
            )
        )

    low_ctx = ExtensionContext(
        workspace_root=tmp_path, system_prompt="STATIC", context_window_tokens=128_000
    )
    not_compacted = compact_messages_if_needed(messages, low_ctx)
    assert low_ctx.state.get("compacted") is not True
    assert len(not_compacted) == len(messages)

    high_ctx = ExtensionContext(
        workspace_root=tmp_path, system_prompt="STATIC", context_window_tokens=1000
    )
    compacted = compact_messages_if_needed(messages, high_ctx, keep_recent_rounds=3)
    assert high_ctx.state.get("compacted") is True
    assert compacted[0].role == "user"
    assert "【核心目标与约束】" in compacted[0].text_content()
    _assert_llm_pairing_valid(convert_to_llm(compacted))


@pytest.mark.asyncio
async def test_agent_runtime_invokes_compaction_extension(tmp_path: Path) -> None:
    (tmp_path / "sample.py").write_text("x = 1\n", encoding="utf-8")

    class _Provider(ModelProvider):
        def __init__(self) -> None:
            self.turn = 0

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
            self.turn += 1
            yield StreamStart(model="mock")
            if self.turn == 1:
                msg = AgentMessage.assistant(
                    tool_calls=[
                        ToolCallBlock(id="tc_1", name="read_file", arguments={"path": "sample.py"})
                    ]
                )
            else:
                yield TextDelta(delta="已完成检查。")
                msg = AgentMessage.assistant(text="已完成检查。")
            yield StreamEnd(
                message=msg, usage=Usage(input_tokens=10, output_tokens=5), model="mock"
            )

    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=_Provider(),
        registry=default_chat_registry(),
        extensions=[GuardExtension(), CompactionExtension()],
        conversation_id="conv-p1-loop",
    )
    events = [ev async for ev in runtime.prompt("看看 sample.py", approval_mode="full")]
    ends = [e for e in events if isinstance(e, ToolExecutionEndEvent)]
    assert len(ends) == 1 and ends[0].result.is_error is False


# ------------------------------------------------ edit_file & bash/run_tests


@pytest.mark.asyncio
async def test_edit_file_tolerance_and_diagnostics_via_chat_tools(tmp_path: Path) -> None:
    target = tmp_path / "service.py"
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
    reg: ToolRegistry = default_chat_registry()
    ctx = ExtensionContext(workspace_root=tmp_path, conversation_id="conv-p1-edit")

    read_res = await reg.get("read_file").execute({"path": "service.py"}, ctx)  # type: ignore[union-attr]
    assert json.loads(read_res.content)["ok"] is True

    ok_res = await reg.get("edit_file").execute(  # type: ignore[union-attr]
        {
            "path": "service.py",
            "old_string": "def run(self):\n    value = compute_total(10)\n    return value + 1",
            "new_string": "def run(self):\n    value = compute_total(20)\n    return value + 2",
        },
        ctx,
    )
    assert json.loads(ok_res.content)["ok"] is True
    updated_raw = target.read_bytes()
    assert (
        b"    def run(self):\r\n        value = compute_total(20)\r\n        return value + 2\r\n"
        in updated_raw
    )

    dup_res = await reg.get("edit_file").execute(  # type: ignore[union-attr]
        {"path": "service.py", "old_string": "    flag = True", "new_string": "    flag = False"},
        ctx,
    )
    dup_data = json.loads(dup_res.content)
    assert dup_data["ok"] is False
    assert "disambiguate" in dup_data["error"]
    assert "lines 7, 8" in dup_data["error"]

    miss_res = await reg.get("edit_file").execute(  # type: ignore[union-attr]
        {
            "path": "service.py",
            "old_string": "def run(self):\n    value = compute_total(999)\n    return value + 999",
            "new_string": "pass",
        },
        ctx,
    )
    miss_data = json.loads(miss_res.content)
    assert miss_data["ok"] is False
    assert "Closest match" in miss_data["error"]
    assert "compute_total(20)" in miss_data["error"]
    serialized = tool_message_content("edit_file", miss_data)
    assert "Closest match" in serialized
    assert "compute_total(20)" in serialized


@pytest.mark.asyncio
async def test_run_command_and_run_tests_return_risk_level_log_path_and_windows_quotes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    reg: ToolRegistry = default_chat_registry()
    ctx = ExtensionContext(workspace_root=tmp_path, conversation_id="conv-p1-cmd")

    ro_res = await reg.get("bash").execute({"command": [sys.executable, "--version"]}, ctx)  # type: ignore[union-attr]
    ro_data = json.loads(ro_res.content)
    assert ro_data["ok"] is True
    assert ro_data["risk_level"] == "read_only"
    assert ro_data["log_path"] is None

    big_res = await reg.get("bash").execute(  # type: ignore[union-attr]
        {"command": [sys.executable, "-c", "print('HEAD_' + ('A' * 6000) + '_TAIL')"]},
        ctx,
    )
    big_data = json.loads(big_res.content)
    assert big_data["ok"] is True
    assert big_data["risk_level"] == "standard"
    assert big_data.get("log_path")
    assert Path(big_data["log_path"]).is_file()

    monkeypatch.setattr("app.agent.sandbox.execution._is_windows", lambda: True)
    monkeypatch.setattr("app.agent.extensions.builtin.test_web_tools_ext._is_windows", lambda: True)
    captured_cmds: list[list[str]] = []

    class FakeExecService:
        async def execute(self, req: Any) -> Any:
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
                isolation_reason="",
                log_path=None,
                risk_level=SimpleNamespace(value="standard"),
            )

    monkeypatch.setattr(
        "app.agent.extensions.builtin.test_web_tools_ext.get_execution_service",
        lambda: FakeExecService(),
    )
    test_res = await reg.get("run_tests").execute(  # type: ignore[union-attr]
        {"command": '"C:\\Program Files\\Python\\python.exe" -m pytest "tests\\my test.py"'},
        ctx,
    )
    test_data = json.loads(test_res.content)
    assert test_data["ok"] is True
    assert test_data["risk_level"] == "standard"
    assert captured_cmds == [
        [
            "C:\\Program Files\\Python\\python.exe",
            "-m",
            "pytest",
            "tests\\my test.py",
        ]
    ]
