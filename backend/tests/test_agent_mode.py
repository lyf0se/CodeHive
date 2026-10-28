from __future__ import annotations

import pytest

from app.agents import orchestrator
from app.models.agent import AgentRun
from app.schemas.agent import AgentRunCreate


class FakeRun:
    goal = "分析订单创建流程"
    task_type = "analysis"
    agent_mode = "multi"
    plan: list = []
    blackboard: dict = {}
    result: dict = {}
    workspace_id = "ws"
    status = "running"
    started_at = None
    finished_at = None


class FakeWorkspace:
    active_index_job_id = None


class FakeDB:
    async def commit(self):
        return None


class FakeSession:
    def __init__(self, run):
        self.run = run

    async def get(self, model, ident):
        if model is AgentRun:
            return self.run
        return FakeWorkspace()

    async def commit(self):
        return None


class FakeSessionContext:
    def __init__(self, session):
        self.session = session

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *args):
        return None


def test_agent_mode_defaults_to_multi() -> None:
    assert AgentRunCreate(goal="x").agent_mode == "multi"
    assert AgentRunCreate(goal="x", agent_mode="single").agent_mode == "single"
    assert AgentRun.__table__.c.agent_mode.default.arg == "multi"


def test_reviewer_defaults_on() -> None:
    assert AgentRunCreate(goal="x").reviewer is True
    assert AgentRunCreate(goal="x", reviewer=False).reviewer is False


def test_agent_mode_rejects_unknown_value() -> None:
    with pytest.raises(ValueError):
        AgentRunCreate(goal="x", agent_mode="duo")


@pytest.mark.asyncio
async def test_single_mode_skips_planner_and_reviewer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    steps: list[str] = []

    async def fake_retrieve(db, run, workspace, blackboard, step_index):
        steps.append("retriever")
        return [], [], "", step_index + 1

    async def fake_add_step(db, run, agent, index, status, output, *args, **kwargs):
        steps.append(agent)

    class OfflineGateway:
        configured = False

    monkeypatch.setattr(orchestrator, "_retrieve_context", fake_retrieve)
    monkeypatch.setattr(orchestrator, "_add_step", fake_add_step)
    monkeypatch.setattr(orchestrator, "LLMGateway", OfflineGateway)

    run = FakeRun()
    await orchestrator._execute_single(FakeDB(), run, None)  # type: ignore[arg-type]

    assert steps == ["retriever", "analyzer"]
    assert run.status == "completed"
    assert run.result["agent_mode"] == "single"
    assert run.result["review"] == {}


@pytest.mark.asyncio
async def test_single_mode_change_task_does_not_wait_for_approval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[str] = []
    run = FakeRun()
    run.task_type = "change"
    run.agent_mode = "single"

    async def fake_single(db, run, workspace):
        calls.append("single")

    async def fake_multi(db, run, workspace):
        calls.append("multi")

    monkeypatch.setattr(orchestrator, "_execute_single", fake_single)
    monkeypatch.setattr(orchestrator, "_execute", fake_multi)
    monkeypatch.setattr(
        orchestrator, "SessionLocal", lambda: FakeSessionContext(FakeSession(run))
    )

    await orchestrator.launch_run("run-id")  # type: ignore[arg-type]

    assert calls == ["single"]
    assert run.status != "waiting_approval"
