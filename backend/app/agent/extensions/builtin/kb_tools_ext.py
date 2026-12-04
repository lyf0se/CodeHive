"""代码知识库与工作区搜索/补丁扩展（KBToolsExtension）。

能力：
1. 注册只读浏览与搜索工具：``list_dir``、``glob``、``grep``、``explore_code``、``search_code``；
2. 注册结构化补丁工具：``apply_patch``（支持 Unified Diff 与 Star Patch 原子落盘）；
3. ``explore_code`` 自动将已展示源码文件写入会话读前锁，避免随后 ``edit_file`` 重复读取；
4. 写操作（``write_file`` / ``edit_file`` / ``apply_patch``）成功后自动同步热层图谱并标记冷层增量索引脏文件。
"""

from __future__ import annotations

import asyncio
import fnmatch
import json
import logging
import os
import re
import shutil
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.agent.extensions.api import Extension, ExtensionAPI, ExtensionContext
from app.agent.tools.base import ToolDefinition, ToolExecutionResult
from app.agent.tools.file_editing import (
    MAX_EDIT_CONTENT_BYTES,
    atomic_write_bytes,
    file_write_locks,
)
from app.ai.types import ToolCallBlock, ToolResultBlock
from app.core.db import SessionLocal
from app.core.security import (
    PathEscapeError,
    is_binary_bytes,
    is_sensitive_relative_path,
    is_write_protected_relative_path,
    redact_secrets,
    resolve_within,
    should_ignore_path,
)
from app.kb.explore import explore as kb_explore
from app.kb.freshness import FreshnessReport, check_files as kb_check_files
from app.kb.gitignore import GitIgnoreMatcher
from app.kb.hot_graph import _norm_path, get_hot_graph, get_index_scheduler
from app.kb.patch import (
    PatchError,
    apply_patch as apply_unified_patch,
    parse_unified_diff,
    strip_code_fence,
)
from app.kb.retrieval import SEARCH_MODES, hybrid_search, pack_context
from app.models.index import RepoFile

from .approval import extract_write_paths
from .guard_ext import record_file_read

logger = logging.getLogger(__name__)

_MAX_DIR_ENTRIES = 200
_MAX_EXPLORE_CHARS = 30_000
_MAX_GREP_FILE_BYTES = 1_000_000
_GREP_OUTPUT_MODES = ("content", "files_with_matches", "count")
_RG_TIMEOUT_SECONDS = 15.0
# rg --json 单行上限：超长压缩行超出 StreamReader 默认 64K 时回退 Python 引擎。
_RG_STREAM_LIMIT_BYTES = 1024 * 1024


def _format_patch_limit() -> str:
    """格式化补丁目标的体积上限描述，与 edit_file 的 5 MiB 口径保持一致。"""
    if MAX_EDIT_CONTENT_BYTES % (1024 * 1024) == 0:
        return f"{MAX_EDIT_CONTENT_BYTES // (1024 * 1024)} MiB"
    return f"{MAX_EDIT_CONTENT_BYTES} bytes"


def _resolve_root(ctx: ExtensionContext) -> Path:
    return Path(ctx.workspace_root).resolve()


def _rel_posix(root: Path, target: Path) -> str:
    rel = target.relative_to(root.resolve()).as_posix()
    return "." if not rel else rel


def _is_ignored_or_sensitive(
    root: Path,
    item: Path,
    *,
    gitignore: GitIgnoreMatcher | None = None,
    is_dir: bool | None = None,
) -> bool:
    rel = _rel_posix(root, item)
    if rel == ".":
        return False
    # 安全优先：敏感路径与硬编码忽略目录/后缀始终最先拦截，不受 .gitignore `!` 否定规则影响
    if is_sensitive_relative_path(rel):
        return True
    item_is_dir = item.is_dir() if is_dir is None else is_dir
    parts = [p for p in rel.split("/") if p]
    for idx, part in enumerate(parts):
        part_is_dir = idx < len(parts) - 1 or item_is_dir
        suffix = "" if part_is_dir else Path(part).suffix.lower()
        if should_ignore_path(part, suffix=suffix, is_dir=part_is_dir):
            return True
    if gitignore is not None and gitignore.is_ignored(rel, is_dir=item_is_dir):
        return True
    return False


def _match_include_glob(rel_posix: str, filename: str, include_glob: str) -> bool:
    if not include_glob:
        return True
    # 支持 "*.py"（按文件名）与 "src/*.py"（按相对路径）两种常见过滤形式
    if "/" in include_glob:
        return fnmatch.fnmatch(rel_posix, include_glob)
    return fnmatch.fnmatch(filename, include_glob) or fnmatch.fnmatch(rel_posix, include_glob)


