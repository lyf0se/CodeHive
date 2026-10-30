from __future__ import annotations

from pathlib import Path

import pytest

from app.agents.chat_tools import run_builtin


@pytest.mark.asyncio
async def test_read_file_accepts_line_aliases(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("a\nb\nc\nd\n", encoding="utf-8")

    result, citations = await run_builtin(
        "read_file",
        {"path": "app.py", "start_line": 2, "end_line": 3},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )

    assert result["ok"] is True
    assert (result["start"], result["end"]) == (2, 3)
    assert "b" in result["content"] and "d" not in result["content"]
    assert citations == []


@pytest.mark.asyncio
async def test_read_file_blocks_path_escape(tmp_path: Path) -> None:
    result, _ = await run_builtin(
        "read_file",
        {"path": "../secret.txt"},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )

    assert result["ok"] is False


@pytest.mark.asyncio
async def test_todo_write_filters_empty_items() -> None:
    result, _ = await run_builtin(
        "todo_write",
        {"items": [{"content": "a"}, {"content": "b", "status": "completed"}, {"content": "  "}]},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=Path("."),
    )

    assert result["items"] == [
        {"content": "a", "status": "pending"},
        {"content": "b", "status": "completed"},
    ]


@pytest.mark.asyncio
async def test_remember_appends_to_memory(tmp_path: Path) -> None:
    result, _ = await run_builtin(
        "remember",
        {"text": "用户偏好中文回复"},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )

    assert result["ok"] is True
    memory = (tmp_path / ".codehive" / "memory.md").read_text(encoding="utf-8")
    assert "用户偏好中文回复" in memory
