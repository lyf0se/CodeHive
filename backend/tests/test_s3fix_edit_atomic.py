"""S3 二次审查修复：edit_file 非 UTF-8 防护、多块体积/重叠校验与原子落盘测试。"""

from __future__ import annotations

import asyncio
import json
import os
import stat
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


# ---------------------------------------------------------------------------
# R4-P0-3：Level 3 缩进替换必须在物化前完成数学体积预检
# ---------------------------------------------------------------------------


def test_indent_level_precheck_rejects_huge_expansion_without_oom() -> None:
    # 10,000 个缩进归一命中 × 4 MiB new_string：旧实现会在预检前物化约 40 GB
    content = "  value = 1\n" * 10_000
    huge_new = "  x = 1\n" + ("y" * (4 * 1024 * 1024))
    started = time.perf_counter()
    with pytest.raises(EditMatchError) as exc_info:
        apply_edits(
            content,
            [{"old_string": "    value = 1", "new_string": huge_new, "replace_all": True}],
            path="oom.txt",
        )
    elapsed = time.perf_counter() - started

    assert exc_info.value.reason == "content_too_large"
    assert "5 MiB" in str(exc_info.value)
    # 预检是 O(命中数) 的纯计算，必须在合理时间内完成而不是先分配巨大字符串
    assert elapsed < 10, f"Level 3 预检耗时过长（{elapsed:.2f}s），可能仍在物化替换结果"


def test_indent_level_allows_exactly_10000_small_hits() -> None:
    # 命中数恰好等于上限（非超过）时仍应正常完成，且按目标真实缩进回写
    content = "  value = 1\n" * 10_000
    updated = apply_edits(
        content,
        [{"old_string": "    value = 1", "new_string": "    value = 2", "replace_all": True}],
        path="indent_boundary.txt",
    )
    assert updated == "  value = 2\n" * 10_000


def test_apply_edits_honors_custom_max_bytes_on_exact_match() -> None:
    with pytest.raises(EditMatchError) as exc_info:
        apply_edits(
            "alpha\n",
            [{"old_string": "alpha", "new_string": "b" * 100}],
            path="custom.txt",
            max_bytes=50,
        )
    assert exc_info.value.reason == "content_too_large"
    # 报错信息必须反映调用方传入的自定义上限，而不是始终写死 5 MiB
    assert "50 bytes" in str(exc_info.value)

    assert (
        apply_edits(
            "alpha\n",
            [{"old_string": "alpha", "new_string": "b" * 10}],
            path="custom.txt",
            max_bytes=50,
        )
        == "b" * 10 + "\n"
    )


def test_apply_edits_honors_custom_max_bytes_on_line_window() -> None:
    # Level 2（忽略行尾空白）路径同样不能忽略自定义上限
    with pytest.raises(EditMatchError) as exc_info:
        apply_edits(
            "value = 1  \n" * 10,
            [{"old_string": "value = 1\n", "new_string": "z" * 50 + "\n", "replace_all": True}],
            path="custom_lines.txt",
            max_bytes=200,
        )
    assert exc_info.value.reason == "content_too_large"
    assert "200 bytes" in str(exc_info.value)


# ---------------------------------------------------------------------------
# R4-P1-9：两阶段定位——四类级联/漂移逃逸必须被消除
# ---------------------------------------------------------------------------


def test_apply_edits_rejects_cross_boundary_cascade() -> None:
    # 第二块 old_string 在原文另一处命中（通过前置校验），第一块替换后又会
    # 在边界拼接出第二个命中；串行 replace_all 会把第一块的新文本一并改写。
    updated = apply_edits(
        "XYZdef keep\nabcdef tail\n",
        [
            {"old_string": "abc", "new_string": "XYZ"},
            {"old_string": "XYZdef", "new_string": "done", "replace_all": True},
        ],
        path="cascade_boundary.txt",
    )
    assert updated == "done keep\nXYZdef tail\n"


def test_apply_edits_rejects_smart_quote_cascade() -> None:
    # 第一块经 Unicode 归一写入 ASCII 文本，与后续原文拼接后形成第二块的跨行 old_string
    updated = apply_edits(
        '"one"\nnext keep\nvalue = “one”\nnext tail\n',
        [
            {"old_string": 'value = "one"', "new_string": 'flag = "one"'},
            {"old_string": '"one"\nnext', "new_string": "REPLACED", "replace_all": True},
        ],
        path="cascade_unicode.txt",
    )
    assert updated == 'REPLACED keep\nflag = "one"\nnext tail\n'


def test_apply_edits_rejects_bom_cascade_asymmetry() -> None:
    # 第一块在文件中段插入 BOM，与后续原文拼接出第二块含 BOM 的跨行 old_string
    updated = apply_edits(
        "zz\n﻿beta\nnext\nalpha\nnext\n",
        [
            {"old_string": "alpha", "new_string": "﻿beta"},
            {"old_string": "﻿beta\nnext", "new_string": "done", "replace_all": True},
        ],
        path="cascade_bom.txt",
    )
    assert updated == "zz\ndone\n﻿beta\nnext\n"


