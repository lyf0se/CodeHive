from __future__ import annotations

import uuid
from datetime import date
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select

from app.agents import memory_store
from app.agents.memory import CoreMemoryEntry, MemoryDraft
from app.models.memory import MemoryEntry

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_create_and_retrieve_memory(db_session, workspace) -> None:
    draft = MemoryDraft(
        kind="decision",
        title="接口统一使用 SSE",
        content="聊天接口使用 SSE，不引入 WebSocket。",
        files=["backend/app/api/chat.py"],
        importance=4,
    )

    entry = await memory_store.create_memory(
        db_session, workspace.id, draft, source="auto"
    )
    await db_session.commit()

    hits = await memory_store.retrieve_memories(
        db_session, workspace.id, "接口", limit=5
    )

    assert [hit.entry.id for hit in hits] == [entry.id]
    assert hits[0].entry.title == "接口统一使用 SSE"


async def test_create_memory_dedupes_exact_content(db_session, workspace) -> None:
    draft = MemoryDraft(kind="fact", title="项目使用 FastAPI", content="后端是 FastAPI。")

    first = await memory_store.create_memory(db_session, workspace.id, draft)
    second = await memory_store.create_memory(db_session, workspace.id, draft)
    await db_session.commit()

    count = await db_session.scalar(
        select(func.count())
        .select_from(MemoryEntry)
        .where(MemoryEntry.workspace_id == workspace.id)
    )

    assert second.id == first.id
    assert count == 1


async def test_create_memory_dedupes_similar_embedding(db_session, workspace) -> None:
    class FakeEmbedder:
        name = "fake"

        async def embed(self, texts):
            return [[1.0] + [0.0] * 1023 for _ in texts]

    first = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="fact", title="项目使用 FastAPI", content="后端是 FastAPI。"),
        embedder=FakeEmbedder(),
    )
    second = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="fact", title="后端框架是 FastAPI", content="服务端采用 FastAPI。"),
        embedder=FakeEmbedder(),
    )
    await db_session.commit()

    assert second.id == first.id


async def test_supersede_hides_old_from_retrieval(db_session, workspace) -> None:
    old = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="decision", title="接口统一使用 SSE", content="聊天接口使用 SSE。"),
    )
    new = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(
            kind="decision",
            title="数据库迁移使用 Alembic",
            content="启动时通过 Alembic upgrade head。",
        ),
    )

    await memory_store.supersede(db_session, old, new.id)
    await db_session.commit()

    hits = await memory_store.retrieve_memories(
        db_session, workspace.id, "接口", limit=10
    )

    assert old.id not in {hit.entry.id for hit in hits}
    await db_session.refresh(old)
    assert old.superseded_by == new.id


async def test_persist_observations_creates_entries(db_session, workspace) -> None:
    drafts = [
        MemoryDraft(kind="fact", title="项目使用 FastAPI", content="后端是 FastAPI。"),
        MemoryDraft(kind="constraint", title="不要自动提交", content="不要自动 git commit。"),
    ]

    entries = await memory_store.persist_observations(
        db_session, workspace.id, drafts, source="auto"
    )
    await db_session.commit()

    assert len(entries) == 2
    titles = {entry.title for entry in entries}
    assert titles == {"项目使用 FastAPI", "不要自动提交"}


async def test_list_entries_excludes_superseded_and_includes_global(
    db_session, workspace
) -> None:
    current = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="fact", title="当前事实", content="当前事实内容。"),
    )
    old = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="fact", title="旧事实", content="旧事实内容。"),
    )
    await memory_store.supersede(db_session, old, current.id)
    global_entry = await memory_store.create_memory(
        db_session,
        None,
        MemoryDraft(kind="preference", title="全局偏好", content="始终用中文。"),
        scope="global",
    )
    await db_session.commit()

    try:
        rows = await memory_store.list_entries(
            db_session, workspace.id, limit=10
        )
        ids = {row.id for row in rows}
        assert current.id in ids
        assert old.id not in ids
        assert global_entry.id in ids
    finally:
        await db_session.execute(
            delete(MemoryEntry).where(MemoryEntry.id == global_entry.id)
        )
        await db_session.commit()


async def test_refresh_global_core_memory_writes_global_file(
    db_session, workspace, monkeypatch, tmp_path
) -> None:
    global_path = tmp_path / "home" / ".codehive" / "memory.md"
    monkeypatch.setattr(memory_store, "global_memory_path", lambda: global_path)
    entry = await memory_store.create_memory(
        db_session,
        None,
        MemoryDraft(kind="constraint", title="全局约束", content="始终使用中文。"),
        scope="global",
        source="user",
        pinned=True,
    )
    await db_session.commit()

    try:
        path = await memory_store.refresh_global_core_memory(db_session)
        await db_session.commit()
        text = global_path.read_text(encoding="utf-8")
        assert path == global_path
        assert "全局约束" in text
    finally:
        await db_session.execute(
            delete(MemoryEntry).where(MemoryEntry.id == entry.id)
        )
        await db_session.commit()


