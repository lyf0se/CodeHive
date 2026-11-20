"""会话级 Git Worktree 隔离生命周期服务。

基于 ``ExecutionRoot`` 与 ``git_service`` 为每个 Coding Agent 会话提供独立的
Git Worktree 隔离工作目录、状态与统一 Diff 查询、安全合入主工作区（含冲突
自动回滚保护与热层图谱同步）以及丢弃清理能力。
"""

from __future__ import annotations

import inspect
import logging
import re
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.core.errors import AppError
from app.core.security import is_binary_bytes, is_sensitive_relative_path
from app.services import git_service
from app.services.execution_root import (
    ExecutionRoot,
    _coerce_optional_uuid,
    _normalize_conversation_id,
    bind_execution_root,
    get_bound_execution_root,
    unbind_execution_root,
)

logger = logging.getLogger(__name__)

# 需要从会话变更统计、自动暂存及主工作区脏状态校验中排除的内部目录与缓存文件名。
_IGNORED_DIR_PARTS = frozenset(
    {
        ".codehive",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
    }
)
_IGNORED_FILE_SUFFIXES = (".pyc", ".pyo")

# 单批 git add 传参上限，避免在 Windows 下触发命令行长度限制。
_GIT_ADD_BATCH_SIZE = 100


@dataclass(frozen=True, slots=True)
class WorktreeSessionInfo:
    """单个会话关联的 Git Worktree 隔离元数据记录。"""

    conversation_id: str
    workspace_id: uuid.UUID | None
    workspace_root: Path
    worktree_path: Path
    branch: str
    base_commit: str
    worktree_root: Path | None
    created_at: float


# 会话 Worktree 元数据内存注册表与可重入线程锁（锁内仅做内存读写，绝不跨越 await）。
_SESSION_LOCK = threading.RLock()
_WORKTREE_SESSIONS: dict[str, WorktreeSessionInfo] = {}


def _safe_session_key(conversation_id: uuid.UUID | str | None) -> str:
    """安全规范化会话标识；空值返回空字符串，非空值遵循 ExecutionRoot 键策略。"""
    raw = str(conversation_id).strip() if conversation_id is not None else ""
    if not raw:
        return ""
    return _normalize_conversation_id(raw)


def clear_worktree_sessions() -> None:
    """清空全部会话 Worktree 元数据记录（主要用于测试隔离清理）。"""
    with _SESSION_LOCK:
        _WORKTREE_SESSIONS.clear()


def get_worktree_session_info(
    conversation_id: uuid.UUID | str,
) -> WorktreeSessionInfo | None:
    """按规范化会话标识查询 Worktree 元数据，未登记时返回 None。"""
    key = _safe_session_key(conversation_id)
    if not key:
        return None
    with _SESSION_LOCK:
        return _WORKTREE_SESSIONS.get(key)


def _set_worktree_session_info(info: WorktreeSessionInfo) -> None:
    """线程安全地写入会话 Worktree 元数据记录。"""
    with _SESSION_LOCK:
        _WORKTREE_SESSIONS[info.conversation_id] = info


def _pop_worktree_session_info(key: str) -> WorktreeSessionInfo | None:
    """线程安全地移除并返回指定会话的 Worktree 元数据记录。"""
    if not key:
        return None
    with _SESSION_LOCK:
        return _WORKTREE_SESSIONS.pop(key, None)


def _normalize_rel_path(rel_path: str) -> str:
    """将 Git 输出的相对路径规范化为统一的 POSIX 形式。"""
    cleaned = str(rel_path or "").strip().replace("\\", "/")
    while cleaned.startswith("./"):
        cleaned = cleaned[2:]
    return cleaned.lstrip("/")


def _is_ignored_worktree_path(rel_path: str) -> bool:
    """判断路径是否属于 ``.codehive/``、临时缓存目录或敏感文件。"""
    norm = _normalize_rel_path(rel_path)
    if not norm:
        return True
    parts = [part for part in norm.split("/") if part and part != "."]
    if not parts:
        return True
    if any(part.lower() in _IGNORED_DIR_PARTS for part in parts):
        return True
    if parts[-1].lower().endswith(_IGNORED_FILE_SUFFIXES):
        return True
    return is_sensitive_relative_path(norm)


