from __future__ import annotations

import asyncio
import difflib
import logging
import os
import re
import shutil
import subprocess
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.errors import AppError
from app.core.security import PathEscapeError, is_binary_bytes, resolve_within
from app.agent.sandbox.sandbox import sanitized_environment

logger = logging.getLogger(__name__)

CLONE_TIMEOUT_SECONDS = 300
MAX_DIFF_CHARS = 1_000_000
REF_PATTERN = re.compile(r"^[A-Za-z0-9._/~^-]+$")
WORKTREE_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,59}$")
WORKTREE_BRANCH_PREFIX = "codehive/"
# 一轮对话只做两次轻量状态快照；超大仓库截断，避免拖慢回答。
SNAPSHOT_MAX_FILES = 2000
TURN_CHANGED_FILES_LIMIT = 50
# 非 Git 工作区快照遍历时跳过的目录与文本精确 diff 内存预算
_NON_GIT_SKIP_DIRS = frozenset(
    {
        ".git",
        ".codehive",
        "node_modules",
        "__pycache__",
        ".venv",
        "venv",
        ".mypy_cache",
        ".pytest_cache",
        ".ruff_cache",
        "dist",
        "build",
        ".next",
        ".turbo",
        "target",
        ".idea",
        ".vscode",
    }
)
_FS_DIFF_MAX_FILE_BYTES = 128 * 1024
_FS_DIFF_TOTAL_BUDGET_BYTES = 4 * 1024 * 1024

# 仓库自带 git 配置里的 hooks / fsmonitor 都可能指向仓库内脚本：克隆一个恶意
# 仓库后执行 `git status`/`commit` 就会在宿主跑它的代码（审计发现 12）。
# 所有 git 调用统一覆盖这些配置，hooks 目录指向空设备等于禁用。
_GIT_SAFETY_ARGS = (
    "-c",
    f"core.hooksPath={os.devnull}",
    "-c",
    "core.fsmonitor=false",
    "-c",
    "core.pager=cat",
    "-c",
    "core.quotepath=false",
)


def _run_git_sync(
    command: list[str], cwd: Path | None, environment: dict[str, str]
) -> tuple[int, str, str]:
    """同步执行 git（当 Windows SelectorEventLoop 不支持异步子进程时兜底）。"""
    try:
        completed = subprocess.run(
            command,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            env=environment,
            timeout=CLONE_TIMEOUT_SECONDS,
            check=False,
        )
    except FileNotFoundError as exc:
        raise AppError(500, "git_missing", "git is not installed or not on PATH") from exc
    except subprocess.TimeoutExpired as exc:
        raise AppError(504, "git_timeout", "git operation timed out") from exc
    return (
        completed.returncode or 0,
        completed.stdout.decode("utf-8", "replace"),
        completed.stderr.decode("utf-8", "replace"),
    )


async def _run_git(args: list[str], cwd: Path | None = None) -> tuple[int, str, str]:
    # 复用统一脱敏（丢弃 *KEY*/*TOKEN*/*SECRET*/*PASSWORD* 等），避免 DB 口令
    # 与供应商密钥进入仓库可控的 git 子进程。
    environment = sanitized_environment()
    environment["GIT_TERMINAL_PROMPT"] = "0"
    environment["GIT_CONFIG_NOSYSTEM"] = "1"
    environment["GIT_OPTIONAL_LOCKS"] = "0"
    command = ["git", *_GIT_SAFETY_ARGS, *args]
    try:
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=str(cwd) if cwd else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            env=environment,
        )
    except FileNotFoundError as exc:
        raise AppError(500, "git_missing", "git is not installed or not on PATH") from exc
    except NotImplementedError:
        # Windows 若以 SelectorEventLoop 启动（如 uvicorn --reload），create_subprocess_exec
        # 会抛出 NotImplementedError，此处自动降级到工作线程同步调用 git。
        return await asyncio.to_thread(_run_git_sync, command, cwd, environment)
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
    # 显式关闭 HTTP 重定向跟随：审计发现 6 —— 校验过的主机不应能把你
    # 302 到另一个（可能是内网的）地址；协议白名单由 git 自身默认兜底。
    args = ["-c", "http.followRedirects=false", "clone", "--depth", "1", "--single-branch"]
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
            if "{" in path and "}" in path:
                prefix, _, rest = path.partition("{")
                inside, _, suffix = rest.partition("}")
                _, _, new = inside.partition(" => ")
                path = (prefix + new + suffix).replace("//", "/")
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


async def branch_name(root: Path) -> str:
    return await _branch(root)


