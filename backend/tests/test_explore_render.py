from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from app.kb.explore import (
    SourceBlock,
    _drop_covered,
    _not_found_context,
    _numbered,
    _query_identifiers,
    _query_paths,
    _render,
    _render_block,
)


def test_numbered_lines_and_clamping() -> None:
    body, start, end = _numbered(["a", "b", "c"], 2, 99)

    assert body == "2\tb\n3\tc"
    assert (start, end) == (2, 3)


def test_render_full_symbol_block() -> None:
    symbol = SimpleNamespace(
        name="login",
        kind="method",
        start_line=2,
        end_line=3,
        signature="def login(self):",
    )
    block = SourceBlock(
        symbol=symbol,
        path="app/auth.py",
        start_line=2,
        end_line=3,
        score=100,
        full=True,
        title="login (method)",
    )

    text, start, end = _render_block(
        block, ["import os", "def login(self):", "    return 1"]
    )

    assert "app/auth.py:2-3" in text
    assert "2\tdef login(self):" in text
    assert "3\t    return 1" in text
    assert "```python" in text
    assert (start, end) == (2, 3)


def test_render_signature_only_block() -> None:
    symbol = SimpleNamespace(
        name="login",
        kind="method",
        start_line=2,
        end_line=3,
        signature="def login(self):",
    )
    block = SourceBlock(
        symbol=symbol,
        path="app/auth.py",
        start_line=2,
        end_line=3,
        score=30,
        full=False,
        title="login (method)",
    )

    text, start, end = _render_block(
        block, ["import os", "def login(self):", "    return 1"]
    )

    assert "仅签名" in text
    assert "2\tdef login(self):" in text
    assert "return 1" not in text
    assert (start, end) == (2, 2)


def test_drop_covered_keeps_only_outer_full_block() -> None:
    symbol = SimpleNamespace(name="Service", kind="class", start_line=1, end_line=10)
    outer = SourceBlock(
        symbol=symbol,
        path="app/service.py",
        start_line=1,
        end_line=10,
        score=100,
        full=True,
        title="Service (class)",
    )
    inner = SourceBlock(
        symbol=SimpleNamespace(name="save", kind="method", start_line=2, end_line=4),
        path="app/service.py",
        start_line=2,
        end_line=4,
        score=80,
        full=True,
        title="save (method)",
    )

    assert _drop_covered([inner, outer]) == [outer]


def test_query_identifier_and_path_extraction() -> None:
    assert _query_identifiers("AuthService.login 在哪里实现？") == [
        "AuthService.login",
    ]
    assert _query_paths("见 backend/app/api/auth.py:18-30 和 docs/x.md") == [
        "backend/app/api/auth.py"
    ]
    assert _query_identifiers("登录逻辑") == []


def test_not_found_context_suggests_retry() -> None:
    text = _not_found_context("不存在", ["Foo.bar"])
    assert "未找到" in text
    assert "Foo.bar" in text


def test_render_truncates_whole_file_block_when_budget_is_small(tmp_path: Path) -> None:
    target = tmp_path / "app" / "big.py"
    target.parent.mkdir()
    target.write_text("\n".join(f"line {index}" for index in range(80)) + "\n", encoding="utf-8")
    block = SourceBlock(
        symbol=None,
        path="app/big.py",
        start_line=1,
        end_line=80,
        score=50,
        full=True,
        title="检索命中片段",
    )

    context, citations, omitted, truncated = _render(
        query="big",
        blocks=[block],
        root=tmp_path,
        lines_cache={},
        budget_chars=120,
        include_source=True,
        path_edges=[],
        path_note="",
        symbols={},
        paths={},
        impact="",
    )

    assert truncated is True
    assert omitted == ["app/big.py"]
    assert citations == []
    assert "输出已按预算截断" in context
