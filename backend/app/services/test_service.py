from __future__ import annotations

import uuid
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import SessionLocal
from app.core.errors import AppError, ConflictError
from app.kb.registry import detect_language
from app.models.enums import TestStatus
from app.models.test import TestRun
from app.models.workspace import Workspace
from app.agent.sandbox.test_runner import get_runner, validate_target
from app.schemas.test import TestRunRequest

# 超过这个时间仍是 queued/running 的记录，多半是服务重启后没跑完，列表里标为超时。
STALE_RUN_SECONDS = 15 * 60

_PYTHON_PROJECT_MARKERS = ("pyproject.toml", "setup.py", "setup.cfg", "pytest.ini", "tox.ini")


def resolve_test_root(root: Path, language: str, target: str | None) -> Path:
    """选 pytest 的工作目录。

    工作区根目录如果是多项目仓库（例如本仓库的 `backend/`），直接在根目录跑 pytest
    会把嵌套示例项目的测试也收进来并导致导入失败。约定：根目录没有 Python 工程
    标记、但恰有一个子目录同时有 pyproject.toml 和 tests/ 时，就在该子目录运行。
    指定了 target 时保持原根目录，避免和用户给的相对路径冲突。
    """
    if language != "python" or target:
        return root
    try:
        if any((root / marker).exists() for marker in _PYTHON_PROJECT_MARKERS):
            return root
        if (root / "tests").is_dir():
            return root
        candidates = sorted(
            child
            for child in root.iterdir()
            if child.is_dir()
            and (child / "pyproject.toml").is_file()
            and (child / "tests").is_dir()
        )
    except OSError:
        return root
    return candidates[0] if len(candidates) == 1 else root


def _resolve_language(workspace: Workspace, target: str | None) -> str:
    if target:
        language = detect_language(target)
        if language:
            return language
    if workspace.primary_language:
        return workspace.primary_language
    if workspace.languages:
        return workspace.languages[0]
    raise AppError(400, "language_unknown", "cannot determine the workspace language")


def describe_command(language: str, target: str | None) -> str:
    if language == "python":
        return f"python -m pytest {target or ''}".strip()
    return f"mvn -B test {('-Dtest=' + target) if target else ''}".strip()


async def start_test_run(
    db: AsyncSession, workspace: Workspace, payload: TestRunRequest
) -> TestRun:
    """校验参数并落一条 queued 记录；真正的执行交给后台任务。"""
    language = _resolve_language(workspace, payload.target)
    try:
        validate_target(payload.target)
    except ValueError as exc:
        raise AppError(400, "invalid_test_target", str(exc)) from exc

    active = await db.scalar(
        select(TestRun.id)
        .where(
            TestRun.workspace_id == workspace.id,
            TestRun.status.in_([TestStatus.QUEUED.value, TestStatus.RUNNING.value]),
        )
        .limit(1)
    )
    if active is not None:
        raise ConflictError("test_running", "a test run is already in progress")

    test_run = TestRun(
        workspace_id=workspace.id,
        agent_run_id=payload.agent_run_id,
        language=language,
        command=describe_command(language, payload.target),
        status=TestStatus.QUEUED.value,
        artifact={
            "target": payload.target,
            "timeout_seconds": payload.timeout_seconds,
        },
    )
    db.add(test_run)
    await db.commit()
    await db.refresh(test_run)
    return test_run


async def execute_test_run(run_id: uuid.UUID) -> None:
    """后台执行：独立会话，避免请求会话已经关闭。"""
    async with SessionLocal() as db:
        run = await db.get(TestRun, run_id)
        if run is None:
            return
        run.status = TestStatus.RUNNING.value
        await db.commit()

        workspace = await db.get(Workspace, run.workspace_id)
        if workspace is None:
            run.status = TestStatus.ERROR.value
            run.stderr = "workspace not found"
            await db.commit()
            return

        artifact = run.artifact or {}
        target = artifact.get("target") or None
        timeout_seconds = int(artifact.get("timeout_seconds") or 300)
        test_root = resolve_test_root(Path(workspace.root_path), run.language, target)

        try:
            result = await get_runner(Path(workspace.root_path)).run(
                test_root, run.language, target, timeout_seconds
            )
        except Exception as exc:  # 沙箱层面失败也要落库，避免记录卡在 running
            run.status = TestStatus.ERROR.value
            run.stderr = str(exc)[:2000]
            await db.commit()
            return

        run.status = result.status
        run.exit_code = result.exit_code
        run.stdout = result.stdout
        run.stderr = result.stderr
        run.duration_ms = result.duration_ms
        run.summary = result.summary
        await db.commit()


async def list_test_runs(
    db: AsyncSession, workspace_id: uuid.UUID, limit: int = 30
) -> list[TestRun]:
    result = await db.execute(
        select(TestRun)
        .where(TestRun.workspace_id == workspace_id)
        .order_by(TestRun.created_at.desc())
        .limit(limit)
    )
    rows = list(result.scalars().all())

    now = datetime.now(timezone.utc)
    changed = False
    for run in rows:
        if run.status not in (TestStatus.QUEUED.value, TestStatus.RUNNING.value):
            continue
        created = run.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        if (now - created).total_seconds() > STALE_RUN_SECONDS:
            run.status = TestStatus.TIMEOUT.value
            run.stderr = f"{run.stderr}\nrun did not finish (server restarted?)".strip()
            changed = True
    if changed:
        await db.commit()
    return rows