def _default_worktree_name(conv_key: str) -> str:
    """基于规范化会话 ID 生成合法的默认 Worktree 名称。"""
    cleaned = re.sub(r"[^A-Za-z0-9_-]+", "", conv_key)
    short = cleaned[:8] or "session"
    return f"chat-{short}"


def _require_git_workspace(ws_root: Path) -> None:
    """校验主工作区目录存在且为有效的 Git 仓库。"""
    if not ws_root.is_dir():
        raise AppError(400, "workspace_not_found", "主工作区目录不存在")
    if not (ws_root / ".git").exists():
        raise AppError(400, "not_a_git_repo", "当前工作区不是 git 仓库")


async def _resolve_commit_sha(repo_root: Path, ref: str) -> str:
    """在指定仓库中解析引用对应的提交 SHA，解析失败时安全返回空字符串。"""
    target = (ref or "HEAD").strip()
    if not target or target.startswith("-") or not git_service.REF_PATTERN.match(target):
        return ""
    code, out, _ = await git_service._run_git(
        ["rev-parse", "--verify", f"{target}^{{commit}}"],
        cwd=repo_root,
    )
    if code == 0 and out.strip():
        return out.strip()
    code, out, _ = await git_service._run_git(
        ["rev-parse", "--verify", target],
        cwd=repo_root,
    )
    return out.strip() if code == 0 else ""


async def _infer_base_commit(ws_root: Path, wt_path: Path) -> str:
    """在缺失会话元数据时安全推断 Worktree 的基线提交 SHA。"""
    ws_head = await git_service.current_commit(ws_root)
    if ws_head:
        code, out, _ = await git_service._run_git(
            ["merge-base", "HEAD", ws_head],
            cwd=wt_path,
        )
        if code == 0 and out.strip():
            return out.strip()
    wt_head = await git_service.current_commit(wt_path)
    return wt_head or ws_head or ""


async def _effective_managed_worktree_root(
    ws_root: Path,
    wt_path: Path,
    recorded_wt_root: Path | None,
) -> Path | None:
    """解析用于移除 Worktree 的受管根目录（兼容重连兜底场景）。"""
    if recorded_wt_root is not None:
        return recorded_wt_root
    default_managed = git_service._worktree_root(None)
    if wt_path.is_relative_to(default_managed):
        return None
    # 重连后内存记录缺失时，仅对确实登记在当前仓库工作树列表中的次级工作树兜底推断父目录。
    worktrees = await git_service.list_worktrees(ws_root, worktree_root=wt_path.parent)
    resolved_wt = wt_path.expanduser().resolve()
    for item in worktrees:
        if not item.get("primary") and Path(item["path"]).expanduser().resolve() == resolved_wt:
            return wt_path.parent
    return None


def _parse_porcelain_z(stdout: str) -> list[dict[str, str]]:
    """解析 ``git status --porcelain=v1 -z --untracked-files=all`` 输出。"""
    tokens = stdout.split("\0")
    entries: list[dict[str, str]] = []
    index = 0
    while index < len(tokens):
        token = tokens[index]
        index += 1
        if len(token) < 4:
            continue
        xy = token[:2]
        path = _normalize_rel_path(token[3:])
        old_path = ""
        if ("R" in xy or "C" in xy) and index < len(tokens):
            old_path = _normalize_rel_path(tokens[index])
            index += 1
        if path:
            entries.append({"xy": xy, "path": path, "old_path": old_path})
    return entries


def _parse_diff_name_status_z(stdout: str) -> list[dict[str, str]]:
    """解析 ``git diff --name-status -z`` 输出。"""
    tokens = stdout.split("\0")
    entries: list[dict[str, str]] = []
    index = 0
    while index < len(tokens):
        status_token = tokens[index]
        index += 1
        if not status_token:
            continue
        code_char = status_token[:1].upper()
        if code_char in {"R", "C"}:
            if index + 1 >= len(tokens):
                break
            old_path = _normalize_rel_path(tokens[index])
            path = _normalize_rel_path(tokens[index + 1])
            index += 2
        else:
            if index >= len(tokens):
                break
            old_path = ""
            path = _normalize_rel_path(tokens[index])
            index += 1
        normalized_status = "A" if code_char == "C" else ("M" if code_char == "T" else code_char)
        if path:
            entries.append({"status": normalized_status, "path": path, "old_path": old_path})
    return entries


