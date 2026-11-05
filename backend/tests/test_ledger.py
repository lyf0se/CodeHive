from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.agents import change, ledger, orchestrator


class FakeRun:
    id = "run-id"
    goal = "修复订单取消逻辑"
    task_type = "change"
    agent_mode = "multi"
    workspace_id = "ws"
    blackboard: dict[str, Any] = {}
    result: dict[str, Any] = {}
    status = "running"
    plan: list[dict[str, Any]] = []
    budget: dict[str, Any] = {}
    finished_at = None


class FakeWorkspace:
    primary_language = "python"
    languages = ["python"]
    active_index_job_id = "job"
    name = "ws"

    def __init__(self, root: Path) -> None:
        self.root_path = str(root)


class FakeDB:
    def __init__(self, workspace: FakeWorkspace | None = None) -> None:
        self.workspace = workspace

    async def commit(self) -> None:
        return None

    async def get(self, model: Any, ident: Any) -> Any:
        if self.workspace is not None and model.__name__ == "Workspace":
            return self.workspace
        return None


@pytest.fixture()
def run() -> FakeRun:
    instance = FakeRun()
    instance.blackboard = {}
    instance.result = {}
    instance.plan = []
    instance.status = "running"
    instance.budget = {}
    instance.finished_at = None
    return instance


@pytest.fixture()
def workspace(tmp_path: Path) -> FakeWorkspace:
    root = tmp_path / "workspace"
    (root / "app").mkdir(parents=True)
    (root / "app" / "service.py").write_text(
        "line one\nold value\n", encoding="utf-8"
    )
    return FakeWorkspace(root)


def test_ledger_records_progress_and_rulings() -> None:
    run = FakeRun()
    ledger.update(run, phase="planner", base_sha="abc")
    ledger.record_tasks(
        run, [{"title": "a", "agent": "coder"}, {"title": "b"}]
    )
    ledger.mark_task(run, "t1", "done", note="ok")
    ledger.ruling(run, "复用现有 helper", "避免新增 API", "两处调用点")
    ledger.event(run, "plan.ready", steps=2)

    data = run.result["ledger"]
    assert data["phase"] == "planner"
    assert data["tasks"][0]["status"] == "done"
    assert data["tasks"][0]["note"] == "ok"
    assert data["rulings"][0]["decision"] == "复用现有 helper"
    assert data["events"][-1]["kind"] == "plan.ready"
    assert data["updated_at"] >= data["created_at"]


def test_git_head_returns_empty_for_non_git(tmp_path: Path) -> None:
    assert ledger.git_head(str(tmp_path)) == ""


@pytest.mark.asyncio
async def test_resume_change_reuses_existing_patch(
    monkeypatch: pytest.MonkeyPatch, run: FakeRun, workspace: FakeWorkspace
) -> None:
    steps: list[str] = []

    async def fake_retrieve(db, run, workspace, blackboard, step_index):
        steps.append("retriever")
        return [], [], "", step_index + 1

    async def fake_add_step(db, run, agent, index, status, output, *args, **kwargs):
        steps.append(agent)

    async def forbidden_coder(*args, **kwargs):
        raise AssertionError("resume must not call the coder again")

    async def fake_tests(workspace_arg, diff, **kwargs):
        return {
            "status": "passed",
            "passed": True,
            "summary": {"passed": 3},
            "stdout": "",
            "stderr": "",
            "duration_ms": 5,
        }

    async def fake_review(
        gateway, run, patch, report, previous_review=None, **kwargs
    ):
        return {
            "verdict": "pass",
            "spec_compliance": "pass",
            "code_quality": "pass",
            "findings": [],
            "blocking_issues": [],
            "suggestions": [],
        }

    monkeypatch.setattr(orchestrator, "_retrieve_context", fake_retrieve)
    monkeypatch.setattr(orchestrator, "_add_step", fake_add_step)
    monkeypatch.setattr(change, "_propose_patch", forbidden_coder)
    monkeypatch.setattr(change, "_run_tests_in_temp", fake_tests)
    monkeypatch.setattr(change, "_review_patch", fake_review)

    patch = {
        "summary": "change the value",
        "files": ["app/service.py"],
        "diff": (
            "--- a/app/service.py\n"
            "+++ b/app/service.py\n"
            "@@ -1,2 +1,2 @@\n"
            " line one\n"
            "-old value\n"
            "+new value\n"
        ),
        "tokens_in": 10,
        "tokens_out": 20,
        "model": "test",
    }
    run.result = {
        "patch": patch,
        "test_report": {"status": "error", "passed": False},
        "review": {"verdict": "revise", "blocking_issues": ["boom"]},
        "iterations": 0,
    }
    run.status = "failed"

    await change.execute_change(FakeDB(), run, workspace, resume=True)

    assert run.status == "waiting_approval"
    assert run.result["ledger"]["status"] == "waiting_approval"
    assert run.result["ledger"]["events"][0]["kind"] == "run.resume"
    assert any(
        event.get("kind") == "coder.done" and event.get("reused") is True
        for event in run.result["ledger"]["events"]
    )
    assert "coder" not in steps
    assert steps == ["retriever", "tester", "reviewer"]


