"""极简核心 4 工具实现：read_file、write_file、edit_file、bash。

所有工具默认受工作区路径逃逸守卫、敏感文件保护与密钥脱敏约束；
命令执行统一收敛到 ``app.agent.sandbox.execution.ExecutionService``。
"""

from __future__ import annotations

import difflib
import json
import os
import shlex
from pathlib import Path
from typing import Any

from app.agent.tools.file_editing import EditMatchError, fuzzy_replace
from app.core.config import settings
from app.core.security import (
    PathEscapeError,
    is_binary_bytes,
    is_sensitive_relative_path,
    is_write_protected_relative_path,
    redact_secrets,
    resolve_within,
)
from app.agent.sandbox import execution as execution_svc
from app.agent.sandbox.execution import (
    ExecutionOrigin,
    ExecutionRequest,
)
from app.agent.sandbox.execution import get_execution_service as _orig_get_execution_service
from app.agent.sandbox.sandbox import Enforcement, SandboxUnavailableError

from .base import ToolDefinition, ToolExecutionResult, ToolRegistry

get_execution_service = _orig_get_execution_service

_MAX_READ_LINES = 200
_MAX_READ_CHARS = 24_000


def _relative_posix(root: Path, target: Path) -> str:
    return target.relative_to(root.resolve()).as_posix()


def _unified_diff(path: str, before: str, after: str) -> str:
    diff_lines = list(
        difflib.unified_diff(
            before.splitlines(keepends=True),
            after.splitlines(keepends=True),
            fromfile=f"a/{path}",
            tofile=f"b/{path}",
            n=3,
        )
    )
    return "".join(diff_lines)


def _spill_dir(ctx: Any) -> Path | None:
    root = getattr(ctx, "workspace_root", None)
    if root is None:
        return None
    return Path(root) / ".codehive" / "cache" / "tool_outputs"


def _resolve_root(ctx: Any) -> Path:
    root = getattr(ctx, "workspace_root", None)
    if root is None:
        raise ValueError("workspace_root is not configured in execution context")
    return Path(root).resolve()


def resolve_tool_path(root: Path, raw_path: str) -> tuple[Path, str]:
    """解析并规范化工作区相对路径，拦截尾斜杠等绕过并保证在工作区根内。"""
    cleaned = str(raw_path or "").strip()
    if not cleaned:
        raise ValueError("path is required")
    target = resolve_within(root, cleaned)
    rel = _relative_posix(root, target)
    return target, rel


def _resolve_safe_file(root: Path, raw_path: str, *, for_write: bool = False) -> tuple[Path, str]:
    target, rel = resolve_tool_path(root, raw_path)
    if is_sensitive_relative_path(rel):
        raise PermissionError(f"access to sensitive path is denied: {rel}")
    if for_write and is_write_protected_relative_path(rel):
        raise PermissionError(f"path is protected from write: {rel}")
    return target, rel


async def _exec_read_file(args: dict[str, Any], ctx: Any) -> ToolExecutionResult:
    try:
        root = _resolve_root(ctx)
        target, rel = _resolve_safe_file(root, str(args.get("path") or ""), for_write=False)
    except (ValueError, PathEscapeError, PermissionError) as exc:
        return ToolExecutionResult.error_json(str(exc))

    if not target.exists():
        return ToolExecutionResult.error_json(f"file not found: {rel}")
    if target.is_dir():
        return ToolExecutionResult.error_json(
            f"path is a directory, not a file: {rel}. Use list_dir instead."
        )

    raw_bytes = target.read_bytes()
    if is_binary_bytes(raw_bytes):
        return ToolExecutionResult.error_json(f"binary file cannot be read as text: {rel}")

    text = raw_bytes.decode("utf-8", errors="replace")
    lines = text.splitlines()
    total_lines = len(lines)

    raw_start = args.get("start_line") if args.get("start_line") is not None else args.get("start")
    raw_end = args.get("end_line") if args.get("end_line") is not None else args.get("end")
    start_line = max(1, int(raw_start or 1))
    end_line = (
        min(total_lines, int(raw_end))
        if raw_end is not None
        else min(total_lines, start_line + _MAX_READ_LINES - 1)
    )
    if end_line - start_line + 1 > _MAX_READ_LINES:
        end_line = start_line + _MAX_READ_LINES - 1

    if total_lines == 0:
        numbered = ""
    else:
        slice_lines = lines[start_line - 1 : end_line]
        numbered = "\n".join(
            f"{start_line + offset}: {line}" for offset, line in enumerate(slice_lines)
        )
        if len(numbered) > _MAX_READ_CHARS:
            numbered = numbered[:_MAX_READ_CHARS] + "\n... [truncated]"

    resolved_end = max(start_line - 1, end_line)
    return ToolExecutionResult.ok_json(
        {
            "ok": True,
            "path": rel,
            "start": start_line,
            "end": resolved_end,
            "start_line": start_line,
            "end_line": resolved_end,
            "total_lines": total_lines,
            "truncated": end_line < total_lines,
            "content": numbered,
        },
        details={"path": rel, "start_line": start_line, "end_line": end_line},
        spill_dir=_spill_dir(ctx),
    )