async def test_list_entries_filters_and_paginates(db_session, workspace) -> None:
    project_fact = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="fact", title="项目事实", content="项目事实内容。"),
        pinned=True,
    )
    project_decision = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="decision", title="项目决策", content="项目决策内容。"),
    )
    global_fact = await memory_store.create_memory(
        db_session,
        None,
        MemoryDraft(kind="fact", title="全局事实", content="全局事实内容。"),
        scope="global",
    )
    await db_session.commit()

    try:
        facts = await memory_store.list_entries(
            db_session, workspace.id, kind="fact"
        )
        assert {row.id for row in facts} == {project_fact.id, global_fact.id}

        project_only = await memory_store.list_entries(
            db_session, workspace.id, scope="project"
        )
        assert global_fact.id not in {row.id for row in project_only}
        assert project_decision.id in {row.id for row in project_only}

        pinned_rows = await memory_store.list_entries(
            db_session, workspace.id, pinned=True
        )
        assert {row.id for row in pinned_rows} == {project_fact.id}

        page = await memory_store.list_entries(
            db_session, workspace.id, limit=1, offset=1
        )
        assert len(page) == 1
        assert await memory_store.count_entries(db_session, workspace.id) == 3
    finally:
        await db_session.execute(
            delete(MemoryEntry).where(MemoryEntry.id == global_fact.id)
        )
        await db_session.commit()


async def test_search_entries_filters_kind(db_session, workspace) -> None:
    decision = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(
            kind="decision",
            title="接口统一使用 SSE",
            content="聊天接口使用 SSE。",
        ),
    )
    await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="fact", title="项目使用 FastAPI", content="后端是 FastAPI。"),
    )
    await db_session.commit()

    hits = await memory_store.search_entries(
        db_session, workspace.id, "接口", kind="decision", limit=5
    )

    assert [hit.entry.id for hit in hits] == [decision.id]


async def test_get_entries_by_ids_preserves_order(db_session, workspace) -> None:
    first = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="fact", title="第一条", content="第一条内容。"),
    )
    second = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="fact", title="第二条", content="第二条内容。"),
    )
    await db_session.commit()

    rows = await memory_store.get_entries_by_ids(
        db_session, workspace.id, [second.id, first.id]
    )

    assert [row.id for row in rows] == [second.id, first.id]


async def test_update_entry_recomputes_hash_and_fields(
    db_session, workspace, monkeypatch
) -> None:
    # 本机 .env 可能配置了真实 embedding 供应商：这条测试必须离线确定。
    from app.core.config import settings as app_settings
    from app.kb.embeddings import HashEmbedder

    monkeypatch.setattr(
        memory_store,
        "get_embedder",
        lambda config=None: HashEmbedder(
            dimension=app_settings.embedding_dim, model="hash-v1"
        ),
    )
    entry = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="fact", title="旧标题", content="旧内容。"),
    )
    old_hash = entry.content_hash

    await memory_store.update_entry(
        db_session,
        entry,
        title="新标题",
        content="新内容。",
        importance=5,
        pinned=True,
    )
    await db_session.commit()
    await db_session.refresh(entry)

    assert entry.title == "新标题"
    assert entry.content == "新内容。"
    assert entry.importance == 5
    assert entry.pinned is True
    assert entry.content_hash != old_hash
    assert entry.embedding is not None


async def test_archive_entry_hides_from_list_and_search(
    db_session, workspace
) -> None:
    entry = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="fact", title="可归档", content="可归档内容。"),
    )
    await memory_store.archive_entry(db_session, entry)
    await db_session.commit()

    rows = await memory_store.list_entries(db_session, workspace.id)
    hits = await memory_store.retrieve_memories(
        db_session, workspace.id, "可归档", limit=5
    )

    assert entry.id not in {row.id for row in rows}
    assert entry.id not in {hit.entry.id for hit in hits}


async def test_delete_entry_removes_row(db_session, workspace) -> None:
    entry = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="fact", title="可删除", content="可删除内容。"),
    )
    await db_session.commit()

    await memory_store.delete_entry(db_session, entry)
    await db_session.commit()

    assert await db_session.get(MemoryEntry, entry.id) is None


async def test_mark_used_increments_counter(db_session, workspace) -> None:
    entry = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="fact", title="项目使用 FastAPI", content="后端是 FastAPI。"),
    )
    await db_session.commit()

    await memory_store.mark_used(db_session, [entry.id])
    await db_session.commit()
    await db_session.refresh(entry)

    assert entry.use_count == 1
    assert entry.last_used_at is not None


async def test_write_core_memory_preserves_manual_lines(workspace) -> None:
    path = Path(workspace.root_path) / ".codehive" / "memory.md"
    path.parent.mkdir(parents=True)
    path.write_text("- 2026-10-01: 手工偏好\n", encoding="utf-8")

    await memory_store.write_core_memory(
        workspace.root_path,
        [
            CoreMemoryEntry(
                id=uuid.uuid4(),
                title="自动偏好",
                created_at=date(2026, 10, 30),
            )
        ],
    )

    text = path.read_text(encoding="utf-8")
    assert "手工偏好" in text
    assert "自动偏好" in text