@pytest.mark.asyncio
async def test_resume_after_coder_failure_retries_coder(
    monkeypatch: pytest.MonkeyPatch, run: FakeRun, workspace: FakeWorkspace
) -> None:
    steps: list[str] = []

    async def fake_retrieve(db, run, workspace, blackboard, step_index):
        steps.append("retriever")
        return [], [], "", step_index + 1

    async def fake_add_step(db, run, agent, index, status, output, *args, **kwargs):
        steps.append(agent)

    async def fake_propose(gateway, run, context, feedback, files_context="", **kwargs):
        return {
            "summary": "new patch",
            "files": ["app/service.py"],
            "diff": (
                "--- a/app/service.py\n"
                "+++ b/app/service.py\n"
                "@@ -1,2 +1,2 @@\n"
                " line one\n"
                "-old value\n"
                "+new value\n"
            ),
            "tokens_in": 1,
            "tokens_out": 2,
            "model": "test",
        }

    async def fake_tests(workspace_arg, diff, **kwargs):
        return {
            "status": "passed",
            "passed": True,
            "summary": {},
            "stdout": "",
            "stderr": "",
            "duration_ms": 1,
        }

    async def fake_review(
        gateway, run, patch, report, previous_review=None, **kwargs
    ):
        return {
            "verdict": "pass",
            "spec_compliance": "pass",
            "code_quality": "pass",
            "findings": [],
            "blocking_issues": [],
            "suggestions": [],
        }

    monkeypatch.setattr(orchestrator, "_retrieve_context", fake_retrieve)
    monkeypatch.setattr(orchestrator, "_add_step", fake_add_step)
    monkeypatch.setattr(change, "_propose_patch", fake_propose)
    monkeypatch.setattr(change, "_run_tests_in_temp", fake_tests)
    monkeypatch.setattr(change, "_review_patch", fake_review)

    run.result = {
        "patch": {"diff": "--- a/old\n+++ b/old\n"},
        "iterations": 0,
    }
    ledger.update(run, phase="coder", resumed_from_phase="coder", resume_count=1)
    run.status = "failed"

    await change.execute_change(FakeDB(), run, workspace, resume=True)

    assert steps == ["retriever", "coder", "tester", "reviewer"]
    assert run.status == "waiting_approval"


class FakeSession:
    def __init__(self, run: FakeRun, workspace: FakeWorkspace) -> None:
        self.run = run
        self.workspace = workspace

    async def get(self, model: Any, ident: Any) -> Any:
        if model.__name__ == "AgentRun":
            return self.run
        if model.__name__ == "Workspace":
            return self.workspace
        return None

    async def commit(self) -> None:
        return None


class FakeSessionContext:
    def __init__(self, session: FakeSession) -> None:
        self.session = session

    async def __aenter__(self) -> FakeSession:
        return self.session

    async def __aexit__(self, *args: Any) -> None:
        return None


@pytest.mark.asyncio
async def test_resume_failed_run_dispatches_change_with_resume(
    monkeypatch: pytest.MonkeyPatch, run: FakeRun, workspace: FakeWorkspace
) -> None:
    run.status = "failed"
    run.result = {"error": "boom", "patch": {"diff": "--- a/x\n+++ b/x\n"}}
    calls: list[bool] = []

    async def fake_execute(db, run, workspace, *, resume=False):
        calls.append(resume)
        run.status = "waiting_approval"

    monkeypatch.setattr(change, "execute_change", fake_execute)
    monkeypatch.setattr(
        orchestrator,
        "SessionLocal",
        lambda: FakeSessionContext(FakeSession(run, workspace)),
    )

    await orchestrator.resume_failed_run("run-id")  # type: ignore[arg-type]

    assert calls == [True]
    assert run.status == "waiting_approval"
    assert run.result["ledger"]["resume_count"] == 1
    assert "error" not in run.result
