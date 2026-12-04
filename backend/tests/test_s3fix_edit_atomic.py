"""S3 二次审查修复：edit_file 非 UTF-8 防护、多块体积/重叠校验与原子落盘测试。"""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

import pytest

from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.builtin import KBToolsExtension
from app.agent.extensions.runner import ExtensionRunner
from app.agent.tools import core_tools, file_editing
from app.agent.tools.base import ToolRegistry
from app.agent.tools.core_tools import _parse_edit_blocks, register_core_tools
from app.agent.tools.file_editing import (
    MAX_EDIT_BLOCKS,
    EditMatchError,
    apply_edits,
    atomic_write_bytes,
    file_write_lock,
)


def _registry() -> ToolRegistry:
    return register_core_tools(ToolRegistry())


def _ctx(tmp_path: Path) -> ExtensionContext:
    return ExtensionContext(workspace_root=tmp_path)


def _patch_registry() -> ToolRegistry:
    """构造带 KBToolsExtension 的注册表。"""
    registry = register_core_tools(ToolRegistry())
    ExtensionRunner(registry, [KBToolsExtension()])
    return registry


def _ctx_for(tmp_path: Path) -> ExtensionContext:
    ctx = ExtensionContext(workspace_root=tmp_path, approval_mode="auto")
    ctx.state["human_gate_passed"] = True
    return ctx


# ---------------------------------------------------------------------------
# P0-4：非 UTF-8 文件必须拒绝编辑，且不得改写原文件
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_edit_file_rejects_non_utf8_without_corrupting_file(tmp_path: Path) -> None:
    target = tmp_path / "gbk.txt"
    original = "标题 = 1\n作者 = 张三\n".encode("gbk")
    target.write_bytes(original)

    result = (
        await _registry()
        .get("edit_file")
        .execute(  # type: ignore[union-attr]
            {"path": "gbk.txt", "old_string": "1", "new_string": "2"},
            _ctx(tmp_path),
        )
    )

    assert result.is_error
    assert "not valid UTF-8" in result.content
    assert "offset" in result.content
    assert target.read_bytes() == original


@pytest.mark.asyncio
async def test_edit_file_rejects_partially_invalid_utf8_bytes(tmp_path: Path) -> None:
    target = tmp_path / "mixed.txt"
    original = b"ok line\n\xff\xfe broken\n"
    target.write_bytes(original)

    result = (
        await _registry()
        .get("edit_file")
        .execute(  # type: ignore[union-attr]
            {"path": "mixed.txt", "old_string": "ok line", "new_string": "OK"},
            _ctx(tmp_path),
        )
    )

    assert result.is_error
    assert "not valid UTF-8" in result.content
    assert target.read_bytes() == original


@pytest.mark.asyncio
async def test_star_patch_rejects_non_utf8_target_without_corruption(tmp_path: Path) -> None:
    target = tmp_path / "gbk.py"
    original = "标题 = 1\n".encode("gbk")
    target.write_bytes(original)

    registry = _patch_registry()
    patch_text = "*** Begin Patch\n*** Update File: gbk.py\n@@\n-标题 = 1\n+标题 = 2\n*** End Patch"
    result = await registry.get("apply_patch").execute(  # type: ignore[union-attr]
        {"patch": patch_text}, _ctx_for(tmp_path)
    )

    assert result.is_error
    assert "not valid UTF-8" in result.content
    assert target.read_bytes() == original


# ---------------------------------------------------------------------------
# P0-4：块数上限与替换体积预检
# ---------------------------------------------------------------------------


def test_parse_edit_blocks_rejects_more_than_limit() -> None:
    blocks = [{"old_string": "a", "new_string": "b"} for _ in range(MAX_EDIT_BLOCKS + 1)]
    with pytest.raises(ValueError, match=f"at most {MAX_EDIT_BLOCKS} blocks"):
        _parse_edit_blocks(blocks)


def test_parse_edit_blocks_accepts_exactly_limit() -> None:
    blocks = [{"old_string": "a", "new_string": "b"} for _ in range(MAX_EDIT_BLOCKS)]
    assert len(_parse_edit_blocks(blocks)) == MAX_EDIT_BLOCKS


