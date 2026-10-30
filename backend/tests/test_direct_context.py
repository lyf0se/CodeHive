from __future__ import annotations

from pathlib import Path

from app.agents.direct_context import build_direct_context


def test_build_direct_context_reads_supported_files(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("def alpha():\n    return 1\n", encoding="utf-8")
    (tmp_path / "B.java").write_text("class B {}\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("ignored\n", encoding="utf-8")

    citations, context = build_direct_context(tmp_path)

    assert [item["path"] for item in citations] == ["B.java", "a.py"]
    assert citations[0]["start_line"] == 1
    assert citations[1]["end_line"] == 3
    assert "class B" in context
    assert "def alpha()" in context
    assert "notes.txt" not in context


def test_build_direct_context_stops_at_char_budget(tmp_path: Path) -> None:
    (tmp_path / "big.py").write_text("x = 1\n" * 100, encoding="utf-8")
    (tmp_path / "small.py").write_text("y = 2\n" * 20, encoding="utf-8")

    citations, _ = build_direct_context(tmp_path, max_chars=700)

    assert [item["path"] for item in citations] == ["big.py"]
