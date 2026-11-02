from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app.agents import change, orchestrator
from app.sandbox.base import SandboxResult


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

    async def fake_tests(workspace_arg, diff, **kwargs):
        assert Path(workspace_arg.root_path, "app", "service.py").read_text().startswith("line one\nold value")
        return {"status": "passed", "passed": True, "summary": {"passed": 3}, "stdout": "", "stderr": "", "duration_ms": 5}

    async def fake_review(gateway, run, patch, report, previous_review=None, **kwargs):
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

    async def fake_tests(workspace_arg, diff, **kwargs):
        return {"status": "failed", "passed": False, "summary": {"failed": 1}, "stdout": "boom", "stderr": "", "duration_ms": 5}

    async def fake_review(gateway, run, patch, report, previous_review=None, **kwargs):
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

    async def fake_tests(workspace_arg, diff, **kwargs):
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

    async def fake_tests(workspace_arg, diff, **kwargs):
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

    async def fake_tests(workspace_arg, diff, **kwargs):
        return {"status": "failed", "passed": False, "summary": {"failed": 1}, "stdout": "", "stderr": "boom", "duration_ms": 5}

    monkeypatch.setattr(change, "_propose_patch", fake_propose)
    monkeypatch.setattr(change, "_run_tests_in_temp", fake_tests)

    await change.execute_single_change(FakeDB(), run, workspace)

    assert run.status == "failed"
    assert run.result["error"] == "tests_failed_single"


def test_soft_issues_are_demoted_to_suggestions() -> None:
    kept, demoted = change._split_soft_issues(
        [
            "改动不够最小，只应该改 OrderService",
            "countByCustomerId 性能不佳，会全量加载",
            "如果 status 为空会抛空指针",
            "测试失败：test_create_order 报错",
        ]
    )
    assert any("空指针" in item for item in kept)
    assert any("测试失败" in item for item in kept)
    assert any("最小" in item for item in demoted)
    assert any("性能" in item for item in demoted)


@pytest.mark.asyncio
async def test_suggestions_do_not_trigger_rework(
    monkeypatch: pytest.MonkeyPatch, run: FakeRun, workspace: FakeWorkspace, recorded_steps
) -> None:
    async def fake_propose(gateway, run, context, feedback, files_context=""):
        return _patch_payload()

    async def fake_tests(workspace_arg, diff, **kwargs):
        return {"status": "passed", "passed": True, "summary": {"passed": 3}, "stdout": "", "stderr": "", "duration_ms": 5}

    async def fake_review(gateway, run, patch, report, previous_review=None, **kwargs):
        return {
            "verdict": "revise",
            "blocking_issues": [],
            "suggestions": ["可以考虑抽个 helper，但不影响正确性"],
        }

    monkeypatch.setattr(change, "_propose_patch", fake_propose)
    monkeypatch.setattr(change, "_run_tests_in_temp", fake_tests)
    monkeypatch.setattr(change, "_review_patch", fake_review)

    await change.execute_change(FakeDB(), run, workspace)

    assert recorded_steps.count("coder") == 1
    assert run.status == "waiting_approval"
    assert run.result["iterations"] == 0
    assert run.result["rework_history"] == []


@pytest.mark.asyncio
async def test_no_blocking_issues_passes_even_if_verdict_revise(
    monkeypatch: pytest.MonkeyPatch, run: FakeRun, workspace: FakeWorkspace, recorded_steps
) -> None:
    async def fake_propose(gateway, run, context, feedback, files_context=""):
        return _patch_payload()

    async def fake_tests(workspace_arg, diff, **kwargs):
        return {"status": "passed", "passed": True, "summary": {"passed": 3}, "stdout": "", "stderr": "", "duration_ms": 5}

    async def fake_review(gateway, run, patch, report, previous_review=None, **kwargs):
        return {"verdict": "revise", "blocking_issues": [], "suggestions": []}

    monkeypatch.setattr(change, "_propose_patch", fake_propose)
    monkeypatch.setattr(change, "_run_tests_in_temp", fake_tests)
    monkeypatch.setattr(change, "_review_patch", fake_review)

    await change.execute_change(FakeDB(), run, workspace)

    assert recorded_steps.count("coder") == 1
    assert run.status == "waiting_approval"