@pytest.mark.asyncio
async def test_edit_file_rejects_too_many_blocks_before_touching_disk(tmp_path: Path) -> None:
    target = tmp_path / "calc.py"
    original = "a = 1\n"
    target.write_text(original, encoding="utf-8")
    edits = [
        {"old_string": f"value_{index}", "new_string": f"new_{index}"}
        for index in range(MAX_EDIT_BLOCKS + 1)
    ]

    result = (
        await _registry()
        .get("edit_file")
        .execute(  # type: ignore[union-attr]
            {"path": "calc.py", "edits": edits}, _ctx(tmp_path)
        )
    )

    assert result.is_error
    assert f"at most {MAX_EDIT_BLOCKS} blocks" in result.content
    assert target.read_text(encoding="utf-8") == original


def test_apply_edits_prechecks_replace_all_expansion_by_hit_count() -> None:
    # 20 万次命中 × 999 字节增量 ≈ 200 MB，必须在构建结果前立即失败
    content = ("x" * 100 + "\n") * 2000
    with pytest.raises(EditMatchError) as exc_info:
        apply_edits(
            content,
            [{"old_string": "x", "new_string": "y" * 1000, "replace_all": True}],
            path="big.txt",
        )

    exc = exc_info.value
    assert exc.reason == "content_too_large"
    assert "5 MiB" in str(exc)


def test_apply_edits_prechecks_line_window_expansion() -> None:
    # 走 Level 2（忽略行尾空白）的整行 replace_all，同样要在构建前拦截
    content = "value = 1  \n" * 1000
    with pytest.raises(EditMatchError) as exc_info:
        apply_edits(
            content,
            [{"old_string": "value = 1\n", "new_string": "z" * 10_000 + "\n", "replace_all": True}],
            path="lines.txt",
        )

    assert exc_info.value.reason == "content_too_large"


@pytest.mark.asyncio
async def test_edit_file_replace_all_expansion_fails_without_writing(tmp_path: Path) -> None:
    target = tmp_path / "big.txt"
    original = ("x" * 100 + "\n") * 2000
    target.write_text(original, encoding="utf-8")

    result = (
        await _registry()
        .get("edit_file")
        .execute(  # type: ignore[union-attr]
            {
                "path": "big.txt",
                "old_string": "x",
                "new_string": "y" * 1000,
                "replace_all": True,
            },
            _ctx(tmp_path),
        )
    )

    assert result.is_error
    assert "5 MiB" in result.content
    assert target.read_text(encoding="utf-8") == original


def test_apply_edits_allows_growth_below_limit() -> None:
    content = "x\n" * 1000
    updated = apply_edits(
        content,
        [{"old_string": "x", "new_string": "y" * 1000, "replace_all": True}],
        path="ok.txt",
    )
    assert len(updated) == 1000 * 1001


# ---------------------------------------------------------------------------
# P1-13：多块命中区间重叠 / 级联检测
# ---------------------------------------------------------------------------


def test_apply_edits_rejects_overlapping_ranges() -> None:
    with pytest.raises(EditMatchError) as exc_info:
        apply_edits(
            "alpha beta gamma\n",
            [
                {"old_string": "alpha beta", "new_string": "ALPHA"},
                {"old_string": "beta gamma", "new_string": "GAMMA"},
            ],
            path="overlap.txt",
        )

    exc = exc_info.value
    assert exc.reason == "overlapping_edits"
    assert "edits[0]" in str(exc) and "edits[1]" in str(exc)
    assert "overlapping" in str(exc)


def test_apply_edits_rejects_swap_via_cascade_check() -> None:
    with pytest.raises(EditMatchError) as exc_info:
        apply_edits(
            "a = 1\nb = 2\n",
            [
                {"old_string": "a = 1", "new_string": "b = 2"},
                {"old_string": "b = 2", "new_string": "a = 1"},
            ],
            path="swap.py",
        )

    exc = exc_info.value
    assert exc.reason == "cascading_edits"
    assert "new_string" in str(exc)
    assert "cascade" in str(exc) or "swap" in str(exc)


