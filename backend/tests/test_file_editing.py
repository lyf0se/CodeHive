"""Coding Agent 主力 edit_file 四级容错替换引擎测试套件。"""

from __future__ import annotations

import pytest

from app.agent.tools.file_editing import EditMatchError, fuzzy_replace


# ---------------------------------------------------------------------------
# Level 1：精确匹配
# ---------------------------------------------------------------------------


def test_level1_exact_unique_replace() -> None:
    content = "def greet(name: str) -> str:\n    return f'hi {name}'\n"
    updated = fuzzy_replace(
        content,
        "return f'hi {name}'",
        "return f'hello {name}'",
        path="greet.py",
    )
    assert updated == "def greet(name: str) -> str:\n    return f'hello {name}'\n"


def test_level1_multi_match_replace_all() -> None:
    content = "val = 1\nother = 2\nval = 1\n"
    updated = fuzzy_replace(content, "val = 1", "val = 99", replace_all=True, path="a.py")
    assert updated == "val = 99\nother = 2\nval = 99\n"


def test_level1_multi_match_raises_with_exact_candidate_lines() -> None:
    lines = [f"line_{i} = {i}" for i in range(1, 101)]
    for target_line in (12, 48, 95):
        lines[target_line - 1] = "target = compute()"
    content = "\n".join(lines) + "\n"

    with pytest.raises(EditMatchError) as exc_info:
        fuzzy_replace(content, "target = compute()", "target = 0", path="mod.py")

    exc = exc_info.value
    assert isinstance(exc, ValueError)
    assert exc.path == "mod.py"
    assert exc.candidate_lines == (12, 48, 95)
    assert "lines 12, 48, 95" in str(exc)
    assert "disambiguate" in str(exc)
    assert "replace_all=True" in str(exc)


def test_level1_multi_match_on_same_line_deduplicates_line_numbers() -> None:
    content = "x = token + token\n"
    with pytest.raises(EditMatchError) as exc_info:
        fuzzy_replace(content, "token", "value", path="inline.py")

    exc = exc_info.value
    assert exc.candidate_lines == (1,)
    assert "line 1" in str(exc)


# ---------------------------------------------------------------------------
# Level 2：忽略行尾空白匹配
# ---------------------------------------------------------------------------


def test_level2_trailing_whitespace_single_match_preserves_trailing_eol() -> None:
    # 末尾有换行符
    content_with_nl = "def calc():   \t\n    x = 1  \n    return x\t\n"
    updated = fuzzy_replace(
        content_with_nl,
        "def calc():\n    x = 1\n    return x",
        "def calc():\n    return 42",
        path="calc.py",
    )
    assert updated == "def calc():\n    return 42\n"

    # 末尾无换行符（保持不加换行符的习惯）
    content_no_nl = "def calc():   \n    x = 1\t\n    return x  "
    updated_no_nl = fuzzy_replace(
        content_no_nl,
        "def calc():\n    x = 1\n    return x",
        "def calc():\n    return 42\n",
        path="calc.py",
    )
    assert updated_no_nl == "def calc():\n    return 42"


def test_level2_trailing_whitespace_on_old_string_also_tolerated() -> None:
    content = "alpha = 1\nbeta = 2\n"
    updated = fuzzy_replace(
        content,
        "alpha = 1   \nbeta = 2\t",
        "alpha = 10\nbeta = 20",
        path="vars.py",
    )
    assert updated == "alpha = 10\nbeta = 20\n"


def test_level2_trailing_whitespace_multi_match_and_replace_all() -> None:
    content = "header\nitem = 1  \nitem = 1\t\nfooter\nitem = 1   \n"

    with pytest.raises(EditMatchError) as exc_info:
        fuzzy_replace(content, "item = 1\n", "item = 2\n", path="items.py")
    assert exc_info.value.candidate_lines == (2, 3, 5)
    assert "lines 2, 3, 5" in str(exc_info.value)

    updated = fuzzy_replace(
        content,
        "item = 1\n",
        "item = 2\n",
        replace_all=True,
        path="items.py",
    )
    assert updated == "header\nitem = 2\nitem = 2\nfooter\nitem = 2\n"


