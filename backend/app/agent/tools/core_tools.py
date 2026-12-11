"""极简核心 4 工具实现：read_file、write_file、edit_file、bash。

所有工具默认受工作区路径逃逸守卫、敏感文件保护与密钥脱敏约束；
命令执行统一收敛到 ``app.agent.sandbox.execution.ExecutionService``。
"""

from __future__ import annotations

import asyncio
import difflib
import json
import math
import os
import shlex
import shutil
from pathlib import Path
from typing import Any

from app.agent.tools.base import consume_approved_dangerous_once, get_active_output_sink
from app.agent.tools.file_editing import (
    MAX_EDIT_BLOCKS,
    EditMatchError,
    _coerce_bool,
    apply_edits,
    apply_edits_best_effort,
    atomic_write_bytes,
    file_write_lock,
)
from app.agent.tools.image import detect_image_mime, process_image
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
    parse_json_command_array,
)
from app.agent.sandbox.execution import get_execution_service as _orig_get_execution_service
from app.agent.sandbox.sandbox import Enforcement, SandboxUnavailableError

from .base import ToolDefinition, ToolExecutionResult, ToolRegistry

get_execution_service = _orig_get_execution_service

_MAX_READ_LINES = 200
_MAX_READ_CHARS = 24_000
_MAX_READ_FILE_BYTES = 5 * 1024 * 1024


def _is_windows() -> bool:
    return os.name == "nt"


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