@pytest.mark.asyncio
async def test_oscillation_fuse_forces_pass(
    monkeypatch: pytest.MonkeyPatch, run: FakeRun, workspace: FakeWorkspace, recorded_steps
) -> None:
    reviews = iter(
        [
            {
                "verdict": "revise",
                "blocking_issues": ["countByCustomerId 缺失"],
                "suggestions": [],
            },
            {
                "verdict": "revise",
                "blocking_issues": ["改动不够最小，只该改 OrderService"],
                "suggestions": [],
            },
        ]
    )

    async def fake_propose(gateway, run, context, feedback, files_context=""):
        return _patch_payload()

    async def fake_tests(workspace_arg, diff, **kwargs):
        return {"status": "passed", "passed": True, "summary": {"passed": 3}, "stdout": "", "stderr": "", "duration_ms": 5}

    async def fake_review(gateway, run, patch, report, previous_review=None, **kwargs):
        return next(reviews)

    monkeypatch.setattr(change, "_propose_patch", fake_propose)
    monkeypatch.setattr(change, "_run_tests_in_temp", fake_tests)
    monkeypatch.setattr(change, "_review_patch", fake_review)

    await change.execute_change(FakeDB(), run, workspace)

    assert recorded_steps.count("coder") == 2
    assert run.status == "waiting_approval"
    assert run.result["reviewer_unstable"] is True
    assert len(run.result["review_history"]) == 2
    assert run.result["review_history"][1]["reviewer_unstable"] is True
    assert run.result["rework_history"][0]["source"] == "reviewer"


@pytest.mark.asyncio
async def test_tests_failure_source_is_recorded(
    monkeypatch: pytest.MonkeyPatch, run: FakeRun, workspace: FakeWorkspace, recorded_steps
) -> None:
    async def fake_propose(gateway, run, context, feedback, files_context=""):
        return _patch_payload()

    async def fake_tests(workspace_arg, diff, **kwargs):
        return {"status": "failed", "passed": False, "summary": {"failed": 1}, "stdout": "boom", "stderr": "", "duration_ms": 5}

    async def fake_review(gateway, run, patch, report, previous_review=None, **kwargs):
        return {"verdict": "pass", "blocking_issues": [], "suggestions": []}

    monkeypatch.setattr(change, "_propose_patch", fake_propose)
    monkeypatch.setattr(change, "_run_tests_in_temp", fake_tests)
    monkeypatch.setattr(change, "_review_patch", fake_review)

    await change.execute_change(FakeDB(), run, workspace)

    assert run.status == "failed"
    assert run.result["rework_history"][0]["source"] == "tests"
    assert len(run.result["rework_history"]) == 3  # 初始 + 2 轮返工


def test_spec_normalization_keeps_acceptance_and_files() -> None:
    spec = orchestrator._normalize_spec(
        {
            "goal": "增加锁定",
            "non_goals": ["不做 UI"],
            "acceptance": [
                {"behavior": "第 5 次失败后返回 423", "test": "pytest -q"}
            ],
            "constraints": ["Python 3.12"],
            "likely_files": ["app/auth.py"],
            "review_focus": [
                {"input_or_condition": "并发登录", "expected": "只锁一次"}
            ],
        },
        "fallback",
    )

    assert spec["goal"] == "增加锁定"
    assert spec["acceptance"][0]["test"] == "pytest -q"
    assert spec["likely_files"]["modify"] == ["app/auth.py"]
    assert spec["review_focus"][0]["expected"] == "只锁一次"


def test_plan_steps_keep_interfaces_and_test_command() -> None:
    steps = orchestrator._normalize_plan_steps(
        [
            {
                "title": "实现锁定",
                "agent": "coder",
                "files": {
                    "modify": ["app/auth.py"],
                    "tests": ["tests/test_auth.py"],
                },
                "interfaces": {
                    "consumes": ["AuthService.login(...)"],
                    "produces": ["LoginLocked"],
                },
                "test_command": "pytest tests/test_auth.py -q",
                "acceptance": ["5 次失败后锁定"],
            }
        ]
    )

    assert steps[0]["files"]["modify"] == ["app/auth.py"]
    assert steps[0]["interfaces"]["produces"] == ["LoginLocked"]
    assert steps[0]["test_command"] == "pytest tests/test_auth.py -q"
    assert steps[0]["acceptance"] == ["5 次失败后锁定"]


