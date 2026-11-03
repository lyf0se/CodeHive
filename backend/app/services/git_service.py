from __future__ import annotations

import asyncio
import logging
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.errors import AppError
from app.core.security import PathEscapeError, is_binary_bytes, resolve_within

logger = logging.getLogger(__name__)

CLONE_TIMEOUT_SECONDS = 300
MAX_DIFF_CHARS = 1_000_000
REF_PATTERN = re.compile(r"^[A-Za-z0-9._/~^-]+$")
# 一轮对话只做两次轻量状态快照；超大仓库截断，避免拖慢回答。
SNAPSHOT_MAX_FILES = 2000
TURN_CHANGED_FILES_LIMIT = 50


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


def _normalized_base(base: str | None) -> str:
    value = (base or "").strip()
    if value in ("", "working"):
        return ""
    if value.startswith("-") or not REF_PATTERN.match(value):
        raise AppError(400, "invalid_git_base", "invalid git base")
    return value


def _parse_numstat(output: str) -> dict[str, tuple[int, int]]:
    counts: dict[str, tuple[int, int]] = {}
    for line in output.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        additions, deletions, path = parts[0], parts[1], parts[2]
        if "=>" in path:
            if "{" in path:
                prefix, _, rest = path.partition("{")
                _, _, new = rest.partition(" => ")
                path = prefix + new.replace("}", "")
            else:
                path = path.split(" => ")[-1]
        counts[path] = (
            int(additions) if additions.isdigit() else 0,
            int(deletions) if deletions.isdigit() else 0,
        )
    return counts


async def _diff_numstat(root: Path, base: str) -> dict[str, tuple[int, int]]:
    code, out, _ = await _run_git(["diff", "--numstat", base], cwd=root)
    return _parse_numstat(out) if code == 0 else {}


def _count_lines(path: Path) -> int:
    try:
        data = path.read_bytes()
    except OSError:
        return 0
    if not data or len(data) > MAX_DIFF_CHARS or is_binary_bytes(data):
        return 0
    text = data.decode("utf-8", "replace")
    return text.count("\n") + (0 if text.endswith("\n") else 1)


async def _branch(root: Path) -> str:
    code, out, _ = await _run_git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=root)
    return out.strip() if code == 0 else ""


async def _commits(root: Path) -> list[dict[str, str]]:
    commits: list[dict[str, str]] = []
    log_code, log_out, _ = await _run_git(
        ["log", "-5", "--oneline", "--no-decorate"], cwd=root
    )
    if log_code == 0:
        for line in log_out.splitlines():
            sha, _, subject = line.partition(" ")
            if sha:
                commits.append({"sha": sha[:8], "subject": subject.strip()})
    return commits


async def _status_working(root: Path) -> dict[str, Any]:
    code, stdout, stderr = await _run_git(["status", "--porcelain=v1", "-b"], cwd=root)
    if code != 0:
        return {
            "available": False,
            "branch": "",
            "changes": [],
            "commits": [],
            "error": stderr.strip()[:300],
            "base": "HEAD",
        }

    branch = ""
    changes: list[dict[str, Any]] = []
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
                    "additions": 0,
                    "deletions": 0,
                }
            )
    changes = changes[:200]

    counts = await _diff_numstat(root, "HEAD")
    for change in changes:
        if change["status"] == "??":
            change["additions"] = _count_lines(root / change["path"])
        else:
            change["additions"], change["deletions"] = counts.get(
                change["path"], (0, 0)
            )

    return {
        "available": True,
        "branch": branch,
        "changes": changes,
        "commits": await _commits(root),
        "error": "",
        "base": "HEAD",
    }