def test_apply_edits_rejects_cascade_dependency() -> None:
    with pytest.raises(EditMatchError) as exc_info:
        apply_edits(
            "foo = 1\n",
            [
                {"old_string": "foo", "new_string": "bar"},
                {"old_string": "bar", "new_string": "baz"},
            ],
            path="cascade.py",
        )

    exc = exc_info.value
    assert "does not match the original file content" in str(exc)
    assert "no changes were written" in str(exc)


def test_apply_edits_allows_disjoint_ranges_on_same_line() -> None:
    updated = apply_edits(
        "a = 1; b = 2\n",
        [
            {"old_string": "a = 1", "new_string": "a = 10"},
            {"old_string": "b = 2", "new_string": "b = 20"},
        ],
        path="same_line.py",
    )
    assert updated == "a = 10; b = 20\n"


def test_apply_edits_rejects_overlap_against_fuzzy_line_window() -> None:
    # 第一块走 Level 2（忽略行尾空白）覆盖两行，第二块的精确命中落在该窗口内
    with pytest.raises(EditMatchError) as exc_info:
        apply_edits(
            "alpha  \nbeta  \n",
            [
                {"old_string": "alpha\nbeta", "new_string": "ALPHA\nBETA"},
                {"old_string": "beta", "new_string": "BETA"},
            ],
            path="fuzzy_overlap.txt",
        )

    assert exc_info.value.reason == "overlapping_edits"


def test_apply_edits_rejects_overlap_in_unicode_normalized_view() -> None:
    # 第一块依赖智能引号归一命中，第二块的精确命中落在同一区间
    with pytest.raises(EditMatchError) as exc_info:
        apply_edits(
            "value = “one”\nnext = 2\n",
            [
                {"old_string": 'value = "one"', "new_string": 'value = "two"'},
                {"old_string": "one", "new_string": "two"},
            ],
            path="unicode_overlap.txt",
        )

    assert exc_info.value.reason in {"overlapping_edits", "cascading_edits"}


def test_apply_edits_rejects_excessive_match_hits_before_span_comparison() -> None:
    # 20 万次命中：旧实现会枚举 20 万 span 并两两比较（约 4e10 次），此处必须立即返回结构化错误
    content = "a" * 200_000
    started = time.perf_counter()
    with pytest.raises(EditMatchError) as exc_info:
        apply_edits(
            content,
            [
                {"old_string": "a", "new_string": "b"},
                {"old_string": "aa", "new_string": "bb"},
            ],
            path="huge_hits.txt",
        )
    elapsed = time.perf_counter() - started

    assert exc_info.value.reason == "too_many_matches"
    assert "safety limit" in str(exc_info.value)
    assert "old_string" in str(exc_info.value)
    assert elapsed < 10, f"高命中数预检耗时过长（{elapsed:.2f}s），可能退化为全量枚举"


@pytest.mark.asyncio
async def test_edit_file_rejects_excessive_match_hits_without_writing(tmp_path: Path) -> None:
    target = tmp_path / "huge_hits.txt"
    original = "a" * 200_000
    target.write_text(original, encoding="utf-8")

    result = (
        await _registry()
        .get("edit_file")
        .execute(  # type: ignore[union-attr]
            {
                "path": "huge_hits.txt",
                "edits": [
                    {"old_string": "a", "new_string": "b"},
                    {"old_string": "aa", "new_string": "bb"},
                ],
            },
            _ctx(tmp_path),
        )
    )

    assert result.is_error
    assert "safety limit" in result.content
    assert "old_string" in result.content
    assert target.read_text(encoding="utf-8") == original


def test_apply_edits_rejects_excessive_line_window_hits() -> None:
    # Level 2（忽略行尾空白）同样要有命中数上限，避免构造 2 万个窗口区间
    content = "value = 1  \n" * 20_000
    with pytest.raises(EditMatchError) as exc_info:
        apply_edits(
            content,
            [{"old_string": "value = 1\n", "new_string": "value = 2\n", "replace_all": True}],
            path="many_lines.txt",
        )

    assert exc_info.value.reason == "too_many_matches"