def _list_dir_sync(root: Path, target: Path, depth: int) -> tuple[list[dict[str, str]], bool]:
    gitignore = GitIgnoreMatcher(root)
    entries: list[dict[str, str]] = []
    truncated = False

    def _walk(curr: Path, curr_depth: int, prefix: str) -> None:
        nonlocal truncated
        if curr_depth > depth or truncated:
            return
        try:
            children = sorted(curr.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
        except OSError:
            return
        for child in children:
            is_dir = child.is_dir()
            if _is_ignored_or_sensitive(root, child, gitignore=gitignore, is_dir=is_dir):
                continue
            display = f"{prefix}/{child.name}" if prefix else child.name
            entries.append({"name": display, "type": "dir" if is_dir else "file"})
            if len(entries) >= _MAX_DIR_ENTRIES:
                truncated = True
                return
            if is_dir and curr_depth < depth:
                _walk(child, curr_depth + 1, display)

    _walk(target, 1, "")
    return entries, truncated


def _glob_sync(root: Path, base: Path, pattern: str, max_results: int) -> tuple[list[str], bool]:
    gitignore = GitIgnoreMatcher(root)
    files: list[str] = []
    truncated = False
    for match in sorted(base.glob(pattern), key=lambda p: p.as_posix()):
        if not match.is_file():
            continue
        try:
            resolved = match.resolve()
        except OSError:
            continue
        if resolved != root and root not in resolved.parents:
            continue
        if _is_ignored_or_sensitive(root, resolved, gitignore=gitignore, is_dir=False):
            continue
        files.append(_rel_posix(root, resolved))
        if len(files) >= max_results:
            truncated = True
            break
    return files, truncated


def _walk_grep_candidates(
    root: Path,
    target: Path,
    include_glob: str,
    gitignore: GitIgnoreMatcher,
) -> list[Path]:
    """剪枝遍历搜索目标目录，跳过忽略目录与 `.gitignore` 命中路径。"""
    candidates: list[Path] = []
    for dirpath, dirnames, filenames in os.walk(target):
        curr_dir = Path(dirpath)
        # 原地剪枝，避免深入 node_modules / .venv / 构建产物等大目录
        kept_dirs: list[str] = []
        for name in sorted(dirnames):
            child_dir = curr_dir / name
            try:
                resolved_dir = child_dir.resolve()
            except OSError:
                continue
            if resolved_dir != root and root not in resolved_dir.parents:
                continue
            if _is_ignored_or_sensitive(root, resolved_dir, gitignore=gitignore, is_dir=True):
                continue
            kept_dirs.append(name)
        dirnames[:] = kept_dirs

        for filename in sorted(filenames):
            file_path = curr_dir / filename
            try:
                resolved_file = file_path.resolve()
            except OSError:
                continue
            if resolved_file != root and root not in resolved_file.parents:
                continue
            if _is_ignored_or_sensitive(root, resolved_file, gitignore=gitignore, is_dir=False):
                continue
            rel = _rel_posix(root, resolved_file)
            if not _match_include_glob(rel, filename, include_glob):
                continue
            candidates.append(resolved_file)
    return candidates


def _grep_python_sync(
    *,
    root: Path,
    target: Path,
    regex: re.Pattern[str],
    include_glob: str,
    max_results: int,
    output_mode: str,
    context_lines: int,
) -> dict[str, Any]:
    """Python 线程池回退引擎：兼容无 ripgrep 环境并严格遵守安全与忽略规则。"""
    gitignore = GitIgnoreMatcher(root)
    if target.is_file():
        candidates = (
            []
            if _is_ignored_or_sensitive(root, target, gitignore=gitignore, is_dir=False)
            else [target]
        )
    else:
        candidates = _walk_grep_candidates(root, target, include_glob, gitignore)

    matches: list[dict[str, Any]] = []
    files: list[str] = []
    counts: list[dict[str, Any]] = []
    total_matches = 0
    truncated = False

    for file_path in candidates:
        try:
            if file_path.stat().st_size > _MAX_GREP_FILE_BYTES:
                continue
            raw = file_path.read_bytes()
        except OSError:
            continue
        if is_binary_bytes(raw):
            continue
        rel = _rel_posix(root, file_path)
        lines = raw.decode("utf-8", errors="replace").splitlines()

        if output_mode == "files_with_matches":
            if any(regex.search(line) for line in lines):
                files.append(rel)
                if len(files) >= max_results:
                    truncated = True
                    break
            continue

        if output_mode == "count":
            hit_count = sum(1 for line in lines if regex.search(line))
            if hit_count > 0:
                counts.append({"path": rel, "count": hit_count})
                total_matches += hit_count
                if len(counts) >= max_results:
                    truncated = True
                    break
            continue

        for idx, line in enumerate(lines):
            if regex.search(line):
                entry: dict[str, Any] = {
                    "path": rel,
                    "line": idx + 1,
                    "text": redact_secrets(line[:400]),
                }
                if context_lines > 0:
                    start_ctx = max(0, idx - context_lines)
                    end_ctx = min(len(lines), idx + context_lines + 1)
                    entry["before"] = [redact_secrets(ln[:400]) for ln in lines[start_ctx:idx]]
                    entry["after"] = [redact_secrets(ln[:400]) for ln in lines[idx + 1 : end_ctx]]
                matches.append(entry)
                if len(matches) >= max_results:
                    truncated = True
                    break
        if truncated:
            break

    if output_mode == "files_with_matches":
        return {
            "files": files,
            "count": len(files),
            "truncated": truncated,
            "engine": "python",
        }
    if output_mode == "count":
        return {
            "counts": counts,
            "total_matches": total_matches,
            "count": len(counts),
            "truncated": truncated,
            "engine": "python",
        }
    return {
        "matches": matches,
        "count": len(matches),
        "truncated": truncated,
        "engine": "python",
    }


async def _kill_ripgrep(proc: asyncio.subprocess.Process) -> None:
    """尽力杀掉 rg 子进程并回收，避免早停/取消后留下僵尸进程或管道。"""
    if proc.returncode is None:
        try:
            proc.kill()
        except (ProcessLookupError, OSError):
            pass
    try:
        await asyncio.wait_for(proc.wait(), timeout=2.0)
    except Exception:  # noqa: BLE001 - 清理阶段吞掉回收异常，避免影响工具结果
        pass


async def _grep_with_ripgrep(
    *,
    rg_bin: str,
    root: Path,
    target: Path,
    pattern: str,
    include_glob: str,
    max_results: int,
    output_mode: str,
    case_sensitive: bool,
    context_lines: int,
    abort_event: asyncio.Event | None = None,
) -> dict[str, Any] | None:
    """流式执行系统 ripgrep：逐行解析 ``--json``，命中上限或取消时立即杀进程。

    失败、超时或超长单行（超过 StreamReader 上限）时返回 ``None``，由调用方
    平滑回退到 Python 引擎。
    """
    cmd: list[str] = [
        rg_bin,
        "--no-messages",
        "--color=never",
        f"--max-filesize={_MAX_GREP_FILE_BYTES}",
        "--glob",
        "!.git/**",
        "--glob",
        "!.env*",
    ]
    if not case_sensitive:
        cmd.append("--ignore-case")
    if include_glob:
        cmd.extend(["--glob", include_glob])
    if output_mode == "files_with_matches":
        cmd.append("--files-with-matches")
    elif output_mode == "count":
        cmd.extend(["--count-matches", "--with-filename"])
    else:
        cmd.append("--json")
        if context_lines > 0:
            cmd.extend(["--context", str(context_lines)])
    cmd.extend(["--", pattern, str(target)])

    proc: asyncio.subprocess.Process | None = None
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=_RG_STREAM_LIMIT_BYTES,
        )
    except Exception:
        logger.debug("ripgrep subprocess failed, falling back to python", exc_info=True)
        return None

    def _safe_rel(raw_path: str) -> str | None:
        if not raw_path:
            return None
        try:
            resolved = resolve_within(root, raw_path)
        except (PathEscapeError, OSError, ValueError):
            return None
        if _is_ignored_or_sensitive(root, resolved, is_dir=False):
            return None
        return _rel_posix(root, resolved)

    matches: list[dict[str, Any]] = []
    files: list[str] = []
    counts: list[dict[str, Any]] = []
    total_matches = 0
    pending_before: dict[str, list[str]] = {}
    last_match_by_file: dict[str, dict[str, Any]] = {}
    truncated = False
    limit_reached = False
    stopped_early = False

    def _handle_line(line: str) -> bool:
        """处理一行 rg 输出；返回 True 表示已证明“还有更多结果”，应立即杀进程。

        恰好达到 ``max_results`` 时先不标记截断，继续读到第 ``max_results + 1``
        条有效结果才置 ``truncated=True``；因此“恰好 max_results 条”会如实返回
        ``truncated=False``。
        """
        nonlocal total_matches, limit_reached, truncated
        if output_mode == "files_with_matches":
            rel = _safe_rel(line.strip())
            if rel is None:
                return False
            if limit_reached:
                truncated = True
                return True
            files.append(rel)
            if len(files) >= max_results:
                limit_reached = True
            return False

        if output_mode == "count":
            if ":" not in line:
                return False
            raw_path, raw_num = line.rsplit(":", 1)
            if target.is_file() and not raw_num.strip().isdigit():
                return False
            try:
                num = int(raw_num.strip())
            except ValueError:
                return False
            rel = _rel_posix(root, target) if target.is_file() else _safe_rel(raw_path.strip())
            if rel is None or num <= 0:
                return False
            if limit_reached:
                truncated = True
                return True
            counts.append({"path": rel, "count": num})
            total_matches += num
            if len(counts) >= max_results:
                limit_reached = True
            return False

        try:
            event = json.loads(line)
        except ValueError:
            return False
        if not isinstance(event, dict):
            return False
        kind = event.get("type")
        data = event.get("data") or {}
        if kind not in ("match", "context") or not isinstance(data, dict):
            return False
        raw_path = ((data.get("path") or {}).get("text") or "").strip()
        rel = _safe_rel(raw_path)
        if rel is None:
            return False
        try:
            line_num = int(data.get("line_number") or 0)
        except (TypeError, ValueError):
            return False
        line_text = ((data.get("lines") or {}).get("text") or "").rstrip("\r\n")
        safe_line = redact_secrets(line_text[:400])

        if kind == "context":
            if limit_reached:
                # 已达上限后不再收集尾随上下文，只等待“下一条 match”确认截断。
                return False
            last_entry = last_match_by_file.get(rel)
            if (
                last_entry is not None
                and context_lines > 0
                and 0 < line_num - last_entry["line"] <= context_lines
            ):
                last_entry.setdefault("after", []).append(safe_line)
            else:
                buf = pending_before.setdefault(rel, [])
                buf.append(safe_line)
                if context_lines > 0 and len(buf) > context_lines:
                    del buf[:-context_lines]
            return False

        if limit_reached:
            truncated = True
            return True
        entry: dict[str, Any] = {
            "path": rel,
            "line": line_num,
            "text": safe_line,
        }
        if context_lines > 0:
            entry["before"] = pending_before.pop(rel, [])[-context_lines:]
            entry["after"] = []
        matches.append(entry)
        last_match_by_file[rel] = entry
        if len(matches) >= max_results:
            limit_reached = True
        return False

    async def _consume() -> None:
        nonlocal stopped_early
        assert proc is not None and proc.stdout is not None
        while True:
            raw = await proc.stdout.readline()
            if not raw:
                break
            line = raw.decode("utf-8", "replace").rstrip("\r\n")
            if not line.strip():
                continue
            if _handle_line(line):
                stopped_early = True
                await _kill_ripgrep(proc)
                break
        if not stopped_early:
            await proc.wait()

    async def _watch_abort() -> None:
        assert abort_event is not None and proc is not None
        try:
            await abort_event.wait()
        except asyncio.CancelledError:
            return
        if proc.returncode is None:
            try:
                proc.kill()
            except (ProcessLookupError, OSError):
                pass

    abort_task: asyncio.Task[None] | None = (
        asyncio.create_task(_watch_abort()) if abort_event is not None else None
    )
    stderr_task: asyncio.Task[bytes] | None = (
        asyncio.create_task(proc.stderr.read()) if proc.stderr is not None else None
    )

    timed_out = False
    stream_failed = False
    cancelled = False
    try:
        await asyncio.wait_for(_consume(), timeout=_RG_TIMEOUT_SECONDS)
    except asyncio.CancelledError:
        # CancelledError 继承 BaseException，不会被下面的 except Exception 捕获。
        # 必须显式标记并在 finally 中杀掉子进程，杜绝孤儿 rg（S2-P1-6）。
        cancelled = True
        raise
    except asyncio.TimeoutError:
        timed_out = True
    except ValueError:
        # 单行超过 StreamReader 上限（例如压缩后的超长行）：回退 Python 引擎。
        stream_failed = True
    except Exception:
        stream_failed = True
        logger.debug("ripgrep streaming failed, falling back to python", exc_info=True)
    finally:
        if abort_task is not None:
            abort_task.cancel()
        if cancelled or timed_out or stream_failed or proc.returncode is None:
            # 非正常读完即终止：取消/超时/流失败/仍存活都杀子进程。
            await _kill_ripgrep(proc)
        if stderr_task is not None:
            try:
                await asyncio.wait_for(stderr_task, timeout=2.0)
            except Exception:
                stderr_task.cancel()
        try:
            await asyncio.wait_for(proc.wait(), timeout=2.0)
        except Exception:
            pass

    aborted = abort_event is not None and abort_event.is_set()
    # 用户取消优先于回退：绝不能在取消后启动不受中断的 Python 全量扫描。
    if (timed_out or stream_failed) and not aborted and not limit_reached:
        return None
    if (timed_out or stream_failed) and limit_reached:
        # 已达上限但扫描未完成（超时/流失败）：保守标记截断，避免误导为“只有这些”。
        truncated = True

    # rg 退出码：0=有命中，1=无命中，>=2=报错（例如不兼容的 PCRE 特性）。
    if not stopped_early and not aborted and proc.returncode not in (0, 1):
        if not limit_reached:
            return None
        # 已收集到上限内的结果但 rg 报错：保留部分结果并保守标记截断。
        truncated = True

    if output_mode == "files_with_matches":
        payload: dict[str, Any] = {
            "files": files,
            "count": len(files),
            "truncated": truncated,
            "engine": "ripgrep",
        }
    elif output_mode == "count":
        payload = {
            "counts": counts,
            "total_matches": total_matches,
            "count": len(counts),
            "truncated": truncated,
            "engine": "ripgrep",
        }
    else:
        payload = {
            "matches": matches,
            "count": len(matches),
            "truncated": truncated,
            "engine": "ripgrep",
        }
    if aborted:
        # 调用方（工具 UI / 日志）据此区分“用户取消后返回的部分结果”与正常完成。
        payload["aborted"] = True
        logger.debug(
            "grep aborted by user after %d results (mode=%s)",
            payload["count"],
            output_mode,
        )
    return payload


