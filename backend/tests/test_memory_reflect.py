from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from app.agents import memory_reflect, memory_store
from app.agents.memory import MemoryDraft

pytestmark = pytest.mark.asyncio(loop_scope="session")


class SameEmbedder:
    name = "fake"

    async def embed(self, texts):
        return [[1.0] + [0.0] * 1023 for _ in texts]


async def test_reflect_merges_similar_entries(db_session, workspace) -> None:
    first = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(
            kind="fact",
            title="项目使用 FastAPI",
            content="后端使用 FastAPI。",
            files=["backend/app/main.py"],
        ),
        embedder=SameEmbedder(),
        dedupe=False,
    )
    second = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(
            kind="fact",
            title="后端框架是 FastAPI",
            content="服务端采用 FastAPI。",
            files=["backend/app/core/db.py"],
        ),
        embedder=SameEmbedder(),
        dedupe=False,
    )
    await db_session.commit()

    result = await memory_reflect.reflect_workspace(
        db_session, workspace.id, workspace.root_path
    )

    active = await memory_store.list_entries(db_session, workspace.id)
    await db_session.refresh(first)
    await db_session.refresh(second)

    assert result.superseded >= 1
    assert len(active) == 1
    assert active[0].id in {first.id, second.id}
    assert first.superseded_by or second.superseded_by


async def test_reflect_resolves_same_title_conflict(db_session, workspace) -> None:
    old = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="decision", title="接口方案", content="旧方案：WebSocket。"),
        dedupe=False,
    )
    new = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="decision", title="接口方案", content="新方案：SSE。"),
        dedupe=False,
    )
    now = datetime.now(timezone.utc)
    old.created_at = now - timedelta(days=1)
    new.created_at = now
    await db_session.commit()

    result = await memory_reflect.reflect_workspace(
        db_session, workspace.id, workspace.root_path
    )

    await db_session.refresh(old)
    await db_session.refresh(new)

    assert result.superseded >= 1
    assert old.superseded_by == new.id
    assert new.superseded_by is None
    assert new.content == "新方案：SSE。"


async def test_reflect_archives_low_value_old_entry(db_session, workspace) -> None:
    entry = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="fact", title="旧的低价值事实", content="可归档。"),
        dedupe=False,
    )
    entry.importance = 1
    entry.created_at = datetime.now(timezone.utc) - timedelta(days=400)
    await db_session.commit()

    result = await memory_reflect.reflect_workspace(
        db_session,
        workspace.id,
        workspace.root_path,
        retention_days=30,
    )

    await db_session.refresh(entry)

    assert result.archived >= 1
    assert entry.archived_at is not None


async def test_reflect_promotes_high_value_entry_to_core(db_session, workspace) -> None:
    """操作员来源的高价值条目按使用度晋升；模型/自动抽取来源不得进 core。"""
    user_entry = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="constraint", title="必须使用中文回复", content="始终用中文。"),
        source="user",
        dedupe=False,
    )
    user_entry.importance = 5
    user_entry.use_count = 3
    auto_entry = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="constraint", title="自动抽取的高价值观察", content="auto text"),
        source="auto",
        dedupe=False,
    )
    auto_entry.importance = 5
    auto_entry.use_count = 3
    await db_session.commit()

    result = await memory_reflect.reflect_workspace(
        db_session, workspace.id, workspace.root_path
    )

    text = (Path(workspace.root_path) / ".codehive" / "memory.md").read_text(
        encoding="utf-8"
    )
    assert result.promoted >= 1
    assert "必须使用中文回复" in text
    assert "auto text" not in text
