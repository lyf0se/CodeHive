"""S3-a #17：edit_file 多块原子编辑、文件级写锁与 Unicode/BOM 归一测试。"""

from __future__ import annotations

import asyncio
import gc
import json
import os
import weakref
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import pytest

from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.builtin import KBToolsExtension
from app.agent.extensions.builtin import kb_tools_ext
from app.agent.extensions.runner import ExtensionRunner
from app.agent.tools import core_tools, file_editing
from app.agent.tools.base import ToolRegistry
from app.agent.tools.core_tools import register_core_tools
from app.agent.tools.file_editing import _lock_key, apply_edits, file_write_lock


def _registry() -> ToolRegistry:
    return register_core_tools(ToolRegistry())


def _ctx(tmp_path: Path) -> ExtensionContext:
    return ExtensionContext(workspace_root=tmp_path)


# ---------------------------------------------------------------------------
# 多块原子编辑
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_multi_edit_applies_all_blocks_in_one_write(tmp_path: Path) -> None:
    target = tmp_path / "calc.py"
    target.write_text("a = 1\nb = 2\nc = 3\n", encoding="utf-8")

    result = (
        await _registry()
        .get("edit_file")
        .execute(  # type: ignore[union-attr]
            {
                "path": "calc.py",
                "edits": [
                    {"old_string": "a = 1", "new_string": "a = 10"},
                    {"old_string": "c = 3", "new_string": "c = 30"},
                ],
            },
            _ctx(tmp_path),
        )
    )

    assert not result.is_error
    payload = json.loads(result.content)
    assert payload["edits_applied"] == 2
    assert payload["multi_block"] is True
    assert target.read_text(encoding="utf-8") == "a = 10\nb = 2\nc = 30\n"


@pytest.mark.asyncio
async def test_multi_edit_partial_match_failure_writes_nothing(tmp_path: Path) -> None:
    target = tmp_path / "calc.py"
    original = "a = 1\nb = 2\nc = 3\n"
    target.write_text(original, encoding="utf-8")
    before_bytes = target.read_bytes()

    result = (
        await _registry()
        .get("edit_file")
        .execute(  # type: ignore[union-attr]
            {
                "path": "calc.py",
                "edits": [
                    {"old_string": "a = 1", "new_string": "a = 10"},
                    {"old_string": "missing_symbol = 99", "new_string": "missing_symbol = 0"},
                    {"old_string": "c = 3", "new_string": "c = 30"},
                ],
            },
            _ctx(tmp_path),
        )
    )

    assert result.is_error
    assert "edits[1] of 3" in result.content
    assert "no changes were written" in result.content
    assert target.read_bytes() == before_bytes


@pytest.mark.asyncio
async def test_multi_edit_supports_replace_all_and_indent_fuzzy(tmp_path: Path) -> None:
    target = tmp_path / "service.py"
    target.write_text(
        "class S:\n"
        "    def run(self):\n"
        "        flag = False\n"
        "        flag = False\n"
        "        return flag\n",
        encoding="utf-8",
    )

    result = (
        await _registry()
        .get("edit_file")
        .execute(  # type: ignore[union-attr]
            {
                "path": "service.py",
                "edits": [
                    {
                        "old_string": "flag = False",
                        "new_string": "flag = True",
                        "replace_all": True,
                    },
                    # 第二块缺少 new_string，应给出结构化错误而不是部分写入
                    {"old_string": "return flag"},
                ],
            },
            _ctx(tmp_path),
        )
    )

    # 第二块缺少 new_string，应给出结构化错误而不是部分写入
    assert result.is_error
    assert "edits[1].new_string is required" in result.content

    ok = (
        await _registry()
        .get("edit_file")
        .execute(  # type: ignore[union-attr]
            {
                "path": "service.py",
                "edits": [
                    {
                        "old_string": "flag = False",
                        "new_string": "flag = True",
                        "replace_all": True,
                    },
                    {"old_string": "return flag", "new_string": "return not flag"},
                ],
            },
            _ctx(tmp_path),
        )
    )
    assert not ok.is_error
    assert target.read_text(encoding="utf-8") == (
        "class S:\n"
        "    def run(self):\n"
        "        flag = True\n"
        "        flag = True\n"
        "        return not flag\n"
    )


