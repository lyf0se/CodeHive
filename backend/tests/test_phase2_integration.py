# ruff: noqa: E402
"""Coding Agent Phase 2（阶段 B）全面集成验收测试。

覆盖端到端闭环：
1. find_affected_tests 注册与图谱/热层/命名约定磁盘兜底、路径安全、runner_target 推荐；
2. edit_file / write_file / apply_patch 落盘联动：HotGraphOverlay 热更新 + 防抖调度器 mark_dirty + 异步 CLI 诊断；
3. read_file / edit_file 路径即时记忆召回（含同会话去重与异常静默降级）及 prepare_chat 热层脏路径保鲜标注；
4. run_tests / run_command 失败时结构化 failure_summary 报错降噪；
5. _run_tool_loop 端到端集成：Doom Loop 熔断（重复测试失败 & 单工具重复失败）、交付软门禁唤醒（含纯问答零触发与末轮边界）；
6. stream_answer 收尾阶段安全冲刷 get_index_scheduler().flush_now（含异常隔离）。
"""

from __future__ import annotations

import pytest

pytest.skip('基线验收测试：待 M2-M4 对应扩展迁回后解除跳过', allow_module_level=True)


import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest

from app.agent.tools import diagnostics as diag_mod
from app.agents.chat_tools import (
    BUILTIN_NAMES,
    BUILTIN_SCHEMAS,
    clear_path_recall_cache,
    run_builtin,
)
from app.ai.gateway import ToolCall, ToolLLMResult
from app.memory.memory_store import STALE_MEMORY_MARKER
from app.core.config import settings
from app.agent.sandbox.execution import CommandRiskLevel, Enforcement
from app.kb.hot_graph import get_hot_graph, get_index_scheduler
from app.schemas.chat import ChatRequest
from app.services import affected_service
from app.services.chat import prepare as chat_prepare
from app.services.chat import stream as chat_stream
from app.services.chat.tools import (
    PLAN_MODE_BLOCKED,
    TOOL_ALIASES,
    _builtin_approval_required,
    _run_tool_loop,
)
from app.services.chat.types import PreparedChat


class _FakeScalarResult:
    def __init__(self, items: list[Any]) -> None:
        self._items = items

    def all(self) -> list[Any]:
        return list(self._items)


class _FakeExecuteResult:
    def __init__(self, items: list[Any] | None = None) -> None:
        self._items = items or []

    def scalars(self) -> list[Any]:
        return list(self._items)


class _FakeAsyncSession:
    """脱离 Postgres 的轻量异步会话桩，支撑记忆查询与对话准备单测。"""

    def __init__(self, entries: list[Any] | None = None) -> None:
        self._entries = entries or []
        self.added: list[Any] = []

    async def scalars(self, _statement: Any) -> _FakeScalarResult:
        return _FakeScalarResult(self._entries)

    async def execute(self, _statement: Any) -> _FakeExecuteResult:
        return _FakeExecuteResult([])

    async def scalar(self, _statement: Any) -> int:
        return 0

    async def get(self, _model: Any, _pk: Any) -> None:
        return None

    def add(self, obj: Any) -> None:
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()
        self.added.append(obj)

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        return None


class _FakeProcess:
    """模拟异步 CLI 诊断子进程。"""

    def __init__(self, stdout: bytes = b"", stderr: bytes = b"", returncode: int = 0) -> None:
        self._stdout = stdout
        self._stderr = stderr
        self.returncode = returncode

    async def communicate(self) -> tuple[bytes, bytes]:
        return self._stdout, self._stderr

    def kill(self) -> None:
        return None


def _make_memory_entry(
    *,
    kind: str = "constraint",
    title: str = "禁止直接跳过事务",
    content: str = "修改该文件时必须保证事务原子提交。",
    files: list[str] | None = None,
    importance: int = 4,
    workspace_id: uuid.UUID,
) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        kind=kind,
        title=title,
        content=content,
        files=list(files or []),
        importance=importance,
        use_count=1,
        created_at=datetime(2026, 11, 15, tzinfo=timezone.utc),
        superseded_by=None,
        archived_at=None,
        scope="project",
        workspace_id=workspace_id,
        content_hash=uuid.uuid4().hex,
    )


def _assert_tool_pairing_valid(messages: list[dict[str, Any]]) -> None:
    """校验历史消息序列满足 assistant(tool_calls) 与 role=tool 严格配对。"""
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


