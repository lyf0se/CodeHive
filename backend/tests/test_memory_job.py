from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.agents import memory_extract, memory_store
from app.models.chat import Conversation, Message
from app.models.enums import MessageRole

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_run_extract_job_persists_observations(
    db_session, workspace, monkeypatch
) -> None:
    conversation = Conversation(workspace_id=workspace.id, title="记忆任务测试")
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
                    '{"observations": [{"kind": "preference", '
                    '"title": "接口使用 SSE", "content": "接口统一使用 SSE。", '
                    '"files": ["backend/app/api/chat.py"], "importance": 4}]}'
                )
            )

    monkeypatch.setattr(
        memory_extract, "LLMGateway", lambda *args, **kwargs: FakeGateway()
    )

    await memory_extract.run_extract_job(job.id)

    await db_session.refresh(job)
    assert job.status == "done"
    hits = await memory_store.retrieve_memories(
        db_session, workspace.id, "接口", limit=5
    )
    assert any(hit.entry.title == "接口使用 SSE" for hit in hits)