def _parse_diff_name_only_z(stdout: str) -> list[str]:
    """解析 ``git diff --name-only -z`` 输出并过滤内部/缓存路径。"""
    paths: list[str] = []
    for raw in stdout.split("\0"):
        rel = _normalize_rel_path(raw)
        if rel and not _is_ignored_worktree_path(rel):
            paths.append(rel)
    return sorted(dict.fromkeys(paths))


def _status_code_from_xy(xy: str) -> str:
    """将 porcelain 状态双字符映射为统一的变更状态码。"""
    if xy == "??":
        return "?"
    if "R" in xy:
        return "R"
    if "A" in xy:
        return "A"
    if "D" in xy:
        return "D"
    if "M" in xy or "T" in xy:
        return "M"
    return (xy.strip()[:1] or "M").upper()


def _extract_diff_section_paths(section: str) -> list[str]:
    """从单个 ``diff --git`` 片段头提取涉及的相对路径，用于排除过滤。"""
    paths: list[str] = []
    lines = section.splitlines()
    for line in lines[:8]:
        if line.startswith("--- a/"):
            paths.append(_normalize_rel_path(line[6:]))
        elif line.startswith("+++ b/"):
            paths.append(_normalize_rel_path(line[6:]))
    if not paths and lines and lines[0].startswith("diff --git "):
        header_rest = lines[0][len("diff --git ") :]
        if header_rest.startswith("a/") and " b/" in header_rest:
            left, _, right = header_rest[2:].partition(" b/")
            paths.extend([_normalize_rel_path(left), _normalize_rel_path(right)])
    return [p for p in paths if p]


def _filter_unified_diff(raw_diff: str) -> str:
    """剔除统一 Diff 中属于 ``.codehive/`` 或敏感缓存文件的段落。"""
    if not raw_diff:
        return ""
    sections = re.split(r"(?m)^(?=diff --git )", raw_diff)
    kept: list[str] = []
    for section in sections:
        if not section:
            continue
        sec_paths = _extract_diff_section_paths(section)
        if sec_paths and any(_is_ignored_worktree_path(p) for p in sec_paths):
            continue
        kept.append(section)
    return "".join(kept)


def _format_untracked_diff(wt_path: Path, rel_path: str, max_bytes: int) -> str:
    """为未追踪文本新文件构造标准 unified diff 片段；二进制文件仅输出标记。"""
    target = wt_path / rel_path
    if not target.is_file():
        return ""
    try:
        data = target.read_bytes()
    except OSError:
        return ""
    if is_binary_bytes(data):
        return (
            f"diff --git a/{rel_path} b/{rel_path}\n"
            f"new file mode 100644\n"
            f"Binary files /dev/null and b/{rel_path} differ\n"
        )
    if max_bytes > 0 and len(data) > max_bytes:
        data = data[:max_bytes]
    text = data.decode("utf-8", errors="replace")
    if not text:
        return (
            f"diff --git a/{rel_path} b/{rel_path}\n"
            f"new file mode 100644\n"
            f"--- /dev/null\n"
            f"+++ b/{rel_path}\n"
        )
    lines = text.splitlines()
    added_body = "\n".join(f"+{line}" for line in lines)
    return (
        f"diff --git a/{rel_path} b/{rel_path}\n"
        f"new file mode 100644\n"
        f"--- /dev/null\n"
        f"+++ b/{rel_path}\n"
        f"@@ -0,0 +1,{len(lines)} @@\n"
        f"{added_body}\n"
    )


