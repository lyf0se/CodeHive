from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.api.memory import get_memory
from app.core.config import settings
from app.memory import memory_extract, memory_store
from app.memory.memory import MemoryDraft
from app.models.chat import Conversation, Message
from app.models.enums import IndexStatus, MessageRole
from app.models.index import IndexJob
from app.schemas.chat import ChatRequest
from app.services import chat_service

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_prepare_chat_injects_retrieved_memory(
    db_session, workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "memory_v2_enabled", True)
    index_job = IndexJob(
        workspace_id=workspace.id,
        status=IndexStatus.COMPLETED.value,
    )
    db_session.add(index_job)
    await db_session.flush()
    workspace.active_index_job_id = index_job.id
    await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(
            kind="decision",
            title="接口统一使用 SSE",
            content="聊天接口使用 SSE，不引入 WebSocket。",
            files=["backend/app/api/chat.py"],
        ),
        source="auto",
    )
    await db_session.commit()

    prepared = await chat_service.prepare_chat(
        db_session,
        workspace,
        ChatRequest(message="接口用什么？"),
    )

    assert prepared.memory_ids
    assert prepared.context_stats["memory_retrieved"] > 0
    assert any("接口统一使用 SSE" in str(message.get("content")) for message in prepared.messages)


async def test_remember_command_persists_archival_memory(
    db_session, workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "memory_v2_enabled", True)
    index_job = IndexJob(
        workspace_id=workspace.id,
        status=IndexStatus.COMPLETED.value,
    )
    db_session.add(index_job)
    await db_session.flush()
    workspace.active_index_job_id = index_job.id
    await db_session.commit()

    await chat_service.prepare_chat(
        db_session,
        workspace,
        ChatRequest(message="/remember 以后都用中文回复"),
    )

    rows = await memory_store.list_entries(db_session, workspace.id)
    assert any(row.title == "以后都用中文回复" for row in rows)
    assert any(row.pinned for row in rows)
    memory_file = Path(workspace.root_path) / ".codehive" / "memory.md"
    text = memory_file.read_text(encoding="utf-8")
    assert "以后都用中文回复" in text
    assert text.count("以后都用中文回复") == 1


async def test_cross_session_memory_reaches_next_prompt(
    db_session, workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "memory_v2_enabled", True)
    index_job = IndexJob(
        workspace_id=workspace.id,
        status=IndexStatus.COMPLETED.value,
    )
    db_session.add(index_job)
    await db_session.flush()
    workspace.active_index_job_id = index_job.id

    conversation = Conversation(workspace_id=workspace.id, title="会话 A")
    db_session.add(conversation)
    await db_session.flush()
    user_message = Message(
        conversation_id=conversation.id,
        role=MessageRole.USER.value,
        content="以后接口都用 SSE，记住这个约定",
    )
    assistant_message = Message(
        conversation_id=conversation.id,
        role=MessageRole.ASSISTANT.value,
        content="好的，已记录。",
        steps=[{"tool": "read_file", "status": "completed"}],
    )
    db_session.add_all([user_message, assistant_message])
    await db_session.commit()

    job = await memory_store.enqueue_job(
        db_session,
        workspace.id,
        "extract_turn",
        {
            "conversation_id": str(conversation.id),
            "user_message_id": str(user_message.id),
            "assistant_message_id": str(assistant_message.id),
            "root": workspace.root_path,
        },
        dedupe_key=f"extract_turn:{assistant_message.id}",
    )
    await db_session.commit()

    class FakeGateway:
        configured = True

        async def complete(self, messages, **kwargs):
            return SimpleNamespace(
                content=(
                    '{"observations": [{"kind": "decision", '
                    '"title": "接口使用 SSE", "content": "接口统一使用 SSE。", '
                    '"files": ["backend/app/api/chat.py"], "importance": 4}]}'
                )
            )

    monkeypatch.setattr(memory_extract, "LLMGateway", lambda *args, **kwargs: FakeGateway())
    await memory_extract.run_extract_job(job.id)

    prepared = await chat_service.prepare_chat(
        db_session,
        workspace,
        ChatRequest(message="接口用什么？"),
    )

    assert any("接口使用 SSE" in str(message.get("content")) for message in prepared.messages)


async def test_get_memory_returns_structured_entries(db_session, workspace) -> None:
    entry = await memory_store.create_memory(
        db_session,
        workspace.id,
        MemoryDraft(
            kind="decision",
            title="接口统一使用 SSE",
            content="聊天接口使用 SSE。",
            files=["backend/app/api/chat.py"],
        ),
        source="auto",
    )
    await db_session.commit()

    result = await get_memory(workspace.id, db=db_session)

    assert any(item.id == str(entry.id) for item in result.entries)
    assert any(item.files == ["backend/app/api/chat.py"] for item in result.entries)