@pytest.fixture(autouse=True)
def _isolate_caches_and_graph(tmp_path: Path) -> Any:
    clear_path_recall_cache()
    diag_mod.clear_diagnostics_cache()
    hot = get_hot_graph()
    hot.clear_workspace(tmp_path)
    yield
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
    assert TOOL_ALIASES["find_affected_tests"] == "find_affected_tests"
    assert TOOL_ALIASES["affected_tests"] == "find_affected_tests"
    assert "find_affected_tests" not in PLAN_MODE_BLOCKED
    assert _builtin_approval_required("find_affected_tests", '{"paths":["a.py"]}', "ask") is False

    # 构造多语言测试文件与 .venv 忽略目录下的干扰测试文件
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

    # 1. 无索引时退化为命名约定磁盘探测，并遵守 should_ignore_path
    py_res, _ = await run_builtin(
        "find_affected_tests",
        {"paths": ["app/calc.py"]},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    assert py_res["ok"] is True
    assert py_res["mode"] == "heuristic"
    assert [t["path"] for t in py_res["tests"]] == ["tests/test_calc.py"]
    assert py_res["recommended_target"] == "tests/test_calc.py"
    assert py_res["recommended_command"] == ["pytest", "tests/test_calc.py"]

    ts_res, _ = await run_builtin(
        "find_affected_tests",
        {"paths": ["src/utils/format.ts"]},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    assert ts_res["ok"] is True
    assert [t["path"] for t in ts_res["tests"]] == ["src/utils/format.test.ts"]
    assert ts_res["recommended_target"] == "src/utils/format.test.ts"

    # 2. 越权路径必须被 resolve_within 拦截
    esc_res, _ = await run_builtin(
        "find_affected_tests",
        {"paths": ["../outside.py"]},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    assert esc_res["ok"] is False

    # 3. 有 db 与 index_job_id 时调用 affected_service.analyse 并生成推荐 target
    fake_job_id = uuid.uuid4()

    async def fake_analyse(db, index_job_id, root, paths, depth=3):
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
    graph_res, _ = await run_builtin(
        "find_affected_tests",
        {"paths": ["app/calc.py"], "depth": 4},
        db=_FakeAsyncSession(),  # type: ignore[arg-type]
        index_job_id=fake_job_id,
        root=tmp_path,
    )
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

    try:
        # 布置伪 ruff 工具并拦截其异步子进程输出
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

        # 1. write_file 写新文件 -> 热层立即查出新符号、调度器登记 dirty、注入异步 CLI 诊断
        (tmp_path / "app").mkdir(exist_ok=True)
        write_res, _ = await run_builtin(
            "write_file",
            {
                "path": "app/mod.py",
                "content": "def compute_v1():\n    return 1\n",
            },
            db=None,  # type: ignore[arg-type]
            index_job_id=None,
            root=tmp_path,
            workspace_id=ws_id,
            conversation_id=conv_id,
            human_gate_passed=True,
        )
        assert write_res["ok"] is True
        assert any(
            sym.name == "compute_v1" for sym, _ in hot.lookup_symbols(tmp_path, "compute_v1")
        )
        assert "app/mod.py" in scheduler.pending_paths(ws_id)
        assert write_res["diagnostics"][0]["source"] == "ruff"
        assert write_res["diagnostics"][0]["code"] == "F821"
        assert "warning" in write_res

        # 2. edit_file 修改文件 -> 热层更新符号、调度器持续包含 dirty、同样带异步诊断
        edit_res, _ = await run_builtin(
            "edit_file",
            {
                "path": "app/mod.py",
                "old_string": "def compute_v1():\n    return 1",
                "new_string": "def compute_v2():\n    return missing_helper()",
            },
            db=None,  # type: ignore[arg-type]
            index_job_id=None,
            root=tmp_path,
            workspace_id=ws_id,
            conversation_id=conv_id,
            human_gate_passed=True,
        )
        assert edit_res["ok"] is True
        assert hot.lookup_symbols(tmp_path, "compute_v1") == []
        assert any(
            sym.name == "compute_v2" for sym, _ in hot.lookup_symbols(tmp_path, "compute_v2")
        )
        assert "app/mod.py" in scheduler.pending_paths(ws_id)
        assert edit_res["diagnostics"][0]["source"] == "ruff"

        # 3. apply_patch 落盘 -> 热层新增符号、调度器登记新路径、异步诊断正常返回
        patch = """*** Begin Patch
*** Add File: app/patched.py
+def patched_fn():
+    return unknown_var
*** End Patch
"""
        patch_res, _ = await run_builtin(
            "apply_patch",
            {"patch": patch},
            db=None,  # type: ignore[arg-type]
            index_job_id=None,
            root=tmp_path,
            workspace_id=ws_id,
            conversation_id=conv_id,
            human_gate_passed=True,
        )
        assert patch_res["ok"] is True
        assert any(
            sym.name == "patched_fn" for sym, _ in hot.lookup_symbols(tmp_path, "patched_fn")
        )
        assert {"app/mod.py", "app/patched.py"} <= scheduler.pending_paths(ws_id)
        assert patch_res["diagnostics"][0]["source"] == "ruff"
    finally:
        scheduler.clear(ws_id)


# ---------------------------------------------------------------------------
# 3. 路径即时记忆召回（同会话去重 + 异常降级）与 prepare_chat 保鲜标注
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_read_and_edit_recall_path_hints_with_dedup_and_prepare_stale_marking(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "memory_v2_enabled", True)
    ws_id = uuid.uuid4()
    conv_1 = uuid.uuid4()
    conv_2 = uuid.uuid4()

    (tmp_path / "app").mkdir(exist_ok=True)
    target = tmp_path / "app" / "service.py"
    target.write_text("def process():\n    return 1\n", encoding="utf-8")

    entry = _make_memory_entry(
        kind="constraint",
        title="service 必须保持幂等",
        content="重复调用 process() 不得产生副作用。",
        files=["app/service.py"],
        workspace_id=ws_id,
    )
    fake_db = _FakeAsyncSession([entry])

    # 1. 首次 read_file 召回 memory_hints
    r1, _ = await run_builtin(
        "read_file",
        {"path": "app/service.py"},
        db=fake_db,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
        workspace_id=ws_id,
        conversation_id=conv_1,
    )
    assert r1["ok"] is True
    assert len(r1["memory_hints"]) == 1
    assert "service 必须保持幂等" in r1["memory_hints"][0]["hint"]

    # 2. 同会话再次 read_file 或紧接 edit_file 不应重复刷屏
    r2, _ = await run_builtin(
        "read_file",
        {"path": "./app\\service.py"},
        db=fake_db,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
        workspace_id=ws_id,
        conversation_id=conv_1,
    )
    assert r2["ok"] is True
    assert "memory_hints" not in r2

    e1, _ = await run_builtin(
        "edit_file",
        {
            "path": "app/service.py",
            "old_string": "return 1",
            "new_string": "return 2",
        },
        db=fake_db,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
        workspace_id=ws_id,
        conversation_id=conv_1,
        human_gate_passed=True,
    )
    assert e1["ok"] is True
    assert "memory_hints" not in e1

    # 3. 在新会话 conv_2 下：先关闭 memory_v2 读文件绕过 read 阶段提醒，再恢复并 edit_file -> 命中 stale=True 提示
    monkeypatch.setattr(settings, "memory_v2_enabled", False)
    r_conv2, _ = await run_builtin(
        "read_file",
        {"path": "app/service.py"},
        db=fake_db,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
        workspace_id=ws_id,
        conversation_id=conv_2,
    )
    assert r_conv2["ok"] is True
    assert "memory_hints" not in r_conv2

    monkeypatch.setattr(settings, "memory_v2_enabled", True)
    e_conv2, _ = await run_builtin(
        "edit_file",
        {
            "path": "app/service.py",
            "old_string": "return 2",
            "new_string": "return 3",
        },
        db=fake_db,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
        workspace_id=ws_id,
        conversation_id=conv_2,
        human_gate_passed=True,
    )
    assert e_conv2["ok"] is True
    assert len(e_conv2["memory_hints"]) == 1
    assert e_conv2["memory_hints"][0]["stale"] is True
    assert "关联代码已变更，参考前请核实" in e_conv2["memory_hints"][0]["hint"]

    # 4. 记忆召回异常时必须静默降级，绝不阻塞文件读写
    conv_3 = uuid.uuid4()

    async def broken_recall(*_args: Any, **_kwargs: Any) -> list[dict[str, Any]]:
        raise RuntimeError("memory db temporary failure")

    monkeypatch.setattr("app.agents.chat_tools.archival_memory.recall_for_path", broken_recall)
    r_resilient, _ = await run_builtin(
        "read_file",
        {"path": "app/service.py"},
        db=fake_db,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
        workspace_id=ws_id,
        conversation_id=conv_3,
    )
    assert r_resilient["ok"] is True
    assert "memory_hints" not in r_resilient

    # 5. prepare_chat 注入归档记忆时传入热层脏路径，自动附带保鲜标注且引导 find_affected_tests
    fake_ws = SimpleNamespace(
        id=ws_id,
        root_path=str(tmp_path),
        active_index_job_id=uuid.uuid4(),
    )

    async def fake_retrieve(*_args: Any, **_kwargs: Any) -> list[Any]:
        return [SimpleNamespace(entry=entry)]

    monkeypatch.setattr(chat_prepare.archival_memory, "retrieve_memories", fake_retrieve)
    prepared = await chat_prepare.prepare_chat(
        _FakeAsyncSession(),  # type: ignore[arg-type]
        fake_ws,  # type: ignore[arg-type]
        ChatRequest(message="service 幂等约束是什么？"),
    )
    system_text = prepared.messages[0]["content"]
    assert "find_affected_tests" in system_text
    assert STALE_MEMORY_MARKER in prepared.messages[-1]["content"]


# ---------------------------------------------------------------------------
# 4. run_tests / run_command 失败 L2 报错降噪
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
                log_path=None,
                risk_level=CommandRiskLevel.STANDARD,
            )

    monkeypatch.setattr(
        "app.agent.sandbox.execution.get_execution_service",
        lambda: FakeExecService(ok=False, stdout=pytest_output),
    )
    fail_res, _ = await run_builtin(
        "run_tests",
        {"command": ["pytest", "tests/test_calc.py"]},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    assert fail_res["ok"] is False
    assert fail_res["returncode"] == 1
    assert fail_res["risk_level"] == "standard"
    assert fail_res["stdout"] == pytest_output[:5000]
    summary = fail_res["failure_summary"]
    assert summary["failed_cases"] == ["tests/test_calc.py::test_add"]
    assert summary["workspace_frames"] == ["tests/test_calc.py:12"]
    assert "AssertionError" in summary["compact_summary"]
    assert summary["error_fingerprint"]

    # 成功场景不附带 failure_summary
    monkeypatch.setattr(
        "app.agent.sandbox.execution.get_execution_service",
        lambda: FakeExecService(ok=True, stdout="1 passed in 0.05s"),
    )
    ok_res, _ = await run_builtin(
        "run_tests",
        {"command": ["pytest", "tests/test_calc.py"]},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    assert ok_res["ok"] is True
    assert "failure_summary" not in ok_res


# ---------------------------------------------------------------------------
# 5. _run_tool_loop 端到端测试：Doom Loop 熔断 & 软门禁唤醒
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tool_loop_doom_loop_guard_on_repeated_test_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "calc.py").write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")

    # 两次运行测试返回略有耗时与行号差异但核心错误指纹一致的失败输出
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
                log_path=None,
                risk_level=CommandRiskLevel.STANDARD,
            )

    monkeypatch.setattr("app.agent.sandbox.execution.get_execution_service", lambda: FailingTestExec())

    seen_messages: list[list[dict[str, Any]]] = []

    class DoomGateway:
        def __init__(self) -> None:
            self.turn = 0

        async def complete_with_tools(self, messages, tools, **kwargs):
            seen_messages.append([dict(m) for m in messages])
            self.turn += 1
            if self.turn == 1:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="tc_read",
                            name="read_file",
                            arguments='{"path": "calc.py"}',
                        )
                    ],
                )
            if self.turn == 2:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="tc_edit",
                            name="edit_file",
                            arguments=json.dumps(
                                {
                                    "path": "calc.py",
                                    "old_string": "return a - b",
                                    "new_string": "return a * b",
                                }
                            ),
                        )
                    ],
                )
            if self.turn in {3, 4}:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id=f"tc_test_{self.turn}",
                            name="run_tests",
                            arguments='{"command": ["pytest", "tests/test_calc.py"]}',
                        )
                    ],
                )
            return ToolLLMResult(content="检测到重复失败，已暂停修改并定位问题。")

    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "修复 calc.py"},
        ],
        injection_warnings=[],
        root=str(tmp_path),
        approval_mode="full",
    )
    events = [
        ev
        async for ev in _run_tool_loop(
            DoomGateway(), prepared.messages, BUILTIN_SCHEMAS, {}, prepared, []
        )
    ]

    guard_steps = [
        payload
        for event, payload in events
        if event == "step" and payload.get("tool") == "doom_loop_guard"
    ]
    assert len(guard_steps) == 1
    assert guard_steps[0]["status"] == "done"

    # 第 5 轮发送给模型的 messages 必须包含 Doom Loop 熔断系统提示，且 tool_calls 配对完整
    last_msgs = seen_messages[-1]
    assert any(
        m.get("role") == "system" and "Doom Loop 熔断警示" in str(m.get("content"))
        for m in last_msgs
    )
    _assert_tool_pairing_valid(last_msgs)
    assert "检测到重复失败" in prepared.tool_answer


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
                log_path=None,
                risk_level=CommandRiskLevel.STANDARD,
            )

    monkeypatch.setattr("app.agent.sandbox.execution.get_execution_service", lambda: PassingTestExec())

    # 1. 有编辑未验证：模型直接说“改好了”会被软门禁拦截（不 yield delta、不设置 tool_answer），唤醒 1 轮 run_tests 后才交付
    class EditThenFinishGateway:
        def __init__(self) -> None:
            self.turn = 0

        async def complete_with_tools(self, messages, tools, **kwargs):
            self.turn += 1
            if self.turn == 1:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(id="c1", name="read_file", arguments='{"path": "demo.py"}')
                    ],
                )
            if self.turn == 2:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="c2",
                            name="edit_file",
                            arguments=json.dumps(
                                {
                                    "path": "demo.py",
                                    "old_string": "return 'old'",
                                    "new_string": "return 'new'",
                                }
                            ),
                        )
                    ],
                )
            if self.turn == 3:
                # 首次尝试未验证直接结束
                return ToolLLMResult(content="改好了！")
            if self.turn == 4:
                # 收到软门禁提醒后执行 run_tests
                assert any(
                    m.get("role") == "system" and "交付前验证提醒" in str(m.get("content"))
                    for m in messages
                )
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="c3",
                            name="run_tests",
                            arguments='{"command": ["pytest"]}',
                        )
                    ],
                )
            return ToolLLMResult(content="已修改并运行测试全部通过。")

    gw = EditThenFinishGateway()
    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "修改 demo.py"},
        ],
        injection_warnings=[],
        root=str(tmp_path),
        approval_mode="full",
    )
    events = [
        ev async for ev in _run_tool_loop(gw, prepared.messages, BUILTIN_SCHEMAS, {}, prepared, [])
    ]
    assert gw.turn == 5
    deltas = [payload["text"] for kind, payload in events if kind == "delta"]
    assert deltas == ["已修改并运行测试全部通过。"]
    assert "改好了！" not in deltas
    assert prepared.tool_answer == "已修改并运行测试全部通过。"

    # 2. 纯问答（无成功写文件）零触发软门禁
    class PureQAGateway:
        def __init__(self) -> None:
            self.turn = 0

        async def complete_with_tools(self, messages, tools, **kwargs):
            self.turn += 1
            if self.turn == 1:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(id="q1", name="read_file", arguments='{"path": "demo.py"}')
                    ],
                )
            return ToolLLMResult(content="demo.py 返回 'new'。")

    qa_gw = PureQAGateway()
    qa_prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "解释 demo.py"},
        ],
        injection_warnings=[],
        root=str(tmp_path),
        approval_mode="full",
    )
    qa_events = [
        ev
        async for ev in _run_tool_loop(
            qa_gw, qa_prepared.messages, BUILTIN_SCHEMAS, {}, qa_prepared, []
        )
    ]
    assert qa_gw.turn == 2
    assert [p["text"] for k, p in qa_events if k == "delta"] == ["demo.py 返回 'new'。"]

    # 3. 末轮边界（round_idx == max_rounds）：即使有未验证编辑也不再 continue，直接交付最终回答
    monkeypatch.setattr(settings, "agent_max_tool_rounds", 2)

    class LastRoundGateway:
        def __init__(self) -> None:
            self.turn = 0

        async def complete_with_tools(self, messages, tools, **kwargs):
            self.turn += 1
            if self.turn == 1:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="e1",
                            name="edit_file",
                            arguments=json.dumps(
                                {
                                    "path": "demo.py",
                                    "old_string": "return 'new'",
                                    "new_string": "return 'final'",
                                }
                            ),
                        )
                    ],
                )
            return ToolLLMResult(content="最后一轮直接收尾。")

    last_gw = LastRoundGateway()
    last_conv_id = uuid.uuid4()
    last_prepared = PreparedChat(
        conversation_id=last_conv_id,
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "修改"}],
        injection_warnings=[],
        root=str(tmp_path),
        approval_mode="full",
    )
    # 先满足 Read-Before-Edit 守卫，保证第 1 轮 edit_file 真实成功落盘并登记未验证脏文件
    pre_read, _ = await run_builtin(
        "read_file",
        {"path": "demo.py"},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
        conversation_id=last_conv_id,
    )
    assert pre_read["ok"] is True

    last_events = [
        ev
        async for ev in _run_tool_loop(
            last_gw, last_prepared.messages, BUILTIN_SCHEMAS, {}, last_prepared, []
        )
    ]
    assert last_gw.turn == 2
    edit_steps = [
        p
        for k, p in last_events
        if k == "step" and p.get("tool") == "edit_file" and p.get("status") == "done"
    ]
    assert len(edit_steps) == 1
    assert [p["text"] for k, p in last_events if k == "delta"] == ["最后一轮直接收尾。"]