async def _collect_tracked_diff(wt_path: Path, base_commit: str) -> str:
    """在 Worktree 中计算相对基线的全部已追踪改动（含已提交与未提交变更）。"""
    if base_commit:
        args = ["diff", base_commit, "--", ".", ":(exclude).codehive"]
        code, out, _ = await git_service._run_git(args, cwd=wt_path)
        if code != 0:
            code, out, _ = await git_service._run_git(["diff", base_commit], cwd=wt_path)
        return _filter_unified_diff(out) if code == 0 else ""

    wt_head = await git_service.current_commit(wt_path)
    if wt_head:
        code, out, _ = await git_service._run_git(
            ["diff", "HEAD", "--", ".", ":(exclude).codehive"],
            cwd=wt_path,
        )
        if code != 0:
            code, out, _ = await git_service._run_git(["diff", "HEAD"], cwd=wt_path)
        return _filter_unified_diff(out) if code == 0 else ""

    chunks: list[str] = []
    for cmd in (["diff", "--cached"], ["diff"]):
        code, out, _ = await git_service._run_git(cmd, cwd=wt_path)
        if code == 0 and out:
            filtered = _filter_unified_diff(out)
            if filtered:
                chunks.append(filtered)
    return "\n".join(chunks)


def _sync_hot_graph_after_merge(
    ws_root: Path,
    wt_path: Path,
    changed_paths: list[str],
) -> None:
    """合入主工作区后使 Worktree 热图缓存失效，并同步更新主工作区变动文件。"""
    try:
        from app.kb.hot_graph import get_hot_graph

        hot_graph = get_hot_graph()
        hot_graph.clear_workspace(wt_path)
        for rel_path in changed_paths:
            if _is_ignored_worktree_path(rel_path):
                continue
            target = ws_root / rel_path
            try:
                if target.is_file():
                    hot_graph.update_file(ws_root, rel_path)
                else:
                    hot_graph.remove_file(ws_root, rel_path)
            except Exception:
                logger.debug("合入后更新热图单文件失败（已忽略）: %s", rel_path, exc_info=True)
    except Exception:
        logger.debug("合入后同步热层图谱失败（已忽略）", exc_info=True)


def _invalidate_hot_graph_root(target_root: Path) -> None:
    """静默清理指定工作目录在热层图谱中的缓存状态。"""
    try:
        from app.kb.hot_graph import get_hot_graph

        get_hot_graph().clear_workspace(target_root)
    except Exception:
        logger.debug("清理热层图谱缓存失败（已忽略）: %s", target_root, exc_info=True)


async def _shutdown_lsp_workspace(wt_path: Path) -> None:
    """延迟加载 LSP 管理器并静默关闭目标 Worktree 关联的语言服务器进程。"""
    try:
        from app.agents.lsp_client import get_lsp_manager

        manager = get_lsp_manager()
        result = manager.shutdown_workspace(wt_path)
        if inspect.isawaitable(result):
            await result
    except Exception:
        logger.debug("静默关闭 Worktree LSP 会话失败（已忽略）: %s", wt_path, exc_info=True)


async def _cleanup_worktree_artifacts(
    ws_root: Path,
    conv_key: str,
    wt_path: Path,
    branch: str,
    recorded_wt_root: Path | None,
    *,
    force: bool = True,
    delete_branch: bool = True,
    force_delete_branch: bool = False,
) -> None:
    """统一清理会话注册表、ExecutionRoot、热图、LSP、Worktree 目录与临时分支。"""
    _pop_worktree_session_info(conv_key)
    unbind_execution_root(conv_key)
    _invalidate_hot_graph_root(wt_path)
    await _shutdown_lsp_workspace(wt_path)

    effective_wt_root = await _effective_managed_worktree_root(
        ws_root,
        wt_path,
        recorded_wt_root,
    )
    managed_root = git_service._worktree_root(effective_wt_root)
    resolved_wt = wt_path.expanduser().resolve()
    resolved_ws = ws_root.expanduser().resolve()

    if (
        resolved_wt.exists()
        and (resolved_wt / ".git").exists()
        and resolved_wt != resolved_ws
        and resolved_wt.is_relative_to(managed_root)
    ):
        await git_service.remove_worktree(
            ws_root,
            str(resolved_wt),
            force=force,
            worktree_root=effective_wt_root,
        )
    elif not resolved_wt.exists() and (resolved_ws / ".git").exists():
        await git_service._run_git(["worktree", "prune"], cwd=ws_root)

    if (
        delete_branch
        and branch
        and branch.startswith(git_service.WORKTREE_BRANCH_PREFIX)
        and (resolved_ws / ".git").exists()
    ):
        flag = "-D" if force_delete_branch else "-d"
        await git_service._run_git(["branch", flag, branch], cwd=ws_root)


