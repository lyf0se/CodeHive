from __future__ import annotations

import json
from types import SimpleNamespace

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
    budget: dict = {}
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


def test_spec_defaults_on() -> None:
    assert AgentRunCreate(goal="x").spec is True
    assert AgentRunCreate(goal="x", spec=False).spec is False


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


@pytest.mark.asyncio
async def test_plan_stores_spec_and_extended_steps(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    recorded: list[tuple[str, dict]] = []
    captured_kwargs: dict[str, object] = {}

    class FakeGateway:
        configured = True

        async def complete(self, messages, **kwargs):
            captured_kwargs.update(kwargs)
            return SimpleNamespace(
                content=json.dumps(
                    {
                        "spec": {
                            "goal": "增加锁定",
                            "acceptance": [
                                {
                                    "behavior": "第 5 次失败后返回 423",
                                    "test": "pytest -q",
                                }
                            ],
                            "likely_files": {"modify": ["app/auth.py"]},
                        },
                        "steps": [
                            {
                                "title": "实现锁定",
                                "agent": "coder",
                                "files": {"modify": ["app/auth.py"]},
                                "interfaces": {"produces": ["LoginLocked"]},
                                "test_command": "pytest -q",
                            }
                        ],
                    }
                ),
                tokens_in=3,
                tokens_out=4,
            )

    async def fake_add_step(
        db, run, agent, index, status, output, *args, **kwargs
    ):
        recorded.append((agent, output))

    monkeypatch.setattr(orchestrator, "LLMGateway", FakeGateway)
    monkeypatch.setattr(orchestrator, "_add_step", fake_add_step)

    run = FakeRun()
    run.task_type = "change"
    run.goal = "增加登录锁定"
    workspace = SimpleNamespace(root_path=str(tmp_path))

    await orchestrator._plan(FakeDB(), run, workspace)

    assert run.result["spec"]["goal"] == "增加锁定"
    assert run.plan[0]["files"]["modify"] == ["app/auth.py"]
    assert run.plan[0]["interfaces"]["produces"] == ["LoginLocked"]
    assert run.blackboard["spec"]["goal"] == "增加锁定"
    assert recorded[0][0] == "planner"
    assert recorded[0][1]["spec"]["goal"] == "增加锁定"
    assert captured_kwargs["role"] == "planner"


def test_ground_spec_drops_hallucinated_paths(tmp_path) -> None:
    root = tmp_path / "workspace"
    (root / "app").mkdir(parents=True)
    (root / "app" / "models.py").write_text("class Order:\n    pass\n", encoding="utf-8")
    (root / "tests").mkdir()
    workspace = SimpleNamespace(root_path=str(root))
    spec = orchestrator._normalize_spec(
        {
            "goal": "给 Order 加 note",
            "likely_files": {
                "modify": [
                    "app/models.py",
                    "src/main/java/com/example/order/Order.java",
                ],
                "tests": ["tests/test_new.py"],
            },
        },
        "给 Order 加 note",
    )

    grounded = orchestrator._ground_spec(spec, workspace, ["app/models.py"])

    assert grounded["likely_files"]["modify"] == ["app/models.py"]
    assert grounded["likely_files"]["tests"] == ["tests/test_new.py"]


@pytest.mark.asyncio
async def test_plan_can_disable_spec(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    recorded: list[tuple[str, dict]] = []
    captured_messages: list[list[dict[str, str]]] = []

    class FakeGateway:
        configured = True

        async def complete(self, messages, **kwargs):
            captured_messages.append(messages)
            return SimpleNamespace(
                content=json.dumps(
                    {
                        "steps": [
                            {
                                "title": "实现锁定",
                                "agent": "coder",
                                "detail": "edit app/auth.py",
                            }
                        ]
                    }
                ),
                tokens_in=1,
                tokens_out=2,
            )

    async def fake_add_step(
        db, run, agent, index, status, output, *args, **kwargs
    ):
        recorded.append((agent, output))

    monkeypatch.setattr(orchestrator, "LLMGateway", FakeGateway)
    monkeypatch.setattr(orchestrator, "_add_step", fake_add_step)

    run = FakeRun()
    run.task_type = "change"
    run.goal = "增加登录锁定"
    run.budget = {"spec": False}
    workspace = SimpleNamespace(root_path=str(tmp_path))

    await orchestrator._plan(FakeDB(), run, workspace)

    assert "spec" not in run.result
    assert run.blackboard["spec"] == {}
    assert run.plan[0]["title"] == "实现锁定"
    assert recorded[0][0] == "planner"
    assert "spec" not in recorded[0][1]
    assert "non_goals" not in captured_messages[0][0]["content"]


def test_goal_file_paths_resolves_basenames(tmp_path) -> None:
    root = tmp_path / "workspace"
    (root / "app").mkdir(parents=True)
    (root / "app" / "service.py").write_text("x = 1\n", encoding="utf-8")
    (root / "app" / "discount.py").write_text("y = 2\n", encoding="utf-8")
    workspace = SimpleNamespace(root_path=str(root))

    paths = orchestrator._goal_file_paths(
        workspace, "在 discount.py 实现策略，在 service.py 接入默认策略"
    )

    assert "app/discount.py" in paths
    assert "app/service.py" in paths


def test_ensure_goal_paths_adds_files_and_drops_contradictory_non_goals() -> None:
    spec = {
        "likely_files": {"create": [], "modify": [], "tests": []},
        "non_goals": ["service.py 不在候选文件中，不做实现", "不新增依赖"],
    }

    grounded = orchestrator._ensure_goal_paths(spec, ["app/service.py"])

    assert grounded["likely_files"]["modify"] == ["app/service.py"]
    assert grounded["non_goals"] == ["不新增依赖"]