async def _exec_write_file(args: dict[str, Any], ctx: Any) -> ToolExecutionResult:
    try:
        root = _resolve_root(ctx)
        target, rel = _resolve_safe_file(root, str(args.get("path") or ""), for_write=True)
    except (ValueError, PathEscapeError, PermissionError) as exc:
        return ToolExecutionResult.error_json(str(exc))

    if "content" not in args or args.get("content") is None:
        return ToolExecutionResult.error_json("content is required")
    content = str(args["content"])

    existed = target.exists()
    if existed and target.is_dir():
        return ToolExecutionResult.error_json(f"cannot overwrite directory: {rel}")

    before = target.read_text(encoding="utf-8", errors="replace") if existed else ""
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(content, encoding="utf-8", newline="\n")
    diff = _unified_diff(rel, before, content)

    return ToolExecutionResult.ok_json(
        {
            "ok": True,
            "path": rel,
            "created": not existed,
            "bytes": len(content.encode("utf-8")),
            "diff": diff[:4000],
        },
        details={"path": rel, "diff": diff, "created": not existed},
        spill_dir=_spill_dir(ctx),
    )


async def _exec_edit_file(args: dict[str, Any], ctx: Any) -> ToolExecutionResult:
    try:
        root = _resolve_root(ctx)
        target, rel = _resolve_safe_file(root, str(args.get("path") or ""), for_write=True)
    except (ValueError, PathEscapeError, PermissionError) as exc:
        return ToolExecutionResult.error_json(str(exc))

    if not target.is_file():
        return ToolExecutionResult.error_json(f"file not found: {rel}")

    old_string = str(args.get("old_string") or "")
    new_string = str(args.get("new_string") or "")
    replace_all = bool(args.get("replace_all", False))
    if not old_string:
        return ToolExecutionResult.error_json("old_string is required")

    raw_bytes = target.read_bytes()
    if is_binary_bytes(raw_bytes):
        return ToolExecutionResult.error_json(f"binary file cannot be edited: {rel}")
    before = raw_bytes.decode("utf-8", errors="replace")

    try:
        after = fuzzy_replace(
            before,
            old_string,
            new_string,
            replace_all=replace_all,
            path=rel,
        )
    except (EditMatchError, ValueError) as exc:
        return ToolExecutionResult.error_json(str(exc))

    target.write_bytes(after.encode("utf-8"))
    diff = _unified_diff(rel, before, after)

    return ToolExecutionResult.ok_json(
        {
            "ok": True,
            "path": rel,
            "diff": diff[:4000],
        },
        details={"path": rel, "diff": diff},
        spill_dir=_spill_dir(ctx),
    )


def _command_to_argv(command: str, shell_name: str | None) -> list[str]:
    """把命令行字符串转为安全 argv 列表（优先交给目标 Shell 以支持管道与跨平台命令）。"""
    chosen = (shell_name or "").strip().lower()
    if not chosen:
        chosen = "powershell" if os.name == "nt" else "sh"

    if chosen in {"powershell", "pwsh"}:
        exe = "pwsh" if os.name != "nt" else "powershell"
        return [exe, "-NoProfile", "-NonInteractive", "-Command", command]
    if chosen in {"bash", "sh"}:
        return [chosen, "-c", command]
    if chosen == "cmd" and os.name == "nt":
        return ["cmd", "/c", command]
    return shlex.split(command, posix=(os.name != "nt"))