def test_apply_edits_handles_thousands_of_disjoint_spans() -> None:
    # 3 块各 1500 个命中，全部互不重叠；区间扫描应为 O(H log H) 并正常完成
    content = "".join(f"a{index} b{index} c{index}\n" for index in range(1500))
    updated = apply_edits(
        content,
        [
            {"old_string": "a", "new_string": "A", "replace_all": True},
            {"old_string": "b", "new_string": "B", "replace_all": True},
            {"old_string": "c", "new_string": "C", "replace_all": True},
        ],
        path="many_spans.txt",
    )

    assert updated == "".join(f"A{index} B{index} C{index}\n" for index in range(1500))


@pytest.mark.asyncio
async def test_edit_file_rejects_multi_block_overlap_without_writing(tmp_path: Path) -> None:
    target = tmp_path / "calc.py"
    original = "alpha beta gamma\n"
    target.write_text(original, encoding="utf-8")

    result = (
        await _registry()
        .get("edit_file")
        .execute(  # type: ignore[union-attr]
            {
                "path": "calc.py",
                "edits": [
                    {"old_string": "alpha beta", "new_string": "ALPHA"},
                    {"old_string": "beta gamma", "new_string": "GAMMA"},
                ],
            },
            _ctx(tmp_path),
        )
    )

    assert result.is_error
    assert "overlapping" in result.content
    assert target.read_text(encoding="utf-8") == original


# ---------------------------------------------------------------------------
# P1-13：原子落盘（同目录临时文件 + os.replace）
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_atomic_write_bytes_replaces_and_cleans_temp_file(tmp_path: Path) -> None:
    target = tmp_path / "a.txt"
    target.write_bytes(b"old\n")

    atomic_write_bytes(target, b"new\n")

    assert target.read_bytes() == b"new\n"
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


@pytest.mark.asyncio
async def test_edit_file_atomic_write_failure_keeps_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "calc.py"
    original = b"a = 1\nb = 2\n"
    target.write_bytes(original)

    def fail_replace(src: object, dst: object) -> None:
        raise OSError("simulated disk failure")

    monkeypatch.setattr(file_editing.os, "replace", fail_replace)
    result = (
        await _registry()
        .get("edit_file")
        .execute(  # type: ignore[union-attr]
            {"path": "calc.py", "old_string": "a = 1", "new_string": "a = 10"},
            _ctx(tmp_path),
        )
    )

    assert result.is_error
    assert "failed to edit" in result.content
    assert target.read_bytes() == original
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


@pytest.mark.asyncio
async def test_write_file_atomic_write_failure_keeps_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "calc.py"
    original = b"a = 1\n"
    target.write_bytes(original)

    def fail_replace(src: object, dst: object) -> None:
        raise OSError("simulated disk failure")

    monkeypatch.setattr(file_editing.os, "replace", fail_replace)
    result = (
        await _registry()
        .get("write_file")
        .execute(  # type: ignore[union-attr]
            {"path": "calc.py", "content": "b = 2\n"}, _ctx(tmp_path)
        )
    )

    assert result.is_error
    assert "failed to write" in result.content
    assert target.read_bytes() == original


@pytest.mark.asyncio
async def test_star_patch_atomic_write_failure_keeps_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "calc.py"
    original = b"a = 1\nb = 2\n"
    target.write_bytes(original)
    patch_text = "*** Begin Patch\n*** Update File: calc.py\n@@\n-a = 1\n+a = 10\n*** End Patch"

    def fail_replace(src: object, dst: object) -> None:
        raise OSError("simulated disk failure")

    monkeypatch.setattr(file_editing.os, "replace", fail_replace)
    registry = _patch_registry()
    result = await registry.get("apply_patch").execute(  # type: ignore[union-attr]
        {"patch": patch_text}, _ctx_for(tmp_path)
    )

    assert result.is_error
    assert "simulated disk failure" in result.content
    assert target.read_bytes() == original