# ---------------------------------------------------------------------------
# Level 3：缩进与空白归一化匹配
# ---------------------------------------------------------------------------


def test_level3_under_indented_old_string_realigns_multiline_new_string() -> None:
    content = (
        "class Service:\n"
        "    def run(self, flag: bool) -> int:\n"
        "        x = 1\n"
        "        y = 2\n"
        "        return x + y\n"
    )
    # 模型少传了 8 空格缩进，且 new_string 含有内部缩进与空行
    old_string = "x = 1\ny = 2\nreturn x + y"
    new_string = "x = 10\nif flag:\n    y = 20\n\nreturn x + y"

    updated = fuzzy_replace(content, old_string, new_string, path="service.py")
    expected = (
        "class Service:\n"
        "    def run(self, flag: bool) -> int:\n"
        "        x = 10\n"
        "        if flag:\n"
        "            y = 20\n"
        "\n"
        "        return x + y\n"
    )
    assert updated == expected


def test_level3_over_indented_old_string_realigns_downward() -> None:
    content = (
        "def process(items):\n"
        "    total = 0\n"
        "    for item in items:\n"
        "        total += item\n"
        "    return total\n"
    )
    # 模型多传了 4 空格前导缩进（8 空格而非 4 空格）
    old_string = "        total = 0\n        for item in items:\n            total += item"
    new_string = (
        "        total = 1\n"
        "        for item in items:\n"
        "            if item > 0:\n"
        "                total += item\n"
        "\n"
        "        assert total >= 1"
    )

    updated = fuzzy_replace(content, old_string, new_string, path="proc.py")
    expected = (
        "def process(items):\n"
        "    total = 1\n"
        "    for item in items:\n"
        "        if item > 0:\n"
        "            total += item\n"
        "\n"
        "    assert total >= 1\n"
        "    return total\n"
    )
    assert updated == expected


def test_level3_replace_all_aligns_each_indent_depth_independently() -> None:
    content = (
        "def handler(cond: bool):\n"
        "    x = 1\n"
        "    y = 2\n"
        "    if cond:\n"
        "        x = 1\n"
        "        y = 2\n"
        "    return x + y\n"
    )
    old_string = "x = 1\ny = 2"
    new_string = "x = 10\nif x > 5:\n    y = 20"

    # replace_all=False 应报告两处不同缩进的候选行号
    with pytest.raises(EditMatchError) as exc_info:
        fuzzy_replace(content, old_string, new_string, path="handler.py")
    assert exc_info.value.candidate_lines == (2, 5)
    assert "lines 2, 5" in str(exc_info.value)

    # replace_all=True 应在 4 空格和 8 空格两处分别按各自真实缩进对齐替换
    updated = fuzzy_replace(content, old_string, new_string, replace_all=True, path="handler.py")
    expected = (
        "def handler(cond: bool):\n"
        "    x = 10\n"
        "    if x > 5:\n"
        "        y = 20\n"
        "    if cond:\n"
        "        x = 10\n"
        "        if x > 5:\n"
        "            y = 20\n"
        "    return x + y\n"
    )
    assert updated == expected


def test_level3_trims_surrounding_blank_lines_in_old_string() -> None:
    content = "def foo():\n    a = 1\n    b = 2\n    return a + b\n"
    old_string = "\n    a = 1\n    b = 2\n\n"
    new_string = "\n    a = 10\n    b = 20\n\n"

    updated = fuzzy_replace(content, old_string, new_string, path="foo.py")
    assert updated == "def foo():\n    a = 10\n    b = 20\n    return a + b\n"


def test_level3_handles_unindented_new_string_when_old_string_over_indented() -> None:
    content = "def f():\n    alpha = 1\n    beta = 2\n"
    old_string = "        alpha = 1\n        beta = 2"
    # new_string 未沿用 old_string 的 8 空格前缀，应安全对齐到目标的 4 空格而非截断代码
    new_string = "alpha = 10\nbeta = 20"

    updated = fuzzy_replace(content, old_string, new_string, path="f.py")
    assert updated == "def f():\n    alpha = 10\n    beta = 20\n"


