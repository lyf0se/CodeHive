from __future__ import annotations

from datetime import date, datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

from app.memory.memory import CoreMemoryEntry
from app.memory.memory_store import (
    compose_core_memory,
    content_hash,
    render_memory_index,
)


def test_content_hash_normalizes_whitespace() -> None:
    assert content_hash("  接口  ", " 使用   SSE ") == content_hash("接口", "使用 SSE")


def test_render_memory_index_contains_only_index_fields() -> None:
    entry = SimpleNamespace(
        id=uuid4(),
        kind="decision",
        title="接口统一使用 SSE",
        created_at=datetime(2026, 10, 30, tzinfo=timezone.utc),
        files=["backend/app/api/chat.py"],
        content="完整内容不应出现在索引里",
    )

    text = render_memory_index([entry])

    assert "接口统一使用 SSE" in text
    assert "backend/app/api/chat.py" in text
    assert "完整内容不应出现在索引里" not in text
    assert entry.id.hex[:8] in text


def test_render_memory_index_respects_budget() -> None:
    entries = [
        SimpleNamespace(
            id=uuid4(),
            kind="fact",
            title=f"条目 {index} " + "长" * 50,
            created_at=datetime.now(timezone.utc),
            files=[],
        )
        for index in range(20)
    ]

    text = render_memory_index(entries, max_chars=200)

    assert len(text) <= 200


def test_compose_core_memory_preserves_manual_lines_and_replaces_auto_block() -> None:
    manual = "- 2026-10-01: 手工偏好\n"
    entries = [
        CoreMemoryEntry(id=uuid4(), title="自动偏好", created_at=date(2026, 10, 30)),
    ]

    text = compose_core_memory(manual, entries, limit=4000)

    assert "手工偏好" in text
    assert "自动偏好" in text
    assert text.count("<!-- codehive:auto:start -->") == 1
    assert text.index("手工偏好") < text.index("codehive:auto:start")

    replaced = compose_core_memory(text, entries, limit=4000)

    assert replaced.count("自动偏好") == 1


def test_compose_core_memory_dedupes_manual_and_auto() -> None:
    manual = "- 2026-10-01: 自动偏好\n"
    entries = [CoreMemoryEntry(id=uuid4(), title="自动偏好", created_at=date(2026, 10, 30))]

    text = compose_core_memory(manual, entries, limit=4000)

    assert text.count("自动偏好") == 1
    assert "codehive:auto:start" not in text


def test_compose_core_memory_respects_limit_and_keeps_manual() -> None:
    manual = "- 2026-10-01: " + "手" * 100 + "\n"
    entries = [
        CoreMemoryEntry(
            id=uuid4(),
            title="自动" + "长" * 100,
            created_at=date(2026, 10, 30),
        )
    ]

    text = compose_core_memory(manual, entries, limit=120)

    assert "手" * 100 in text
    assert "自动" not in text
    assert len(text) <= 120
