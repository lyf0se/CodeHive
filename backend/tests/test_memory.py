from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.agents import memory


def _write_memory(root: Path, lines: list[str]) -> Path:
    path = root / ".codehive" / "memory.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_read_entries_parses_dated_and_plain_lines(tmp_path: Path) -> None:
    _write_memory(
        tmp_path,
        ["- 2026-10-30: 用中文回复", "* 不要自动提交", "", "普通文本不算记忆"],
    )

    assert memory.read_entries(tmp_path / ".codehive" / "memory.md") == [
        "用中文回复",
        "不要自动提交",
    ]


def test_append_memory_writes_dated_entry(tmp_path: Path) -> None:
    path = memory.append_memory(tmp_path, "  接口   用 SSE  ")

    assert path.is_file()
    assert "接口 用 SSE" in path.read_text(encoding="utf-8")
    assert (tmp_path / ".codehive" / "cache" / "memory.json").is_file()


def test_needs_consolidation_by_entry_count(tmp_path: Path) -> None:
    _write_memory(tmp_path, [f"- 2026-10-30: 条目 {index}" for index in range(5)])
    assert memory.needs_consolidation(tmp_path) is False

    _write_memory(tmp_path, [f"- 2026-10-30: 条目 {index}" for index in range(20)])
    assert memory.needs_consolidation(tmp_path) is True


@pytest.mark.asyncio
async def test_consolidate_dedupes_without_llm(tmp_path: Path) -> None:
    _write_memory(
        tmp_path,
        [
            "- 2026-10-30: 用中文回复",
            "- 2026-10-31: 用中文回复",
            "- 2026-10-31: 参考 docs/15 的约定",
        ],
    )

    result = await memory.consolidate(tmp_path, None, force=True)

    assert result.used_llm is False
    assert result.before == 3
    assert result.after == 2
    assert result.changed is True
    assert "参考 docs/15 的约定" in result.text


@pytest.mark.asyncio
async def test_consolidate_uses_llm_when_configured(tmp_path: Path) -> None:
    _write_memory(
        tmp_path,
        [
            "- 2026-10-30: 用中文回复",
            "- 2026-10-30: 用户是本科生",
            "- 2026-10-30: 提交信息用英文",
        ],
    )

    class FakeGateway:
        configured = True

        async def complete(self, messages, **kwargs):
            return SimpleNamespace(
                content="- 用中文回复\n- 用户是本科生\n- 提交信息用英文"
            )

    result = await memory.consolidate(tmp_path, FakeGateway(), force=True)

    assert result.used_llm is True
    assert result.after == 3
    assert "用户是本科生" in result.text


@pytest.mark.asyncio
async def test_consolidate_keeps_entries_when_llm_fails(tmp_path: Path) -> None:
    _write_memory(tmp_path, ["- 2026-10-30: 甲", "- 2026-10-30: 乙", "- 2026-10-30: 丙"])

    class BrokenGateway:
        configured = True

        async def complete(self, messages, **kwargs):
            raise RuntimeError("boom")

    result = await memory.consolidate(tmp_path, BrokenGateway(), force=True)

    assert result.used_llm is False
    assert result.after == 3
    assert any("LLM 整理失败" in note for note in result.notes)


@pytest.mark.asyncio
async def test_consolidate_respects_threshold_without_force(tmp_path: Path) -> None:
    _write_memory(tmp_path, ["- 2026-10-30: 只有一条"])

    result = await memory.consolidate(tmp_path, None)

    assert result.changed is False
    assert result.notes == ["未达到整理阈值"]


@pytest.mark.asyncio
async def test_consolidate_handles_empty_memory(tmp_path: Path) -> None:
    result = await memory.consolidate(tmp_path, None, force=True)

    assert result.before == 0
    assert result.changed is False


@pytest.mark.asyncio
async def test_consolidate_all_covers_project_and_global(tmp_path, monkeypatch) -> None:
    home = tmp_path / "home"
    (home / ".codehive").mkdir(parents=True)
    (home / ".codehive" / "memory.md").write_text(
        "- 2026-01-01: 全局偏好\n- 2026-01-01: 全局偏好\n", encoding="utf-8"
    )
    monkeypatch.setattr(Path, "home", lambda: home)
    _write_memory(tmp_path, ["- 2026-01-01: 项目事实", "- 2026-01-01: 项目事实"])

    results = await memory.consolidate_all(tmp_path, None, force=True)

    assert results["project"].before == 2
    assert results["project"].after == 1
    assert results["global"].before == 2
    assert results["global"].after == 1
    assert "全局偏好" in (home / ".codehive" / "memory.md").read_text(encoding="utf-8")