async def enable_conversation_worktree(
    workspace_root: Path | str,
    conversation_id: uuid.UUID | str,
    *,
    workspace_id: uuid.UUID | None = None,
    name: str | None = None,
    base: str = "",
    worktree_root: Path | None = None,
) -> dict[str, Any]:
    """为指定会话开启并绑定隔离的 Git Worktree（支持幂等重入）。"""
    conv_key = _normalize_conversation_id(conversation_id)
    coerced_uuid = _coerce_optional_uuid(conversation_id)
    ws_root = Path(workspace_root).expanduser().resolve()

    existing_bound = get_bound_execution_root(conv_key)
    existing_info = get_worktree_session_info(conv_key)

    if existing_bound is not None and existing_bound.kind == "worktree":
        if existing_bound.exists():
            return await get_conversation_worktree_status(
                ws_root,
                conv_key,
                include_diff=True,
            )
        # 磁盘目录已失效：清理残留绑定并剪除 Git 失效元数据后重建。
        unbind_execution_root(conv_key)
        _pop_worktree_session_info(conv_key)
        if (ws_root / ".git").exists():
            await git_service._run_git(["worktree", "prune"], cwd=ws_root)
    elif existing_info is not None:
        # 若 ExecutionRoot 未处于绑定状态，则先清除残留会话记录。
        _pop_worktree_session_info(conv_key)

    _require_git_workspace(ws_root)

    wt_name = _default_worktree_name(conv_key) if not name else name
    base_ref = (base or "HEAD").strip()
    base_commit = await _resolve_commit_sha(ws_root, base_ref)

    wt = await git_service.create_worktree(
        ws_root,
        wt_name,
        base=base,
        worktree_root=worktree_root,
    )
    if not base_commit:
        base_commit = str(wt.get("head") or "").strip()

    wt_path = Path(wt["path"]).expanduser().resolve()
    branch = str(wt["branch"])
    created_at = time.time()
    resolved_wt_root = (
        worktree_root.expanduser().resolve() if worktree_root is not None else None
    )

    info = WorktreeSessionInfo(
        conversation_id=conv_key,
        workspace_id=workspace_id,
        workspace_root=ws_root,
        worktree_path=wt_path,
        branch=branch,
        base_commit=base_commit,
        worktree_root=resolved_wt_root,
        created_at=created_at,
    )
    bind_execution_root(
        conv_key,
        ExecutionRoot(
            root_path=wt_path,
            kind="worktree",
            workspace_id=workspace_id,
            conversation_id=coerced_uuid,
            branch=branch,
        ),
    )
    _set_worktree_session_info(info)

    return {
        "active": True,
        "kind": "worktree",
        "workspace_root": str(ws_root),
        "root_path": str(wt_path),
        "branch": branch,
        "base_commit": base_commit,
        "changed_files": [],
        "diff": "",
        "diff_truncated": False,
        "created_at": created_at,
    }