@pytest.mark.asyncio
async def test_multi_edit_rejects_result_exceeding_5mib(tmp_path: Path) -> None:
    limit = 5 * 1024 * 1024
    # 文件本身略低于上限，单块也低于上限，但合并替换后会越过上限
    target = tmp_path / "big.txt"
    target.write_text("a" + "b" * (limit - 3) + "\n", encoding="utf-8")
    before_bytes = target.read_bytes()

    result = (
        await _registry()
        .get("edit_file")
        .execute(  # type: ignore[union-attr]
            {
                "path": "big.txt",
                "edits": [{"old_string": "a", "new_string": "a" * 1000}],
            },
            _ctx(tmp_path),
        )
    )

    assert result.is_error
    assert "edited content exceeds 5 MiB safety limit" in result.content
    assert target.read_bytes() == before_bytes


@pytest.mark.asyncio
async def test_edit_file_rejects_empty_or_malformed_edits(tmp_path: Path) -> None:
    target = tmp_path / "calc.py"
    target.write_text("a = 1\n", encoding="utf-8")

    empty = (
        await _registry()
        .get("edit_file")
        .execute(  # type: ignore[union-attr]
            {"path": "calc.py", "edits": []}, _ctx(tmp_path)
        )
    )
    assert empty.is_error
    assert "at least one replacement" in empty.content

    malformed = (
        await _registry()
        .get("edit_file")
        .execute(  # type: ignore[union-attr]
            {"path": "calc.py", "edits": "not-json"}, _ctx(tmp_path)
        )
    )
    assert malformed.is_error
    assert "JSON array" in malformed.content


@pytest.mark.asyncio
async def test_single_block_edit_remains_compatible(tmp_path: Path) -> None:
    target = tmp_path / "calc.py"
    target.write_text("a = 1\nb = 2\n", encoding="utf-8")

    result = (
        await _registry()
        .get("edit_file")
        .execute(  # type: ignore[union-attr]
            {"path": "calc.py", "old_string": "a = 1", "new_string": "a = 2"},
            _ctx(tmp_path),
        )
    )

    assert not result.is_error
    payload = json.loads(result.content)
    assert payload["edits_applied"] == 1
    assert payload["multi_block"] is False
    assert target.read_text(encoding="utf-8") == "a = 2\nb = 2\n"


# ---------------------------------------------------------------------------
# BOM / 智能引号 / 破折号归一
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_edit_file_preserves_bom_and_matches_without_it(tmp_path: Path) -> None:
    target = tmp_path / "bom.txt"
    target.write_bytes("\ufeffbeta = \u201ctwo\u201d\n".encode("utf-8"))

    result = (
        await _registry()
        .get("edit_file")
        .execute(  # type: ignore[union-attr]
            {"path": "bom.txt", "old_string": 'beta = "two"', "new_string": 'beta = "TWO"'},
            _ctx(tmp_path),
        )
    )

    assert not result.is_error
    raw = target.read_bytes()
    assert raw.startswith(b"\xef\xbb\xbf")
    assert raw.decode("utf-8") == '\ufeffbeta = "TWO"\n'


@pytest.mark.asyncio
async def test_smart_quotes_and_dashes_match_without_rewriting_untouched_lines(
    tmp_path: Path,
) -> None:
    target = tmp_path / "notes.txt"
    target.write_text(
        "title = \u201ckeep\u201d\nvalue = a \u2014 b\n",
        encoding="utf-8",
    )

    result = (
        await _registry()
        .get("edit_file")
        .execute(  # type: ignore[union-attr]
            {"path": "notes.txt", "old_string": "value = a - b", "new_string": "value = a + b"},
            _ctx(tmp_path),
        )
    )

    assert not result.is_error
    # 未命中行保留原有智能引号，命中行写入模型提供的 ASCII 内容
    assert target.read_text(encoding="utf-8") == ("title = \u201ckeep\u201d\nvalue = a + b\n")


@pytest.mark.asyncio
async def test_unicode_normalization_combines_with_trailing_whitespace_level(
    tmp_path: Path,
) -> None:
    target = tmp_path / "labels.txt"
    target.write_text("label = \u201cx\u201d   \nnext = 1\n", encoding="utf-8")

    result = (
        await _registry()
        .get("edit_file")
        .execute(  # type: ignore[union-attr]
            {
                "path": "labels.txt",
                "old_string": 'label = "x"\nnext = 1',
                "new_string": 'label = "y"\nnext = 2',
            },
            _ctx(tmp_path),
        )
    )

    assert not result.is_error
    assert target.read_text(encoding="utf-8") == 'label = "y"\nnext = 2\n'