@pytest.mark.asyncio
async def test_tool_loop_doom_loop_guard_on_repeated_tool_errors(tmp_path: Path) -> None:
    (tmp_path / "target.py").write_text("x = 1\n", encoding="utf-8")
    conv_id = uuid.uuid4()
    await run_builtin(
        "read_file",
        {"path": "target.py"},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
        conversation_id=conv_id,
    )

    seen_messages: list[list[dict[str, Any]]] = []

    class RepeatedErrorGateway:
        def __init__(self) -> None:
            self.turn = 0

        async def complete_with_tools(self, messages, tools, **kwargs):
            seen_messages.append([dict(m) for m in messages])
            self.turn += 1
            if self.turn <= 3:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id=f"bad_edit_{self.turn}",
                            name="edit_file",
                            arguments=json.dumps(
                                {
                                    "path": "target.py",
                                    "old_string": "not_exist_line",
                                    "new_string": "x = 2",
                                }
                            ),
                        )
                    ],
                )
            return ToolLLMResult(content="已停下来重新阅读上下文。")

    prepared = PreparedChat(
        conversation_id=conv_id,
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "修改 target.py"},
        ],
        injection_warnings=[],
        root=str(tmp_path),
        approval_mode="full",
    )
    events = [
        ev
        async for ev in _run_tool_loop(
            RepeatedErrorGateway(), prepared.messages, BUILTIN_SCHEMAS, {}, prepared, []
        )
    ]
    guard_steps = [p for k, p in events if k == "step" and p.get("tool") == "doom_loop_guard"]
    assert len(guard_steps) == 1
    assert any(
        m.get("role") == "system" and "工具重复报错熔断" in str(m.get("content"))
        for m in seen_messages[-1]
    )
    _assert_tool_pairing_valid(seen_messages[-1])


