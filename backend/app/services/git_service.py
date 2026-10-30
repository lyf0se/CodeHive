from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any

from app.core.errors import AppError
from app.core.security import PathEscapeError, is_binary_bytes, resolve_within

logger = logging.getLogger(__name__)

CLONE_TIMEOUT_SECONDS = 300
MAX_DIFF_CHARS = 1_000_000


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
            raw_path = line[3:].strip()
            old_path = ""
            if " -> " in raw_path:
                old_path, _, raw_path = raw_path.partition(" -> ")
            changes.append(
                {
                    "status": line[:2].strip() or "??",
                    "path": raw_path,
                    "old_path": old_path.strip(),
                }
            )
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


async def file_diff(root: Path, relative: str) -> dict[str, Any]:
    """返回一个文件在 HEAD 与工作区之间的内容，供前端做并排对比。

    未跟踪文件没有 HEAD 版本，`original` 为空；删除的文件 `modified` 为空；
    重命名文件用旧路径取原始内容。二进制内容只返回标记，不返回正文。
    """
    base = root.expanduser().resolve()
    empty: dict[str, Any] = {
        "available": False,
        "path": relative,
        "old_path": "",
        "status": "",
        "original": "",
        "modified": "",
        "binary": False,
        "truncated": False,
        "error": "",
    }
    if not (base / ".git").exists():
        return {**empty, "error": "not a git repository"}

    try:
        target = resolve_within(base, relative)
    except PathEscapeError as exc:
        raise AppError(400, "path_escape", str(exc)) from exc
    try:
        rel = target.relative_to(base).as_posix()
    except ValueError as exc:
        raise AppError(400, "path_escape", "path escapes workspace root") from exc

    status = ""
    old_path = ""
    code, out, _ = await _run_git(["status", "--porcelain=v1", "--", rel], cwd=base)
    if code == 0 and out.strip():
        line = out.strip().splitlines()[0]
        status = line[:2].strip() or "??"
        if " -> " in line:
            old, _, new = line[3:].partition(" -> ")
            old_path = old.strip()
            rel = new.strip()
            target = resolve_within(base, rel)

    original_path = old_path or rel
    code, out, _ = await _run_git(["show", f"HEAD:{original_path}"], cwd=base)
    original = out if code == 0 else ""

    binary = "\x00" in original[:8192]
    modified = ""
    truncated = False
    if target.is_file():
        try:
            data = target.read_bytes()
        except OSError as exc:
            return {**empty, "available": True, "path": rel, "error": str(exc)}
        if is_binary_bytes(data):
            binary = True
        else:
            if len(data) > MAX_DIFF_CHARS:
                data = data[:MAX_DIFF_CHARS]
                truncated = True
            modified = data.decode("utf-8", "replace")
    if len(original) > MAX_DIFF_CHARS:
        original = original[:MAX_DIFF_CHARS]
        truncated = True

    return {
        "available": True,
        "path": rel,
        "old_path": old_path,
        "status": status,
        "original": "" if binary else original,
        "modified": "" if binary else modified,
        "binary": binary,
        "truncated": truncated,
        "error": "",
    }