# ---------------------------------------------------------------------------
# 文件级写锁
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_file_write_lock_serializes_same_path(tmp_path: Path) -> None:
    order: list[str] = []

    async def worker(name: str) -> None:
        async with file_write_lock(tmp_path / "same.txt"):
            order.append(f"{name}-enter")
            await asyncio.sleep(0.01)
            order.append(f"{name}-exit")

    await asyncio.gather(worker("a"), worker("b"))

    assert order in (
        ["a-enter", "a-exit", "b-enter", "b-exit"],
        ["b-enter", "b-exit", "a-enter", "a-exit"],
    )


@pytest.mark.asyncio
async def test_concurrent_edit_file_writes_are_serialized(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "calc.py"
    target.write_text("a = 1\nb = 2\n", encoding="utf-8")

    real_lock = core_tools.file_write_lock
    events: list[str] = []

    @asynccontextmanager
    async def spy(path: Any) -> Any:
        async with real_lock(path):
            events.append("enter")
            # 人为让出事件循环，未加锁时两个写操作会在此处交错
            await asyncio.sleep(0.01)
            try:
                yield
            finally:
                events.append("exit")

    monkeypatch.setattr(core_tools, "file_write_lock", spy)
    registry = _registry()
    ctx = _ctx(tmp_path)

    first = asyncio.create_task(
        registry.get("edit_file").execute(  # type: ignore[union-attr]
            {"path": "calc.py", "old_string": "a = 1", "new_string": "a = 10"}, ctx
        )
    )
    second = asyncio.create_task(
        registry.get("edit_file").execute(  # type: ignore[union-attr]
            {"path": "calc.py", "old_string": "b = 2", "new_string": "b = 20"}, ctx
        )
    )
    results = await asyncio.gather(first, second)

    assert all(not result.is_error for result in results)
    assert events == ["enter", "exit", "enter", "exit"]
    assert target.read_text(encoding="utf-8") == "a = 10\nb = 20\n"


@pytest.mark.asyncio
async def test_apply_patch_and_edit_file_share_the_same_write_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "calc.py"
    target.write_text("a = 1\nb = 2\n", encoding="utf-8")

    registry = register_core_tools(ToolRegistry())
    ExtensionRunner(registry, [KBToolsExtension()])
    ctx = ExtensionContext(workspace_root=tmp_path, approval_mode="auto")
    ctx.state["human_gate_passed"] = True

    real_locks = kb_tools_ext.file_write_locks

    @asynccontextmanager
    async def spy(paths: Any) -> Any:
        async with real_locks(paths):
            await asyncio.sleep(0.01)
            yield

    monkeypatch.setattr(kb_tools_ext, "file_write_locks", spy)

    patch_text = "--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n-a = 1\n+a = 10\n b = 2\n"
    patch_task = asyncio.create_task(
        registry.get("apply_patch").execute({"patch": patch_text}, ctx)  # type: ignore[union-attr]
    )
    edit_task = asyncio.create_task(
        registry.get("edit_file").execute(  # type: ignore[union-attr]
            {"path": "calc.py", "old_string": "b = 2", "new_string": "b = 20"}, ctx
        )
    )
    patch_result, edit_result = await asyncio.gather(patch_task, edit_task)

    assert not patch_result.is_error
    assert not edit_result.is_error
    assert target.read_text(encoding="utf-8") == "a = 10\nb = 20\n"


def test_apply_edits_coerces_string_replace_all() -> None:
    updated = apply_edits(
        "x = 1\nx = 1\n",
        [{"old_string": "x = 1", "new_string": "x = 2", "replace_all": "true"}],
        path="coerce.py",
    )
    assert updated == "x = 2\nx = 2\n"

    single = apply_edits(
        "x = 1\n",
        [{"old_string": "x = 1", "new_string": "x = 2", "replace_all": "false"}],
        path="coerce.py",
    )
    assert single == "x = 2\n"


def test_lock_key_resolves_symlink_alias(tmp_path: Path) -> None:
    target = tmp_path / "real.txt"
    target.write_text("x\n", encoding="utf-8")
    alias = tmp_path / "alias.txt"
    try:
        os.symlink(target, alias)
    except (OSError, NotImplementedError):
        pytest.skip("当前平台不允许创建符号链接")

    assert _lock_key(target) == _lock_key(alias)


def test_write_lock_table_uses_weak_event_loop_keys() -> None:
    """写锁表以事件循环对象为弱键，循环回收时整张子表可被释放。"""
    assert isinstance(file_editing._FILE_WRITE_LOCKS, weakref.WeakKeyDictionary)


@pytest.mark.asyncio
async def test_write_lock_entry_released_after_scope(tmp_path: Path) -> None:
    loop = asyncio.get_running_loop()
    target = tmp_path / "cleanup.txt"

    async with file_write_lock(target):
        assert _lock_key(target) in file_editing._FILE_WRITE_LOCKS[loop]

    # 引用计数归零后路径键与空子表都应立即回收
    assert loop not in file_editing._FILE_WRITE_LOCKS


def test_write_lock_table_reclaims_closed_event_loops(tmp_path: Path) -> None:
    async def use_lock() -> None:
        async with file_write_lock(tmp_path / "gc.txt"):
            pass

    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(use_lock())
    finally:
        loop.close()
    del loop
    gc.collect()

    assert len(file_editing._FILE_WRITE_LOCKS) == 0


@pytest.mark.asyncio
async def test_write_file_and_edit_file_share_the_same_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "calc.py"
    target.write_text("a = 1\nb = 2\n", encoding="utf-8")

    real_lock = core_tools.file_write_lock
    events: list[str] = []

    @asynccontextmanager
    async def spy(path: Any) -> Any:
        async with real_lock(path):
            events.append("enter")
            # 让出事件循环：若两个工具未共用同一把锁，进入区间会交错
            await asyncio.sleep(0.01)
            try:
                yield
            finally:
                events.append("exit")

    monkeypatch.setattr(core_tools, "file_write_lock", spy)
    registry = _registry()
    ctx = _ctx(tmp_path)

    write_task = asyncio.create_task(
        registry.get("write_file").execute(  # type: ignore[union-attr]
            {"path": "calc.py", "content": "a = 1\nb = 2\n"}, ctx
        )
    )
    edit_task = asyncio.create_task(
        registry.get("edit_file").execute(  # type: ignore[union-attr]
            {"path": "calc.py", "old_string": "b = 2", "new_string": "b = 20"}, ctx
        )
    )
    write_result, edit_result = await asyncio.gather(write_task, edit_task)

    assert not write_result.is_error
    assert not edit_result.is_error
    assert events == ["enter", "exit", "enter", "exit"]
    # 顺序不同会导致最终内容不同，但两者必须都是完整写入后的合法状态
    assert target.read_text(encoding="utf-8") in {"a = 1\nb = 2\n", "a = 1\nb = 20\n"}


@pytest.mark.asyncio
async def test_two_apply_patches_with_reversed_path_order_do_not_deadlock(
    tmp_path: Path,
) -> None:
    (tmp_path / "a.py").write_text("a1 = 1\na2 = 2\n", encoding="utf-8")
    (tmp_path / "b.py").write_text("b1 = 1\nb2 = 2\n", encoding="utf-8")

    registry = register_core_tools(ToolRegistry())
    ExtensionRunner(registry, [KBToolsExtension()])
    ctx = ExtensionContext(workspace_root=tmp_path, approval_mode="auto")
    ctx.state["human_gate_passed"] = True

    # 两个补丁都以 a.py、b.py 的相反顺序声明路径；内部排序加锁后不应死锁
    patch_ab = (
        "*** Begin Patch\n"
        "*** Update File: a.py\n@@\n-a1 = 1\n+a1 = 10\n"
        "*** Update File: b.py\n@@\n-b1 = 1\n+b1 = 10\n"
        "*** End Patch"
    )
    patch_ba = (
        "*** Begin Patch\n"
        "*** Update File: b.py\n@@\n-b2 = 2\n+b2 = 20\n"
        "*** Update File: a.py\n@@\n-a2 = 2\n+a2 = 20\n"
        "*** End Patch"
    )

    first = asyncio.create_task(
        registry.get("apply_patch").execute({"patch": patch_ab}, ctx)  # type: ignore[union-attr]
    )
    second = asyncio.create_task(
        registry.get("apply_patch").execute({"patch": patch_ba}, ctx)  # type: ignore[union-attr]
    )
    try:
        first_result, second_result = await asyncio.wait_for(
            asyncio.gather(first, second), timeout=5
        )
    except TimeoutError:
        pytest.fail("两个 apply_patch 以相反路径顺序并发时发生死锁")

    assert not first_result.is_error
    assert not second_result.is_error
    assert (tmp_path / "a.py").read_text(encoding="utf-8") == "a1 = 10\na2 = 20\n"
    assert (tmp_path / "b.py").read_text(encoding="utf-8") == "b1 = 10\nb2 = 20\n"
