from __future__ import annotations

import shutil
import subprocess
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.services import pr_service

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
    (root / "app.py").write_text("print('old')\n", encoding="utf-8")
    _git(root, "add", "app.py")
    _git(root, "commit", "-q", "-m", "init")
    return root


def _run(**overrides) -> SimpleNamespace:
    result = {
        "applied": True,
        "spec": {
            "goal": "Add login flow",
            "acceptance": [{"behavior": "login works", "test": "pytest -q"}],
        },
        "patch": {
            "diff": (
                "--- a/app.py\n"
                "+++ b/app.py\n"
                "@@ -1 +1 @@\n"
                "-old\n"
                "+new\n"
            ),
            "files": ["app.py"],
        },
        "test_report": {"status": "passed", "passed": True, "exit_code": 0},
        "review": {"verdict": "pass", "findings": [{"issue": "none"}]},
    }
    result.update(overrides)
    return SimpleNamespace(id=uuid.uuid4(), goal="Add login", result=result)


def test_builds_pr_title_and_body() -> None:
    run = _run()

    body = pr_service.build_pr_body(run)

    assert pr_service.pr_title(run) == "Add login flow"
    assert "## 目标" in body
    assert "Add login flow" in body
    assert "- [ ] login works — `pytest -q`" in body
    assert "- `app.py`" in body
    assert "状态：passed · 通过" in body
    assert "结论：pass" in body
    assert str(run.id) in body


@pytest.mark.asyncio
async def test_builds_draft_from_git_workspace(repo: Path) -> None:
    _git(repo, "remote", "add", "origin", "https://github.com/example/repo.git")
    workspace = SimpleNamespace(root_path=str(repo))
    run = _run()

    draft = await pr_service.build_pr_draft(run, workspace)

    assert draft["title"] == "Add login flow"
    assert draft["branch"]
    assert draft["base"] == "main"
    assert draft["remote"].endswith("repo.git")
    assert draft["files"] == ["app.py"]
    assert draft["body"].startswith("## 目标")
    assert draft["note"]


def test_parses_gh_pr_url() -> None:
    url, number = pr_service._parse_pr(
        "Creating pull request for feature into main\n"
        "https://github.com/example/repo/pull/42\n"
    )

    assert url == "https://github.com/example/repo/pull/42"
    assert number == 42


def test_pr_create_args_include_head_and_draft() -> None:
    args = pr_service.build_pr_create_args(
        "title", "body", "main", "codehive/demo", draft=True
    )

    assert args[:2] == ["pr", "create"]
    assert args[args.index("--base") + 1] == "main"
    assert args[args.index("--head") + 1] == "codehive/demo"
    assert "--draft" in args


def test_parses_pr_checks() -> None:
    checks = pr_service.parse_pr_checks(
        [
            {
                "name": "pytest",
                "state": "SUCCESS",
                "link": "https://github.com/example/repo/actions/1",
                "startedAt": "2026-11-03T00:00:00Z",
                "completedAt": "2026-11-03T00:01:00Z",
            },
            {"name": "lint", "state": "PENDING", "link": ""},
        ]
    )

    assert checks[0]["name"] == "pytest"
    assert checks[0]["status"] == "completed"
    assert checks[0]["conclusion"] == "success"
    assert checks[0]["url"].endswith("/actions/1")
    assert checks[1]["status"] == "in_progress"
    assert checks[1]["conclusion"] == ""


@pytest.mark.asyncio
async def test_draft_includes_existing_pr_url(repo: Path) -> None:
    workspace = SimpleNamespace(root_path=str(repo))
    run = _run(
        pr={
            "url": "https://github.com/example/repo/pull/7",
            "number": 7,
            "branch": "feature",
        }
    )

    draft = await pr_service.build_pr_draft(run, workspace)

    assert draft["pr_url"] == "https://github.com/example/repo/pull/7"
    assert draft["pr_number"] == 7


@pytest.mark.asyncio
async def test_checks_without_pr_are_unavailable(repo: Path) -> None:
    result = await pr_service.get_pr_checks(
        _run(), SimpleNamespace(root_path=str(repo))
    )

    assert result["available"] is False
    assert "PR" in result["note"]


@pytest.mark.asyncio
async def test_create_requires_applied_patch(repo: Path) -> None:
    workspace = SimpleNamespace(root_path=str(repo))

    with pytest.raises(AppError):
        await pr_service.create_pull_request(
            _run(applied=False), workspace, "title", "body", "main"
        )
    with pytest.raises(AppError):
        await pr_service.create_pull_request(
            _run(patch={}), workspace, "title", "body", "main"
        )