async def _status_base(root: Path, base: str) -> dict[str, Any]:
    branch = await _branch(root)
    code, _, _ = await _run_git(["rev-parse", "--verify", "--quiet", base], cwd=root)
    if code != 0:
        return {
            "available": True,
            "branch": branch,
            "changes": [],
            "commits": await _commits(root),
            "error": f"unknown revision: {base}",
            "base": base,
        }

    code, out, stderr = await _run_git(["diff", "--name-status", base], cwd=root)
    if code != 0:
        return {
            "available": False,
            "branch": branch,
            "changes": [],
            "commits": [],
            "error": stderr.strip()[:300],
            "base": base,
        }

    changes: list[dict[str, Any]] = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        status = parts[0][0] if parts[0] else "M"
        old_path = ""
        path = parts[1]
        if status == "R" and len(parts) >= 3:
            old_path, path = parts[1], parts[2]
        changes.append(
            {
                "status": status,
                "path": path,
                "old_path": old_path,
                "additions": 0,
                "deletions": 0,
            }
        )
    changes = changes[:200]

    counts = await _diff_numstat(root, base)
    for change in changes:
        change["additions"], change["deletions"] = counts.get(
            change["path"], (0, 0)
        )

    return {
        "available": True,
        "branch": branch,
        "changes": changes,
        "commits": await _commits(root),
        "error": "",
        "base": base,
    }


async def status(root: Path, base: str | None = None) -> dict[str, Any]:
    """只读的 git 状态：分支、改动（含 +/- 行数）、最近提交。

    ``base`` 为空或 ``working`` 时对比工作区与 HEAD，包含未跟踪文件；
    传入 ref（如 ``HEAD`` / ``origin/HEAD``）时对比该 ref 与工作区。
    非 git 目录返回 ``available: false``，不抛异常，前端据此展示空态。
    """
    if not (root / ".git").exists():
        return {
            "available": False,
            "branch": "",
            "changes": [],
            "commits": [],
            "error": "",
            "base": "",
        }

    normalized = _normalized_base(base)
    if not normalized:
        return await _status_working(root)
    return await _status_base(root, normalized)


async def file_diff(
    root: Path, relative: str, base: str | None = None
) -> dict[str, Any]:
    """返回一个文件在指定 base 与工作区之间的内容，供前端做并排对比。

    未跟踪文件没有 base 版本，`original` 为空；删除的文件 `modified` 为空；
    重命名文件用旧路径取原始内容。二进制内容只返回标记，不返回正文。
    """
    base_dir = root.expanduser().resolve()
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
        "base": "HEAD",
    }
    if not (base_dir / ".git").exists():
        return {**empty, "error": "not a git repository"}

    base_ref = _normalized_base(base) or "HEAD"
    code, _, _ = await _run_git(
        ["rev-parse", "--verify", "--quiet", base_ref], cwd=base_dir
    )
    if code != 0:
        return {
            **empty,
            "available": True,
            "path": relative,
            "error": f"unknown revision: {base_ref}",
            "base": base_ref,
        }

    try:
        target = resolve_within(base_dir, relative)
    except PathEscapeError as exc:
        raise AppError(400, "path_escape", str(exc)) from exc
    try:
        rel = target.relative_to(base_dir).as_posix()
    except ValueError as exc:
        raise AppError(400, "path_escape", "path escapes workspace root") from exc

    status_value = ""
    old_path = ""
    if base_ref == "HEAD":
        code, out, _ = await _run_git(["status", "--porcelain=v1", "--", rel], cwd=base_dir)
        if code == 0 and out.strip():
            line = out.strip().splitlines()[0]
            status_value = line[:2].strip() or "??"
            if " -> " in line:
                old, _, new = line[3:].partition(" -> ")
                old_path = old.strip()
                rel = new.strip()
                target = resolve_within(base_dir, rel)
    else:
        code, out, _ = await _run_git(
            ["diff", "--name-status", base_ref, "--", rel], cwd=base_dir
        )
        if code == 0 and out.strip():
            line = out.strip().splitlines()[0]
            parts = line.split("\t")
            status_value = parts[0][0] if parts[0] else ""
            if status_value == "R" and len(parts) >= 3:
                old_path, rel = parts[1], parts[2]
                target = resolve_within(base_dir, rel)

    original_path = old_path or rel
    code, out, _ = await _run_git(
        ["show", f"{base_ref}:{original_path}"], cwd=base_dir
    )
    original = out if code == 0 else ""

    binary = "\x00" in original[:8192]
    modified = ""
    truncated = False
    if target.is_file():
        try:
            data = target.read_bytes()
        except OSError as exc:
            return {
                **empty,
                "available": True,
                "path": rel,
                "error": str(exc),
                "base": base_ref,
            }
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
        "status": status_value,
        "original": "" if binary else original,
        "modified": "" if binary else modified,
        "binary": binary,
        "truncated": truncated,
        "error": "",
        "base": base_ref,
    }


