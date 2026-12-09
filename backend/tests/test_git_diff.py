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
async def test_status_reports_line_counts(repo: Path) -> None:
    (repo / "a.py").write_bytes(b"print('new')\nprint('line2')\n")

    data = await git_service.status(repo)

    assert data["available"] is True
    assert data["changes"][0]["status"] == "M"
    assert data["changes"][0]["additions"] == 2
    assert data["changes"][0]["deletions"] == 1


@pytest.mark.asyncio
async def test_status_counts_untracked_files(repo: Path) -> None:
    (repo / "b.py").write_bytes(b"print('new file')\n")

    data = await git_service.status(repo)
    change = next(item for item in data["changes"] if item["path"] == "b.py")

    assert change["status"] == "??"
    assert change["additions"] == 1
    assert change["deletions"] == 0


@pytest.mark.asyncio
async def test_status_compares_against_a_base_ref(repo: Path) -> None:
    _git(repo, "checkout", "-b", "feature")
    (repo / "a.py").write_bytes(b"print('feature')\n")
    _git(repo, "commit", "-am", "feature")
    (repo / "a.py").write_bytes(b"print('working')\n")

    data = await git_service.status(repo, "HEAD~1")

    assert data["available"] is True
    assert data["base"] == "HEAD~1"
    assert data["changes"][0]["path"] == "a.py"
    assert data["changes"][0]["status"] == "M"
    assert data["changes"][0]["additions"] == 1
    assert data["changes"][0]["deletions"] == 1


@pytest.mark.asyncio
async def test_status_reports_unknown_base(repo: Path) -> None:
    data = await git_service.status(repo, "no-such-ref")

    assert data["available"] is True
    assert data["changes"] == []
    assert "unknown revision" in data["error"]


@pytest.mark.asyncio
async def test_file_diff_uses_the_requested_base(repo: Path) -> None:
    _git(repo, "checkout", "-b", "feature")
    (repo / "a.py").write_bytes(b"print('feature')\n")
    _git(repo, "commit", "-am", "feature")
    (repo / "a.py").write_bytes(b"print('working')\n")

    data = await git_service.file_diff(repo, "a.py", "HEAD~1")

    assert data["base"] == "HEAD~1"
    assert _lf(data["original"]) == "print('old')\n"
    assert _lf(data["modified"]) == "print('working')\n"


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


@pytest.mark.asyncio
async def test_changes_since_reports_files_touched_during_a_turn(repo: Path) -> None:
    (repo / "doomed.py").write_bytes(b"print('gone')\n")
    _git(repo, "add", "doomed.py")
    _git(repo, "commit", "-q", "-m", "add doomed")
    before = await git_service.worktree_snapshot(repo)

    (repo / "a.py").write_bytes(b"print('changed during the turn')\n")
    (repo / "b.py").write_bytes(b"print('new file')\n")
    (repo / "doomed.py").unlink()

    changed = await git_service.changes_since(repo, before)

    by_path = {item["path"]: item for item in changed}
    assert by_path["a.py"]["status"] == "M"
    assert by_path["a.py"]["additions"] >= 1
    assert by_path["a.py"]["deletions"] >= 1
    assert by_path["b.py"]["status"] == "??"
    assert by_path["b.py"]["additions"] == 1
    assert by_path["b.py"]["deletions"] == 0
    assert by_path["doomed.py"]["status"] == "D"
    assert by_path["doomed.py"]["additions"] == 0
    assert by_path["doomed.py"]["deletions"] == 1


@pytest.mark.asyncio
async def test_changes_since_ignores_existing_dirty_files(repo: Path) -> None:
    (repo / "a.py").write_bytes(b"print('dirty before the turn')\n")
    before = await git_service.worktree_snapshot(repo)

    changed = await git_service.changes_since(repo, before)

    assert changed == []


@pytest.mark.asyncio
async def test_changes_since_reports_renames(repo: Path) -> None:
    before = await git_service.worktree_snapshot(repo)
    _git(repo, "mv", "a.py", "renamed.py")

    changed = await git_service.changes_since(repo, before)

    by_path = {item["path"]: item for item in changed}
    assert by_path["renamed.py"]["status"].startswith("R")
    assert by_path["renamed.py"]["old_path"] == "a.py"


@pytest.mark.asyncio
async def test_changes_since_includes_commits_made_during_a_turn(repo: Path) -> None:
    before = await git_service.worktree_snapshot(repo)
    (repo / "a.py").write_bytes(b"print('committed during the turn')\n")
    _git(repo, "commit", "-am", "turn commit")

    changed = await git_service.changes_since(repo, before)

    assert [item["path"] for item in changed] == ["a.py"]
    assert changed[0]["status"] == "M"


@pytest.mark.asyncio
async def test_changes_since_requires_a_baseline(repo: Path) -> None:
    (repo / "a.py").write_bytes(b"print('no baseline')\n")

    assert await git_service.changes_since(repo, None) == []


@pytest.mark.asyncio
async def test_worktree_snapshot_handles_non_git_folders(tmp_path: Path) -> None:
    folder = tmp_path / "plain"
    folder.mkdir()

    snapshot = await git_service.worktree_snapshot(folder)

    assert snapshot.available is False


@pytest.mark.asyncio
async def test_changes_since_tracks_non_git_folder_add_modify_delete_and_line_counts(
    tmp_path: Path,
) -> None:
    folder = tmp_path / "plain-workspace"
    folder.mkdir()
    (folder / "keep.py").write_text("line1\nline2\n", encoding="utf-8")
    (folder / "remove_me.txt").write_text("old1\nold2\nold3\n", encoding="utf-8")
    (folder / "untouched.svg").write_text("<svg/>\n", encoding="utf-8")

    before = await git_service.worktree_snapshot(folder)
    assert before.available is False

    # 本轮：修改 keep.py (+2 -1)、新增 preview.html (+3 -0)、删除 remove_me.txt (+0 -3)，
    # 同时写入并删除临时脚本 _tmp.py，不应出现在最终变更列表中。
    (folder / "keep.py").write_text("line1\nline2-edited\nline3\n", encoding="utf-8")
    (folder / "preview.html").write_text("<html>\n<body>hi</body>\n</html>\n", encoding="utf-8")
    (folder / "remove_me.txt").unlink()
    (folder / "_tmp.py").write_text("print('temp')\n", encoding="utf-8")
    (folder / "_tmp.py").unlink()

    changed = await git_service.changes_since(folder, before)
    by_path = {item["path"]: item for item in changed}

    assert set(by_path) == {"keep.py", "preview.html", "remove_me.txt"}
    assert by_path["keep.py"]["status"] == "M"
    assert by_path["keep.py"]["additions"] == 2
    assert by_path["keep.py"]["deletions"] == 1
    assert by_path["preview.html"]["status"] == "A"
    assert by_path["preview.html"]["additions"] == 3
    assert by_path["preview.html"]["deletions"] == 0
    assert by_path["remove_me.txt"]["status"] == "D"
    assert by_path["remove_me.txt"]["additions"] == 0
    assert by_path["remove_me.txt"]["deletions"] == 3


@pytest.mark.asyncio
async def test_run_git_falls_back_to_sync_on_not_implemented_error(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Windows SelectorEventLoop 下 create_subprocess_exec 抛 NotImplementedError 时自动回退同步 git。"""
    import asyncio

    async def _raise_not_implemented(*_args, **_kwargs):
        raise NotImplementedError

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _raise_not_implemented)
    sha = await git_service.current_commit(repo)

    assert sha is not None
    assert len(sha) == 40
