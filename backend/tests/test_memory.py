from __future__ import annotations

from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.agents import memory


def _write_memory(root: Path, lines: list[str]) -> Path:
    path = root / ".codehive" / "memory.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_load_memory_keeps_global_entries_when_project_is_long(tmp_path: Path) -> None:
    _write_memory(tmp_path, [f"- 2026-10-30: {'项' * 100}" for _ in range(38)])
    global_path = tmp_path / "home" / ".codehive" / "memory.md"
    global_path.parent.mkdir(parents=True)
    global_path.write_text("- 2026-10-30: 全局偏好不能丢\n", encoding="utf-8")

    from app.agents import memory as memory_module

    original = memory_module.global_memory_path
    memory_module.global_memory_path = lambda: global_path
    try:
        text = memory_module.load_memory(tmp_path)
    finally:
        memory_module.global_memory_path = original

    assert "全局偏好不能丢" in text
    assert len(text) <= memory_module.MEMORY_LIMIT


def test_append_memory_supports_global_scope(tmp_path: Path, monkeypatch) -> None:
    global_path = tmp_path / "home" / ".codehive" / "memory.md"
    monkeypatch.setattr(memory, "global_memory_path", lambda: global_path)

    path = memory.append_memory(tmp_path, "全局偏好", scope="global")

    assert path == global_path
    assert "全局偏好" in global_path.read_text(encoding="utf-8")
    assert not (tmp_path / ".codehive" / "memory.md").exists()


def test_read_entries_can_include_auto_block(tmp_path: Path) -> None:
    path = _write_memory(
        tmp_path,
        [
            "- 2026-10-01: 手工条目",
            memory.CORE_AUTO_START,
            "- 2026-10-30: 自动条目",
            memory.CORE_AUTO_END,
        ],
    )

    assert memory.read_entries(path) == ["手工条目"]
    assert memory.read_entries(path, include_auto=True) == ["手工条目", "自动条目"]


def test_write_entries_preserves_auto_block(tmp_path: Path) -> None:
    path = _write_memory(
        tmp_path,
        [
            "- 2026-10-01: 手工条目",
            memory.CORE_AUTO_START,
            "- 2026-10-30: 自动条目",
            memory.CORE_AUTO_END,
        ],
    )

    memory.write_entries(path, ["手工条目", "新条目"])

    text = path.read_text(encoding="utf-8")
    assert memory.CORE_AUTO_START in text
    assert "自动条目" in text
    assert "- 2026-10-01: 手工条目" in text
    assert "新条目" in text


def test_write_entries_preserves_original_dates(tmp_path: Path) -> None:
    path = _write_memory(
        tmp_path,
        ["- 2026-10-01: 旧条目", "- 2026-10-02: 另一条"],
    )

    memory.write_entries(path, ["旧条目", "另一条", "新条目"])

    text = path.read_text(encoding="utf-8")
    assert "- 2026-10-01: 旧条目" in text
    assert "- 2026-10-02: 另一条" in text
    assert text.count(date.today().isoformat()) == 1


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