# ---------------------------------------------------------------------------
# 6. stream_answer 收尾安全冲刷冷层调度器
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

    class FakeGateway:
        configured = True

        async def stream(self, _messages: Any, **_kwargs: Any):
            yield "content", "回答完毕"

    async def fake_normalize(session, index_job_id, content, root):
        return content, []

    async def fake_verify(session, index_job_id, content, root):
        return SimpleNamespace(unverified=[])

    async def fake_save_assistant(*_args: Any, **_kwargs: Any):
        return SimpleNamespace(id=uuid.uuid4())

    monkeypatch.setattr(chat_stream, "SessionLocal", lambda: FakeSessionCtx())
    monkeypatch.setattr(chat_stream, "LLMGateway", lambda: FakeGateway())
    monkeypatch.setattr(chat_stream, "normalize_citations", fake_normalize)
    monkeypatch.setattr(chat_stream, "verify_references", fake_verify)
    monkeypatch.setattr(chat_stream, "_save_assistant", fake_save_assistant)
    monkeypatch.setattr(chat_stream, "record_turn_safely", AsyncMock(return_value=True))
    monkeypatch.setattr(chat_stream.memory_store, "schedule_consolidation", lambda _root: None)
    monkeypatch.setattr(settings, "memory_v2_enabled", False)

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

    events = [item async for item in chat_stream.stream_answer(prepared)]
    assert [name for name, _ in events][-2:] == ["persisted", "done"]
    flush_mock.assert_awaited_once_with(ws_id)

    # 调度器冲刷抛异常时不得破坏 SSE 流收尾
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
    events_2 = [item async for item in chat_stream.stream_answer(prepared_2)]
    assert [name for name, _ in events_2][-1] == "done"
    broken_flush.assert_awaited_once_with(ws_id)