def _parse_edit_blocks(raw: Any) -> list[dict[str, Any]]:
    """校验并规范化 edit_file 的 ``edits`` 数组参数。

    兼容模型把数组序列化成 JSON 字符串、或只传单个编辑对象的常见偏差。
    """
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise ValueError(f"edits must be a JSON array: {exc}") from exc
    if isinstance(raw, dict):
        raw = [raw]
    if not isinstance(raw, list):
        raise ValueError("edits must be an array of {old_string, new_string, replace_all?} objects")
    if not raw:
        raise ValueError("edits must contain at least one replacement")
    if len(raw) > MAX_EDIT_BLOCKS:
        raise ValueError(f"edits supports at most {MAX_EDIT_BLOCKS} blocks, got {len(raw)}")

    blocks: list[dict[str, Any]] = []
    for index, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"edits[{index}] must be an object")
        old_string = item.get("old_string")
        new_string = item.get("new_string")
        if not isinstance(old_string, str) or not old_string:
            raise ValueError(f"edits[{index}].old_string is required and cannot be empty")
        if not isinstance(new_string, str):
            raise ValueError(f"edits[{index}].new_string is required")
        blocks.append(
            {
                "old_string": old_string,
                "new_string": new_string,
                "replace_all": _coerce_bool(item.get("replace_all", False)),
            }
        )
    return blocks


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

    try:
        file_size = target.stat().st_size
    except OSError as exc:
        return ToolExecutionResult.error_json(f"failed to stat {rel}: {exc}")
    if file_size > _MAX_READ_FILE_BYTES:
        return ToolExecutionResult.error_json(
            f"file is too large to read directly ({file_size} bytes > {_MAX_READ_FILE_BYTES}): {rel}"
        )

    raw_bytes = target.read_bytes()
    # 图片文件：复用图片缩放编码流程，以多模态工具结果回传给视觉模型；
    # 非视觉模型直接返回明确的“不支持图片”文本提示，不注入无效图片块。
    image_mime = detect_image_mime(raw_bytes)
    if image_mime is not None:
        state = getattr(ctx, "state", None)
        supports_vision = state.get("supports_vision", True) if isinstance(state, dict) else True
        if not supports_vision:
            return ToolExecutionResult.error_json(
                "当前模型不支持图片输入，无法读取图片内容",
                details={"path": rel, "image": True, "image_unsupported_by_model": True},
                extra={"path": rel, "image": True},
            )
        # 大图解码/缩放是 CPU 密集操作，放到线程池避免阻塞事件循环。
        processed = await asyncio.to_thread(process_image, raw_bytes, name=target.name)
        notes = processed.message or "\n".join(processed.hints)
        if not processed.ok:
            return ToolExecutionResult.error_json(
                notes or "图片处理失败",
                details={"path": rel, "image": True, "image_process_failed": True},
                extra={"path": rel, "image": True},
            )
        payload = {
            "ok": True,
            "path": rel,
            "image": True,
            "mime_type": processed.mime_type,
            "note": notes,
        }
        return ToolExecutionResult(
            content=json.dumps(payload, ensure_ascii=False),
            details={"path": rel, "image": True, "mime_type": processed.mime_type},
            images=(processed.to_block(),),
        )

    if is_binary_bytes(raw_bytes):
        return ToolExecutionResult.error_json(f"binary file cannot be read as text: {rel}")

    text = raw_bytes.decode("utf-8", errors="replace")
    lines = text.splitlines()
    total_lines = len(lines)

    raw_start = args.get("start_line") if args.get("start_line") is not None else args.get("start")
    raw_end = args.get("end_line") if args.get("end_line") is not None else args.get("end")
    try:
        start_line = max(1, int(1 if raw_start is None else raw_start))
        end_line = (
            min(total_lines, int(raw_end))
            if raw_end is not None
            else min(total_lines, start_line + _MAX_READ_LINES - 1)
        )
    except (TypeError, ValueError):
        return ToolExecutionResult.error_json("start_line and end_line must be integers")
    if end_line - start_line + 1 > _MAX_READ_LINES:
        end_line = start_line + _MAX_READ_LINES - 1

    char_truncated = False
    resolved_end = max(start_line - 1, end_line)
    if total_lines == 0:
        numbered = ""
    else:
        slice_lines = lines[start_line - 1 : end_line]
        numbered_lines = [
            f"{start_line + offset}: {line}" for offset, line in enumerate(slice_lines)
        ]
        numbered = "\n".join(numbered_lines)
        if len(numbered) > _MAX_READ_CHARS:
            char_truncated = True
            kept: list[str] = []
            used = 0
            for entry in numbered_lines:
                add_len = len(entry) + (1 if kept else 0)
                if used + add_len > _MAX_READ_CHARS:
                    break
                kept.append(entry)
                used += add_len
            if not kept and numbered_lines:
                numbered = numbered_lines[0][:_MAX_READ_CHARS] + "\n... [truncated]"
                resolved_end = start_line
            else:
                numbered = "\n".join(kept) + "\n... [truncated]"
                resolved_end = start_line + len(kept) - 1

    is_truncated = (resolved_end < total_lines) or char_truncated
    payload: dict[str, Any] = {
        "ok": True,
        "path": rel,
        "start": start_line,
        "end": resolved_end,
        "start_line": start_line,
        "end_line": resolved_end,
        "total_lines": total_lines,
        "truncated": is_truncated,
        "content": numbered,
    }
    if is_truncated and resolved_end < total_lines:
        payload["next_start_line"] = resolved_end + 1
    return ToolExecutionResult.ok_json(
        payload,
        details={"path": rel, "start_line": start_line, "end_line": resolved_end},
        spill_dir=_spill_dir(ctx),
        max_chars=26_000,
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
    if len(content.encode("utf-8")) > 5 * 1024 * 1024:
        return ToolExecutionResult.error_json(
            f"content exceeds 5 MiB safety limit for write_file: {rel}"
        )

    # 与 edit_file / apply_patch 共用同一路径写锁，避免并发写互相覆盖
    try:
        async with file_write_lock(target):
            existed = target.exists()
            if existed and target.is_dir():
                return ToolExecutionResult.error_json(f"cannot overwrite directory: {rel}")

            if existed:
                try:
                    file_size = target.stat().st_size
                except OSError:
                    file_size = 0
                if file_size <= 5 * 1024 * 1024:
                    raw_before = target.read_bytes()
                    before = raw_before.decode("utf-8", errors="replace")
                    if (
                        b"\r\n" in raw_before
                        and b"\n" not in raw_before.replace(b"\r\n", b"")
                        and "\r\n" not in content
                    ):
                        content = content.replace("\n", "\r\n")
                        # CRLF 归一会让每个 \n 多占 1 字节，必须重新校验体积上限，
                        # 防止归一后才越过 5 MiB 而静默写入超大文件。
                        if len(content.encode("utf-8")) > 5 * 1024 * 1024:
                            return ToolExecutionResult.error_json(
                                f"content exceeds 5 MiB safety limit for write_file: {rel}"
                            )
                else:
                    before = ""
            else:
                before = ""
            target.parent.mkdir(parents=True, exist_ok=True)
            # 同目录临时文件 + os.replace：进程中断不会留下半截文件
            atomic_write_bytes(target, content.encode("utf-8"))
    except OSError as exc:
        return ToolExecutionResult.error_json(f"failed to write {rel}: {exc}")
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

    raw_edits = args.get("edits")
    if raw_edits is not None:
        try:
            edit_blocks = _parse_edit_blocks(raw_edits)
        except ValueError as exc:
            return ToolExecutionResult.error_json(str(exc))
        for index, block in enumerate(edit_blocks):
            if len(block["new_string"].encode("utf-8")) > 5 * 1024 * 1024:
                return ToolExecutionResult.error_json(
                    f"edits[{index}].new_string exceeds 5 MiB safety limit for edit_file: {rel}"
                )
        multi_block = True
    else:
        if "new_string" not in args or args.get("new_string") is None:
            return ToolExecutionResult.error_json(
                "new_string is required when edits is not provided"
            )
        old_string = str(args.get("old_string") or "")
        new_string = str(args["new_string"])
        if not old_string:
            return ToolExecutionResult.error_json("old_string is required")
        if len(new_string.encode("utf-8")) > 5 * 1024 * 1024:
            return ToolExecutionResult.error_json(
                f"new_string exceeds 5 MiB safety limit for edit_file: {rel}"
            )
        edit_blocks = [
            {
                "old_string": old_string,
                "new_string": new_string,
                "replace_all": _coerce_bool(args.get("replace_all", False)),
            }
        ]
        multi_block = False

    # 同一路径的写操作串行化；所有编辑块先在内存中应用成功后才落盘
    try:
        async with file_write_lock(target):
            if not target.is_file():
                return ToolExecutionResult.error_json(f"file not found: {rel}")
            try:
                if target.stat().st_size > 5 * 1024 * 1024:
                    return ToolExecutionResult.error_json(
                        f"file exceeds 5 MiB safety limit for edit_file: {rel}"
                    )
            except OSError as exc:
                return ToolExecutionResult.error_json(str(exc))

            raw_bytes = target.read_bytes()
            if len(raw_bytes) > 5 * 1024 * 1024:
                return ToolExecutionResult.error_json(
                    f"file exceeds 5 MiB safety limit for edit_file: {rel}"
                )
            if is_binary_bytes(raw_bytes):
                return ToolExecutionResult.error_json(f"binary file cannot be edited: {rel}")
            # 严格 UTF-8 解码：非 UTF-8 文件绝不能用 errors="replace" 解码后回写，
            # 否则未命中的非法字节会被替换符覆盖，造成静默数据损坏。
            try:
                before = raw_bytes.decode("utf-8")
            except UnicodeDecodeError as exc:
                return ToolExecutionResult.error_json(
                    f"file is not valid UTF-8 and cannot be edited safely: {rel} "
                    f"(invalid byte sequence at offset {exc.start}); "
                    "convert the file to UTF-8 before editing."
                )

            best_effort = _coerce_bool(args.get("best_effort", False)) and multi_block
            applied_indices: list[int] = list(range(len(edit_blocks)))
            failed_blocks: list[dict[str, Any]] = []
            try:
                if best_effort:
                    after, applied_indices, failed_blocks = apply_edits_best_effort(
                        before, edit_blocks, path=rel
                    )
                else:
                    after = apply_edits(before, edit_blocks, path=rel)
            except (EditMatchError, ValueError) as exc:
                msg = str(exc)
                if multi_block and not best_effort:
                    msg += (
                        "\n提示：当前为多块原子编辑，任一块失配会整批回滚；"
                        "如希望先应用其余命中块并仅返修失败块，可传入 best_effort=true。"
                    )
                return ToolExecutionResult.error_json(msg)
            # 多块合并后整体体积仍需守住 5 MiB 上限，避免逐块校验通过但结果超限
            if len(after.encode("utf-8")) > 5 * 1024 * 1024:
                return ToolExecutionResult.error_json(
                    f"edited content exceeds 5 MiB safety limit for edit_file: {rel}"
                )

            # 同目录临时文件 + os.replace：任何中断都不会留下半截文件
            atomic_write_bytes(target, after.encode("utf-8"))
    except OSError as exc:
        return ToolExecutionResult.error_json(f"failed to edit {rel}: {exc}")

    diff = _unified_diff(rel, before, after)

    payload: dict[str, Any] = {
        "ok": True,
        "path": rel,
        "edits_applied": len(applied_indices),
        "multi_block": multi_block,
        "diff": diff[:4000],
    }
    if best_effort:
        payload["partial"] = bool(failed_blocks)
        payload["applied_indices"] = applied_indices
        if failed_blocks:
            payload["failed_edits"] = failed_blocks

    return ToolExecutionResult.ok_json(
        payload,
        details={"path": rel, "diff": diff, "edits_applied": len(applied_indices)},
        spill_dir=_spill_dir(ctx),
    )


def _command_to_argv(
    command: str,
    shell_name: str | None,
    *,
    container_linux: bool = False,
) -> list[str]:
    """把命令行字符串转为安全 argv 列表（优先交给目标 Shell 以支持管道与跨平台命令）。"""
    chosen = (shell_name or "").strip().lower()
    if container_linux:
        if not chosen or chosen in {"powershell", "pwsh", "cmd"}:
            chosen = "sh"
    elif not chosen:
        if _is_windows():
            chosen = "pwsh" if shutil.which("pwsh") else "powershell"
        else:
            chosen = "sh"

    if chosen in {"powershell", "pwsh"}:
        if _is_windows():
            exe = "pwsh" if (chosen == "pwsh" and shutil.which("pwsh")) else "powershell"
        else:
            exe = "pwsh"
        return [exe, "-NoProfile", "-NonInteractive", "-Command", command]
    if chosen in {"bash", "sh"}:
        return [chosen, "-c", command]
    if chosen == "cmd" and _is_windows():
        return ["cmd", "/c", command]
    return shlex.split(command, posix=(not _is_windows()))


def _build_bash_failure_hint(
    *,
    sandbox_mode: str,
    isolation_reason: str | None,
    returncode: int,
    output_text: str,
    container_linux: bool,
) -> str:
    """在命令失败时生成面向模型的环境纠偏提示，减少跨平台与沙箱试错。"""
    lower = output_text.lower()
    if sandbox_mode == "docker" and isolation_reason == "untrusted_workspace":
        if (
            returncode == 127
            or "not found" in lower
            or "syntax error" in lower
            or "no such file or directory" in lower
        ):
            return (
                "当前工作区未信任，命令运行在离线 Linux Docker 容器（sh）中，"
                "无法访问宿主机 CLI/浏览器与外网；如需宿主机能力，请提示用户先点击顶栏「信任工作区」。"
            )
        if (
            "temporary failure in name resolution" in lower
            or "name or service not known" in lower
            or "could not resolve host" in lower
            or "network is unreachable" in lower
            or "connection refused" in lower
            or "urlopen error" in lower
            or "failed to establish a new connection" in lower
        ):
            return (
                "当前工作区未信任，Docker 容器处于断网隔离状态，无法访问外网或在线下载依赖；"
                "前端页面/CDN 验证请改用 `browser_open`，如需联网环境请让用户在顶栏开启「信任工作区」。"
            )
        return (
            "当前命令在未信任工作区的离线 Linux Docker 容器（sh）中执行失败；"
            "请勿重复尝试宿主机工具或外网请求，如需宿主机环境可请用户在顶栏点击「信任工作区」。"
        )
    if _is_windows() and not container_linux:
        if (
            "parsererror" in lower
            or "不会被识别为 cmdlet" in output_text
            or "is not recognized as the name of a cmdlet" in lower
        ):
            return (
                "当前运行在 Windows PowerShell：请勿使用 POSIX 命令或 `&&`，"
                "复杂多行或含嵌套引号脚本请改用单引号 here-string `@' ... '@` 或临时脚本文件。"
            )
    return ""


async def _exec_bash(args: dict[str, Any], ctx: Any) -> ToolExecutionResult:
    try:
        root = _resolve_root(ctx)
    except ValueError as exc:
        return ToolExecutionResult.error_json(str(exc))

    workspace_root = getattr(ctx, "workspace_root_origin", None) or root
    require_isolation = bool(getattr(ctx, "require_isolation", False))
    svc = (
        get_execution_service()
        if get_execution_service is not _orig_get_execution_service
        else execution_svc.get_execution_service()
    )
    will_use_docker_fn = getattr(svc, "will_use_docker", None)
    container_linux = (
        bool(
            will_use_docker_fn(
                cwd=root,
                workspace_root=Path(workspace_root),
                require_isolation=require_isolation,
            )
        )
        if callable(will_use_docker_fn)
        else require_isolation
    )

    raw_cmd = args.get("command")
    if isinstance(raw_cmd, list):
        argv = [str(part) for part in raw_cmd if str(part)]
    elif isinstance(raw_cmd, str) and raw_cmd.strip():
        stripped = raw_cmd.strip()
        try:
            json_argv = parse_json_command_array(stripped)
        except ValueError:
            return ToolExecutionResult.error_json("command must be a non-empty string or argv list")
        if json_argv is not None:
            argv = json_argv
        else:
            argv = _command_to_argv(
                stripped,
                args.get("shell"),
                container_linux=container_linux,
            )
    else:
        return ToolExecutionResult.error_json("command must be a non-empty string or argv list")

    raw_timeout = args.get("timeout_s")
    try:
        timeout_s = float(raw_timeout if raw_timeout is not None else 30.0)
    except (TypeError, ValueError):
        timeout_s = 30.0
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        timeout_s = 30.0
    timeout_s = max(1.0, min(timeout_s, 300.0))

    approved_once = consume_approved_dangerous_once(ctx, ("bash", "run_command", "pwsh"))
    extra_env = (
        {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"}
        if _is_windows() and not container_linux
        else None
    )
    eff_shell = (
        "sh"
        if container_linux
        and (
            not args.get("shell")
            or str(args.get("shell")).strip().lower() in {"powershell", "pwsh", "cmd"}
        )
        else (str(args.get("shell")).strip().lower() if args.get("shell") else None)
    )
    req = ExecutionRequest(
        origin=ExecutionOrigin.COMMAND,
        command=argv,
        cwd=root,
        workspace_root=Path(workspace_root),
        timeout_s=timeout_s,
        require_isolation=require_isolation,
        allow_dangerous=bool(getattr(ctx, "allow_dangerous_commands", False)) or approved_once,
        extra_env=extra_env,
        abort_event=getattr(ctx, "abort_event", None),
        shell=eff_shell,
        on_output=get_active_output_sink(),
    )
    try:
        res = await svc.execute(req)
    except SandboxUnavailableError as exc:
        extra: dict[str, Any] = {"error_code": "sandbox_unavailable", "isolation_required": True}
        if "untrusted_workspace" in str(exc):
            extra["hint"] = (
                "当前工作区未信任且 Docker 不可用；请启动 Docker 或让用户在顶栏点击「信任工作区」后再重试。"
            )
        return ToolExecutionResult.error_json(
            f"command execution failed: {exc}",
            extra=extra,
        )
    stdout_text = redact_secrets(res.stdout or "")
    stderr_text = redact_secrets(res.stderr or "")
    combined_raw = "\n".join(part for part in (res.stdout, res.stderr) if part)
    output_text = redact_secrets(combined_raw)
    blocked_reason = res.warning or ""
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
        # 引擎已按首尾保留策略截断并携带“完整日志见”尾注；这里禁止二次硬切片，
        # 否则会把定位提示或尾部关键错误一并吞掉。
        "stdout": stdout_text,
        "stderr": stderr_text,
        "log_path": res.log_path,
        "fullOutputPath": res.log_path,
        "fullOutputComplete": getattr(res, "log_complete", True),
        "output": output_text,
    }
    if res.isolation_reason:
        payload["isolation_reason"] = res.isolation_reason
    if not res.ok and not output_text:
        payload["error"] = (
            blocked_reason
            or ("command timed out" if res.timed_out else f"command exited with code {res.returncode}")
        )
    elif blocked_reason and not output_text:
        payload["error"] = blocked_reason
    if not res.ok:
        hint = _build_bash_failure_hint(
            sandbox_mode=sandbox_mode,
            isolation_reason=res.isolation_reason,
            returncode=res.returncode,
            output_text=output_text,
            container_linux=container_linux,
        )
        if hint:
            payload["hint"] = hint

    details = {
        "returncode": res.returncode,
        "duration_s": round(res.duration_s, 3),
        "enforcement": res.enforcement.value,
        "risk_level": res.risk_level.value,
        "ok": res.ok,
        "log_path": res.log_path,
        "fullOutputPath": res.log_path,
        "fullOutputComplete": getattr(res, "log_complete", True),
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
                "读取工作区内文件：文本返回带行号的行范围内容（修改前应先读取真实内容）；"
                "图片（PNG/JPEG/WEBP/GIF）返回多模态图片块供视觉模型查看，非视觉模型返回不支持提示。"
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
                "对已有文件做局部精准替换：可用 edits 数组一次提交多个互不重叠的编辑块"
                "（默认原子模式任一块失配则不写入；传 best_effort=true 可跳过失配块、落盘其余合法块并返回失败块上下文），"
                "也可继续使用单块 old_string/new_string。支持 BOM、智能引号/破折号与缩进容错匹配。"
            ),
            parameters={
                "type": "object",
                "properties": {
                    "path": {"type": "string", "description": "相对工作区根的文件路径"},
                    "edits": {
                        "type": "array",
                        "description": "多块编辑列表；提供后优先于 old_string/new_string",
                        "items": {
                            "type": "object",
                            "properties": {
                                "old_string": {
                                    "type": "string",
                                    "description": "待替换的原代码片段",
                                },
                                "new_string": {
                                    "type": "string",
                                    "description": "替换后的新代码片段",
                                },
                                "replace_all": {
                                    "type": "boolean",
                                    "description": "是否替换该块的所有匹配项，默认 false",
                                },
                            },
                            "required": ["old_string", "new_string"],
                        },
                    },
                    "best_effort": {
                        "type": "boolean",
                        "description": "多块编辑容错模式（默认 false 原子模式）；传 true 时跳过个别失配块并落盘其余合法块，同时返回失败块的最近匹配行上下文，适合批量视觉与参数调优",
                    },
                    "old_string": {
                        "type": "string",
                        "description": "待替换的原代码片段（单块模式）",
                    },
                    "new_string": {
                        "type": "string",
                        "description": "替换后的新代码片段（单块模式）",
                    },
                    "replace_all": {
                        "type": "boolean",
                        "description": "是否替换所有匹配项，默认 false（单块模式）",
                    },
                },
                "required": ["path"],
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
