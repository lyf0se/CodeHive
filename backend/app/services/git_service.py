from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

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