def test_apply_edits_keeps_single_bom_across_blocks() -> None:
    updated = apply_edits(
        "﻿a = 1\nb = 2\n",
        [
            {"old_string": "a = 1", "new_string": "﻿A = 1"},
            {"old_string": "b = 2", "new_string": "B = 2"},
        ],
        path="bom_multi.txt",
    )
    assert updated == "﻿A = 1\nB = 2\n"


def test_apply_edits_uses_original_eol_for_all_blocks() -> None:
    # 第一块删除 CRLF 后若重新检测换行风格会漂移为 LF；统一按原文 CRLF 归一回写
    updated = apply_edits(
        "a\r\nb\r\nc\n",
        [
            {"old_string": "a\r\nb\r\n", "new_string": "ab"},
            {"old_string": "c", "new_string": "x\ny"},
        ],
        path="mixed_eol.txt",
    )
    assert updated == "abx\r\ny\n"


def test_apply_edits_single_block_ambiguity_still_rejected() -> None:
    with pytest.raises(EditMatchError) as exc_info:
        apply_edits("a\na\n", [{"old_string": "a", "new_string": "b"}], path="amb.txt")
    assert exc_info.value.reason == "multiple_exact_matches"
    assert "replace_all=True" in str(exc_info.value)


def test_find_edit_spans_level3_normalized_requires_equal_line_counts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # 构造长度不变但会改变行数的归一映射，验证 Level 3 归一的行数相等守卫
    real_normalize = file_editing._normalize_for_match

    def fake_normalize(text: str) -> str:
        # 长度不变（1 对 1）但会把 "X" 变成换行，从而改变归一后的行数
        return real_normalize(text).replace("X", "\n")

    monkeypatch.setattr(file_editing, "_normalize_for_match", fake_normalize)
    with pytest.raises(EditMatchError) as exc_info:
        file_editing._find_edit_spans("aXz\n", "    z", path="lines.txt")
    assert exc_info.value.reason == "not_found"


# ---------------------------------------------------------------------------
# R4-P1-9：Windows 原子写健壮性（重试 / 只读临时文件 / 长文件名 / umask）
# ---------------------------------------------------------------------------


def test_atomic_write_bytes_retries_transient_replace_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "retry.txt"
    target.write_bytes(b"old\n")
    real_replace = file_editing.os.replace
    attempts = {"count": 0}

    def flaky_replace(src: object, dst: object) -> None:
        attempts["count"] += 1
        if attempts["count"] <= 2:
            error = OSError("sharing violation")
            error.winerror = 32  # type: ignore[attr-defined]
            raise error
        real_replace(src, dst)

    monkeypatch.setattr(file_editing.os, "replace", flaky_replace)
    atomic_write_bytes(target, b"new\n")

    assert attempts["count"] == 3
    assert target.read_bytes() == b"new\n"


def test_atomic_write_bytes_cleans_readonly_temp_on_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "readonly.txt"
    target.write_bytes(b"old\n")

    def fail_and_freeze(src: object, dst: object) -> None:
        # 模拟 Windows 只读目标：临时文件被同步为只读，直接 unlink 会失败
        os.chmod(str(src), stat.S_IREAD)
        raise OSError("replace failed")

    monkeypatch.setattr(file_editing.os, "replace", fail_and_freeze)
    with pytest.raises(OSError):
        atomic_write_bytes(target, b"new\n")

    assert target.read_bytes() == b"old\n"
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


def test_temp_prefix_truncates_long_basenames() -> None:
    prefix = file_editing._temp_prefix("x" * 300 + ".py")
    assert len(os.fsencode(prefix)) <= file_editing._TEMP_PREFIX_BYTE_BUDGET
    assert prefix.startswith(".") and prefix.endswith(".")
    assert file_editing._temp_prefix("a.txt") == ".a.txt."


