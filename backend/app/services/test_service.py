from __future__ import annotations

import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.kb.registry import detect_language
from app.models.test import TestRun
from app.models.workspace import Workspace
from app.sandbox.base import validate_target
from app.sandbox.runner import get_runner
from app.schemas.test import TestRunRequest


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


async def run_tests(
    db: AsyncSession, workspace: Workspace, payload: TestRunRequest
) -> TestRun:
    language = _resolve_language(workspace, payload.target)
    try:
        validate_target(payload.target)
    except ValueError as exc:
        raise AppError(400, "invalid_test_target", str(exc)) from exc

    runner = get_runner()
    test_root = resolve_test_root(Path(workspace.root_path), language, payload.target)
    result = await runner.run(
        test_root,
        language,
        payload.target,
        payload.timeout_seconds,
    )
    command = (
        f"python -m pytest {payload.target or ''}".strip()
        if language == "python"
        else f"mvn -B test {('-Dtest=' + payload.target) if payload.target else ''}".strip()
    )
    test_run = TestRun(
        workspace_id=workspace.id,
        agent_run_id=payload.agent_run_id,
        language=language,
        command=command,
        status=result.status,
        exit_code=result.exit_code,
        stdout=result.stdout,
        stderr=result.stderr,
        duration_ms=result.duration_ms,
        summary=result.summary,
    )
    db.add(test_run)
    await db.commit()
    await db.refresh(test_run)
    return test_run


async def list_test_runs(
    db: AsyncSession, workspace_id: uuid.UUID, limit: int = 30
) -> list[TestRun]:
    result = await db.execute(
        select(TestRun)
        .where(TestRun.workspace_id == workspace_id)
        .order_by(TestRun.created_at.desc())
        .limit(limit)
    )
    return list(result.scalars().all())
