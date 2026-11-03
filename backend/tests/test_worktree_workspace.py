from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import delete

from app.core.errors import AppError
from app.models.workspace import Workspace
from app.services import git_service, workspace_service

pytestmark = [
    pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed"),
    pytest.mark.asyncio(loop_scope="session"),
]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Tester")
    _git(root, "config", "core.autocrlf", "false")
    (root / "a.py").write_text("print('old')\n", encoding="utf-8")
    _git(root, "add", "a.py")
    _git(root, "commit", "-q", "-m", "init")
    return root


async def test_open_worktree_registers_a_workspace(
    db_session, workspace, repo: Path, tmp_path: Path
) -> None:
    managed = tmp_path / "managed"
    created = await git_service.create_worktree(
        repo, "demo", worktree_root=managed
    )
    opened: Workspace | None = None
    try:
        opened = await workspace_service.open_worktree(
            db_session, workspace, created["path"], worktree_root=managed
        )

        assert opened.root_path == str(Path(created["path"]).resolve())
        assert opened.name.startswith(workspace.name)
        assert "python" in opened.languages

        again = await workspace_service.open_worktree(
            db_session, workspace, created["path"], worktree_root=managed
        )
        assert again.id == opened.id
    finally:
        if opened is not None:
            await db_session.execute(
                delete(Workspace).where(Workspace.id == opened.id)
            )
            await db_session.commit()


async def test_open_worktree_rejects_unmanaged_paths(
    db_session, workspace, repo: Path, tmp_path: Path
) -> None:
    with pytest.raises(AppError):
        await workspace_service.open_worktree(
            db_session,
            workspace,
            str(repo),
            worktree_root=tmp_path / "managed",
        )
