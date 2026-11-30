# ruff: noqa: E402
from __future__ import annotations

import pytest

pytest.skip('基线验收测试：待 M2-M4 对应扩展迁回后解除跳过', allow_module_level=True)


import uuid
from pathlib import Path

import pytest

from app.memory import memory_store
from app.agents.chat_tools import run_builtin
from app.memory.memory import MemoryDraft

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
    row = next(row for row in rows if row.kind == "decision" and row.pinned)
    # 模型发起的写入不再伪装成用户输入（core memory 晋升只认 operator 来源）。
    assert row.source == "model"


async def test_remember_tool_rejects_global_scope(db_session, workspace) -> None:
    """跨工作区注入通道已关闭：模型只能写本工作区记忆。"""
    result, _ = await run_builtin(
        "remember",
        {"text": "全局偏好", "kind": "preference", "scope": "global"},
        db=db_session,
        index_job_id=None,
        root=Path(workspace.root_path),
        workspace_id=workspace.id,
    )

    assert result["ok"] is False
    assert "scope" in result["error"]


async def test_core_memory_promotion_requires_operator_source(
    db_session, workspace, tmp_path
) -> None:
    """core memory 以 role=system 注入：模型/自动抽取来源不得晋升。"""
    await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="fact", title="模型写入", content="model text"),
        source="model",
        pinned=True,
    )
    await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(kind="fact", title="用户确认", content="user text"),
        source="user",
        pinned=True,
    )
    await db_session.commit()

    path = await memory_store.refresh_core_memory(db_session, workspace.id, tmp_path)
    text = path.read_text(encoding="utf-8")
    assert "用户确认" in text
    assert "model text" not in text
