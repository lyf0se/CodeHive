from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from app.core.errors import AppError
from app.services import git_service

pytestmark = pytest.mark.skipif(
    shutil.which("git") is None, reason="git is not installed"
)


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


@pytest.mark.asyncio
async def test_create_list_and_remove_worktree(repo: Path, tmp_path: Path) -> None:
    managed = tmp_path / "managed"

    created = await git_service.create_worktree(
        repo, "demo", worktree_root=managed
    )

    assert Path(created["path"]).is_dir()
    assert created["branch"].startswith("codehive/demo-")
    assert created["managed"] is True
    listed = await git_service.list_worktrees(repo, worktree_root=managed)
    assert any(item["path"] == created["path"] for item in listed)
    assert any(item["primary"] for item in listed)
    assert any(item["managed"] for item in listed)

    await git_service.remove_worktree(
        repo, created["path"], force=True, worktree_root=managed
    )

    assert not Path(created["path"]).exists()
    listed = await git_service.list_worktrees(repo, worktree_root=managed)
    assert all(item["path"] != created["path"] for item in listed)


@pytest.mark.asyncio
async def test_remove_requires_force_for_dirty_worktree(
    repo: Path, tmp_path: Path
) -> None:
    managed = tmp_path / "managed"
    created = await git_service.create_worktree(
        repo, "dirty", worktree_root=managed
    )
    (Path(created["path"]) / "dirty.txt").write_text("x", encoding="utf-8")

    with pytest.raises(AppError):
        await git_service.remove_worktree(
            repo, created["path"], force=False, worktree_root=managed
        )

    await git_service.remove_worktree(
        repo, created["path"], force=True, worktree_root=managed
    )
    assert not Path(created["path"]).exists()


@pytest.mark.asyncio
async def test_rejects_invalid_worktree_names_and_paths(
    repo: Path, tmp_path: Path
) -> None:
    managed = tmp_path / "managed"

    with pytest.raises(AppError):
        await git_service.create_worktree(repo, "../evil", worktree_root=managed)
    with pytest.raises(AppError):
        await git_service.create_worktree(repo, "-bad", worktree_root=managed)
    with pytest.raises(AppError):
        await git_service.remove_worktree(
            repo, str(repo), force=True, worktree_root=managed
        )
    with pytest.raises(AppError):
        await git_service.remove_worktree(
            repo, str(tmp_path / "outside"), force=True, worktree_root=managed
        )


@pytest.mark.asyncio
async def test_handles_non_git_folders(tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()

    assert await git_service.list_worktrees(folder) == []
    with pytest.raises(AppError):
        await git_service.create_worktree(folder, "demo")
