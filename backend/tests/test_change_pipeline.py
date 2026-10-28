from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.agents import change, orchestrator
from app.sandbox.base import SandboxResult


class FakeRun:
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
    return instance


@pytest.fixture()
def workspace(tmp_path: Path) -> FakeWorkspace:
    root = tmp_path / "workspace"
    (root / "app").mkdir(parents=True)
    (root / "app" / "service.py").write_text(
        "line one\nold value\nline three\n", encoding="utf-8"
    )
    return FakeWorkspace(root)


@pytest.fixture()
def recorded_steps(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    steps: list[str] = []

    async def fake_retrieve(db, run, workspace, blackboard, step_index):
        steps.append("retriever")
        return [], [], "", step_index + 1

    async def fake_add_step(db, run, agent, index, status, output, *args, **kwargs):
        steps.append(agent)

    monkeypatch.setattr(orchestrator, "_retrieve_context", fake_retrieve)
    monkeypatch.setattr(orchestrator, "_add_step", fake_add_step)
    return steps


def _patch_payload() -> dict[str, Any]:
    return {
        "summary": "change the value",
        "files": ["app/service.py"],
        "diff": (
            "--- a/app/service.py\n"
            "+++ b/app/service.py\n"
            "@@ -1,3 +1,3 @@\n"
            " line one\n"
            "-old value\n"
            "+new value\n"
            " line three\n"
        ),
        "tokens_in": 10,
        "tokens_out": 20,
        "model": "test",
    }


@pytest.mark.asyncio
async def test_change_waits_for_diff_approval_without_writing(
    monkeypatch: pytest.MonkeyPatch, run: FakeRun, workspace: FakeWorkspace, recorded_steps
) -> None:
    async def fake_propose(gateway, run, context, feedback, files_context=""):
        assert (workspace.root_path and Path(workspace.root_path, "app", "service.py").read_text()).startswith("line one\nold value")
        return _patch_payload()

    async def fake_tests(workspace_arg, diff):
        assert Path(workspace_arg.root_path, "app", "service.py").read_text().startswith("line one\nold value")
        return {"status": "passed", "passed": True, "summary": {"passed": 3}, "stdout": "", "stderr": "", "duration_ms": 5}

    async def fake_review(gateway, run, patch, report):
        return {"verdict": "pass", "issues": [], "suggestions": []}

    monkeypatch.setattr(change, "_propose_patch", fake_propose)
    monkeypatch.setattr(change, "_run_tests_in_temp", fake_tests)
    monkeypatch.setattr(change, "_review_patch", fake_review)

    await change.execute_change(FakeDB(), run, workspace)

    original = Path(workspace.root_path, "app", "service.py").read_text()
    assert run.status == "waiting_approval"
    assert run.result["approval_gate"] == "diff"
    assert run.result["applied"] is False
    assert original.startswith("line one\nold value")
    assert recorded_steps == ["retriever", "coder", "tester", "reviewer"]


@pytest.mark.asyncio
async def test_diff_reject_never_writes(
    monkeypatch: pytest.MonkeyPatch, run: FakeRun, workspace: FakeWorkspace
) -> None:
    run.result = {
        "patch": _patch_payload(),
        "approval_gate": "diff",
        "iterations": 0,
        "applied": False,
    }
    run.status = "waiting_approval"

    await orchestrator._decide_diff(FakeDB(workspace), run, False, "no")

    assert run.status == "cancelled"
    assert run.result["applied"] is False
    assert run.result["approvals"]["diff"]["approved"] is False
    assert Path(workspace.root_path, "app", "service.py").read_text().startswith(
        "line one\nold value"
    )


@pytest.mark.asyncio
async def test_diff_approve_applies_patch(
    monkeypatch: pytest.MonkeyPatch, run: FakeRun, workspace: FakeWorkspace
) -> None:
    run.result = {
        "patch": _patch_payload(),
        "approval_gate": "diff",
        "iterations": 0,
        "applied": False,
    }
    run.status = "waiting_approval"

    await orchestrator._decide_diff(FakeDB(workspace), run, True, "ok")

    assert run.status == "completed"
    assert run.result["applied"] is True
    assert run.result["applied_files"] == ["app/service.py"]
    assert Path(workspace.root_path, "app", "service.py").read_text() == (
        "line one\nnew value\nline three\n"
    )


@pytest.mark.asyncio
async def test_rework_stops_after_two_rounds(
    monkeypatch: pytest.MonkeyPatch, run: FakeRun, workspace: FakeWorkspace, recorded_steps
) -> None:
    async def fake_propose(gateway, run, context, feedback, files_context=""):
        return _patch_payload()

    async def fake_tests(workspace_arg, diff):
        return {"status": "failed", "passed": False, "summary": {"failed": 1}, "stdout": "boom", "stderr": "", "duration_ms": 5}

    async def fake_review(gateway, run, patch, report):
        return {"verdict": "revise", "issues": ["still broken"], "suggestions": []}

    monkeypatch.setattr(change, "_propose_patch", fake_propose)
    monkeypatch.setattr(change, "_run_tests_in_temp", fake_tests)
    monkeypatch.setattr(change, "_review_patch", fake_review)

    await change.execute_change(FakeDB(), run, workspace)

    assert recorded_steps.count("coder") == 3  # 初始 + 2 轮返工
    assert run.status == "failed"
    assert run.result["iterations"] == 2
    assert run.result["patch"]["diff"]
    assert run.result["test_report"]["passed"] is False
    assert run.result["error"] == "review_or_tests_not_passed"
    assert Path(workspace.root_path, "app", "service.py").read_text().startswith(
        "line one\nold value"
    )


@pytest.mark.asyncio
async def test_temp_workspace_is_cleaned(
    monkeypatch: pytest.MonkeyPatch, workspace: FakeWorkspace
) -> None:
    seen: list[Path] = []

    class FakeRunner:
        async def run(self, root: Path, language: str, target: str | None, timeout: int):
            seen.append(root)
            assert (root / "app" / "service.py").read_text() == (
                "line one\nnew value\nline three\n"
            )
            return SandboxResult(
                status="passed",
                exit_code=0,
                stdout="3 passed",
                stderr="",
                duration_ms=7,
                summary={"passed": 3},
            )

    monkeypatch.setattr(change, "get_runner", lambda: FakeRunner())

    report = await change._run_tests_in_temp(workspace, _patch_payload()["diff"])

    assert report["passed"] is True
    assert report["temp_cleaned"] is True
    assert len(seen) == 1
    assert not seen[0].exists()
    assert Path(workspace.root_path, "app", "service.py").read_text().startswith(
        "line one\nold value"
    )


@pytest.mark.asyncio
async def test_reviewer_off_skips_reviewer_step(
    monkeypatch: pytest.MonkeyPatch, run: FakeRun, workspace: FakeWorkspace, recorded_steps
) -> None:
    run.budget = {"reviewer": False}

    async def fake_propose(gateway, run, context, feedback, files_context=""):
        return _patch_payload()

    async def fake_tests(workspace_arg, diff):
        return {"status": "passed", "passed": True, "summary": {"passed": 3}, "stdout": "", "stderr": "", "duration_ms": 5}

    async def forbidden_review(*args, **kwargs):
        raise AssertionError("reviewer must not run when reviewer=off")

    monkeypatch.setattr(change, "_propose_patch", fake_propose)
    monkeypatch.setattr(change, "_run_tests_in_temp", fake_tests)
    monkeypatch.setattr(change, "_review_patch", forbidden_review)

    await change.execute_change(FakeDB(), run, workspace)

    assert recorded_steps == ["retriever", "coder", "tester"]
    assert run.status == "waiting_approval"
    assert run.result["review"]["verdict"] == "skipped"


@pytest.mark.asyncio
async def test_single_change_is_one_generation_then_tests(
    monkeypatch: pytest.MonkeyPatch, run: FakeRun, workspace: FakeWorkspace, recorded_steps
) -> None:
    run.agent_mode = "single"

    async def fake_propose(gateway, run, context, feedback, files_context=""):
        return _patch_payload()

    async def fake_tests(workspace_arg, diff):
        return {"status": "passed", "passed": True, "summary": {"passed": 3}, "stdout": "", "stderr": "", "duration_ms": 5}

    monkeypatch.setattr(change, "_propose_patch", fake_propose)
    monkeypatch.setattr(change, "_run_tests_in_temp", fake_tests)

    await change.execute_single_change(FakeDB(), run, workspace)

    assert recorded_steps == ["retriever", "coder", "tester"]
    assert run.status == "waiting_approval"
    assert run.result["approval_gate"] == "diff"
    assert run.result["iterations"] == 0


@pytest.mark.asyncio
async def test_single_change_test_failure_marks_failed(
    monkeypatch: pytest.MonkeyPatch, run: FakeRun, workspace: FakeWorkspace, recorded_steps
) -> None:
    run.agent_mode = "single"

    async def fake_propose(gateway, run, context, feedback, files_context=""):
        return _patch_payload()

    async def fake_tests(workspace_arg, diff):
        return {"status": "failed", "passed": False, "summary": {"failed": 1}, "stdout": "", "stderr": "boom", "duration_ms": 5}

    monkeypatch.setattr(change, "_propose_patch", fake_propose)
    monkeypatch.setattr(change, "_run_tests_in_temp", fake_tests)

    await change.execute_single_change(FakeDB(), run, workspace)

    assert run.status == "failed"
    assert run.result["error"] == "tests_failed_single"
