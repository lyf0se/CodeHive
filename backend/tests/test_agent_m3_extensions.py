"""M3 知识库检索、工作区浏览/补丁、受影响测试与网页抓取扩展单元测试。"""

from __future__ import annotations

import json
import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.builtin import (
    GuardExtension,
    KBToolsExtension,
    TestWebToolsExtension,
)
from app.agent.extensions.builtin.guard_ext import clear_read_records
from app.agent.extensions.runner import ExtensionRunner
from app.agent.tools.base import ToolRegistry
from app.agent.tools.core_tools import register_core_tools
from app.ai.types import ToolCallBlock, ToolResultBlock
from app.kb.hot_graph import get_hot_graph, get_index_scheduler


@pytest.fixture(autouse=True)
def _reset_m3_state(tmp_path: Path) -> Any:
    clear_read_records()
    get_hot_graph().clear_workspace(tmp_path)
    yield
    clear_read_records()
    get_hot_graph().clear_workspace(tmp_path)


def _make_runner() -> tuple[ToolRegistry, ExtensionRunner]:
    reg = register_core_tools(ToolRegistry())
    runner = ExtensionRunner(
        reg, [GuardExtension(), KBToolsExtension(), TestWebToolsExtension()]
    )
    return reg, runner


@pytest.mark.asyncio
async def test_kb_list_dir_glob_and_grep(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("def hello():\n    return 'world'\n", encoding="utf-8")
    (tmp_path / ".env").write_text("API_KEY=secret-token\n", encoding="utf-8")
    (tmp_path / ".venv" / "pkg.py").parent.mkdir(parents=True)
    (tmp_path / ".venv" / "pkg.py").write_text("def hello(): pass\n", encoding="utf-8")

    reg, _ = _make_runner()
    ctx = ExtensionContext(workspace_root=tmp_path, conversation_id="conv-m3-browse")

    # list_dir 递归与文件错误提示
    ls_res = await reg.get("list_dir").execute({"path": ".", "depth": 2}, ctx)  # type: ignore[union-attr]
    ls_data = json.loads(ls_res.content)
    assert ls_data["ok"] is True
    names = [e["name"] for e in ls_data["entries"]]
    assert "src/main.py" in names
    assert ".env" not in names

    file_err = await reg.get("list_dir").execute({"path": "src/main.py"}, ctx)  # type: ignore[union-attr]
    assert file_err.is_error is True
    assert "Use read_file" in file_err.content

    # glob
    glob_res = await reg.get("glob").execute({"pattern": "**/*.py"}, ctx)  # type: ignore[union-attr]
    glob_data = json.loads(glob_res.content)
    assert glob_data["files"] == ["src/main.py"]

    # grep 跳过 .env 与 .venv，并拦截非法正则
    grep_res = await reg.get("grep").execute({"pattern": r"def hello"}, ctx)  # type: ignore[union-attr]
    grep_data = json.loads(grep_res.content)
    assert [m["path"] for m in grep_data["matches"]] == ["src/main.py"]

    env_grep = await reg.get("grep").execute({"pattern": "secret", "path": ".env"}, ctx)  # type: ignore[union-attr]
    assert json.loads(env_grep.content)["matches"] == []

    bad_grep = await reg.get("grep").execute({"pattern": "("}, ctx)  # type: ignore[union-attr]
    assert bad_grep.is_error is True


@pytest.mark.asyncio
async def test_apply_patch_explore_and_hot_graph_sync(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "app").mkdir()
    mod = tmp_path / "app" / "calc.py"
    mod.write_text("def add(a, b):\n    return a + b\n", encoding="utf-8", newline="\n")

    reg, runner = _make_runner()
    ws_id = uuid.uuid4()
    ctx = ExtensionContext(
        workspace_root=tmp_path,
        workspace_id=str(ws_id),
        conversation_id="conv-m3-patch",
        approval_mode="auto",
        index_job_id=uuid.uuid4(),
    )

    # 1. human_gate_passed=False 时零副作用
    patch_text = "--- a/app/calc.py\n+++ b/app/calc.py\n@@ -1,2 +1,2 @@\n def add(a, b):\n-    return a + b\n+    return a + b + 1\n"
    ctx.state["human_gate_passed"] = False
    denied = await reg.get("apply_patch").execute({"patch": patch_text}, ctx)  # type: ignore[union-attr]
    assert denied.is_error is True
    assert json.loads(denied.content)["pending_approval"] is True
    assert "return a + b\n" in mod.read_text(encoding="utf-8")

    # 2. 通过后落盘并通过 tool_result 同步 HotGraph 与 Dirty 调度器
    ctx.state["human_gate_passed"] = True
    call = ToolCallBlock(id="p1", name="apply_patch", arguments={"patch": patch_text})
    applied = await reg.get("apply_patch").execute(call.arguments, ctx)  # type: ignore[union-attr]
    assert applied.is_error is False
    await runner.emit_tool_result(
        call,
        ToolResultBlock(
            tool_call_id="p1",
            tool_name="apply_patch",
            content=applied.content,
            is_error=False,
            details=applied.details,
        ),
        ctx,
    )
    assert "return a + b + 1" in mod.read_text(encoding="utf-8")
    assert get_hot_graph().lookup_symbols(tmp_path, "add")
    assert "app/calc.py" in get_index_scheduler().pending_paths(str(ws_id))
    get_index_scheduler().clear(str(ws_id))

    # 3. explore_code 自动记录读前锁，随后可直接 edit_file
    async def _fake_explore(_db: Any, _job: Any, _root: Path, **_kwargs: Any) -> Any:
        return SimpleNamespace(
            found=True,
            context="app/calc.py:1-2 def add(a, b)",
            citations=[{"path": "app/calc.py", "start_line": 1, "end_line": 2}],
        )

    class _DummyDB:
        async def __aenter__(self) -> Any:
            return self

        async def __aexit__(self, *args: Any) -> None:
            return None

    monkeypatch.setattr("app.agent.extensions.builtin.kb_tools_ext.kb_explore", _fake_explore)
    ctx_db = ExtensionContext(
        workspace_root=tmp_path,
        conversation_id="conv-m3-explore",
        approval_mode="auto",
        index_job_id=uuid.uuid4(),
        db=_DummyDB(),
    )
    exp_res = await reg.get("explore_code").execute({"symbols": ["add"]}, ctx_db)  # type: ignore[union-attr]
    assert json.loads(exp_res.content)["found"] is True

    edit_call = ToolCallBlock(
        id="e1",
        name="edit_file",
        arguments={
            "path": "app/calc.py",
            "old_string": "return a + b + 1",
            "new_string": "return a + b + 2",
        },
    )
    decision = await runner.emit_tool_call(edit_call, ctx_db)
    assert decision.block is False


@pytest.mark.asyncio
async def test_test_web_tools_find_run_and_web_fetch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "math_ops.py").write_text("def mul(a, b): return a * b\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_math_ops.py").write_text(
        "def test_ok(): assert 2 * 3 == 6\n", encoding="utf-8"
    )

    reg, _ = _make_runner()
    ctx = ExtensionContext(workspace_root=tmp_path, conversation_id="conv-m3-test")

    # find_affected_tests 启发式命中与越权拦截
    aff = await reg.get("find_affected_tests").execute({"paths": ["app/math_ops.py"]}, ctx)  # type: ignore[union-attr]
    aff_data = json.loads(aff.content)
    assert aff_data["mode"] == "heuristic"
    assert aff_data["recommended_target"] == "tests/test_math_ops.py"

    esc = await reg.get("find_affected_tests").execute({"paths": ["../evil.py"]}, ctx)  # type: ignore[union-attr]
    assert esc.is_error is True

    # run_tests 成功与失败摘要
    ok_res = await reg.get("run_tests").execute(  # type: ignore[union-attr]
        {"command": ["python", "-c", "print('ok_run')"]}, ctx
    )
    ok_data = json.loads(ok_res.content)
    assert ok_data["ok"] is True and "ok_run" in ok_data["stdout"]

    fail_res = await reg.get("run_tests").execute(  # type: ignore[union-attr]
        {"command": ["python", "-c", "import sys; print('FAILED tests/a.py::test_x - AssertionError'); sys.exit(1)"]},
        ctx,
    )
    assert fail_res.is_error is True
    assert "failure_summary" in json.loads(fail_res.content)

    # web_fetch SSRF 阻断内网地址 & 正常公网转发
    ssrf_res = await reg.get("web_fetch").execute({"url": "http://127.0.0.1:8080/secret"}, ctx)  # type: ignore[union-attr]
    assert ssrf_res.is_error is True

    async def _fake_fetch(url: str, *, max_chars: int = 12000) -> dict[str, Any]:
        return {"ok": True, "url": url, "content": f"body({max_chars})"}

    monkeypatch.setattr("app.agent.extensions.builtin.test_web_tools_ext.execute_web_fetch", _fake_fetch)
    web_res = await reg.get("web_fetch").execute({"url": "https://example.com/docs"}, ctx)  # type: ignore[union-attr]
    assert json.loads(web_res.content)["ok"] is True
