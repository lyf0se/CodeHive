from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from sqlalchemy import delete

from app.agents import memory, memory_store
from app.agents.chat_tools import run_builtin
from app.agents.memory import MemoryDraft
from app.models.memory import MemoryEntry

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_search_memory_returns_compact_index(db_session, workspace) -> None:
    entry = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(
            kind="decision",
            title="接口统一使用 SSE",
            content="聊天接口使用 SSE。",
            files=["backend/app/api/chat.py"],
        ),
    )
    await db_session.commit()

    result, _ = await run_builtin(
        "search_memory",
        {"query": "接口", "kind": "decision", "limit": 5},
        db=db_session,
        index_job_id=None,
        root=Path(workspace.root_path),
        workspace_id=workspace.id,
    )

    assert result["ok"] is True
    assert result["entries"][0]["id"] == str(entry.id)
    assert "content" not in result["entries"][0]
    assert "接口统一使用 SSE" in result["index"]


async def test_get_memory_returns_full_content(db_session, workspace) -> None:
    entry = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="fact", title="项目事实", content="完整内容。"),
    )
    await db_session.commit()

    result, _ = await run_builtin(
        "get_memory",
        {"ids": [str(entry.id)]},
        db=db_session,
        index_job_id=None,
        root=Path(workspace.root_path),
        workspace_id=workspace.id,
    )

    assert result["ok"] is True
    assert result["entries"][0]["content"] == "完整内容。"

    too_many, _ = await run_builtin(
        "get_memory",
        {"ids": [str(uuid.uuid4()) for _ in range(6)]},
        db=db_session,
        index_job_id=None,
        root=Path(workspace.root_path),
        workspace_id=workspace.id,
    )
    assert too_many["ok"] is False


async def test_remember_tool_writes_kind_and_pinned(db_session, workspace) -> None:
    result, _ = await run_builtin(
        "remember",
        {
            "text": "接口统一使用 SSE",
            "kind": "decision",
            "scope": "project",
            "pinned": True,
        },
        db=db_session,
        index_job_id=None,
        root=Path(workspace.root_path),
        workspace_id=workspace.id,
    )

    assert result["ok"] is True
    rows = await memory_store.list_entries(db_session, workspace.id)
    assert any(row.kind == "decision" and row.pinned for row in rows)


async def test_remember_tool_supports_global_scope(
    db_session, workspace, monkeypatch, tmp_path
) -> None:
    global_path = tmp_path / "home" / ".codehive" / "memory.md"
    monkeypatch.setattr(memory, "global_memory_path", lambda: global_path)

    result, _ = await run_builtin(
        "remember",
        {"text": "全局偏好", "kind": "preference", "scope": "global"},
        db=db_session,
        index_job_id=None,
        root=Path(workspace.root_path),
        workspace_id=workspace.id,
    )

    assert result["ok"] is True
    assert "全局偏好" in global_path.read_text(encoding="utf-8")
    rows = await memory_store.list_entries(db_session, workspace.id, scope="global")
    try:
        assert any(row.title == "全局偏好" for row in rows)
    finally:
        await db_session.execute(
            delete(MemoryEntry).where(MemoryEntry.scope == "global")
        )
        await db_session.commit()
