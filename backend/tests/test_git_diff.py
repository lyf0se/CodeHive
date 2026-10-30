from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from app.core.errors import AppError
from app.services import git_service

pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="git is not installed")


def _git(repo: Path, *args: str) -> None:
    subprocess.run(
        ["git", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    )


def _lf(text: str) -> str:
    return text.replace("\r\n", "\n")


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "test@example.com")
    _git(root, "config", "user.name", "Tester")
    _git(root, "config", "core.autocrlf", "false")
    (root / "a.py").write_bytes(b"print('old')\n")
    _git(root, "add", "a.py")
    _git(root, "commit", "-q", "-m", "init")
    return root


@pytest.mark.asyncio
async def test_file_diff_returns_head_and_working_content(repo: Path) -> None:
    (repo / "a.py").write_bytes(b"print('new')\n")

    data = await git_service.file_diff(repo, "a.py")

    assert data["available"] is True
    assert data["status"] == "M"
    assert _lf(data["original"]) == "print('old')\n"
    assert _lf(data["modified"]) == "print('new')\n"
    assert data["binary"] is False


@pytest.mark.asyncio
async def test_file_diff_handles_untracked_files(repo: Path) -> None:
    (repo / "b.py").write_bytes(b"print('new file')\n")

    data = await git_service.file_diff(repo, "b.py")

    assert data["status"] == "??"
    assert data["original"] == ""
    assert _lf(data["modified"]) == "print('new file')\n"


@pytest.mark.asyncio
async def test_file_diff_handles_deleted_files(repo: Path) -> None:
    (repo / "a.py").unlink()

    data = await git_service.file_diff(repo, "a.py")

    assert data["status"] == "D"
    assert _lf(data["original"]) == "print('old')\n"
    assert data["modified"] == ""


@pytest.mark.asyncio
async def test_file_diff_rejects_paths_outside_the_workspace(repo: Path) -> None:
    with pytest.raises(AppError):
        await git_service.file_diff(repo, "../outside.py")


@pytest.mark.asyncio
async def test_file_diff_reports_non_git_workspaces(tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()

    data = await git_service.file_diff(folder, "a.py")

    assert data["available"] is False
    assert data["error"]
