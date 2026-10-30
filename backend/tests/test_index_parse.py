from __future__ import annotations

from app.services.index_service import _parse_source


def test_parse_source_builds_ast_chunks() -> None:
    source = "def alpha() -> int:\n    return 1\n"

    parsed, chunks = _parse_source("app/alpha.py", source, "ast")

    assert parsed.symbols
    assert chunks
    assert all(chunk.kind != "window" for chunk in chunks)


def test_parse_source_builds_window_chunks() -> None:
    source = "\n".join(f"line {index}" for index in range(120)) + "\n"

    _, chunks = _parse_source("app/window.py", source, "window")

    assert len(chunks) >= 2
    assert all(chunk.kind == "window" for chunk in chunks)
    assert chunks[0].start_line == 1