def test_review_demotes_blocking_without_evidence() -> None:
    review = change._normalize_review_payload(
        {
            "findings": [
                {"severity": "critical", "issue": "改动不够最小", "evidence": ""},
                {
                    "severity": "important",
                    "issue": "缺少 countByCustomerId",
                    "evidence": "app/service.py:12",
                },
            ],
            "suggestions": ["可以考虑抽个 helper"],
        },
        {"passed": True, "stdout": "", "stderr": ""},
    )

    assert review["blocking_issues"] == ["缺少 countByCustomerId"]
    assert any("改动不够最小" in item for item in review["suggestions"])
    assert review["code_quality"] == "revise"
    assert review["demoted_issues"]


def test_review_keeps_blocking_with_test_evidence() -> None:
    review = change._normalize_review_payload(
        {
            "findings": [
                {
                    "category": "quality",
                    "severity": "critical",
                    "issue": "测试失败：test_lockout",
                    "evidence": "FAILED tests/test_auth.py::test_lockout",
                }
            ]
        },
        {
            "passed": False,
            "stdout": "FAILED tests/test_auth.py::test_lockout",
            "stderr": "",
        },
    )

    assert review["blocking_issues"] == ["测试失败：test_lockout"]
    assert review["code_quality"] == "revise"


def test_review_without_evidence_passes() -> None:
    review = change._normalize_review_payload(
        {
            "findings": [
                {"severity": "critical", "issue": "我觉得可以更好", "evidence": ""}
            ]
        },
        {"passed": True, "stdout": "", "stderr": ""},
    )

    assert review["blocking_issues"] == []
    assert review["verdict"] == "pass"
    assert review["suggestions"] == ["我觉得可以更好"]


@pytest.mark.asyncio
async def test_review_prompt_includes_spec_and_files(run: FakeRun) -> None:
    captured: list[list[dict[str, str]]] = []
    captured_kwargs: dict[str, object] = {}

    class FakeGateway:
        configured = True

        async def complete(self, messages, **kwargs):
            captured.append(messages)
            captured_kwargs.update(kwargs)
            return SimpleNamespace(
                content=json.dumps(
                    {
                        "spec_compliance": "pass",
                        "code_quality": "pass",
                        "findings": [],
                        "verdict": "pass",
                    }
                ),
                tokens_in=1,
                tokens_out=2,
            )

    run.result = {
        "spec": {
            "goal": "增加锁定",
            "acceptance": [
                {"behavior": "第 5 次失败后返回 423", "test": "pytest -q"}
            ],
        }
    }
    run.plan = [{"title": "实现锁定", "agent": "coder"}]

    review = await change._review_patch(
        FakeGateway(),
        run,
        _patch_payload(),
        {"passed": True, "stdout": "", "stderr": ""},
        files_context="### app/service.py\n1| line one",
    )

    assert review["verdict"] == "pass"
    assert captured_kwargs["role"] == "reviewer"
    user_payload = json.loads(captured[0][1]["content"])
    assert user_payload["spec"]["goal"] == "增加锁定"
    assert user_payload["plan"][0]["title"] == "实现锁定"
    assert "app/service.py" in user_payload["files_context"]


@pytest.mark.asyncio
async def test_coder_uses_coder_role(run: FakeRun) -> None:
    captured: dict[str, object] = {}

    class FakeGateway:
        configured = True

        async def complete(self, messages, **kwargs):
            captured.update(kwargs)
            return SimpleNamespace(
                content=json.dumps(_patch_payload()),
                tokens_in=1,
                tokens_out=2,
                model="coder-model",
            )

    run.result = {"spec": {"goal": "x"}}

    patch = await change._propose_patch(FakeGateway(), run, "context", None)

    assert captured["role"] == "coder"
    assert patch["diff"].startswith("--- ")