async def _commits(root: Path) -> list[dict[str, str]]:
    commits: list[dict[str, str]] = []
    log_code, log_out, _ = await _run_git(["log", "-5", "--oneline", "--no-decorate"], cwd=root)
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
            change["additions"], change["deletions"] = counts.get(change["path"], (0, 0))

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
        change["additions"], change["deletions"] = counts.get(change["path"], (0, 0))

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


async def file_diff(root: Path, relative: str, base: str | None = None) -> dict[str, Any]:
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
    code, _, _ = await _run_git(["rev-parse", "--verify", "--quiet", base_ref], cwd=base_dir)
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
        if code == 0 and out.splitlines():
            line = out.splitlines()[0]
            status_value = line[:2].strip() or "??"
            if " -> " in line:
                old, _, new = line[3:].partition(" -> ")
                old_path = old.strip()
                rel = new.strip()
                target = resolve_within(base_dir, rel)
    else:
        code, out, _ = await _run_git(["diff", "--name-status", base_ref, "--", rel], cwd=base_dir)
        if code == 0 and out.splitlines():
            line = out.splitlines()[0]
            parts = line.split("\t")
            status_value = parts[0][0] if parts[0] else ""
            if status_value == "R" and len(parts) >= 3:
                old_path, rel = parts[1], parts[2]
                target = resolve_within(base_dir, rel)

    original_path = old_path or rel
    code, out, _ = await _run_git(["show", f"{base_ref}:{original_path}"], cwd=base_dir)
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
class FsFileSnapshot:
    """非 Git 目录中单个文件的轻量状态与文本行快照。"""

    mtime_ns: int
    size: int
    line_count: int
    lines: tuple[str, ...] | None = None


@dataclass(slots=True)
class WorktreeSnapshot:
    available: bool
    head: str
    files: dict[str, WorktreeFile]
    fs_files: dict[str, FsFileSnapshot] | None = field(default=None)


def _snapshot_entry(root: Path, path: str, status: str, old_path: str = "") -> WorktreeFile:
    try:
        stat = (root / path).stat()
        return WorktreeFile(status, old_path, stat.st_mtime_ns, stat.st_size)
    except OSError:
        return WorktreeFile(status, old_path, 0, 0)


def _scan_fs_snapshot(root: Path) -> dict[str, FsFileSnapshot]:
    """扫描普通工作区目录文件状态，供非 Git 目录逐轮 diff 使用。"""
    snapshots: dict[str, FsFileSnapshot] = {}
    if not root.is_dir():
        return snapshots
    budget_used = 0
    for dirpath, dirnames, filenames in os.walk(root, topdown=True, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d not in _NON_GIT_SKIP_DIRS)
        cur_dir = Path(dirpath)
        for filename in sorted(filenames):
            file_path = cur_dir / filename
            try:
                rel = file_path.relative_to(root).as_posix()
                stat = file_path.stat()
            except (ValueError, OSError):
                continue
            size = int(stat.st_size)
            line_count = 0
            cached_lines: tuple[str, ...] | None = None
            if size <= _FS_DIFF_MAX_FILE_BYTES:
                try:
                    raw = file_path.read_bytes()
                except OSError:
                    raw = b""
                if raw and not is_binary_bytes(raw):
                    raw_lines = raw.decode("utf-8", "replace").splitlines()
                    line_count = len(raw_lines)
                    if budget_used + len(raw) <= _FS_DIFF_TOTAL_BUDGET_BYTES:
                        cached_lines = tuple(raw_lines)
                        budget_used += len(raw)
            else:
                line_count = _count_lines(file_path)
            snapshots[rel] = FsFileSnapshot(
                mtime_ns=int(stat.st_mtime_ns),
                size=size,
                line_count=line_count,
                lines=cached_lines,
            )
            if len(snapshots) >= SNAPSHOT_MAX_FILES:
                return snapshots
    return snapshots


def _line_diff_counts(
    old_lines: tuple[str, ...] | None,
    new_lines: tuple[str, ...] | None,
    old_count: int,
    new_count: int,
) -> tuple[int, int]:
    """计算两版文本的行级增删数；缺少文本行缓存时按总行数变化兜底。"""
    if old_lines is not None and new_lines is not None:
        additions = 0
        deletions = 0
        for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
            None, old_lines, new_lines
        ).get_opcodes():
            if tag == "insert":
                additions += j2 - j1
            elif tag == "delete":
                deletions += i2 - i1
            elif tag == "replace":
                deletions += i2 - i1
                additions += j2 - j1
        return additions, deletions
    return max(0, new_count - old_count), max(0, old_count - new_count)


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
        norm_p = path.replace("\\", "/")
        while norm_p.startswith("./"):
            norm_p = norm_p[2:]
        if norm_p == ".codehive" or norm_p.startswith(".codehive/"):
            continue
        files[path] = _snapshot_entry(root, path, status, old_path)
        if len(files) >= SNAPSHOT_MAX_FILES:
            break
    return files