async def get_conversation_worktree_status(
    workspace_root: Path | str,
    conversation_id: uuid.UUID | str,
    *,
    include_diff: bool = True,
    max_diff_chars: int = 40_000,
) -> dict[str, Any]:
    """查询会话当前 Worktree 隔离状态、变更文件列表与统一 Diff。"""
    conv_key = _normalize_conversation_id(conversation_id)
    ws_root = Path(workspace_root).expanduser().resolve()

    bound = get_bound_execution_root(conv_key)
    info = get_worktree_session_info(conv_key)

    if bound is None or bound.kind != "worktree" or not bound.exists():
        if bound is not None and bound.kind == "worktree" and not bound.exists():
            unbind_execution_root(conv_key)
        if info is not None:
            _pop_worktree_session_info(conv_key)
        return {
            "active": False,
            "kind": "workspace",
            "root_path": str(ws_root),
            "branch": "",
            "base_commit": "",
            "changed_files": [],
            "diff": "",
            "diff_truncated": False,
        }

    wt_path = bound.root_path.expanduser().resolve()
    branch = (info.branch if info and info.branch else bound.branch) or (
        await git_service.branch_name(wt_path)
    )
    base_commit = (
        info.base_commit
        if info is not None and info.base_commit
        else await _infer_base_commit(ws_root, wt_path)
    )

    changes_map: dict[str, dict[str, Any]] = {}

    # 1) 汇总自 base_commit 以来已提交到分支的变更。
    if base_commit and (wt_path / ".git").exists():
        code, out, _ = await git_service._run_git(
            ["diff", "--name-status", "-z", f"{base_commit}..HEAD"],
            cwd=wt_path,
        )
        if code == 0:
            for item in _parse_diff_name_status_z(out):
                rel_path = item["path"]
                if _is_ignored_worktree_path(rel_path):
                    continue
                changes_map[rel_path] = {
                    "path": rel_path,
                    "status": item["status"],
                    "committed": True,
                }

    # 2) 汇总 Worktree 内未提交变动（含暂存/未暂存改动与未追踪文件）。
    untracked_paths: list[str] = []
    if (wt_path / ".git").exists():
        code, out, _ = await git_service._run_git(
            ["status", "--porcelain=v1", "-z", "--untracked-files=all"],
            cwd=wt_path,
        )
        if code == 0:
            for entry in _parse_porcelain_z(out):
                rel_path = entry["path"]
                if _is_ignored_worktree_path(rel_path):
                    continue
                status_code = _status_code_from_xy(entry["xy"])
                if status_code == "?":
                    untracked_paths.append(rel_path)
                existing = changes_map.get(rel_path)
                if existing is not None:
                    merged_status = (
                        "A"
                        if existing["status"] == "A" and status_code == "M"
                        else status_code
                    )
                    changes_map[rel_path] = {
                        "path": rel_path,
                        "status": merged_status,
                        "committed": False,
                    }
                else:
                    changes_map[rel_path] = {
                        "path": rel_path,
                        "status": status_code,
                        "committed": False,
                    }

    changed_files = [changes_map[key] for key in sorted(changes_map.keys())]

    diff_text = ""
    diff_truncated = False
    if include_diff and (wt_path / ".git").exists():
        tracked_diff = await _collect_tracked_diff(wt_path, base_commit)
        parts: list[str] = [tracked_diff] if tracked_diff else []
        current_len = len(tracked_diff)
        byte_cap = max(max_diff_chars * 4, 4096) if max_diff_chars >= 0 else 0

        for rel_path in sorted(dict.fromkeys(untracked_paths)):
            if max_diff_chars >= 0 and current_len > max_diff_chars:
                diff_truncated = True
                break
            snippet = _format_untracked_diff(wt_path, rel_path, byte_cap)
            if snippet:
                parts.append(snippet)
                current_len += len(snippet)

        diff_text = "\n".join(part.rstrip("\n") for part in parts if part)
        if parts and diff_text:
            diff_text += "\n"
        if max_diff_chars >= 0 and len(diff_text) > max_diff_chars:
            diff_text = diff_text[:max_diff_chars]
            diff_truncated = True

    return {
        "active": True,
        "kind": "worktree",
        "workspace_root": str(ws_root),
        "root_path": str(wt_path),
        "branch": branch,
        "base_commit": base_commit,
        "changed_files": changed_files,
        "diff": diff_text,
        "diff_truncated": diff_truncated,
        "created_at": info.created_at if info is not None else None,
    }


