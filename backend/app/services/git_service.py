from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any

from app.core.errors import AppError

logger = logging.getLogger(__name__)

CLONE_TIMEOUT_SECONDS = 300


async def _run_git(args: list[str], cwd: Path | None = None) -> tuple[int, str, str]:
    environment = os.environ.copy()
    environment["GIT_TERMINAL_PROMPT"] = "0"
    try:
        process = await asyncio.create_subprocess_exec(
            "git",
            *args,
            cwd=str(cwd) if cwd else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=environment,
        )
    except FileNotFoundError as exc:
        raise AppError(500, "git_missing", "git is not installed or not on PATH") from exc
    try:
        stdout, stderr = await asyncio.wait_for(
            process.communicate(), timeout=CLONE_TIMEOUT_SECONDS
        )
    except asyncio.TimeoutError as exc:
        process.kill()
        await process.wait()
        raise AppError(504, "git_timeout", "git operation timed out") from exc
    return (
        process.returncode or 0,
        stdout.decode("utf-8", "replace"),
        stderr.decode("utf-8", "replace"),
    )


async def clone_repo(url: str, destination: Path, branch: str | None = None) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    args = ["clone", "--depth", "1", "--single-branch"]
    if branch:
        args.extend(["--branch", branch])
    args.extend([url, str(destination)])
    code, _, stderr = await _run_git(args)
    if code != 0:
        raise AppError(
            400,
            "clone_failed",
            "git clone failed",
            {"stderr": stderr.strip()[:2000]},
        )


async def current_commit(root: Path) -> str | None:
    if not (root / ".git").exists():
        return None
    code, stdout, _ = await _run_git(["rev-parse", "HEAD"], cwd=root)
    return stdout.strip() if code == 0 else None


async def status(root: Path) -> dict[str, Any]:
    """只读的 git 状态：分支、工作区改动、最近提交。

    非 git 目录返回 ``available: false``，不抛异常，前端据此展示空态。
    """
    if not (root / ".git").exists():
        return {"available": False, "branch": "", "changes": [], "commits": [], "error": ""}

    code, stdout, stderr = await _run_git(["status", "--porcelain=v1", "-b"], cwd=root)
    if code != 0:
        return {
            "available": False,
            "branch": "",
            "changes": [],
            "commits": [],
            "error": stderr.strip()[:300],
        }

    branch = ""
    changes: list[dict[str, str]] = []
    for line in stdout.splitlines():
        if line.startswith("## "):
            branch = line[3:].split("...")[0].strip()
            continue
        if len(line) > 3:
            changes.append({"status": line[:2].strip() or "??", "path": line[3:].strip()})
    changes = changes[:200]

    commits: list[dict[str, str]] = []
    log_code, log_out, _ = await _run_git(["log", "-5", "--oneline", "--no-decorate"], cwd=root)
    if log_code == 0:
        for line in log_out.splitlines():
            sha, _, subject = line.partition(" ")
            if sha:
                commits.append({"sha": sha[:8], "subject": subject.strip()})

    return {
        "available": True,
        "branch": branch,
        "changes": changes,
        "commits": commits,
        "error": "",
    }
