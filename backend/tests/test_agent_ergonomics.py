"""Claude Code / DSH / ZCode 对标能力测试套件：

覆盖：
1. PatchOverlay.edit 三级容错块替换与 unified_diff 导出；
2. check_file_diagnostics 实时 AST/Linter 诊断；
3. Read-Before-Edit 乐观锁防幻觉守卫；
4. WorkspaceCheckpoint 快照记录与一键精确还原；
5. _mask_stale_tool_observations 单轮内滑动窗口折叠。
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.agent.extensions.builtin.guard_ext import check_file_read, record_file_read
from app.agent.tools.diagnostics import check_file_diagnostics
from app.agent.sandbox.sandbox import (
    PatchConflictError,
    PatchOverlay,
    ReadOnlyView,
)
from app.services.checkpoint_service import (
    create_checkpoint,
    list_checkpoints,
    restore_checkpoint,
)
from app.services.chat.tools import _mask_stale_tool_observations


def test_patch_overlay_edit_exact_match(tmp_path: Path) -> None:
    test_file = tmp_path / "hello.py"
    test_file.write_text("def foo():\n    return 1\n", encoding="utf-8")

    overlay = PatchOverlay(base=ReadOnlyView(tmp_path))
    diff = overlay.edit("hello.py", "return 1", "return 42")

    assert "hello.py" in overlay.changed_paths()
    assert overlay.read("hello.py") == "def foo():\n    return 42\n"
    assert "--- a/hello.py" in diff
    assert "+    return 42" in diff
    assert "-    return 1" in diff


def test_patch_overlay_edit_trailing_whitespace_tolerance(tmp_path: Path) -> None:
    # 模拟原文行尾有空格，而模型生成的 old_string 没有行尾空格
    test_file = tmp_path / "whitespace.py"
    test_file.write_text("def compute():   \n    val = 100   \n    return val\n", encoding="utf-8")

    overlay = PatchOverlay(base=ReadOnlyView(tmp_path))
    diff = overlay.edit(
        "whitespace.py",
        "def compute():\n    val = 100\n    return val",
        "def compute():\n    return 200",
    )

    assert overlay.read("whitespace.py") == "def compute():\n    return 200\n"
    assert "+    return 200" in diff


def test_patch_overlay_edit_conflict_on_duplicate(tmp_path: Path) -> None:
    test_file = tmp_path / "dup.py"
    test_file.write_text("item = 1\nitem = 1\n", encoding="utf-8")

    overlay = PatchOverlay(base=ReadOnlyView(tmp_path))
    with pytest.raises(PatchConflictError) as exc_info:
        overlay.edit("dup.py", "item = 1", "item = 2")
    assert "disambiguate" in str(exc_info.value)

    # replace_all=True 则允许全部替换
    overlay.edit("dup.py", "item = 1", "item = 2", replace_all=True)
    assert overlay.read("dup.py") == "item = 2\nitem = 2\n"


def test_patch_overlay_unified_diff(tmp_path: Path) -> None:
    file_a = tmp_path / "a.py"
    file_a.write_text("line 1\n", encoding="utf-8")

    overlay = PatchOverlay(base=ReadOnlyView(tmp_path))
    overlay.edit("a.py", "line 1", "line 1 modified")
    overlay.write("new.py", "new content\n")

    diff = overlay.unified_diff()
    assert "--- a/a.py" in diff
    assert "+line 1 modified" in diff
    assert "+++ b/new.py" in diff
    assert "+new content" in diff


def test_diagnostics_python_syntax_error() -> None:
    bad_code = "def broken(\n    return 1"
    diags = check_file_diagnostics("foo.py", bad_code)
    assert len(diags) >= 1
    assert diags[0]["severity"] == "error"
    assert diags[0]["source"] == "ast"
    assert diags[0]["line"] in (1, 2)

    good_code = "def valid():\n    return 1\n"
    assert check_file_diagnostics("foo.py", good_code) == []


def test_diagnostics_json_error() -> None:
    bad_json = '{"key": "value",}'
    diags = check_file_diagnostics("config.json", bad_json)
    assert len(diags) == 1
    assert diags[0]["severity"] == "error"
    assert diags[0]["source"] == "json"

    good_json = '{"key": "value"}'
    assert check_file_diagnostics("config.json", good_json) == []


def test_read_before_edit_guard() -> None:
    session = "test-session-123"
    path = "app/models.py"

    # 1. 从未读取时拒绝编辑
    ok, err = check_file_read(session, path, current_mtime_ns=100000)
    assert not ok
    assert "Stale or unread file" in err

    # 2. 读取后允许编辑
    record_file_read(session, path, mtime_ns=100000)
    ok, err = check_file_read(session, path, current_mtime_ns=100000)
    assert ok
    assert err == ""

    # 3. 外部大幅修改后提示重新读取
    ok, err = check_file_read(session, path, current_mtime_ns=100000 + 200_000_000)
    assert not ok
    assert "modified externally" in err


def test_workspace_checkpoint_and_restore(tmp_path: Path) -> None:
    file1 = tmp_path / "file1.txt"
    file1.write_text("original content 1", encoding="utf-8")
    new_file = tmp_path / "new_file.txt"

    conv_id = "test-conv-001"
    # 创建快照（记录 file1 存在且内容，new_file 不存在）
    cp_id = create_checkpoint(
        tmp_path, conv_id, ["file1.txt", "new_file.txt"], label="Test Checkpoint"
    )
    assert cp_id.startswith("cp-")

    # 执行修改
    file1.write_text("corrupted content 1", encoding="utf-8")
    new_file.write_text("extra created file", encoding="utf-8")

    # 列出检查点
    cps = list_checkpoints(tmp_path, conv_id)
    assert len(cps) == 1
    assert cps[0]["id"] == cp_id

    # 执行恢复
    restored = restore_checkpoint(tmp_path, conv_id, cp_id)
    assert "file1.txt" in restored
    assert "new_file.txt" in restored

    # 验证现场被精确还原
    assert file1.read_text(encoding="utf-8") == "original content 1"
    assert not new_file.exists()


def test_observation_masking() -> None:
    long_output = "x" * 2000
    messages = [
        {"role": "user", "content": "q1"},
        {
            "role": "assistant",
            "content": "step 1",
            "tool_calls": [{"id": "c1", "name": "read_file"}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": f"path/to/old.py:1-100\n{long_output}"},
        {
            "role": "assistant",
            "content": "step 2",
            "tool_calls": [{"id": "c2", "name": "read_file"}],
        },
        {"role": "tool", "tool_call_id": "c2", "content": "recent output 1"},
        {
            "role": "assistant",
            "content": "step 3",
            "tool_calls": [{"id": "c3", "name": "read_file"}],
        },
        {"role": "tool", "tool_call_id": "c3", "content": "recent output 2"},
    ]

    # 折叠早于最近 2 轮的工具输出
    _mask_stale_tool_observations(messages, keep_recent_rounds=2)

    # 第一轮的超长输出应该被折叠为 _masked
    m0 = json.loads(messages[2]["content"])
    assert m0.get("_masked") is True
    assert "Earlier tool output folded" in m0.get("summary", "")
    assert len(messages[2]["content"]) < 300

    # 最近两轮的消息保持不变
    assert messages[4]["content"] == "recent output 1"
    assert messages[6]["content"] == "recent output 2"


def test_read_before_edit_guard_persists_across_memory_reset(tmp_path: Path) -> None:
    """验证读前锁快照在内存表清空后可跨轮恢复，且外部篡改 mtime 后仍严格拦截。"""
    from app.agent.extensions.builtin import guard_ext

    session = "test-persist-session-001"
    path = "index.html"
    guard_ext.clear_read_records(session, workspace_root=tmp_path)

    # 1. 记录读取并落盘快照
    guard_ext.record_file_read(session, path, mtime_ns=500_000, workspace_root=tmp_path)

    # 2. 模拟进程重启/内存缓存清空后再次校验（同 mtime 放行）
    guard_ext._SESSION_READ_RECORDS.clear()
    ok, err = guard_ext.check_file_read(
        session, path, current_mtime_ns=500_000, workspace_root=tmp_path
    )
    assert ok is True
    assert err == ""

    # 3. 外部大幅修改 mtime 后依然拦截
    ok_stale, err_stale = guard_ext.check_file_read(
        session, path, current_mtime_ns=999_000_000, workspace_root=tmp_path
    )
    assert ok_stale is False
    assert "modified externally" in err_stale

    # 4. 清理后彻底失效
    guard_ext.clear_read_records(session, workspace_root=tmp_path)
    ok_cleared, err_cleared = guard_ext.check_file_read(
        session, path, current_mtime_ns=500_000, workspace_root=tmp_path
    )
    assert ok_cleared is False
    assert "Stale or unread file" in err_cleared
