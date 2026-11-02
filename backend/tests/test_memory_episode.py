from __future__ import annotations

import pytest

from app.agents import memory_episode, memory_store
from app.models.agent import AgentRun
from app.models.enums import RunStatus


def _run(workspace_id) -> AgentRun:
    return AgentRun(
        workspace_id=workspace_id,
        task_type="qa",
        agent_mode="single",
        status=RunStatus.COMPLETED.value,
        goal="解释工具循环并给出实现文件",
        result={
            "answer": "工具循环在 chat_service 中实现。",
            "citations": [{"path": "backend/app/services/chat_service.py"}],
            "review": {"verdict": "pass"},
        },
    )


def test_build_episode_draft_contains_goal_and_files() -> None:
    draft = memory_episode.build_episode_draft(_run(None))

    assert draft.kind == "episode"
    assert "解释工具循环" in draft.title
    assert "chat_service.py" in draft.content
    assert draft.files == ["backend/app/services/chat_service.py"]
    assert draft.importance >= 3


@pytest.mark.asyncio(loop_scope="session")
async def test_run_episode_job_persists_episode(db_session, workspace) -> None:
    run = _run(workspace.id)
    db_session.add(run)
    await db_session.commit()

    job = await memory_store.enqueue_job(
        db_session,
        workspace.id,
        "extract_run",
        {"agent_run_id": str(run.id)},
        dedupe_key=f"extract_run:{run.id}",
    )
    await db_session.commit()

    await memory_episode.run_episode_job(job.id)

    await db_session.refresh(job)
    rows = await memory_store.list_entries(
        db_session, workspace.id, kind="episode"
    )

    assert job.status == "done"
    assert any(row.agent_run_id == run.id for row in rows)
    assert any("工具循环" in row.content for row in rows)