async def worktree_snapshot(root: Path) -> WorktreeSnapshot:
    """记录工作区未提交文件与 HEAD；非 Git 目录补充文件系统快照以支持逐轮变更展示。"""
    if not (root / ".git").exists():
        fs_files = await asyncio.to_thread(_scan_fs_snapshot, root)
        return WorktreeSnapshot(False, "", {}, fs_files=fs_files)
    try:
        status_result, head_result = await asyncio.gather(
            _run_git(
                ["status", "--porcelain=v1", "-z", "--untracked-files=all"],
                cwd=root,
            ),
            _run_git(["rev-parse", "HEAD"], cwd=root),
        )
    except AppError:
        fs_files = await asyncio.to_thread(_scan_fs_snapshot, root)
        return WorktreeSnapshot(False, "", {}, fs_files=fs_files)
    code, stdout, _ = status_result
    if code != 0:
        fs_files = await asyncio.to_thread(_scan_fs_snapshot, root)
        return WorktreeSnapshot(False, "", {}, fs_files=fs_files)
    head_code, head_out, _ = head_result
    return WorktreeSnapshot(
        True,
        head_out.strip() if head_code == 0 else "",
        _parse_worktree_status(root, stdout),
    )


async def _committed_changes(root: Path, before_head: str, after_head: str) -> list[dict[str, str]]:
    code, out, _ = await _run_git(["diff", "--name-status", before_head, after_head], cwd=root)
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
        norm_p = path.replace("\\", "/")
        while norm_p.startswith("./"):
            norm_p = norm_p[2:]
        if norm_p == ".codehive" or norm_p.startswith(".codehive/"):
            continue
        results.append({"path": path, "status": status, "old_path": old_path})
    return results


async def changes_since(
    root: Path,
    before: WorktreeSnapshot | None,
    after: WorktreeSnapshot | None = None,
    limit: int = TURN_CHANGED_FILES_LIMIT,
) -> list[dict[str, Any]]:
    """列出 ``before`` 之后新增、修改或删除的文件及行增删统计（兼容 Git 与普通目录）。"""
    if before is None:
        return []

    if not before.available:
        if before.fs_files is None:
            return []
        current_fs = (
            after.fs_files
            if (after is not None and after.fs_files is not None)
            else await asyncio.to_thread(_scan_fs_snapshot, root)
        )
        fs_changed: list[dict[str, Any]] = []
        for path, cur in current_fs.items():
            prev = before.fs_files.get(path)
            if prev is None:
                fs_changed.append(
                    {
                        "path": path,
                        "status": "A",
                        "old_path": "",
                        "additions": cur.line_count,
                        "deletions": 0,
                    }
                )
            elif prev.mtime_ns != cur.mtime_ns or prev.size != cur.size:
                additions, deletions = _line_diff_counts(
                    prev.lines, cur.lines, prev.line_count, cur.line_count
                )
                fs_changed.append(
                    {
                        "path": path,
                        "status": "M",
                        "old_path": "",
                        "additions": additions,
                        "deletions": deletions,
                    }
                )
        for path, prev in before.fs_files.items():
            if path not in current_fs:
                fs_changed.append(
                    {
                        "path": path,
                        "status": "D",
                        "old_path": "",
                        "additions": 0,
                        "deletions": prev.line_count,
                    }
                )
        fs_changed.sort(key=lambda item: item["path"])
        return fs_changed[: max(1, limit)]

    current = after if after is not None else await worktree_snapshot(root)
    if not current.available:
        return []

    changed: dict[str, dict[str, Any]] = {}
    for path, state in current.files.items():
        norm_p = path.replace("\\", "/")
        while norm_p.startswith("./"):
            norm_p = norm_p[2:]
        if norm_p == ".codehive" or norm_p.startswith(".codehive/"):
            continue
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
            changed.setdefault(item["path"], dict(item))

    if changed:
        base_ref = before.head or "HEAD"
        counts = await _diff_numstat(root, base_ref) if current.head else {}
        for item in changed.values():
            path = item["path"]
            if path in counts:
                additions, deletions = counts[path]
            elif item["status"] in {"??", "A"}:
                additions, deletions = _count_lines(root / path), 0
            else:
                additions, deletions = 0, 0
            item["additions"] = additions
            item["deletions"] = deletions

    return sorted(changed.values(), key=lambda item: item["path"])[: max(1, limit)]


def _worktree_root(value: Path | None = None) -> Path:
    return (value or settings.worktree_root).expanduser().resolve()


