from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from app.agents import orchestrator, supervisor
from app.agents.gateway import ToolCall, ToolLLMResult


class FakeRun:
    id = "run-id"
    goal = "分析订单创建流程"
    task_type = "analysis"
    workspace_id = "ws"
    plan: list[dict[str, Any]] = []
    blackboard: dict[str, Any] = {}
    result: dict[str, Any] = {}
    status = "running"
    finished_at = None

    def __init__(self, budget: dict[str, Any] | None = None) -> None:
        self.budget = budget or {"max_tokens": 20000}
        self.plan = []
        self.blackboard = {}
        self.result = {}
        self.status = "running"
        self.finished_at = None


class FakeWorkspace:
    name = "sample-python"
    active_index_job_id = "job"

    def __init__(self, root: Path) -> None:
        self.root_path = str(root)


class FakeDB:
    async def commit(self) -> None:
        return None


class FakeGateway:
    configured = True

    def __init__(self, results: list[ToolLLMResult]) -> None:
        self.results = list(results)

    async def complete_with_tools(
        self, messages, tools, tool_choice=None, temperature=None, **kwargs
    ):
        return self.results.pop(0)


@pytest.fixture()
def workspace(tmp_path: Path) -> FakeWorkspace:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "service.py").write_text("print('hi')\n", encoding="utf-8")
    return FakeWorkspace(tmp_path)


