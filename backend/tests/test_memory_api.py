from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete

from app.agents import memory_store
from app.agents.memory import MemoryDraft
from app.api.memory import (
    MemoryEntryCreate,
    MemoryEntryUpdate,
    MemorySearchIn,
    archive_memory_entry,
    create_memory_entry,
    delete_memory_entry,
    list_memory_entries,
    reflect_memory,
    search_memory_entries,
    update_memory_entry,
)
from app.models.memory import MemoryEntry

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_create_list_update_archive_and_delete_memory(
    db_session, workspace
) -> None:
    created = await create_memory_entry(
        workspace.id,
        MemoryEntryCreate(
            kind="decision",
            title="接口统一使用 SSE",
            content="聊天接口使用 SSE。",
            files=["backend/app/api/chat.py"],
            pinned=True,
        ),
        db=db_session,
    )

    assert created.kind == "decision"
    assert created.pinned is True

    listed = await list_memory_entries(
        workspace.id,
        query="",
        kind="decision",
        scope="project",
        pinned=True,
        limit=10,
        offset=0,
        db=db_session,
    )

    assert listed.total == 1
    assert listed.items[0].id == created.id

    updated = await update_memory_entry(
        workspace.id,
        created.id,
        MemoryEntryUpdate(
            title="接口统一用 SSE",
            files=["backend/app/api/chat.py", "backend/app/services/chat_service.py"],
            tags=["api", "streaming"],
            importance=5,
            pinned=False,
        ),
        db=db_session,
    )

    assert updated.title == "接口统一用 SSE"
    assert updated.importance == 5
    assert updated.pinned is False
    assert updated.tags == ["api", "streaming"]
    assert len(updated.files) == 2

    archived = await archive_memory_entry(
        workspace.id, created.id, hard=False, db=db_session
    )

    assert archived.archived is True
    listed_after = await list_memory_entries(
        workspace.id,
        query="",
        kind=None,
        scope=None,
        pinned=None,
        limit=10,
        offset=0,
        db=db_session,
    )
    assert listed_after.total == 0

    deleted = await delete_memory_entry(
        workspace.id, created.id, hard=True, db=db_session
    )

    assert deleted.deleted is True
    assert await db_session.get(MemoryEntry, created.id) is None


async def test_create_memory_entry_can_skip_dedupe(db_session, workspace) -> None:
    first = await create_memory_entry(
        workspace.id,
        MemoryEntryCreate(kind="fact", title="同题", content="旧内容。"),
        db=db_session,
    )
    second = await create_memory_entry(
        workspace.id,
        MemoryEntryCreate(
            kind="fact", title="同题", content="新内容。", dedupe=False
        ),
        db=db_session,
    )

    assert first.id != second.id


async def test_global_pinned_memory_promotes_global_core(
    db_session, workspace, monkeypatch, tmp_path
) -> None:
    global_path = tmp_path / "home" / ".codehive" / "memory.md"
    monkeypatch.setattr(memory_store, "global_memory_path", lambda: global_path)

    entry = await create_memory_entry(
        workspace.id,
        MemoryEntryCreate(
            kind="constraint",
            title="全局约束",
            content="始终使用中文。",
            scope="global",
            pinned=True,
        ),
        db=db_session,
    )

    text = global_path.read_text(encoding="utf-8")
    assert "全局约束" in text

    await db_session.execute(
        delete(MemoryEntry).where(MemoryEntry.id == entry.id)
    )
    await db_session.commit()


async def test_search_memory_entries_returns_index(db_session, workspace) -> None:
    entry = await create_memory_entry(
        workspace.id,
        MemoryEntryCreate(
            kind="decision",
            title="接口统一使用 SSE",
            content="聊天接口使用 SSE。",
        ),
        db=db_session,
    )

    result = await search_memory_entries(
        workspace.id,
        MemorySearchIn(query="接口", kind="decision", limit=5),
        db=db_session,
    )

    assert [item.id for item in result.items] == [entry.id]
    assert "接口统一使用 SSE" in result.index
    assert "聊天接口使用 SSE" not in result.index


async def test_reflect_memory_merges_conflicts_and_throttles(
    db_session, workspace, monkeypatch, tmp_path
) -> None:
    global_path = tmp_path / "home" / ".codehive" / "memory.md"
    monkeypatch.setattr(memory_store, "global_memory_path", lambda: global_path)
    old = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="decision", title="接口方案", content="旧方案。"),
        dedupe=False,
    )
    new = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="decision", title="接口方案", content="新方案。"),
        dedupe=False,
    )
    now = datetime.now(timezone.utc)
    old.created_at = now - timedelta(days=1)
    new.created_at = now
    await db_session.commit()

    result = await reflect_memory(workspace.id, force=True, db=db_session)

    assert result.skipped is False
    assert result.superseded >= 1
    active = await memory_store.list_entries(db_session, workspace.id)
    assert len(active) == 1
    assert active[0].content == "新方案。"

    throttled = await reflect_memory(workspace.id, force=False, db=db_session)
    assert throttled.skipped is True