async def merge_conversation_worktree(
    workspace_root: Path | str,
    conversation_id: uuid.UUID | str,
    *,
    cleanup: bool = True,
    allow_dirty_target: bool = False,
) -> dict[str, Any]:
    """将 Worktree 中的会话改动安全合入主工作区（含脏检查、冲突回滚与热图同步）。"""
    conv_key = _normalize_conversation_id(conversation_id)
    ws_root = Path(workspace_root).expanduser().resolve()

    bound = get_bound_execution_root(conv_key)
    info = get_worktree_session_info(conv_key)

    if bound is None or bound.kind != "worktree" or not bound.exists():
        if bound is not None and bound.kind == "worktree" and not bound.exists():
            unbind_execution_root(conv_key)
        if info is not None:
            _pop_worktree_session_info(conv_key)
        raise AppError(404, "worktree_not_active", "当前会话未开启 Worktree 隔离")

    _require_git_workspace(ws_root)

    wt_path = bound.root_path.expanduser().resolve()
    branch = (info.branch if info and info.branch else bound.branch) or (
        await git_service.branch_name(wt_path)
    )
    info_wt_root = info.worktree_root if info is not None else None
    base_commit = (
        info.base_commit
        if info is not None and info.base_commit
        else await _infer_base_commit(ws_root, wt_path)
    )

    # 1) 若 Worktree 存在未提交改动（排除 .codehive/ 及敏感临时缓存），先显式暂存并提交至隔离分支。
    code, status_out, status_err = await git_service._run_git(
        ["status", "--porcelain=v1", "-z", "--untracked-files=all"],
        cwd=wt_path,
    )
    if code != 0:
        raise AppError(
            500,
            "worktree_status_failed",
            "读取 Worktree 状态失败",
            {"stderr": status_err.strip()[:500]},
        )

    stage_paths: list[str] = []
    for entry in _parse_porcelain_z(status_out):
        rel_path = entry["path"]
        if not _is_ignored_worktree_path(rel_path):
            stage_paths.append(rel_path)
        old_path = entry["old_path"]
        if old_path and not _is_ignored_worktree_path(old_path):
            stage_paths.append(old_path)

    unique_stage_paths = sorted(dict.fromkeys(stage_paths))
    if unique_stage_paths:
        for offset in range(0, len(unique_stage_paths), _GIT_ADD_BATCH_SIZE):
            batch = unique_stage_paths[offset : offset + _GIT_ADD_BATCH_SIZE]
            add_code, _, add_err = await git_service._run_git(
                ["add", "-A", "--", *batch],
                cwd=wt_path,
            )
            if add_code != 0:
                raise AppError(
                    500,
                    "worktree_stage_failed",
                    "暂存 Worktree 改动失败",
                    {"stderr": add_err.strip()[:500]},
                )

        cached_code, _, _ = await git_service._run_git(
            ["diff", "--cached", "--quiet"],
            cwd=wt_path,
        )
        if cached_code != 0:
            commit_code, commit_out, commit_err = await git_service._run_git(
                [
                    "-c",
                    "user.name=CodeHive",
                    "-c",
                    "user.email=codehive@local",
                    "commit",
                    "-m",
                    "codehive: worktree session changes",
                ],
                cwd=wt_path,
            )
            if commit_code != 0:
                raise AppError(
                    500,
                    "worktree_commit_failed",
                    "提交 Worktree 会话改动失败",
                    {"stderr": (commit_err or commit_out).strip()[:500]},
                )

    # 2) 检查 Worktree 当前 HEAD 相对基线是否存在可合入的净改动。
    compare_ref = base_commit or (await git_service.current_commit(ws_root) or "")
    commit_count = 0
    diff_files: list[str] = []
    if compare_ref:
        cnt_code, cnt_out, _ = await git_service._run_git(
            ["rev-list", "--count", f"{compare_ref}..HEAD"],
            cwd=wt_path,
        )
        if cnt_code == 0 and cnt_out.strip().isdigit():
            commit_count = int(cnt_out.strip())

        diff_code, diff_out, _ = await git_service._run_git(
            ["diff", "--name-only", "-z", f"{compare_ref}..HEAD"],
            cwd=wt_path,
        )
        if diff_code == 0:
            diff_files = _parse_diff_name_only_z(diff_out)

    if commit_count == 0 or not diff_files:
        if cleanup:
            await _cleanup_worktree_artifacts(
                ws_root,
                conv_key,
                wt_path,
                branch,
                info_wt_root,
                force=True,
                delete_branch=True,
                force_delete_branch=(commit_count > 0),
            )
        return {
            "merged": False,
            "changed_files": [],
            "branch": branch,
            "cleaned_up": bool(cleanup),
            "message": "Worktree 中无待合入改动",
        }

    # 3) Fail-Closed 校验主工作区是否干净（排除 .codehive/ 及缓存）。
    ws_code, ws_status_out, ws_status_err = await git_service._run_git(
        ["status", "--porcelain=v1", "-z", "--untracked-files=all"],
        cwd=ws_root,
    )
    if ws_code != 0:
        raise AppError(
            500,
            "workspace_status_failed",
            "读取主工作区状态失败",
            {"stderr": ws_status_err.strip()[:500]},
        )

    dirty_ws_files = [
        entry["path"]
        for entry in _parse_porcelain_z(ws_status_out)
        if not _is_ignored_worktree_path(entry["path"])
    ]
    if dirty_ws_files and not allow_dirty_target:
        raise AppError(
            409,
            "workspace_dirty",
            "主工作区存在未提交改动，请先提交或暂存后再合入 Worktree",
            {"dirty_files": sorted(dict.fromkeys(dirty_ws_files))[:50]},
        )

    # 4) 在主工作区执行非快进合入；发生冲突时立即 abort 并保留 Worktree 供人工处理。
    pre_merge_head = await git_service.current_commit(ws_root) or ""
    merge_code, merge_out, merge_err = await git_service._run_git(
        [
            "-c",
            "user.name=CodeHive",
            "-c",
            "user.email=codehive@local",
            "merge",
            "--no-ff",
            "--no-edit",
            branch,
        ],
        cwd=ws_root,
    )
    if merge_code != 0:
        u_code, u_out, _ = await git_service._run_git(
            ["diff", "--name-only", "--diff-filter=U", "-z"],
            cwd=ws_root,
        )
        conflict_files = _parse_diff_name_only_z(u_out) if u_code == 0 else []
        await git_service._run_git(["merge", "--abort"], cwd=ws_root)
        raise AppError(
            409,
            "worktree_merge_conflict",
            "合入 Worktree 时与主工作区发生冲突，已安全回滚合并状态",
            {
                "branch": branch,
                "conflicts": conflict_files,
                "stderr": (merge_err or merge_out).strip()[:1000],
            },
        )

    new_head = await git_service.current_commit(ws_root) or ""
    merged_files = diff_files
    if pre_merge_head and new_head:
        m_code, m_out, _ = await git_service._run_git(
            ["diff", "--name-only", "-z", f"{pre_merge_head}..{new_head}"],
            cwd=ws_root,
        )
        if m_code == 0:
            merged_files = _parse_diff_name_only_z(m_out)

    # 5) 同步热层知识图谱：失效 Worktree 缓存并更新主工作区变动文件。
    _sync_hot_graph_after_merge(ws_root, wt_path, merged_files)

    # 6) 按要求清理会话记录、ExecutionRoot、LSP、Worktree 目录与临时分支。
    if cleanup:
        await _cleanup_worktree_artifacts(
            ws_root,
            conv_key,
            wt_path,
            branch,
            info_wt_root,
            force=True,
            delete_branch=True,
            force_delete_branch=False,
        )

    return {
        "merged": True,
        "changed_files": merged_files,
        "branch": branch,
        "commit": new_head,
        "cleaned_up": bool(cleanup),
        "message": "已将 Worktree 改动合入主工作区",
    }