@asynccontextmanager
async def _maybe_db_session(ctx: ExtensionContext):
    if ctx.db is not None:
        yield ctx.db
        return
    async with SessionLocal() as session:
        yield session


async def _exec_list_dir(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    try:
        root = _resolve_root(ctx)
        raw_path = str(args.get("path") or ".").strip() or "."
        target = resolve_within(root, raw_path)
    except (PathEscapeError, ValueError) as exc:
        return ToolExecutionResult.error_json(str(exc))

    rel = _rel_posix(root, target)
    if not target.exists():
        return ToolExecutionResult.error_json(f"directory not found: {rel}")
    if target.is_file():
        return ToolExecutionResult.error_json(
            f"path is a file, not a directory: {rel}. Use read_file instead."
        )

    depth = max(1, min(int(args.get("depth") or 1), 4))
    entries, truncated = await asyncio.to_thread(_list_dir_sync, root, target, depth)
    return ToolExecutionResult.ok_json(
        {
            "ok": True,
            "path": rel,
            "depth": depth,
            "entries": entries,
            "count": len(entries),
            "truncated": truncated,
        }
    )


async def _exec_glob(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    pattern = str(args.get("pattern") or "").strip()
    if not pattern:
        return ToolExecutionResult.error_json("pattern is required")
    if (
        pattern.startswith(("/", "\\"))
        or Path(pattern).is_absolute()
        or ".." in re.split(r"[\\/]", pattern)
    ):
        return ToolExecutionResult.error_json(
            f"invalid glob pattern (must be relative within workspace): {pattern}"
        )
    try:
        root = _resolve_root(ctx)
        raw_path = str(args.get("path") or ".").strip() or "."
        base = resolve_within(root, raw_path)
    except (PathEscapeError, ValueError) as exc:
        return ToolExecutionResult.error_json(str(exc))

    if not base.is_dir():
        return ToolExecutionResult.error_json(f"directory not found: {_rel_posix(root, base)}")

    max_results = max(1, min(int(args.get("max_results") or 100), 300))
    try:
        files, truncated = await asyncio.to_thread(_glob_sync, root, base, pattern, max_results)
    except (ValueError, NotImplementedError) as exc:
        return ToolExecutionResult.error_json(f"invalid glob pattern: {exc}")

    return ToolExecutionResult.ok_json(
        {
            "ok": True,
            "pattern": pattern,
            "files": files,
            "count": len(files),
            "truncated": truncated,
        }
    )


async def _exec_grep(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    pattern = str(args.get("pattern") or "")
    if not pattern:
        return ToolExecutionResult.error_json("pattern is required")

    output_mode = str(args.get("output_mode") or "content").strip().lower()
    if output_mode not in _GREP_OUTPUT_MODES:
        return ToolExecutionResult.error_json(
            f"unsupported output_mode: {output_mode}. expected one of {', '.join(_GREP_OUTPUT_MODES)}"
        )

    raw_case = args.get("case_sensitive")
    case_sensitive = True if raw_case is None else bool(raw_case)
    context_lines = max(0, min(int(args.get("context_lines") or 0), 5))
    if output_mode != "content":
        context_lines = 0

    try:
        regex = re.compile(pattern, 0 if case_sensitive else re.IGNORECASE)
    except re.error as exc:
        return ToolExecutionResult.error_json(f"invalid regex pattern: {exc}")

    try:
        root = _resolve_root(ctx)
        raw_path = str(args.get("path") or ".").strip() or "."
        target = resolve_within(root, raw_path)
    except (PathEscapeError, ValueError) as exc:
        return ToolExecutionResult.error_json(str(exc))

    max_results = max(1, min(int(args.get("max_results") or 50), 200))
    include_glob = str(args.get("include") or "").strip()

    if not target.exists():
        return ToolExecutionResult.error_json(f"path not found: {_rel_posix(root, target)}")

    if target.is_file() and is_sensitive_relative_path(_rel_posix(root, target)):
        if output_mode == "files_with_matches":
            return ToolExecutionResult.ok_json(
                {
                    "ok": True,
                    "pattern": pattern,
                    "output_mode": output_mode,
                    "files": [],
                    "count": 0,
                    "truncated": False,
                }
            )
        if output_mode == "count":
            return ToolExecutionResult.ok_json(
                {
                    "ok": True,
                    "pattern": pattern,
                    "output_mode": output_mode,
                    "counts": [],
                    "total_matches": 0,
                    "count": 0,
                    "truncated": False,
                }
            )
        return ToolExecutionResult.ok_json(
            {
                "ok": True,
                "pattern": pattern,
                "output_mode": output_mode,
                "matches": [],
                "count": 0,
                "truncated": False,
            }
        )

    payload: dict[str, Any] | None = None
    rg_bin = shutil.which("rg")
    if rg_bin:
        payload = await _grep_with_ripgrep(
            rg_bin=rg_bin,
            root=root,
            target=target,
            pattern=pattern,
            include_glob=include_glob,
            max_results=max_results,
            output_mode=output_mode,
            case_sensitive=case_sensitive,
            context_lines=context_lines,
            abort_event=getattr(ctx, "abort_event", None),
        )
    if payload is None:
        payload = await asyncio.to_thread(
            _grep_python_sync,
            root=root,
            target=target,
            regex=regex,
            include_glob=include_glob,
            max_results=max_results,
            output_mode=output_mode,
            context_lines=context_lines,
        )

    return ToolExecutionResult.ok_json(
        {
            "ok": True,
            "pattern": pattern,
            "output_mode": output_mode,
            **payload,
        }
    )


async def _exec_explore_code(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    root = _resolve_root(ctx)
    query = str(args.get("query") or "").strip()
    raw_symbols = args.get("symbols") or []
    symbols = (
        [str(s).strip() for s in raw_symbols if str(s).strip()]
        if isinstance(raw_symbols, list)
        else []
    )
    path = str(args.get("path") or "").strip() or None
    depth = max(0, min(int(args.get("depth") if args.get("depth") is not None else 1), 3))

    if ctx.index_job_id is not None:
        try:
            async with _maybe_db_session(ctx) as session:
                res = await kb_explore(
                    session,
                    ctx.index_job_id,
                    root,
                    query=query,
                    symbols=symbols,
                    path=path,
                    depth=depth,
                )
            session_key = ctx.conversation_id or "default"
            for cit in res.citations:
                cpath = str(cit.get("path") or "").strip()
                if not cpath or is_sensitive_relative_path(cpath):
                    continue
                try:
                    target = resolve_within(root, cpath)
                    if target.is_file():
                        record_file_read(session_key, cpath, mtime_ns=target.stat().st_mtime_ns)
                except (PathEscapeError, OSError, ValueError):
                    pass

            context_text = res.context[:_MAX_EXPLORE_CHARS]
            return ToolExecutionResult.ok_json(
                {
                    "ok": True,
                    "found": res.found,
                    "context": context_text,
                    "citations": res.citations,
                    "anchors": len(res.citations),
                },
                details={"citations": list(res.citations), "found": res.found},
                max_chars=_MAX_EXPLORE_CHARS + 2000,
            )
        except Exception as exc:
            logger.debug("explore_code db lookup failed, falling back to hot graph: %s", exc)

    # 无数据库索引时退化为 HotGraphOverlay 内存符号检索
    hot = get_hot_graph()
    terms = list(symbols)
    if query and not terms:
        terms.append(query)
    hits: list[dict[str, Any]] = []
    for term in terms[:5]:
        for sym, file_path in hot.lookup_symbols(root, term, limit=8):
            hits.append(
                {
                    "path": file_path,
                    "name": sym.qualified_name or sym.name,
                    "kind": sym.kind,
                    "start_line": sym.start_line,
                    "end_line": sym.end_line,
                }
            )
    return ToolExecutionResult.ok_json(
        {
            "ok": True,
            "found": bool(hits),
            "mode": "hot_graph",
            "hits": hits,
            "context": "\n".join(
                f"{h['path']}:{h['start_line']}-{h['end_line']} {h['kind']} {h['name']}"
                for h in hits
            ),
        },
        details={"citations": []},
    )


async def _exec_search_code(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    query = str(args.get("query") or "").strip()
    if not query:
        return ToolExecutionResult.error_json("query is required")
    if ctx.index_job_id is None:
        return ToolExecutionResult.error_json(
            "workspace has no active index; use grep, glob, list_dir, and read_file directly or build an index first"
        )

    mode = str(args.get("mode") or "hybrid").strip().lower()
    if mode not in SEARCH_MODES:
        return ToolExecutionResult.error_json(
            f"unsupported search mode: {mode}. expected one of {', '.join(SEARCH_MODES)}"
        )

    root = _resolve_root(ctx)
    top_k = max(1, min(int(args.get("top_k") or 8), 20))
    hot = get_hot_graph()
    report: FreshnessReport | None = None

    async with _maybe_db_session(ctx) as session:
        hits = await hybrid_search(
            session,
            ctx.index_job_id,
            query,
            top_k=top_k,
            mode=mode,  # type: ignore[arg-type]
        )
        if hits:
            unique_paths = list(dict.fromkeys(h.path for h in hits if h.path))
            repo_rows: list[RepoFile] = []
            if unique_paths:
                try:
                    repo_rows = list(
                        (
                            await session.execute(
                                select(RepoFile).where(
                                    RepoFile.index_job_id == ctx.index_job_id,
                                    RepoFile.path.in_(unique_paths),
                                )
                            )
                        ).scalars()
                    )
                except Exception:
                    # 兼容单元测试中仅模拟检索查询的简化会话桩
                    logger.debug("search_code freshness lookup skipped", exc_info=True)
            if repo_rows:
                fresh_hot_paths = await asyncio.to_thread(
                    lambda: {_norm_path(p) for p in unique_paths if hot.is_snapshot_fresh(root, p)}
                )
                cold_rows = [
                    row for row in repo_rows if _norm_path(row.path) not in fresh_hot_paths
                ]
                report = await kb_check_files(root, cold_rows)
                if fresh_hot_paths:
                    if report.stale:
                        report.stale = [
                            item for item in report.stale if _norm_path(item) not in fresh_hot_paths
                        ]
                    report.checked += len(fresh_hot_paths)

    citations = [
        {
            "path": h.path,
            "start_line": h.start_line,
            "end_line": h.end_line,
            "score": round(float(h.score), 4),
            "symbol_name": h.symbol_name,
        }
        for h in hits
    ]
    return ToolExecutionResult.ok_json(
        {
            "ok": True,
            "query": query,
            "mode": mode,
            "hits": [h.to_dict() for h in hits],
            "context": pack_context(hits) if hits else "",
            "freshness_notice": report.notice() if report else "",
            "citations": citations,
        },
        details={"citations": citations},
    )


def _apply_star_patch_files(root: Path, patch_text: str) -> list[str]:
    """解析并原子应用 ``*** Begin Patch`` 风格补丁，写前全量校验路径与敏感保护。"""
    lines = patch_text.splitlines()
    ops: list[tuple[str, str, list[str]]] = []
    curr_kind: str | None = None
    curr_path: str | None = None
    curr_body: list[str] = []

    def _flush() -> None:
        nonlocal curr_kind, curr_path, curr_body
        if curr_kind and curr_path:
            ops.append((curr_kind, curr_path, list(curr_body)))
        curr_kind, curr_path, curr_body = None, None, []

    for line in lines:
        if line.startswith("*** Begin Patch"):
            continue
        if line.startswith("*** End Patch"):
            _flush()
            break
        if line.startswith("*** Add File:"):
            _flush()
            curr_kind = "add"
            curr_path = line.split(":", 1)[1].strip()
        elif line.startswith("*** Update File:"):
            _flush()
            curr_kind = "update"
            curr_path = line.split(":", 1)[1].strip()
        elif line.startswith("*** Delete File:"):
            _flush()
            curr_kind = "delete"
            curr_path = line.split(":", 1)[1].strip()
        elif curr_kind is not None:
            curr_body.append(line)
    _flush()

    if not ops:
        raise PatchError("empty patch")

    staged: list[tuple[str, Path, str | None]] = []
    touched: list[str] = []

    for kind, raw_path, body in ops:
        target = resolve_within(root, raw_path)
        rel = target.relative_to(root.resolve()).as_posix()
        if is_sensitive_relative_path(rel) or is_write_protected_relative_path(rel):
            raise PermissionError(f"path is protected from write: {rel}")

        if kind == "add":
            if target.exists():
                raise PatchError(f"new file target already exists: {rel}")
            new_lines = [ln[1:] if ln.startswith("+") else ln for ln in body]
            text = "\n".join(new_lines) + ("\n" if new_lines else "")
            staged.append(("write", target, text))
        elif kind == "delete":
            if not target.is_file():
                raise PatchError(f"delete target does not exist: {rel}")
            staged.append(("delete", target, None))
        else:
            if not target.is_file():
                raise PatchError(f"update target does not exist: {rel}")
            # 与 edit_file 对齐：先按 stat 体积预检，避免把超大文件整体读入内存；
            # 二进制文件一旦被当作文本解码再写回会损坏原始字节，必须在解码前拒绝。
            try:
                target_size = target.stat().st_size
            except OSError as exc:
                raise PatchError(f"cannot stat patch target: {rel}: {exc}") from exc
            if target_size > MAX_EDIT_CONTENT_BYTES:
                raise PatchError(
                    f"patch target exceeds {_format_patch_limit()} safety limit: {rel}"
                )
            raw_bytes = target.read_bytes()
            if len(raw_bytes) > MAX_EDIT_CONTENT_BYTES:
                raise PatchError(
                    f"patch target exceeds {_format_patch_limit()} safety limit: {rel}"
                )
            if is_binary_bytes(raw_bytes):
                raise PatchError(f"binary file cannot be patched as text: {rel}")
            eol = "\r\n" if b"\r\n" in raw_bytes else "\n"
            # 严格 UTF-8 解码：非 UTF-8 文件禁止用 errors="replace" 解码后回写，
            # 否则未命中 hunk 的非法字节会被替换符覆盖，造成静默数据损坏。
            try:
                original = raw_bytes.decode("utf-8").splitlines()
            except UnicodeDecodeError as exc:
                raise PatchError(
                    f"patch target is not valid UTF-8: {rel} "
                    f"(invalid byte sequence at offset {exc.start})"
                ) from exc
            # 按 @@ 拆分多 hunk 块并依次匹配替换；兼容裸空行，纯 '+' hunk 在非空/多 hunk 场景按位置插入。
            hunks: list[list[str]] = []
            current_hunk: list[str] = []
            for ln in body:
                if ln.startswith("@@"):
                    if current_hunk:
                        hunks.append(current_hunk)
                        current_hunk = []
                    continue
                current_hunk.append(ln)
            if current_hunk:
                hunks.append(current_hunk)

            updated_lines = list(original)
            cursor = 0
            for hk in hunks:
                trimmed_hk = list(hk)
                while trimmed_hk and trimmed_hk[0] == "":
                    trimmed_hk.pop(0)
                while trimmed_hk and trimmed_hk[-1] == "":
                    trimmed_hk.pop()
                if not trimmed_hk:
                    continue
                norm_hk = [" " if ln == "" else ln for ln in trimmed_hk]
                old_seg = [ln[1:] for ln in norm_hk if ln.startswith(("-", " "))]
                new_seg = [ln[1:] for ln in norm_hk if ln.startswith(("+", " "))]
                if old_seg:
                    m = len(old_seg)
                    matched_at = -1
                    for idx in range(cursor, len(updated_lines) - m + 1):
                        if updated_lines[idx : idx + m] == old_seg:
                            matched_at = idx
                            break
                    if matched_at < 0:
                        for idx in range(0, min(cursor, len(updated_lines) - m + 1)):
                            if updated_lines[idx : idx + m] == old_seg:
                                matched_at = idx
                                break
                    if matched_at < 0:
                        raise PatchError(f"patch hunk mismatch in {rel}")
                    updated_lines = (
                        updated_lines[:matched_at] + new_seg + updated_lines[matched_at + m :]
                    )
                    cursor = matched_at + len(new_seg)
                else:
                    repl = [
                        ln[1:] if ln.startswith("+") else ln[1:] if ln.startswith(" ") else ln
                        for ln in norm_hk
                    ]
                    if not updated_lines:
                        updated_lines = repl
                        cursor = len(updated_lines)
                    else:
                        updated_lines[cursor:cursor] = repl
                        cursor += len(repl)
            updated_text = eol.join(updated_lines) + (eol if updated_lines else "")
            staged.append(("write", target, updated_text))
        if rel not in touched:
            touched.append(rel)

    for action, target, content in staged:
        if action == "delete":
            target.unlink(missing_ok=True)
        else:
            target.parent.mkdir(parents=True, exist_ok=True)
            # 同目录临时文件 + os.replace：所有 hunk 校验通过后才逐文件原子替换
            atomic_write_bytes(target, (content or "").encode("utf-8"))
    return touched


def _apply_unified_patch_atomically(root: Path, patch_text: str) -> list[str]:
    """在临时目录副本上应用 unified diff，再把结果逐文件原子替换回工作区。

    ``apply_patch`` 内部会直接写目标文件；这里先复制目标到临时副本，确保解析、
    上下文校验与 hunks 应用全部成功后才用 ``os.replace`` 一次性替换真实文件，
    失败时工作区保持零副作用，成功时也不会留下半截文件。
    """
    patches = parse_unified_diff(patch_text)
    rel_paths = [patch.path for patch in patches]
    with tempfile.TemporaryDirectory(prefix="codehive-patch-") as tmp_dir:
        staging_root = Path(tmp_dir)
        for rel in rel_paths:
            source = resolve_within(root, rel)
            if not source.is_file():
                continue
            staged_target = staging_root / rel
            staged_target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, staged_target)

        applied = apply_unified_patch(staging_root, patch_text)
        for rel in applied:
            staged_target = staging_root / rel
            real_target = resolve_within(root, rel)
            if staged_target.is_file():
                real_target.parent.mkdir(parents=True, exist_ok=True)
                atomic_write_bytes(real_target, staged_target.read_bytes())
            else:
                real_target.unlink(missing_ok=True)
    return applied


async def _exec_apply_patch(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    raw_patch = str(args.get("patch") or "")
    if not raw_patch.strip():
        return ToolExecutionResult.error_json("patch is required")

    root = _resolve_root(ctx)
    paths = extract_write_paths("apply_patch", {"patch": raw_patch})
    if not paths:
        return ToolExecutionResult.error_json("could not parse valid workspace paths from patch")

    targets: list[Path] = []
    for rel in paths:
        try:
            target = resolve_within(root, rel)
        except (PathEscapeError, ValueError) as exc:
            return ToolExecutionResult.error_json(str(exc))
        if is_sensitive_relative_path(rel) or is_write_protected_relative_path(rel):
            return ToolExecutionResult.error_json(f"path is protected from write: {rel}")
        targets.append(target)

    if ctx.state.get("human_gate_passed") is False:
        return ToolExecutionResult(
            content=redact_secrets(
                ToolExecutionResult.ok_json(
                    {
                        "ok": False,
                        "pending_approval": True,
                        "paths": paths,
                        "error": "apply_patch requires human approval before any disk write",
                    }
                ).content
            ),
            is_error=True,
            details={"pending_approval": True, "paths": paths},
        )

    cleaned = strip_code_fence(raw_patch)
    try:
        # 与 write_file / edit_file 共用路径写锁；多路径按排序加锁避免死锁
        async with file_write_locks(targets):
            if "*** Begin Patch" in cleaned:
                applied = _apply_star_patch_files(root, cleaned)
            else:
                applied = _apply_unified_patch_atomically(root, cleaned)
    except (PatchError, PathEscapeError, PermissionError, ValueError, OSError) as exc:
        return ToolExecutionResult.error_json(str(exc))

    return ToolExecutionResult.ok_json(
        {
            "ok": True,
            "paths": applied,
            "diff": cleaned[:4000],
        },
        details={"paths": applied, "diff": cleaned[:4000]},
    )


def _notify_file_written(ctx: ExtensionContext, rel_path: str) -> None:
    try:
        hot = get_hot_graph()
        target = resolve_within(ctx.workspace_root, rel_path)
        if target.is_file():
            hot.update_file(ctx.workspace_root, rel_path)
        else:
            hot.remove_file(ctx.workspace_root, rel_path)
        if ctx.workspace_id:
            get_index_scheduler().mark_dirty(ctx.workspace_id, ctx.workspace_root, rel_path)
    except Exception:
        logger.debug("sync hot graph after write failed for %s", rel_path, exc_info=True)


class KBToolsExtension(Extension):
    """知识库检索、工作区浏览、结构化补丁与热层同步扩展。"""

    name = "kb_tools"

    def setup(self, api: ExtensionAPI) -> None:
        api.register_tool(
            ToolDefinition(
                name="list_dir",
                label="列出目录",
                read_only=True,
                description="列出工作区指定目录下的文件和子目录（自动跳过忽略目录与敏感路径）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {
                            "type": "string",
                            "description": "相对工作区根的目录路径，默认 '.'",
                        },
                        "depth": {"type": "integer", "description": "递归深度（1-4），默认 1"},
                    },
                },
                execute=_exec_list_dir,
            )
        )
        api.register_tool(
            ToolDefinition(
                name="glob",
                label="匹配文件",
                read_only=True,
                description="使用通配符模式（如 **/*.py）在工作区中查找匹配的文件路径。",
                parameters={
                    "type": "object",
                    "properties": {
                        "pattern": {"type": "string", "description": "Glob 匹配模式"},
                        "path": {"type": "string", "description": "起始相对目录，默认 '.'"},
                        "max_results": {"type": "integer", "description": "最多返回条数"},
                    },
                    "required": ["pattern"],
                },
                execute=_exec_glob,
            )
        )
        api.register_tool(
            ToolDefinition(
                name="grep",
                label="正则搜索",
                read_only=True,
                description="使用正则表达式在工作区文本文件中实时搜索（优先 ripgrep，遵循 .gitignore，自动跳过二进制与敏感文件）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "pattern": {"type": "string", "description": "正则表达式"},
                        "path": {"type": "string", "description": "搜索目录或单文件路径，默认 '.'"},
                        "include": {"type": "string", "description": "可选文件通配过滤（如 *.py）"},
                        "max_results": {
                            "type": "integer",
                            "description": "最大返回条数，默认 50（上限 200）",
                        },
                        "output_mode": {
                            "type": "string",
                            "enum": ["content", "files_with_matches", "count"],
                            "description": "输出模式：content（匹配行，默认）、files_with_matches（仅命中文件列表）、count（按文件统计次数）",
                        },
                        "case_sensitive": {
                            "type": "boolean",
                            "description": "是否区分大小写，默认 true",
                        },
                        "context_lines": {
                            "type": "integer",
                            "description": "匹配行前后上下文行数（0-5），仅 content 模式有效",
                        },
                    },
                    "required": ["pattern"],
                },
                execute=_exec_grep,
            )
        )
        api.register_tool(
            ToolDefinition(
                name="explore_code",
                label="图谱探索",
                read_only=True,
                description="基于代码图谱与热层符号索引，一次性返回目标符号带行号的源码、调用路径与影响面。",
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "自然语言问题或关键字"},
                        "symbols": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "精确符号名列表（如 ['AuthService.login']）",
                        },
                        "path": {"type": "string", "description": "限定范围文件或目录路径"},
                        "depth": {"type": "integer", "description": "图扩展跳数（0-3）"},
                    },
                },
                execute=_exec_explore_code,
            )
        )
        api.register_tool(
            ToolDefinition(
                name="search_code",
                label="语义检索",
                read_only=True,
                description="在当前活动索引快照上执行代码检索（默认 hybrid：向量+关键词+符号+图融合），返回相关代码片段与新鲜度提示。",
                parameters={
                    "type": "object",
                    "properties": {
                        "query": {"type": "string", "description": "检索查询语句"},
                        "top_k": {"type": "integer", "description": "返回结果条数，默认 8"},
                        "mode": {
                            "type": "string",
                            "enum": ["hybrid", "vector", "keyword"],
                            "description": "检索模式：hybrid（默认融合检索）、vector（纯向量语义）、keyword（仅关键词与符号名）",
                        },
                    },
                    "required": ["query"],
                },
                execute=_exec_search_code,
            )
        )
        api.register_tool(
            ToolDefinition(
                name="apply_patch",
                label="应用补丁",
                read_only=False,
                description=(
                    "将 Unified Diff 或多文件 Patch 原子应用到工作区文件。"
                    "Requires human approval before any disk write（未批准前零副作用）。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "patch": {"type": "string", "description": "Unified Diff 或 Patch 文本"},
                    },
                    "required": ["patch"],
                },
                execute=_exec_apply_patch,
            )
        )

        async def _on_tool_result(
            call: ToolCallBlock, result: ToolResultBlock, ctx: ExtensionContext
        ) -> None:
            if result.is_error or call.name not in {"write_file", "edit_file", "apply_patch"}:
                return None
            paths = extract_write_paths(call.name, call.arguments) or []
            for rel in paths:
                _notify_file_written(ctx, rel)
            return None

        api.on("tool_result", _on_tool_result, name="sync_hot_graph_after_write")
