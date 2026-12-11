"""工程守卫扩展（GuardExtension）。

集成能力：
1. 读前锁（Read-Before-Write）：拦截未读取或读取后被外部篡改的既有文件编辑；
2. 三档审批流（ask / auto / full）与会话级同类放行、拒批反馈透传；
3. 写前自动懒创建轮次 Checkpoint（Turn Checkpoint）并把 ``checkpoint_id`` 写入结果详情；
4. 写后刷新该文件的读取记录，避免同会话连续编辑误触发读前锁。
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any

from app.agent.extensions.api import (
    Extension,
    ExtensionAPI,
    ExtensionContext,
    ToolCallDecision,
    ToolResultPatch,
)
from app.agent.sandbox.execution import (
    CommandRiskLevel,
    classify_command,
    is_auto_approvable_command,
)
from app.ai.types import AgentMessage, ToolCallBlock, ToolResultBlock
from app.core.security import PathEscapeError, resolve_within
from app.services import checkpoint_service

from .approval import (
    builtin_approval_required,
    derive_session_rule,
    extract_write_paths,
    get_session_approvals,
    mcp_approval_required,
)

logger = logging.getLogger(__name__)

_READ_LOCK = threading.RLock()
# key: (session_id, normalized_rel_path) -> mtime_ns
_SESSION_READ_RECORDS: dict[tuple[str, str], int] = {}
# 记录当前进程曾写入过的磁盘读快照文件，便于 clear_read_records 同步清理（测试隔离）。
_SESSION_RECORD_FILES: dict[str, set[Path]] = {}
_MTIME_TOLERANCE_NS = 100_000_000  # 100ms 容差，兼容文件系统精度抖动
_SAFE_SESSION_RE = re.compile(r"[^A-Za-z0-9_-]+")


def _norm_rel(path: str) -> str:
    return str(path or "").replace("\\", "/").lstrip("./")


def _read_records_file(workspace_root: Path | str, session_id: str) -> Path:
    """计算会话读前锁快照文件路径（存放于工作区 `.codehive/cache/read_records/`）。"""
    sid = str(session_id or "default")
    cleaned = _SAFE_SESSION_RE.sub("_", sid).strip("_") or "default"
    if len(cleaned) > 48 or cleaned != sid:
        digest = hashlib.blake2b(sid.encode("utf-8"), digest_size=6).hexdigest()
        file_stem = f"{cleaned[:40]}-{digest}"
    else:
        file_stem = cleaned
    root = Path(workspace_root).expanduser().resolve()
    return root / ".codehive" / "cache" / "read_records" / f"{file_stem}.json"


def _load_session_read_records(session_id: str, workspace_root: Path | str | None) -> None:
    """若磁盘存在对应会话读快照，将其懒加载回填进内存表。"""
    if workspace_root is None:
        return
    sid = str(session_id or "default")
    snap_path = _read_records_file(workspace_root, sid)
    try:
        if not snap_path.is_file():
            return
        raw = json.loads(snap_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return
    if not isinstance(raw, dict):
        return
    with _READ_LOCK:
        for rel_path, mtime_val in raw.items():
            if (
                isinstance(rel_path, str)
                and isinstance(mtime_val, int)
                and not isinstance(mtime_val, bool)
            ):
                key = (sid, _norm_rel(rel_path))
                _SESSION_READ_RECORDS.setdefault(key, mtime_val)
        _SESSION_RECORD_FILES.setdefault(sid, set()).add(snap_path)


def _persist_session_read_records(session_id: str, workspace_root: Path | str | None) -> None:
    """将会话当前的读/写 mtime 快照原子写入磁盘，支撑跨轮/重启后保留读前锁状态。"""
    if workspace_root is None:
        return
    sid = str(session_id or "default")
    snap_path = _read_records_file(workspace_root, sid)
    with _READ_LOCK:
        payload = {
            rel: mtime for (rec_sid, rel), mtime in _SESSION_READ_RECORDS.items() if rec_sid == sid
        }
        _SESSION_RECORD_FILES.setdefault(sid, set()).add(snap_path)
    try:
        snap_path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = snap_path.with_name(
            f".{snap_path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
        )
        tmp_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp_path, snap_path)
    except OSError:
        logger.debug("persist read_records snapshot skipped", exc_info=True)


def record_file_read(
    session_id: str,
    path: str,
    *,
    mtime_ns: int,
    workspace_root: Path | str | None = None,
) -> None:
    """记录指定会话最近一次读取文件的修改时间戳，并按需持久化快照。"""
    sid = str(session_id or "default")
    key = (sid, _norm_rel(path))
    with _READ_LOCK:
        _SESSION_READ_RECORDS[key] = int(mtime_ns)
    if workspace_root is not None:
        _persist_session_read_records(sid, workspace_root)


def check_file_read(
    session_id: str,
    path: str,
    *,
    current_mtime_ns: int,
    workspace_root: Path | str | None = None,
) -> tuple[bool, str]:
    """校验文件是否已在当前会话读取且未被外部修改（内存未命中时可从磁盘快照恢复）。"""
    sid = str(session_id or "default")
    norm = _norm_rel(path)
    key = (sid, norm)
    with _READ_LOCK:
        recorded = _SESSION_READ_RECORDS.get(key)
    if recorded is None and workspace_root is not None:
        _load_session_read_records(sid, workspace_root)
        with _READ_LOCK:
            recorded = _SESSION_READ_RECORDS.get(key)
    if recorded is None:
        return False, f"Stale or unread file: {norm}. Call read_file before editing."
    if abs(int(current_mtime_ns) - recorded) > _MTIME_TOLERANCE_NS:
        return (
            False,
            f"File {norm} was modified externally since last read. Call read_file again.",
        )
    return True, ""


def clear_read_records(
    session_id: str | None = None,
    *,
    workspace_root: Path | str | None = None,
) -> None:
    """清空指定会话或全局读前锁内存记录及关联磁盘快照。"""
    files_to_remove: list[Path] = []
    with _READ_LOCK:
        if session_id is None:
            _SESSION_READ_RECORDS.clear()
            for paths in _SESSION_RECORD_FILES.values():
                files_to_remove.extend(paths)
            _SESSION_RECORD_FILES.clear()
        else:
            prefix = str(session_id or "default")
            for k in [key for key in _SESSION_READ_RECORDS if key[0] == prefix]:
                _SESSION_READ_RECORDS.pop(k, None)
            files_to_remove.extend(_SESSION_RECORD_FILES.pop(prefix, set()))
            if workspace_root is not None:
                files_to_remove.append(_read_records_file(workspace_root, prefix))
    for fp in files_to_remove:
        try:
            fp.unlink(missing_ok=True)
        except OSError:
            pass


def _summarize_args(args: dict[str, Any]) -> str:
    if not args:
        return ""
    for key in ("command", "path", "url", "query"):
        if args.get(key):
            return f"{key}={str(args[key])[:200]}"
    return str(args)[:200]


def _resolve_existing_file(root: Path, rel_path: str) -> tuple[Path, str] | None:
    if not rel_path:
        return None
    try:
        target = resolve_within(root, rel_path)
    except (PathEscapeError, ValueError):
        return None
    rel = target.relative_to(root.resolve()).as_posix()
    return target, rel


def _grant_approved_dangerous_once(ctx: ExtensionContext, call: ToolCallBlock) -> None:
    """为当前命令调用签发绑定 `call.id:call.name` 的单次执行放行令牌。"""
    token = f"{call.id}:{call.name}"
    existing = ctx.state.get("approved_dangerous_once")
    if isinstance(existing, set):
        existing.add(token)
    elif isinstance(existing, str) and existing:
        ctx.state["approved_dangerous_once"] = {existing, token}
    else:
        ctx.state["approved_dangerous_once"] = {token}


class GuardExtension(Extension):
    """安全审批、读前锁与写前自动快照扩展。"""

    name = "guard"

    def setup(self, api: ExtensionAPI) -> None:
        bound_registry = getattr(api, "_registry", None)

        async def _on_tool_call(call: ToolCallBlock, ctx: ExtensionContext) -> ToolCallDecision:
            session_key = ctx.conversation_id or "default"

            # 1. 读前锁：edit_file、覆写已存在文件以及 apply_patch 修改已有文件时强校验
            if call.name in {"edit_file", "write_file", "apply_patch"}:
                if call.name == "apply_patch":
                    target_paths = extract_write_paths(call.name, call.arguments) or []
                else:
                    raw_path = str(call.arguments.get("path") or "")
                    target_paths = [raw_path] if raw_path else []
                for raw_path in target_paths:
                    resolved = _resolve_existing_file(ctx.workspace_root, raw_path)
                    if resolved is not None:
                        target, rel = resolved
                        if target.is_file():
                            ok, err = check_file_read(
                                session_key,
                                rel,
                                current_mtime_ns=target.stat().st_mtime_ns,
                                workspace_root=ctx.workspace_root,
                            )
                            if not ok:
                                return ToolCallDecision(block=True, reason=err)

            tool_registry = bound_registry or (
                ctx.state.get("_tool_registry")
                if isinstance(getattr(ctx, "state", None), dict)
                else None
            )
            tool_def = tool_registry.get(call.name) if tool_registry is not None else None
            is_dynamic_mutating = bool(
                tool_def is not None and not tool_def.is_builtin and not tool_def.read_only
            )

            # 2. 审批门控（先检查外部 MCP 强制审批，再检查内置及动态工具三档审批）
            is_mcp = call.name in ctx.mcp_tools
            force_mcp_approval = False
            if is_mcp:
                entry = ctx.mcp_tools.get(call.name)
                server = entry[0] if isinstance(entry, tuple) and entry else entry
                force_mcp_approval = bool(getattr(server, "require_approval", False))
                needs_approval = mcp_approval_required(call.name, ctx.mcp_tools, ctx.approval_mode)
            else:
                needs_approval = builtin_approval_required(
                    call.name,
                    call.arguments,
                    ctx.approval_mode,
                    tool_read_only=getattr(tool_def, "read_only", None),
                    tool_is_builtin=getattr(tool_def, "is_builtin", None),
                )

            if needs_approval:
                registry = get_session_approvals()
                can_session = (
                    (not force_mcp_approval)
                    and (not is_dynamic_mutating)
                    and registry.can_allow_session(call.name, call.arguments)
                )
                if not (
                    can_session
                    and registry.is_allowed_in_session(session_key, call.name, call.arguments)
                ):
                    rule_preview = (
                        derive_session_rule(call.name, call.arguments) if can_session else None
                    )
                    risk_level = (
                        classify_command(
                            call.arguments.get("command"),
                            shell=call.arguments.get("shell"),
                        ).value
                        if call.name in {"bash", "run_command", "pwsh", "run_tests"}
                        and call.arguments.get("command") is not None
                        else CommandRiskLevel.STANDARD.value
                    )
                    payload = {
                        "tool": call.name,
                        "args": _summarize_args(call.arguments),
                        "arguments": dict(call.arguments),
                        "risk_level": risk_level,
                        "can_allow_session": can_session,
                        "session_rule": rule_preview.to_dict() if rule_preview else None,
                    }
                    decision = await ctx.ui.request(
                        "approval",
                        payload,
                        conversation_id=ctx.conversation_id,
                        workspace_id=ctx.workspace_id,
                    )
                    if decision is None:
                        return ToolCallDecision(block=True, reason="approval timed out")
                    if not decision.get("approved"):
                        feedback = str(decision.get("answer") or "").strip()
                        reason = (
                            f"user rejected: {feedback}" if feedback else "user rejected tool call"
                        )
                        return ToolCallDecision(block=True, reason=reason)
                    if decision.get("scope") == "session" and can_session:
                        registry.allow_for_session(session_key, call.name, call.arguments)
                    # 用户明确批准的命令在本次工具调用（绑定 call.id + call.name）期间免于二次硬拦截
                    if call.name in {"bash", "run_command", "pwsh", "run_tests"}:
                        _grant_approved_dangerous_once(ctx, call)
            elif (
                str(ctx.approval_mode or "ask").strip().lower() == "auto"
                and call.name in {"bash", "run_command", "pwsh", "run_tests"}
                and call.arguments.get("command") is not None
                and classify_command(
                    call.arguments.get("command"),
                    shell=call.arguments.get("shell"),
                )
                == CommandRiskLevel.DANGEROUS
                and is_auto_approvable_command(
                    call.arguments.get("command"),
                    shell=call.arguments.get("shell"),
                )
            ):
                # auto 模式已判定可免弹窗放行的安全复合命令/软 reset，签发单次令牌避免执行层二次拦死
                _grant_approved_dangerous_once(ctx, call)

            # 3. 写前自动懒创建轮次 Checkpoint
            if call.name in {"write_file", "edit_file", "apply_patch"}:
                paths = extract_write_paths(call.name, call.arguments)
                if paths:
                    try:
                        cp_id = str(ctx.state.get("turn_checkpoint_id") or "")
                        if not cp_id:
                            cp_id = checkpoint_service.start_turn_checkpoint(
                                ctx.workspace_root,
                                session_key,
                                label=f"edit {paths[0]}",
                            )
                            ctx.state["turn_checkpoint_id"] = cp_id
                        checkpoint_service.record_turn_file_before_write(
                            ctx.workspace_root, session_key, cp_id, paths
                        )
                    except Exception:
                        logger.warning("record turn checkpoint before write failed", exc_info=True)

            return ToolCallDecision(block=False)

        async def _on_tool_result(
            call: ToolCallBlock, result: ToolResultBlock, ctx: ExtensionContext
        ) -> ToolResultPatch | None:
            session_key = ctx.conversation_id or "default"
            if result.is_error:
                return None

            if call.name == "read_file":
                raw_path = str(call.arguments.get("path") or "")
                resolved = _resolve_existing_file(ctx.workspace_root, raw_path)
                if resolved is not None:
                    target, rel = resolved
                    if target.is_file():
                        record_file_read(
                            session_key,
                            rel,
                            mtime_ns=target.stat().st_mtime_ns,
                            workspace_root=ctx.workspace_root,
                        )
                return None

            if call.name in {"write_file", "edit_file", "apply_patch"}:
                paths = extract_write_paths(call.name, call.arguments) or []
                for rel in paths:
                    resolved = _resolve_existing_file(ctx.workspace_root, rel)
                    if resolved is not None and resolved[0].is_file():
                        record_file_read(
                            session_key,
                            resolved[1],
                            mtime_ns=resolved[0].stat().st_mtime_ns,
                            workspace_root=ctx.workspace_root,
                        )
                cp_id = ctx.state.get("turn_checkpoint_id")
                if cp_id:
                    return ToolResultPatch(details={"checkpoint_id": cp_id})
            return None

        async def _on_turn_end(_turn_messages: list[AgentMessage], ctx: ExtensionContext) -> None:
            if isinstance(ctx.state, dict):
                ctx.state.pop("turn_checkpoint_id", None)
            return None

        api.on("tool_call", _on_tool_call, name="guard_tool_call")
        api.on("tool_result", _on_tool_result, name="guard_tool_result")
        api.on("turn_end", _on_turn_end, name="guard_turn_end")