@dataclass(slots=True)
class WorktreeFile:
    """一个未提交文件在快照时刻的状态；mtime/size 用来发现再次编辑。"""

    status: str
    old_path: str
    mtime_ns: int
    size: int


@dataclass(slots=True)
class WorktreeSnapshot:
    available: bool
    head: str
    files: dict[str, WorktreeFile]


def _snapshot_entry(
    root: Path, path: str, status: str, old_path: str = ""
) -> WorktreeFile:
    try:
        stat = (root / path).stat()
        return WorktreeFile(status, old_path, stat.st_mtime_ns, stat.st_size)
    except OSError:
        return WorktreeFile(status, old_path, 0, 0)


def _parse_worktree_status(root: Path, stdout: str) -> dict[str, WorktreeFile]:
    """解析 ``git status --porcelain=v1 -z``；重命名时下一项是旧路径。"""
    tokens = stdout.split("\0")
    files: dict[str, WorktreeFile] = {}
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if len(token) < 4:
            continue
        status = token[:2].strip() or "??"
        path = token[3:]
        old_path = ""
        if ("R" in status or "C" in status) and index < len(tokens):
            old_path = tokens[index]
            index += 1
        files[path] = _snapshot_entry(root, path, status, old_path)
        if len(files) >= SNAPSHOT_MAX_FILES:
            break
    return files


async def worktree_snapshot(root: Path) -> WorktreeSnapshot:
    """记录工作区未提交文件与 HEAD，供逐轮 changed_files 对比。"""
    if not (root / ".git").exists():
        return WorktreeSnapshot(False, "", {})
    try:
        status_result, head_result = await asyncio.gather(
            _run_git(
                ["status", "--porcelain=v1", "-z", "--untracked-files=all"],
                cwd=root,
            ),
            _run_git(["rev-parse", "HEAD"], cwd=root),
        )
    except AppError:
        return WorktreeSnapshot(False, "", {})
    code, stdout, _ = status_result
    if code != 0:
        return WorktreeSnapshot(False, "", {})
    head_code, head_out, _ = head_result
    return WorktreeSnapshot(
        True,
        head_out.strip() if head_code == 0 else "",
        _parse_worktree_status(root, stdout),
    )


async def _committed_changes(
    root: Path, before_head: str, after_head: str
) -> list[dict[str, str]]:
    code, out, _ = await _run_git(
        ["diff", "--name-status", before_head, after_head], cwd=root
    )
    if code != 0:
        return []
    results: list[dict[str, str]] = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) < 2:
            continue
        status = (parts[0][:1] or "M").upper()
        old_path = ""
        path = parts[1]
        if status in {"R", "C"} and len(parts) >= 3:
            old_path, path = parts[1], parts[2]
        results.append({"path": path, "status": status, "old_path": old_path})
    return results


async def changes_since(
    root: Path,
    before: WorktreeSnapshot | None,
    after: WorktreeSnapshot | None = None,
    limit: int = TURN_CHANGED_FILES_LIMIT,
) -> list[dict[str, str]]:
    """列出 ``before`` 之后新增、修改或删除的文件。

    没有可用基线时返回空列表，避免把整棵脏工作区冒充成“本轮改动”。
    文件在此前就已是未提交状态、本轮又没有再改动的，不计入。
    """
    if before is None or not before.available:
        return []
    current = after if after is not None else await worktree_snapshot(root)
    if not current.available:
        return []

    changed: dict[str, dict[str, str]] = {}
    for path, state in current.files.items():
        previous = before.files.get(path)
        if (
            previous is None
            or previous.status != state.status
            or previous.mtime_ns != state.mtime_ns
            or previous.size != state.size
        ):
            changed[path] = {
                "path": path,
                "status": state.status,
                "old_path": state.old_path,
            }
    if before.head and current.head and before.head != current.head:
        # 本轮里有命令/技能提交了改动：工作区快照看不到，补一次提交区间 diff。
        for item in await _committed_changes(root, before.head, current.head):
            changed.setdefault(item["path"], item)
    return sorted(changed.values(), key=lambda item: item["path"])[: max(1, limit)]
