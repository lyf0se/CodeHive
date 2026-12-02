"""Phase 2 阶段 B 后端集成测试（新内核流式扩展版本，无 Postgres 依赖）。"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from app.agent.agent import AgentRuntime
from app.agent.bridge import chat_adapter
from app.agent.events import ToolExecutionEndEvent
from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.builtin import create_default_extensions
from app.agent.extensions.builtin.guard_ext import clear_read_records
from app.agent.extensions.builtin.memory_ext import clear_path_recall_cache
from app.agent.extensions.runner import ExtensionRunner
from app.agent.sandbox.execution import CommandRiskLevel
from app.agent.sandbox.sandbox import Enforcement
from app.agent.tools import diagnostics as diag_mod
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
from app.core.config import settings
from app.kb.hot_graph import get_hot_graph, get_index_scheduler
from app.services import affected_service
from app.services.chat.tools import BUILTIN_NAMES, BUILTIN_SCHEMAS, default_chat_registry
from app.services.chat.types import PreparedChat


class _FakeAsyncSession:
    async def scalars(self, *_args: Any, **_kwargs: Any) -> list[Any]:
        return []

    async def execute(self, *_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(scalars=lambda: [], all=lambda: [])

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


class _FakeProcess:
    def __init__(self, stdout: bytes = b"", stderr: bytes = b"", returncode: int = 0) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode

    async def communicate(self) -> tuple[bytes, bytes]:
        return self._stdout, self._stderr

    def kill(self) -> None:
        return None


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
def _isolate_caches_and_graph(tmp_path: Path) -> Any:
    clear_read_records()
    clear_path_recall_cache()
    diag_mod.clear_diagnostics_cache()
    hot = get_hot_graph()
    hot.clear_workspace(tmp_path)
    yield
    clear_read_records()
    clear_path_recall_cache()
    diag_mod.clear_diagnostics_cache()
    hot.clear_workspace(tmp_path)


# ---------------------------------------------------------------------------
# 1. find_affected_tests 工具集成测试
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_find_affected_tests_schema_heuristic_fallback_and_graph_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert "find_affected_tests" in BUILTIN_NAMES
    schema = next(s for s in BUILTIN_SCHEMAS if s["function"]["name"] == "find_affected_tests")
    assert schema["function"]["parameters"]["required"] == ["paths"]
    assert "depth" in schema["function"]["parameters"]["properties"]

    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "calc.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_calc.py").write_text(
        "def test_add(): assert True\n", encoding="utf-8"
    )
    (tmp_path / ".venv" / "tests").mkdir(parents=True)
    (tmp_path / ".venv" / "tests" / "test_calc.py").write_text("ignored", encoding="utf-8")
    (tmp_path / "src" / "utils").mkdir(parents=True)
    (tmp_path / "src" / "utils" / "format.ts").write_text(
        "export const fmt = () => '';\n", encoding="utf-8"
    )
    (tmp_path / "src" / "utils" / "format.test.ts").write_text(
        "test('fmt', () => {});\n", encoding="utf-8"
    )

    reg = default_chat_registry()
    ctx_no_idx = ExtensionContext(workspace_root=tmp_path, conversation_id="conv-aff-1")

    py_raw = await reg.get("find_affected_tests").execute({"paths": ["app/calc.py"]}, ctx_no_idx)  # type: ignore[union-attr]
    py_res = json.loads(py_raw.content)
    assert py_res["ok"] is True
    assert py_res["mode"] == "heuristic"
    assert [t["path"] for t in py_res["tests"]] == ["tests/test_calc.py"]
    assert py_res["recommended_target"] == "tests/test_calc.py"
    assert py_res["recommended_command"] == ["pytest", "tests/test_calc.py"]

    ts_raw = await reg.get("find_affected_tests").execute(  # type: ignore[union-attr]
        {"paths": ["src/utils/format.ts"]}, ctx_no_idx
    )
    ts_res = json.loads(ts_raw.content)
    assert ts_res["ok"] is True
    assert [t["path"] for t in ts_res["tests"]] == ["src/utils/format.test.ts"]
    assert ts_res["recommended_target"] == "src/utils/format.test.ts"

    esc_raw = await reg.get("find_affected_tests").execute(  # type: ignore[union-attr]
        {"paths": ["../outside.py"]}, ctx_no_idx
    )
    assert esc_raw.is_error is True

    fake_job_id = uuid.uuid4()

    async def fake_analyse(
        _db: Any, index_job_id: Any, _root: Path, paths: list[str], depth: int = 3
    ) -> dict[str, Any]:
        assert index_job_id == fake_job_id
        assert paths == ["app/calc.py"]
        assert depth == 4
        return {
            "index_job_id": index_job_id,
            "changed": ["app/calc.py"],
            "unmatched": [],
            "tests": [
                {"path": "tests/unit/test_calc_core.py", "distance": 1, "via": "app/calc.py"},
                {"path": "tests/unit/test_billing.py", "distance": 2, "via": "app/billing.py"},
            ],
            "truncated": False,
            "depth": depth,
        }

    monkeypatch.setattr(affected_service, "analyse", fake_analyse)
    ctx_graph = ExtensionContext(
        workspace_root=tmp_path,
        conversation_id="conv-aff-2",
        db=_FakeAsyncSession(),
        index_job_id=fake_job_id,
    )
    graph_raw = await reg.get("find_affected_tests").execute(  # type: ignore[union-attr]
        {"paths": ["app/calc.py"], "depth": 4}, ctx_graph
    )
    graph_res = json.loads(graph_raw.content)
    assert graph_res["ok"] is True
    assert graph_res["mode"] == "graph"
    assert len(graph_res["tests"]) == 2
    assert graph_res["recommended_target"] == "tests/unit"


# ---------------------------------------------------------------------------
# 2. 写工具落盘联动（Hot Graph + 冷层调度器 + 异步 CLI 诊断）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_write_tools_trigger_hot_graph_scheduler_and_async_cli_diagnostics(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws_id = uuid.uuid4()
    conv_id = uuid.uuid4()
    hot = get_hot_graph()
    scheduler = get_index_scheduler()
    scheduler.clear(ws_id)
    monkeypatch.setattr(settings, "workspace_exec_config", "allow")

    try:
        fake_ruff = tmp_path / ".venv" / "bin" / "ruff"
        fake_ruff.parent.mkdir(parents=True, exist_ok=True)
        fake_ruff.write_text("", encoding="utf-8")
        monkeypatch.setattr("app.agent.tools.diagnostics.shutil.which", lambda _name: None)

        ruff_payload = [
            {
                "code": "F821",
                "severity": "error",
                "message": "Undefined name `missing_helper`",
                "location": {"row": 2, "column": 12},
            }
        ]

        async def fake_exec(*_args: Any, **_kwargs: Any) -> _FakeProcess:
            return _FakeProcess(stdout=json.dumps(ruff_payload).encode("utf-8"), returncode=1)

        monkeypatch.setattr("app.agent.tools.diagnostics.asyncio.create_subprocess_exec", fake_exec)
        (tmp_path / "app").mkdir(exist_ok=True)

        class _WriteAndEditProvider(ModelProvider):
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
                            ToolCallBlock(
                                id="w1",
                                name="write_file",
                                arguments={
                                    "path": "app/mod.py",
                                    "content": "def compute_v1():\n    return 1\n",
                                },
                            )
                        ]
                    )
                elif self.turn == 2:
                    msg = AgentMessage.assistant(
                        tool_calls=[
                            ToolCallBlock(
                                id="e1",
                                name="edit_file",
                                arguments={
                                    "path": "app/mod.py",
                                    "old_string": "return 1",
                                    "new_string": "return missing_helper()",
                                },
                            )
                        ]
                    )
                else:
                    yield TextDelta(delta="完成")
                    msg = AgentMessage.assistant(text="完成")
                yield StreamEnd(
                    message=msg, usage=Usage(input_tokens=10, output_tokens=5), model="mock"
                )

        runtime = AgentRuntime(
            workspace_root=tmp_path,
            provider=_WriteAndEditProvider(),
            extensions=create_default_extensions(),
            conversation_id=str(conv_id),
            workspace_id=str(ws_id),
        )
        events = [ev async for ev in runtime.prompt("写入并编辑 app/mod.py", approval_mode="full")]
        ends = [e for e in events if isinstance(e, ToolExecutionEndEvent)]
        assert len(ends) == 2
        assert ends[1].result.details.get("diagnostics")
        assert ends[1].result.details["diagnostics"][0]["source"] == "ruff"
        assert hot.lookup_symbols(tmp_path, "compute_v1")
        assert "app/mod.py" in scheduler.pending_paths(str(ws_id))
    finally:
        scheduler.clear(ws_id)


@pytest.mark.asyncio
async def test_read_and_edit_recall_path_hints_with_dedup_and_prepare_stale_marking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agent.extensions.builtin import MemoryExtension
    from app.agent.tools.base import ToolRegistry
    from app.agent.tools.core_tools import register_core_tools
    from app.ai.types import ToolResultBlock
    from app.memory import memory_store

    monkeypatch.setattr(settings, "memory_v2_enabled", True)
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "auth.py").write_text("TOKEN = 1\n", encoding="utf-8")

    recall_calls = 0

    async def _fake_recall_for_path(
        _db: Any, _ws_id: Any, rel_path: str, **_kwargs: Any
    ) -> list[dict[str, Any]]:
        nonlocal recall_calls
        recall_calls += 1
        assert rel_path == "src/auth.py"
        return [
            {
                "id": "mem-auth-1",
                "kind": "constraint",
                "title": "校验 Token 过期",
                "hint": "必须校验 exp 字段",
            }
        ]

    monkeypatch.setattr(memory_store, "recall_for_path", _fake_recall_for_path)

    reg = register_core_tools(ToolRegistry())
    runner = ExtensionRunner(reg, [MemoryExtension()])
    ctx = ExtensionContext(
        workspace_root=tmp_path,
        workspace_id=str(uuid.uuid4()),
        conversation_id=str(uuid.uuid4()),
        db=_FakeAsyncSession(),
    )
    call = ToolCallBlock(id="r1", name="read_file", arguments={"path": "src/auth.py"})
    res = await reg.get("read_file").execute(call.arguments, ctx)  # type: ignore[union-attr]
    patched_1 = await runner.emit_tool_result(
        call,
        ToolResultBlock(tool_call_id="r1", tool_name="read_file", content=res.content),
        ctx,
    )
    assert "mem-auth-1" in patched_1.content
    assert recall_calls == 1

    # 同会话再次读取同一文件应去重不再重复附着记忆
    patched_2 = await runner.emit_tool_result(
        call,
        ToolResultBlock(tool_call_id="r2", tool_name="read_file", content=res.content),
        ctx,
    )
    assert patched_2.content == res.content


# ---------------------------------------------------------------------------
# 4. run_tests 失败 L2 报错降噪
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_run_tests_failure_attaches_structured_failure_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest_output = (
        f"============================= test session starts =============================\n"
        f"{tmp_path.as_posix()}/tests/test_calc.py:12: in test_add\n"
        f"    assert add(1, 2) == 4\n"
        f"{tmp_path.as_posix()}/.venv/lib/python3.12/site-packages/pluggy/hooks.py:55: in call\n"
        f"    pass\n"
        f"E   AssertionError: assert 3 == 4\n"
        f"FAILED tests/test_calc.py::test_add - AssertionError: assert 3 == 4\n"
    )

    class FakeExecService:
        def __init__(self, ok: bool, stdout: str) -> None:
            self._ok = ok
            self._stdout = stdout

        async def execute(self, _req: Any) -> Any:
            return SimpleNamespace(
                ok=self._ok,
                returncode=0 if self._ok else 1,
                stdout=self._stdout,
                stderr="",
                timed_out=False,
                enforcement=Enforcement.PARTIAL,
                duration_s=0.12,
                warning=None,
                isolation_reason="",
                log_path=None,
                risk_level=CommandRiskLevel.STANDARD,
            )

    reg = default_chat_registry()
    ctx = ExtensionContext(workspace_root=tmp_path, conversation_id="conv-rt-fail")

    monkeypatch.setattr(
        "app.agent.extensions.builtin.test_web_tools_ext.get_execution_service",
        lambda: FakeExecService(ok=False, stdout=pytest_output),
    )
    fail_raw = await reg.get("run_tests").execute(
        {"command": ["pytest", "tests/test_calc.py"]}, ctx
    )  # type: ignore[union-attr]
    fail_res = json.loads(fail_raw.content)
    assert fail_res["ok"] is False
    assert fail_res["returncode"] == 1
    assert fail_res["risk_level"] == "standard"
    summary = fail_res["failure_summary"]
    assert summary["failed_cases"] == ["tests/test_calc.py::test_add"]
    assert summary["workspace_frames"] == ["tests/test_calc.py:12"]
    assert "AssertionError" in summary["compact_summary"]
    assert summary["error_fingerprint"]

    monkeypatch.setattr(
        "app.agent.extensions.builtin.test_web_tools_ext.get_execution_service",
        lambda: FakeExecService(ok=True, stdout="1 passed in 0.05s"),
    )
    ok_raw = await reg.get("run_tests").execute({"command": ["pytest", "tests/test_calc.py"]}, ctx)  # type: ignore[union-attr]
    ok_res = json.loads(ok_raw.content)
    assert ok_res["ok"] is True
    assert "failure_summary" not in ok_res


# ---------------------------------------------------------------------------
# 5. AgentRuntime 端到端测试：Doom Loop 熔断 & 软门禁唤醒
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_loop_doom_loop_guard_on_repeated_test_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")

    outputs = iter(
        [
            "FAILED tests/test_calc.py::test_add\nE   AssertionError: 1 != 3\nin 0.11s",
            "FAILED tests/test_calc.py::test_add\nE   AssertionError: 1 != 3\nin 0.45s",
        ]
    )

    class FailingTestExec:
        async def execute(self, _req: Any) -> Any:
            return SimpleNamespace(
                ok=False,
                returncode=1,
                stdout=next(outputs),
                stderr="",
                timed_out=False,
                enforcement=Enforcement.PARTIAL,
                duration_s=0.1,
                warning=None,
                isolation_reason="",
                log_path=None,
                risk_level=CommandRiskLevel.STANDARD,
            )

    monkeypatch.setattr(
        "app.agent.extensions.builtin.test_web_tools_ext.get_execution_service",
        lambda: FailingTestExec(),
    )

    seen_messages: list[list[LLMMessage]] = []

    class DoomProvider(ModelProvider):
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
            seen_messages.append(list(messages))
            self.turn += 1
            yield StreamStart(model="mock")
            if self.turn == 1:
                msg = AgentMessage.assistant(
                    tool_calls=[
                        ToolCallBlock(id="tc_read", name="read_file", arguments={"path": "calc.py"})
                    ]
                )
            elif self.turn == 2:
                msg = AgentMessage.assistant(
                    tool_calls=[
                        ToolCallBlock(
                            id="tc_edit",
                            name="edit_file",
                            arguments={
                                "path": "calc.py",
                                "old_string": "return a - b",
                                "new_string": "return a * b",
                            },
                        )
                    ]
                )
            elif self.turn in {3, 4}:
                msg = AgentMessage.assistant(
                    tool_calls=[
                        ToolCallBlock(
                            id=f"tc_test_{self.turn}",
                            name="run_tests",
                            arguments={"command": ["pytest", "tests/test_calc.py"]},
                        )
                    ]
                )
            else:
                text = "检测到重复失败，已暂停修改并定位问题。"
                yield TextDelta(delta=text)
                msg = AgentMessage.assistant(text=text)
            yield StreamEnd(
                message=msg, usage=Usage(input_tokens=10, output_tokens=5), model="mock"
            )

    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=DoomProvider(),
        extensions=create_default_extensions(),
        conversation_id="conv-doom",
    )
    _ = [ev async for ev in runtime.prompt("修复 calc.py", approval_mode="full")]

    last_msgs = seen_messages[-1]
    assert any("Doom Loop 熔断警示" in m.content for m in last_msgs)
    _assert_llm_pairing_valid(last_msgs)


@pytest.mark.asyncio
async def test_tool_loop_soft_completion_gate_nudges_once_and_skips_pure_qa(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "demo.py").write_text("def greet():\n    return 'old'\n", encoding="utf-8")

    class PassingTestExec:
        async def execute(self, _req: Any) -> Any:
            return SimpleNamespace(
                ok=True,
                returncode=0,
                stdout="1 passed",
                stderr="",
                timed_out=False,
                enforcement=Enforcement.PARTIAL,
                duration_s=0.05,
                warning=None,
                isolation_reason="",
                log_path=None,
                risk_level=CommandRiskLevel.STANDARD,
            )

    monkeypatch.setattr(
        "app.agent.extensions.builtin.test_web_tools_ext.get_execution_service",
        lambda: PassingTestExec(),
    )

    class EditThenFinishProvider(ModelProvider):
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
                        ToolCallBlock(id="c1", name="read_file", arguments={"path": "demo.py"})
                    ]
                )
            elif self.turn == 2:
                msg = AgentMessage.assistant(
                    tool_calls=[
                        ToolCallBlock(
                            id="c2",
                            name="edit_file",
                            arguments={
                                "path": "demo.py",
                                "old_string": "return 'old'",
                                "new_string": "return 'new'",
                            },
                        )
                    ]
                )
            elif self.turn == 3:
                msg = AgentMessage.assistant(text="改好了！")
            elif self.turn == 4:
                assert any("交付前验证提醒" in m.content for m in messages)
                msg = AgentMessage.assistant(
                    tool_calls=[
                        ToolCallBlock(id="c3", name="run_tests", arguments={"command": ["pytest"]})
                    ]
                )
            else:
                text = "已修改并运行测试全部通过。"
                yield TextDelta(delta=text)
                msg = AgentMessage.assistant(text=text)
            yield StreamEnd(
                message=msg, usage=Usage(input_tokens=10, output_tokens=5), model="mock"
            )

    provider = EditThenFinishProvider()
    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=provider,
        extensions=create_default_extensions(),
        conversation_id="conv-soft-gate",
    )
    _ = [ev async for ev in runtime.prompt("修改 demo.py", approval_mode="full")]
    assert provider.turn == 5

    # 纯问答（无写盘）不触发软门禁
    class PureQAProvider(ModelProvider):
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
                        ToolCallBlock(id="q1", name="read_file", arguments={"path": "demo.py"})
                    ]
                )
            else:
                yield TextDelta(delta="demo.py 返回 'new'。")
                msg = AgentMessage.assistant(text="demo.py 返回 'new'。")
            yield StreamEnd(
                message=msg, usage=Usage(input_tokens=10, output_tokens=5), model="mock"
            )

    qa_provider = PureQAProvider()
    qa_runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=qa_provider,
        extensions=create_default_extensions(),
        conversation_id="conv-qa-only",
    )
    _ = [ev async for ev in qa_runtime.prompt("解释 demo.py", approval_mode="full")]
    assert qa_provider.turn == 2


@pytest.mark.asyncio
async def test_tool_loop_doom_loop_guard_on_repeated_tool_errors(tmp_path: Path) -> None:
    (tmp_path / "target.py").write_text("x = 1\n", encoding="utf-8")

    seen_messages: list[list[LLMMessage]] = []

    class RepeatedErrorProvider(ModelProvider):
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
            seen_messages.append(list(messages))
            self.turn += 1
            yield StreamStart(model="mock")
            if self.turn == 1:
                msg = AgentMessage.assistant(
                    tool_calls=[
                        ToolCallBlock(id="r0", name="read_file", arguments={"path": "target.py"})
                    ]
                )
            elif self.turn <= 4:
                msg = AgentMessage.assistant(
                    tool_calls=[
                        ToolCallBlock(
                            id=f"bad_edit_{self.turn}",
                            name="edit_file",
                            arguments={
                                "path": "target.py",
                                "old_string": "not_exist_line",
                                "new_string": "x = 2",
                            },
                        )
                    ]
                )
            else:
                msg = AgentMessage.assistant(text="已停下来重新阅读上下文。")
            yield StreamEnd(
                message=msg, usage=Usage(input_tokens=10, output_tokens=5), model="mock"
            )

    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=RepeatedErrorProvider(),
        extensions=create_default_extensions(),
        conversation_id="conv-tool-doom",
    )
    _ = [ev async for ev in runtime.prompt("修改 target.py", approval_mode="full")]

    last_msgs = seen_messages[-1]
    assert any("工具重复报错熔断" in m.content for m in last_msgs)
    _assert_llm_pairing_valid(last_msgs)


# ---------------------------------------------------------------------------
# 6. stream_chat_events 收尾安全冲刷冷层调度器
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_stream_answer_flushes_debounced_index_scheduler_on_finish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws_id = uuid.uuid4()
    conv_id = uuid.uuid4()

    class FakeSessionCtx:
        async def __aenter__(self) -> _FakeAsyncSession:
            return _FakeAsyncSession()

        async def __aexit__(self, *_args: Any) -> None:
            return None

    async def fake_normalize(
        _session: Any, _job: Any, content: str, _root: Path
    ) -> tuple[str, list[Any]]:
        return content, []

    async def fake_verify(_session: Any, _job: Any, _content: str, _root: Path) -> Any:
        return SimpleNamespace(unverified=[])

    async def fake_save_assistant(*_args: Any, **_kwargs: Any) -> Any:
        return SimpleNamespace(id=uuid.uuid4())

    monkeypatch.setattr(chat_adapter, "SessionLocal", lambda: FakeSessionCtx())
    monkeypatch.setattr(chat_adapter, "normalize_citations", fake_normalize)
    monkeypatch.setattr(chat_adapter, "verify_references", fake_verify)
    monkeypatch.setattr(chat_adapter, "_save_assistant_db", fake_save_assistant)
    monkeypatch.setattr(chat_adapter, "_collect_changed_files_safe", AsyncMock(return_value=[]))

    flush_mock = AsyncMock(return_value={"app/demo.py"})
    monkeypatch.setattr(get_index_scheduler(), "flush_now", flush_mock)

    prepared = PreparedChat(
        conversation_id=conv_id,
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[],
        injection_warnings=[],
        root=str(tmp_path),
        workspace_id=ws_id,
        direct_answer="直接答复内容",
        question="你好",
    )

    events = [item async for item in chat_adapter.stream_chat_events(prepared)]
    assert [name for name, _ in events][-2:] == ["persisted", "done"]
    flush_mock.assert_awaited_once_with(ws_id)

    broken_flush = AsyncMock(side_effect=RuntimeError("scheduler error"))
    monkeypatch.setattr(get_index_scheduler(), "flush_now", broken_flush)
    prepared_2 = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[],
        injection_warnings=[],
        root=str(tmp_path),
        workspace_id=ws_id,
        direct_answer="依然正常完成",
        question="你好",
    )
    events_2 = [item async for item in chat_adapter.stream_chat_events(prepared_2)]
    assert [name for name, _ in events_2][-1] == "done"
    broken_flush.assert_awaited_once_with(ws_id)
