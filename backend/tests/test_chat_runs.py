from __future__ import annotations

import pytest
from fastapi import BackgroundTasks

from app.agents import interjections
from app.api.agents import create_run
from app.core.errors import AppError, ConflictError
from app.models.agent import AgentRun
from app.models.chat import Conversation
from app.schemas.agent import AgentRunCreate
from app.services import chat_service

pytestmark = pytest.mark.asyncio(loop_scope="session")

PATCH = (
    "--- a/app/service.py\n"
    "+++ b/app/service.py\n"
    "@@ -1 +1 @@\n"
    "-old\n"
    "+new\n"
    "--- /dev/null\n"
    "+++ b/app/new.py\n"
    "@@ -0,0 +1 @@\n"
    "+created\n"
)


async def test_create_run_attaches_message_and_patch_files(db_session, workspace) -> None:
    conversation = Conversation(workspace_id=workspace.id, title="新会话")
    db_session.add(conversation)
    await db_session.commit()
    await db_session.refresh(conversation)

    tasks = BackgroundTasks()
    run_out = await create_run(
        workspace.id,
        AgentRunCreate(goal="Add a helper", conversation_id=conversation.id),
        tasks,
        db_session,
    )

    assert run_out.conversation_id == conversation.id
    assert tasks.tasks
    messages = await chat_service.list_messages(
        db_session, workspace.id, conversation.id
    )
    assert len(messages) == 1
    assert messages[0].agent_run_id == run_out.id
    assert messages[0].run_status == "pending"
    assert messages[0].content.startswith("已提交变更运行")
    assert messages[0].changed_files == []

    run = await db_session.get(AgentRun, run_out.id)
    assert run is not None
    run.status = "running"
    run.result = {
        "patch": {
            "diff": PATCH,
            "files": ["app/service.py", "app/new.py"],
        }
    }
    await db_session.commit()

    messages = await chat_service.list_messages(
        db_session, workspace.id, conversation.id
    )
    assert messages[0].run_status == "running"
    changes = {item.path: item.status for item in messages[0].changed_files}
    assert changes == {"app/service.py": "M", "app/new.py": "A"}


async def test_interject_persists_user_message_and_queues_text(
    db_session, workspace
) -> None:
    conversation = Conversation(workspace_id=workspace.id, title="插话")
    db_session.add(conversation)
    await db_session.commit()
    await db_session.refresh(conversation)
    stream = interjections.register(str(conversation.id))
    try:
        interjections.set_accepting(stream, True)

        message = await chat_service.interject(
            db_session, workspace, conversation.id, "看看 app.py"
        )

        assert message.role == "user"
        assert message.content == "看看 app.py"
        assert [item["text"] for item in interjections.drain(stream)] == [
            "看看 app.py"
        ]
    finally:
        interjections.unregister(str(conversation.id), stream)

    history = await chat_service.list_messages(
        db_session, workspace.id, conversation.id
    )
    assert any(item.content == "看看 app.py" for item in history)

    with pytest.raises(ConflictError):
        await chat_service.interject(db_session, workspace, conversation.id, "没有流")
    with pytest.raises(AppError):
        await chat_service.interject(db_session, workspace, conversation.id, "   ")


async def test_create_run_can_start_a_conversation(db_session, workspace) -> None:
    tasks = BackgroundTasks()

    run_out = await create_run(
        workspace.id,
        AgentRunCreate(goal="Fix the parser", attach_conversation=True),
        tasks,
        db_session,
    )

    assert run_out.conversation_id is not None
    messages = await chat_service.list_messages(
        db_session, workspace.id, run_out.conversation_id
    )
    assert len(messages) == 1
    assert messages[0].agent_run_id == run_out.id