@pytest.fixture()
def step_recorder(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    steps: list[tuple[str, dict[str, Any]]] = []

    async def fake_add_step(db, run, agent, index, status, output, *args, **kwargs):
        steps.append((agent, output))

    monkeypatch.setattr(orchestrator, "_add_step", fake_add_step)
    return steps


@pytest.mark.asyncio
async def test_no_tool_call_finishes_normally(
    monkeypatch: pytest.MonkeyPatch, workspace: FakeWorkspace, step_recorder
) -> None:
    gateway = FakeGateway(
        [ToolLLMResult(content="分析完成", tokens_in=10, tokens_out=5)]
    )
    monkeypatch.setattr(supervisor, "LLMGateway", lambda: gateway)
    run = FakeRun()

    await supervisor.execute_supervisor(FakeDB(), run, workspace)

    assert run.status == "completed"
    assert run.result["answer"] == "分析完成"
    assert run.result["budget_exhausted"] is False
    assert [agent for agent, _ in step_recorder] == ["supervisor"]


@pytest.mark.asyncio
async def test_budget_exhaustion_forces_finish(
    monkeypatch: pytest.MonkeyPatch, workspace: FakeWorkspace, step_recorder
) -> None:
    call = ToolCall(id="1", name="list_dir", arguments='{"path": ""}')
    gateway = FakeGateway(
        [
            ToolLLMResult(content="", tokens_in=800, tokens_out=200, tool_calls=[call]),
            ToolLLMResult(content="", tokens_in=800, tokens_out=200, tool_calls=[call]),
        ]
    )
    monkeypatch.setattr(supervisor, "LLMGateway", lambda: gateway)
    run = FakeRun(budget={"max_tokens": 1500})

    await supervisor.execute_supervisor(FakeDB(), run, workspace)

    assert run.status == "completed"
    assert run.result["budget_exhausted"] is True
    assert run.result["tool_calls"] == 2
    assert any("budget_exhausted" in note for note in run.result["unfinished"])
    assert "没有给出最终结论" in run.result["answer"]


@pytest.mark.asyncio
async def test_finish_tool_ends_loop(
    monkeypatch: pytest.MonkeyPatch, workspace: FakeWorkspace, step_recorder
) -> None:
    call = ToolCall(id="1", name="finish", arguments='{"answer": "done"}')
    gateway = FakeGateway(
        [ToolLLMResult(content="", tokens_in=10, tokens_out=5, tool_calls=[call])]
    )
    monkeypatch.setattr(supervisor, "LLMGateway", lambda: gateway)
    run = FakeRun()

    await supervisor.execute_supervisor(FakeDB(), run, workspace)

    assert run.status == "completed"
    assert run.result["answer"] == "done"
    assert [agent for agent, _ in step_recorder] == ["supervisor", "tool:finish"]


@pytest.mark.asyncio
async def test_subagents_cannot_spawn_beyond_depth_one(
    workspace: FakeWorkspace,
) -> None:
    state = supervisor.SupervisorState()
    result = await supervisor._tool_spawn_subagent(
        None,  # type: ignore[arg-type]
        FakeRun(),
        workspace,
        FakeGateway([]),
        {"role": "retriever", "goal": "find it"},
        state,
        depth=1,
    )

    assert result["ok"] is False
    assert "cannot spawn" in result["error"]


@pytest.mark.asyncio
async def test_subagent_summary_is_truncated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = supervisor.SupervisorState()
    state.patch = {"diff": "--- a/x\n+++ b/x\n@@ -1 +1 @@\n-a\n+b\n"}

    async def fake_review(*args, **kwargs):
        return {
            "verdict": "revise",
            "blocking_issues": ["x" * 5000],
            "suggestions": [],
        }

    monkeypatch.setattr(supervisor, "_review_patch", fake_review)
    result = await supervisor._subagent_reviewer(
        FakeRun(), FakeGateway([]), "goal", "", state
    )

    assert result["ok"] is True
    assert len(result["summary"]) <= supervisor.SUBAGENT_OUTPUT_LIMIT + len(
        "...[truncated]"
    )
    assert result["summary"].endswith("...[truncated]")


def test_main_agent_cannot_propose_patch() -> None:
    names = {
        tool["function"]["name"]
        for tool in supervisor.TOOL_SCHEMAS
        if tool.get("type") == "function"
    }
    assert "propose_patch" not in names
    assert "spawn_subagent" in names
    assert "run_tests" in names


def test_fold_tool_messages_keeps_last_three() -> None:
    messages = [{"role": "user", "content": "go"}]
    for index in range(5):
        messages.append(
            {
                "role": "tool",
                "tool_call_id": f"call-{index}",
                "content": f"result-{index}-" + "x" * 500,
            }
        )
    names = {f"call-{index}": f"tool-{index}" for index in range(5)}

    folded = supervisor._fold_tool_messages(messages, names)

    assert folded[1]["content"].startswith("[folded tool-0]")
    assert len(folded[1]["content"]) <= 160
    assert folded[2]["content"].startswith("[folded tool-1]")
    assert folded[3]["content"].startswith("result-2-")
    assert folded[4]["content"].startswith("result-3-")
    assert folded[5]["content"].startswith("result-4-")


def test_read_file_default_limit(workspace: FakeWorkspace) -> None:
    target = Path(workspace.root_path) / "app" / "big.py"
    target.write_text(
        "\n".join(f"line {index}" for index in range(120)), encoding="utf-8"
    )

    result = supervisor._tool_read_file(workspace, {"path": "app/big.py"})

    assert result["ok"] is True
    assert result["end"] - result["start"] + 1 <= supervisor.READ_FILE_DEFAULT
    assert result["truncated"] is True


@pytest.mark.asyncio
async def test_change_run_without_patch_triggers_fallback_coder(
    monkeypatch: pytest.MonkeyPatch, workspace: FakeWorkspace, step_recorder
) -> None:
    call = ToolCall(id="1", name="finish", arguments='{"answer": "done"}')
    gateway = FakeGateway(
        [ToolLLMResult(content="", tokens_in=10, tokens_out=5, tool_calls=[call])]
    )
    monkeypatch.setattr(supervisor, "LLMGateway", lambda: gateway)

    hints: list[str] = []

    async def fake_coder(db, run, workspace, gateway, goal, hint, state):
        hints.append(hint)
        state.patch = {
            "diff": "--- a/app/service.py\n+++ b/app/service.py\n@@ -1 +1 @@\n-print('hi')\n+print('bye')\n",
            "files": ["app/service.py"],
            "summary": "fallback patch",
        }
        return {"ok": True, "role": "coder"}

    async def fake_tests(workspace, diff):
        return {"status": "passed", "passed": True, "stdout": "", "stderr": ""}

    monkeypatch.setattr(supervisor, "_subagent_coder", fake_coder)
    monkeypatch.setattr(supervisor, "_run_tests_in_temp", fake_tests)

    run = FakeRun()
    run.task_type = "change"

    await supervisor.execute_supervisor(FakeDB(), run, workspace)

    assert hints and hints[0]
    assert run.status == "waiting_approval"
    assert any("fallback_coder" in note for note in run.result["unfinished"])