def test_level3_whitespace_only_old_string_does_not_offset_match() -> None:
    content = "def f():\n    x = 1\n"
    with pytest.raises(EditMatchError) as exc_info:
        fuzzy_replace(content, "        \n        ", "    ", path="blank.py")
    assert exc_info.value.reason == "not_found"


def test_level3_single_line_over_indented_and_tab_indented_files() -> None:
    # 单行多传缩进容错
    content_spaces = "def f():\n    return 1\n"
    updated_spaces = fuzzy_replace(
        content_spaces,
        "        return 1",
        "        val = 42\n        return val",
        path="single.py",
    )
    assert updated_spaces == "def f():\n    val = 42\n    return val\n"

    # 制表符缩进文件被空格或无缩进 old_string 命中后保留制表符缩进
    content_tabs = "class A:\n\tdef m(self):\n\t\tx = 1\n\t\ty = 2\n"
    updated_tabs = fuzzy_replace(
        content_tabs,
        "    x = 1\n    y = 2",
        "    x = 10\n    if x:\n        y = 20",
        path="tabs.py",
    )
    assert updated_tabs == "class A:\n\tdef m(self):\n\t\tx = 10\n\t\tif x:\n\t\t    y = 20\n"


# ---------------------------------------------------------------------------
# Level 4：诊断式失败提示
# ---------------------------------------------------------------------------


def test_level4_not_found_returns_closest_snippet_with_line_range_and_context() -> None:
    content = (
        "# header comment\n"
        "def unrelated_one():\n"
        "    return 1\n"
        "\n"
        "def calculate_discount(price: float, rate: float) -> float:\n"
        "    discounted = price * (1.0 - rate)\n"
        "    if discounted < 0:\n"
        "        return 0.0\n"
        "    return round(discounted, 2)\n"
        "\n"
        "def unrelated_two():\n"
        "    return 2\n"
    )
    # 故意写错变量名和条件导致前 3 级均不匹配
    old_string = (
        "def calculate_discount(price: float, discount_rate: float) -> float:\n"
        "    final_price = price * (1.0 - discount_rate)\n"
        "    if final_price <= 0:\n"
        "        return 0.0\n"
        "    return round(final_price, 3)"
    )

    with pytest.raises(EditMatchError) as exc_info:
        fuzzy_replace(content, old_string, "pass", path="billing.py")

    exc = exc_info.value
    msg = str(exc)
    assert exc.path == "billing.py"
    assert exc.reason == "not_found"
    assert exc.candidate_lines == ()
    assert exc.closest_snippet != ""
    assert "lines 5-9" in msg
    assert "calculate_discount" in exc.closest_snippet
    # 确认包含上下文行（第 4 行空行与第 10-11 行）
    assert "unrelated_two" in exc.closest_snippet
    assert "read_file" in msg


def test_level4_low_similarity_omits_snippet_and_guides_reread() -> None:
    content = "def alpha():\n    return 1\n\ndef beta():\n    return 2\n"
    old_string = "completely_unrelated_symbol_xyz = quantum_entangle(999999)"

    with pytest.raises(EditMatchError) as exc_info:
        fuzzy_replace(content, old_string, "pass", path="other.py")

    exc = exc_info.value
    assert exc.closest_snippet == ""
    assert "no similar snippet found" in str(exc)
    assert "read_file" in str(exc)


def test_level4_long_closest_snippet_is_bounded_within_800_chars() -> None:
    long_line = "data_payload = '" + ("x" * 1000) + "'"
    content = f"def make_payload():\n    {long_line}\n    return data_payload\n"
    old_string = f"def make_payload():\n    {long_line}_typo\n    return data_payload"

    with pytest.raises(EditMatchError) as exc_info:
        fuzzy_replace(content, old_string, "pass", path="big_line.py")

    exc = exc_info.value
    assert exc.closest_snippet != ""
    assert len(exc.closest_snippet) <= 800
    assert "truncated" in exc.closest_snippet