async def _exec_bash(args: dict[str, Any], ctx: Any) -> ToolExecutionResult:
    try:
        root = _resolve_root(ctx)
    except ValueError as exc:
        return ToolExecutionResult.error_json(str(exc))

    raw_cmd = args.get("command")
    if isinstance(raw_cmd, list):
        argv = [str(part) for part in raw_cmd if str(part)]
    elif isinstance(raw_cmd, str) and raw_cmd.strip():
        argv = _command_to_argv(raw_cmd.strip(), args.get("shell"))
    else:
        return ToolExecutionResult.error_json("command must be a non-empty string or argv list")

    timeout_s = float(args.get("timeout_s") or 30.0)
    timeout_s = max(1.0, min(timeout_s, 300.0))

    workspace_root = getattr(ctx, "workspace_root_origin", None) or root
    require_isolation = bool(getattr(ctx, "require_isolation", False))

    svc = (
        get_execution_service()
        if get_execution_service is not _orig_get_execution_service
        else execution_svc.get_execution_service()
    )
    req = ExecutionRequest(
        origin=ExecutionOrigin.COMMAND,
        command=argv,
        cwd=root,
        workspace_root=Path(workspace_root),
        timeout_s=timeout_s,
        require_isolation=require_isolation,
        allow_dangerous=bool(getattr(ctx, "allow_dangerous_commands", False)),
    )
    try:
        res = await svc.execute(req)
    except SandboxUnavailableError as exc:
        return ToolExecutionResult.error_json(
            f"command execution failed: {exc}",
            extra={"error_code": "sandbox_unavailable", "isolation_required": True},
        )
    stdout_text = redact_secrets(res.stdout or "")
    stderr_text = redact_secrets(res.stderr or "")
    combined_raw = "\n".join(part for part in (res.stdout, res.stderr) if part)
    output_text = redact_secrets(combined_raw)
    blocked_reason = res.warning or res.isolation_reason or ""
    sandbox_mode = getattr(res, "sandbox_mode", None) or (
        "docker" if res.enforcement == Enforcement.FULL else "subprocess"
    )
    payload: dict[str, Any] = {
        "ok": res.ok,
        "returncode": res.returncode,
        "timed_out": res.timed_out,
        "blocked_reason": blocked_reason,
        "risk_level": res.risk_level.value,
        "enforcement": res.enforcement.value,
        "sandbox_mode": sandbox_mode,
        "duration_s": round(res.duration_s, 3),
        "stdout": stdout_text[:2800],
        "stderr": stderr_text[:1500],
        "log_path": res.log_path,
        "output": output_text[:3000],
    }
    if res.isolation_reason:
        payload["isolation_reason"] = res.isolation_reason
    if blocked_reason and not output_text:
        payload["error"] = blocked_reason

    details = {
        "returncode": res.returncode,
        "duration_s": round(res.duration_s, 3),
        "enforcement": res.enforcement.value,
        "risk_level": res.risk_level.value,
        "ok": res.ok,
        "log_path": res.log_path,
    }
    return ToolExecutionResult(
        content=redact_secrets(json.dumps(payload, ensure_ascii=False)),
        is_error=not res.ok,
        details=details,
    )


def create_core_tools() -> list[ToolDefinition]:
    """构造极简基础 4 工具集合（read_file / write_file / edit_file / bash）。"""
    return [
        ToolDefinition(
            name="read_file",
            label="读取文件",
            read_only=True,
            description=(
                "读取工作区内指定文本文件的行范围内容（带行号）。修改已有文件前应先读取真实内容。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "相对工作区根的文件路径"},
                    "start_line": {"type": "integer", "description": "起始行号（从 1 开始）"},
                    "end_line": {"type": "integer", "description": "结束行号（包含）"},
                },
                "required": ["path"],
            },
            execute=_exec_read_file,
        ),
        ToolDefinition(
            name="write_file",
            label="写入文件",
            read_only=False,
            description="新建文件或整文件覆写，自动创建缺失的父目录。",
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "相对工作区根的文件路径"},
                    "content": {"type": "string", "description": "完整文件内容"},
                },
                "required": ["path", "content"],
            },
            execute=_exec_write_file,
        ),
        ToolDefinition(
            name="edit_file",
            label="局部编辑",
            read_only=False,
            description=(
                "使用 old_string / new_string 对已有文件进行局部精准替换，支持缩进容错匹配。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "相对工作区根的文件路径"},
                    "old_string": {"type": "string", "description": "待替换的原代码片段"},
                    "new_string": {"type": "string", "description": "替换后的新代码片段"},
                    "replace_all": {
                        "type": "boolean",
                        "description": "是否替换所有匹配项，默认 false",
                    },
                },
                "required": ["path", "old_string", "new_string"],
            },
            execute=_exec_edit_file,
        ),
        ToolDefinition(
            name="bash",
            label="执行命令",
            read_only=False,
            description=(
                "在工作区受控执行环境中运行命令（如 pytest、git status、ruff 等），支持跨平台 Shell。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "command": {"type": "string", "description": "要执行的命令字符串"},
                    "shell": {
                        "type": "string",
                        "description": f"可选 Shell（默认 {settings.default_terminal_shell} / sh）",
                    },
                    "timeout_s": {"type": "number", "description": "超时秒数，默认 30"},
                },
                "required": ["command"],
            },
            execute=_exec_bash,
        ),
    ]


def register_core_tools(registry: ToolRegistry) -> ToolRegistry:
    """将核心 4 工具注册到指定 ``ToolRegistry``。"""
    for tool in create_core_tools():
        registry.register(tool)
    return registry