async def discard_conversation_worktree(
    workspace_root: Path | str,
    conversation_id: uuid.UUID | str,
    *,
    force: bool = True,
    delete_branch: bool = True,
) -> dict[str, Any]:
    """丢弃会话关联的 Worktree 隔离环境并清理全部注册状态与临时目录。"""
    conv_key = _safe_session_key(conversation_id)
    if not conv_key:
        return {
            "discarded": False,
            "branch": "",
            "message": "当前会话未开启 Worktree 隔离",
        }

    ws_root = Path(workspace_root).expanduser().resolve()
    bound = get_bound_execution_root(conv_key)
    info = get_worktree_session_info(conv_key)

    is_bound_worktree = bound is not None and bound.kind == "worktree"
    if not is_bound_worktree and info is None:
        return {
            "discarded": False,
            "branch": "",
            "message": "当前会话未开启 Worktree 隔离",
        }

    if info is not None:
        wt_path = info.worktree_path.expanduser().resolve()
        branch = info.branch
        recorded_wt_root = info.worktree_root
    else:
        assert bound is not None
        wt_path = bound.root_path.expanduser().resolve()
        branch = bound.branch
        recorded_wt_root = None

    if not branch and (wt_path / ".git").exists():
        branch = await git_service.branch_name(wt_path)

    await _cleanup_worktree_artifacts(
        ws_root,
        conv_key,
        wt_path,
        branch,
        recorded_wt_root,
        force=force,
        delete_branch=delete_branch,
        force_delete_branch=True,
    )

    return {
        "discarded": True,
        "branch": branch,
        "worktree_path": str(wt_path),
        "message": "已丢弃并清理会话 Worktree",
    }