def test_level4_empty_file_gives_clear_diagnostic() -> None:
    with pytest.raises(EditMatchError) as exc_info:
        fuzzy_replace("", "def missing():\n    pass", "pass", path="empty.py")

    exc = exc_info.value
    assert exc.closest_snippet == ""
    assert "empty" in str(exc)


def test_level4_large_file_candidate_scan_locates_close_match() -> None:
    lines = [f"def helper_{i}(): return {i}" for i in range(1, 520)]
    lines[478] = "def target_pipeline_step(payload):"
    lines[479] = "    cleaned = payload.strip()"
    lines[480] = "    return cleaned.upper()"
    content = "\n".join(lines) + "\n"

    old_string = "def target_pipeline_step(payload):\n    cleaned = payload.lstrip()\n    return cleaned.lower()"
    with pytest.raises(EditMatchError) as exc_info:
        fuzzy_replace(content, old_string, "pass", path="large.py")

    exc = exc_info.value
    assert "lines 479-481" in str(exc)
    assert "target_pipeline_step" in exc.closest_snippet


# ---------------------------------------------------------------------------
# CRLF 换行风格保持与边界条件
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("level", ["exact", "exact_lf_query", "trailing_ws", "indent"])
def test_crlf_line_endings_preserved_across_levels(level: str) -> None:
    if level == "exact":
        content = "def f():\r\n    return 1\r\n"
        updated = fuzzy_replace(content, "return 1", "x = 2\nreturn x", path="win.py")
        expected = "def f():\r\n    x = 2\r\nreturn x\r\n"
    elif level == "exact_lf_query":
        content = "def f():\r\n    a = 1\r\n    return a\r\n"
        updated = fuzzy_replace(
            content,
            "    a = 1\n    return a",
            "    a = 2\n    return a + 1",
            path="win.py",
        )
        expected = "def f():\r\n    a = 2\r\n    return a + 1\r\n"
    elif level == "trailing_ws":
        content = "def f():  \r\n    return 1\t\r\n"
        updated = fuzzy_replace(
            content,
            "def f():\n    return 1",
            "def f():\n    x = 2\n    return x",
            path="win.py",
        )
        expected = "def f():\r\n    x = 2\r\n    return x\r\n"
    else:
        content = "class C:\r\n    def f(self):\r\n        a = 1\r\n        return a\r\n"
        updated = fuzzy_replace(
            content,
            "a = 1\nreturn a",
            "a = 2\nb = 3\nreturn a + b",
            path="win.py",
        )
        expected = "class C:\r\n    def f(self):\r\n        a = 2\r\n        b = 3\r\n        return a + b\r\n"

    assert updated == expected
    # 确保不存在孤立的 \n
    assert "\n" not in updated.replace("\r\n", "")


def test_crlf_without_trailing_newline_preserved() -> None:
    content = "a = 1  \r\nb = 2"
    updated = fuzzy_replace(content, "a = 1\nb = 2", "a = 10\nb = 20", path="no_eol.py")
    assert updated == "a = 10\r\nb = 20"
    assert "\n" not in updated.replace("\r\n", "")


def test_empty_old_string_raises_value_error() -> None:
    with pytest.raises(ValueError, match="old_string cannot be empty"):
        fuzzy_replace("hello\n", "", "world", path="x.py")


def test_pure_deletion_across_levels() -> None:
    # Level 1 精确删除
    assert fuzzy_replace("a\nb\nc\n", "b\n", "", path="del1.py") == "a\nc\n"

    # Level 2 忽略行尾空白整行删除
    assert fuzzy_replace("a  \nb  \nc  \n", "b\n", "", path="del2.py") == "a  \nc  \n"

    # Level 3 缩进容错多行删除
    content = "def f():\n    keep = 1\n    drop_1 = 2\n    drop_2 = 3\n    return keep\n"
    updated = fuzzy_replace(content, "drop_1 = 2\ndrop_2 = 3", "", path="del3.py")
    assert updated == "def f():\n    keep = 1\n    return keep\n"

    # 全文件行删除时返回空串而非残留换行
    assert fuzzy_replace("only_line  \n", "only_line\n", "", path="del_all.py") == ""