def test_atomic_write_bytes_supports_long_file_names(tmp_path: Path) -> None:
    target = tmp_path / ("n" * 120 + ".txt")
    target.write_bytes(b"old\n")

    atomic_write_bytes(target, b"new\n")

    assert target.read_bytes() == b"new\n"
    assert [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []


@pytest.mark.skipif(
    os.name == "nt", reason="Windows 的 os.chmod 只切换只读位，无法验证 umask 权限位"
)
def test_atomic_write_bytes_new_file_respects_umask(tmp_path: Path) -> None:
    target = tmp_path / "umask.txt"
    previous = os.umask(0o077)
    try:
        atomic_write_bytes(target, b"x\n")
    finally:
        os.umask(previous)

    assert stat.S_IMODE(target.stat().st_mode) == 0o600


# ---------------------------------------------------------------------------
# R4-P1-9：apply_patch / write_file 边界防护
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_star_patch_rejects_binary_target(tmp_path: Path) -> None:
    target = tmp_path / "bin.dat"
    original = b"\x00\x01binary\n"
    target.write_bytes(original)
    patch_text = "*** Begin Patch\n*** Update File: bin.dat\n@@\n-binary\n+BINARY\n*** End Patch"

    result = (
        await _patch_registry()
        .get("apply_patch")
        .execute(  # type: ignore[union-attr]
            {"patch": patch_text}, _ctx_for(tmp_path)
        )
    )

    assert result.is_error
    assert "binary" in result.content
    assert target.read_bytes() == original


@pytest.mark.asyncio
async def test_star_patch_rejects_oversized_target(tmp_path: Path) -> None:
    target = tmp_path / "big.txt"
    limit = 5 * 1024 * 1024
    target.write_bytes(b"a" * (limit + 1))
    patch_text = "*** Begin Patch\n*** Update File: big.txt\n@@\n-a\n+b\n*** End Patch"

    result = (
        await _patch_registry()
        .get("apply_patch")
        .execute(  # type: ignore[union-attr]
            {"patch": patch_text}, _ctx_for(tmp_path)
        )
    )

    assert result.is_error
    assert "5 MiB" in result.content
    assert target.stat().st_size == limit + 1


@pytest.mark.asyncio
async def test_write_file_rechecks_limit_after_crlf_normalization(tmp_path: Path) -> None:
    limit = 5 * 1024 * 1024
    target = tmp_path / "crlf.txt"
    target.write_bytes(b"x\r\n")
    content = "a" * (limit - 100) + "\n" * 90
    # 归一前刚好低于上限，CRLF 归一后每个换行多 1 字节从而越过上限
    assert len(content.encode("utf-8")) <= limit
    assert len(content.replace("\n", "\r\n").encode("utf-8")) > limit

    result = (
        await _registry()
        .get("write_file")
        .execute(  # type: ignore[union-attr]
            {"path": "crlf.txt", "content": content}, _ctx(tmp_path)
        )
    )

    assert result.is_error
    assert "5 MiB" in result.content
    assert target.read_bytes() == b"x\r\n"


# ---------------------------------------------------------------------------
# 复审补充：删除“无末尾换行的最后一行”不得多留分隔换行
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("content", "old_string", "expected"),
    [
        # Level 2：最后一行带行尾空白，且文件无末尾换行
        ("x = 1\ny = 2   ", "y = 2\n", "x = 1"),
        # Level 2 + CRLF
        ("x = 1\r\ny = 2   ", "y = 2\n", "x = 1"),
        # Level 3：缩进归一命中最后一行（制表符缩进，避免被 Level 1 子串命中）
        ("x = 1\n\t    y = 2", "        y = 2", "x = 1"),
    ],
)
def test_apply_edits_delete_final_line_without_trailing_newline(
    content: str, old_string: str, expected: str
) -> None:
    updated = apply_edits(
        content,
        [{"old_string": old_string, "new_string": ""}],
        path="delete_final.txt",
    )

    assert updated == expected
    # 与单块旧引擎的按行数组重建结果必须完全一致
    assert file_editing.fuzzy_replace(content, old_string, "", path="delete_final.txt") == expected


@pytest.mark.parametrize("separator", ["\n", "\r\n"])
def test_apply_edits_multi_block_delete_final_line_without_trailing_newline(
    separator: str,
) -> None:
    content = f"a{separator}B   "
    updated = apply_edits(
        content,
        [
            {"old_string": "a", "new_string": "A"},
            {"old_string": "B\n", "new_string": ""},
        ],
        path="multi_delete_final.txt",
    )

    assert updated == "A"


def test_apply_edits_still_keeps_separator_for_middle_line_deletion() -> None:
    # 删除中间行时窗口本身包含尾部换行，不应触发前移逻辑
    assert (
        apply_edits("a\nb\nc", [{"old_string": "b\n", "new_string": ""}], path="mid.txt") == "a\nc"
    )


# ---------------------------------------------------------------------------
# 复审补充：fuzzy_replace 未显式传 max_bytes 时也必须关闭 Level 3 OOM 路径
# ---------------------------------------------------------------------------


def test_fuzzy_replace_without_max_bytes_still_guards_level3_oom() -> None:
    content = "  value = 1\n" * 10_000
    huge_new = "  x = 1\n" + ("y" * (4 * 1024 * 1024))
    started = time.perf_counter()
    with pytest.raises(EditMatchError) as exc_info:
        file_editing.fuzzy_replace(
            content,
            "    value = 1",
            huge_new,
            replace_all=True,
            path="oom_default_limit.txt",
        )
    elapsed = time.perf_counter() - started

    assert exc_info.value.reason == "content_too_large"
    assert "5 MiB" in str(exc_info.value)
    assert elapsed < 10, f"默认上限下 Level 3 预检耗时过长（{elapsed:.2f}s）"