def _worktree_slug(value: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", value.lower()).strip("-")
    return slug[:40] or "worktree"


def _normalize_worktree(item: dict[str, Any], root: Path, managed_root: Path) -> dict[str, Any]:
    path = Path(item["path"]).expanduser().resolve()
    managed = path.is_relative_to(managed_root)
    branch = str(item.get("branch") or "")
    name = path.name if managed else (branch.rsplit("/", 1)[-1] if branch else path.name)
    return {
        "path": str(path),
        "branch": branch,
        "head": str(item.get("head") or ""),
        "name": name,
        "primary": path == root.resolve(),
        "detached": bool(item.get("detached")),
        "locked": bool(item.get("locked")),
        "bare": bool(item.get("bare")),
        "managed": managed,
    }


async def list_worktrees(root: Path, worktree_root: Path | None = None) -> list[dict[str, Any]]:
    """列出仓库的 git worktree；非 git 目录返回空列表。"""
    if not (root / ".git").exists():
        return []
    code, out, _ = await _run_git(["worktree", "list", "--porcelain"], cwd=root)
    if code != 0:
        return []
    managed_root = _worktree_root(worktree_root)
    result: list[dict[str, Any]] = []
    current: dict[str, Any] = {}
    for line in out.splitlines():
        if not line.strip():
            if current:
                result.append(_normalize_worktree(current, root, managed_root))
                current = {}
            continue
        key, _, value = line.partition(" ")
        if key == "worktree":
            current["path"] = value
        elif key == "HEAD":
            current["head"] = value
        elif key == "branch":
            current["branch"] = value.removeprefix("refs/heads/")
        elif key in {"detached", "bare", "locked"}:
            current[key] = True
    if current:
        result.append(_normalize_worktree(current, root, managed_root))
    return result


async def create_worktree(
    root: Path,
    name: str,
    base: str = "",
    worktree_root: Path | None = None,
) -> dict[str, Any]:
    """在 CodeHive 管理的目录下创建 worktree 和独立分支。

    分支保留（不自动删除），移除 worktree 时只清理工作目录；放弃未提交改动
    需要显式 ``force``。
    """
    if not (root / ".git").exists():
        raise AppError(400, "not_a_git_repo", "当前工作区不是 git 仓库")
    raw = name.strip()
    if not WORKTREE_NAME_PATTERN.match(raw):
        raise AppError(
            400,
            "invalid_worktree_name",
            "worktree 名称只能包含字母、数字、点、下划线和短横线",
        )
    base_ref = (base or "HEAD").strip()
    if base_ref.startswith("-") or not REF_PATTERN.match(base_ref):
        raise AppError(400, "invalid_git_base", "invalid git base")

    managed_root = _worktree_root(worktree_root)
    managed_root.mkdir(parents=True, exist_ok=True)
    slug = _worktree_slug(raw)
    suffix = uuid.uuid4().hex[:6]
    branch = f"{WORKTREE_BRANCH_PREFIX}{slug}-{suffix}"
    target = managed_root / f"{_worktree_slug(root.name)}-{slug}-{suffix}"

    code, _, stderr = await _run_git(
        ["worktree", "add", "-b", branch, str(target), base_ref], cwd=root
    )
    if code != 0:
        shutil.rmtree(target, ignore_errors=True)
        await _run_git(["worktree", "prune"], cwd=root)
        raise AppError(
            400,
            "worktree_create_failed",
            (stderr.strip() or "git worktree add failed")[:500],
        )
    head_code, head_out, _ = await _run_git(["rev-parse", "HEAD"], cwd=target)
    return {
        "path": str(target),
        "branch": branch,
        "head": head_out.strip() if head_code == 0 else "",
        "name": target.name,
        "primary": False,
        "detached": False,
        "locked": False,
        "bare": False,
        "managed": True,
    }


async def remove_worktree(
    root: Path,
    path: str,
    force: bool = False,
    worktree_root: Path | None = None,
) -> None:
    """移除 CodeHive 管理目录下的 worktree；分支保留。"""
    if not (root / ".git").exists():
        raise AppError(400, "not_a_git_repo", "当前工作区不是 git 仓库")
    managed_root = _worktree_root(worktree_root)
    target = Path(path).expanduser().resolve()
    if target == root.resolve() or not target.is_relative_to(managed_root):
        raise AppError(
            400,
            "invalid_worktree_path",
            "只能移除 CodeHive 管理的 worktree",
        )
    args = ["worktree", "remove"]
    if force:
        args.append("--force")
    args.append(str(target))
    code, out, stderr = await _run_git(args, cwd=root)
    if code != 0:
        raise AppError(
            400,
            "worktree_remove_failed",
            (stderr.strip() or out.strip() or "git worktree remove failed")[:500],
        )