@pytest.mark.asyncio
async def test_unified_patch_atomic_write_failure_keeps_original(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "calc.py"
    original = b"a = 1\nb = 2\n"
    target.write_bytes(original)
    patch_text = "--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n-a = 1\n+a = 10\n b = 2\n"

    def fail_replace(src: object, dst: object) -> None:
        raise OSError("simulated disk failure")

    monkeypatch.setattr(file_editing.os, "replace", fail_replace)
    registry = _patch_registry()
    result = await registry.get("apply_patch").execute(  # type: ignore[union-attr]
        {"patch": patch_text}, _ctx_for(tmp_path)
    )

    assert result.is_error
    assert "simulated disk failure" in result.content
    assert target.read_bytes() == original


@pytest.mark.asyncio
async def test_unified_patch_success_applies_content(tmp_path: Path) -> None:
    target = tmp_path / "calc.py"
    target.write_bytes(b"a = 1\nb = 2\n")
    patch_text = "--- a/calc.py\n+++ b/calc.py\n@@ -1,2 +1,2 @@\n-a = 1\n+a = 10\n b = 2\n"

    registry = _patch_registry()
    result = await registry.get("apply_patch").execute(  # type: ignore[union-attr]
        {"patch": patch_text}, _ctx_for(tmp_path)
    )

    assert not result.is_error
    assert target.read_bytes() == b"a = 10\nb = 2\n"
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


# ---------------------------------------------------------------------------
# P2：写锁重入与双 BOM
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_file_write_lock_is_reentrant_within_same_task(tmp_path: Path) -> None:
    events: list[str] = []

    async def use_nested_lock() -> None:
        async with file_write_lock(tmp_path / "same.txt"):
            events.append("outer")
            async with file_write_lock(tmp_path / "same.txt"):
                events.append("inner")
            events.append("after-inner")

    await asyncio.wait_for(use_nested_lock(), timeout=2)
    assert events == ["outer", "inner", "after-inner"]


@pytest.mark.asyncio
async def test_child_task_does_not_inherit_parent_lock_as_reentrant(tmp_path: Path) -> None:
    target = tmp_path / "same.txt"
    events: list[str] = []

    async def child() -> None:
        async with file_write_lock(target):
            events.append("child-enter")

    async with file_write_lock(target):
        task = asyncio.create_task(child())
        await asyncio.sleep(0.05)
        events.append("parent-body")
    await asyncio.wait_for(task, timeout=2)

    assert events == ["parent-body", "child-enter"]


@pytest.mark.asyncio
async def test_edit_file_avoids_double_bom_when_new_string_starts_with_bom(
    tmp_path: Path,
) -> None:
    target = tmp_path / "bom.txt"
    target.write_bytes(b"\xef\xbb\xbfalpha\r\nbeta\r\n")

    result = (
        await _registry()
        .get("edit_file")
        .execute(  # type: ignore[union-attr]
            {
                "path": "bom.txt",
                "old_string": "alpha\nbeta",
                "new_string": "﻿ALPHA\nBETA",
            },
            _ctx(tmp_path),
        )
    )

    assert not result.is_error, result.content
    raw = target.read_bytes()
    assert raw.count(b"\xef\xbb\xbf") == 1
    assert raw.decode("utf-8") == "﻿ALPHA\r\nBETA\r\n"


def test_fuzzy_replace_preserves_crlf_and_single_bom() -> None:
    updated = file_editing.fuzzy_replace(
        "﻿a = 1\r\nb = 2\r\n",
        "a = 1\nb = 2",
        "﻿a = 10\nb = 20",
        path="win.txt",
    )
    assert updated == "﻿a = 10\r\nb = 20\r\n"


# ---------------------------------------------------------------------------
# 多块成功路径回归：确保新增校验不误伤独立编辑
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_multi_edit_independent_blocks_still_apply(tmp_path: Path) -> None:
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

    assert not result.is_error, result.content
    payload = json.loads(result.content)
    assert payload["edits_applied"] == 2
    assert target.read_text(encoding="utf-8") == "a = 10\nb = 2\nc = 30\n"


def test_apply_edits_block_limit_is_enforced_directly() -> None:
    blocks = [
        {"old_string": f"old_{index}", "new_string": "new"} for index in range(MAX_EDIT_BLOCKS + 1)
    ]
    with pytest.raises(ValueError, match="at most"):
        apply_edits("content\n", blocks, path="many.py")


def test_core_tools_reexports_block_limit() -> None:
    """core_tools 与引擎使用同一块数上限，避免两处漂移。"""
    assert core_tools.MAX_EDIT_BLOCKS == MAX_EDIT_BLOCKS