@pytest.mark.asyncio
async def test_edit_file_best_effort_partial_apply_and_all_fail(tmp_path) -> None:
    """校验 edit_file 在 best_effort=False 原子回滚、best_effort=True 部分落盘、全失配拒写及重叠块跳过行为。"""
    import json
    from types import SimpleNamespace

    from app.agent.tools.core_tools import create_core_tools

    target = tmp_path / "scene.js"
    original = "const a = 1;\nconst b = 2;\nconst c = 3;\nconst d = 4;\n"
    target.write_text(original, encoding="utf-8")

    edit_tool = next(t for t in create_core_tools() if t.name == "edit_file")
    ctx = SimpleNamespace(workspace_root=str(tmp_path), conversation_id="conv-edit-be")

    # 1. best_effort=False：1 块失配导致整次失败，文件不变
    atomic_res = await edit_tool.execute(
        {
            "path": "scene.js",
            "edits": [
                {"old_string": "const a = 1;", "new_string": "const a = 10;"},
                {"old_string": "const missing = 999;", "new_string": "const missing = 0;"},
                {"old_string": "const c = 3;", "new_string": "const c = 30;"},
            ],
            "best_effort": False,
        },
        ctx,
    )
    assert atomic_res.is_error
    assert target.read_text(encoding="utf-8") == original

    # 2. best_effort=True：合法 2 块写入，跳过失配块并返回 failed_edits
    partial_res = await edit_tool.execute(
        {
            "path": "scene.js",
            "edits": [
                {"old_string": "const a = 1;", "new_string": "const a = 10;"},
                {"old_string": "const missing = 999;", "new_string": "const missing = 0;"},
                {"old_string": "const c = 3;", "new_string": "const c = 30;"},
            ],
            "best_effort": True,
        },
        ctx,
    )
    assert not partial_res.is_error
    partial_data = json.loads(partial_res.content)
    assert partial_data["partial"] is True
    assert partial_data["edits_applied"] == 2
    assert partial_data["applied_indices"] == [0, 2]
    assert len(partial_data["failed_edits"]) == 1
    assert partial_data["failed_edits"][0]["index"] == 1
    assert partial_data["failed_edits"][0]["reason"] == "not_found"
    assert target.read_text(encoding="utf-8") == (
        "const a = 10;\nconst b = 2;\nconst c = 30;\nconst d = 4;\n"
    )

    # 3. best_effort=True 且与已采纳块重叠：跳过重叠块并落盘合法块
    overlap_res = await edit_tool.execute(
        {
            "path": "scene.js",
            "edits": [
                {
                    "old_string": "const b = 2;\nconst c = 30;",
                    "new_string": "const b = 20;\nconst c = 300;",
                },
                {"old_string": "const b = 2;", "new_string": "const b = 999;"},
                {"old_string": "const d = 4;", "new_string": "const d = 40;"},
            ],
            "best_effort": True,
        },
        ctx,
    )
    assert not overlap_res.is_error
    overlap_data = json.loads(overlap_res.content)
    assert overlap_data["partial"] is True
    assert overlap_data["applied_indices"] == [0, 2]
    assert overlap_data["failed_edits"][0]["reason"] == "overlapping_edits"
    assert target.read_text(encoding="utf-8") == (
        "const a = 10;\nconst b = 20;\nconst c = 300;\nconst d = 40;\n"
    )

    # 4. best_effort=True 且全部失配：返回错误且磁盘不变
    all_fail_res = await edit_tool.execute(
        {
            "path": "scene.js",
            "edits": [
                {"old_string": "const x = 1;", "new_string": "const x = 2;"},
                {"old_string": "const y = 1;", "new_string": "const y = 2;"},
            ],
            "best_effort": True,
        },
        ctx,
    )
    assert all_fail_res.is_error
    assert target.read_text(encoding="utf-8") == (
        "const a = 10;\nconst b = 20;\nconst c = 300;\nconst d = 40;\n"
    )
