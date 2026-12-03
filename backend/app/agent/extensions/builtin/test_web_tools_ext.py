"""测试影响面分析、结构化测试执行与安全网页抓取扩展（TestWebToolsExtension）。"""

from __future__ import annotations

import json
import math
import os
import posixpath
import shutil
import sys
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from app.agent.extensions.api import Extension, ExtensionAPI, ExtensionContext
from app.agent.tools.base import consume_approved_dangerous_once, get_active_output_sink
from app.agent.sandbox import execution as execution_svc
from app.agent.sandbox.execution import (
    ExecutionOrigin,
    ExecutionRequest,
    normalize_command,
    parse_json_command_array,
)
from app.agent.sandbox.execution import get_execution_service as _orig_get_execution_service
from app.agent.sandbox.sandbox import Enforcement, SandboxUnavailableError
from app.agent.sandbox.test_runner import build_command as build_test_command, validate_target
from app.agent.tools.base import ToolDefinition, ToolExecutionResult
from app.agent.tools.verification import summarize_test_failure
from app.core.db import SessionLocal
from app.core.security import (
    PathEscapeError,
    is_sensitive_relative_path,
    redact_secrets,
    resolve_within,
    should_ignore_path,
)
from app.services import affected_service
from app.services.web_fetch import execute_web_fetch

get_execution_service = _orig_get_execution_service


def _is_windows() -> bool:
    return os.name == "nt"


def _command_to_argv(command: Any, *, container_linux: bool = False) -> list[str]:
    """将命令参数归一化为 argv 列表；进入 Linux 容器时统一使用 sh 避免调用宿主机 powershell。"""
    if isinstance(command, list):
        return [str(part) for part in command if str(part)]
    raw = str(command or "").strip()
    if not raw:
        return []
    try:
        json_argv = parse_json_command_array(raw)
    except ValueError:
        return []
    if json_argv is not None:
        return json_argv
    shell_prefix = (
        [
            "pwsh" if shutil.which("pwsh") else "powershell",
            "-NoProfile",
            "-NonInteractive",
            "-Command",
            raw,
        ]
        if (not container_linux and _is_windows())
        else ["sh", "-c", raw]
    )
    if any(tok in raw for tok in ("&&", "||", "|", ";", ">", "<")):
        return shell_prefix
    try:
        return normalize_command(raw)
    except ValueError:
        return shell_prefix


def _common_parent(paths: list[str]) -> str:
    if not paths:
        return ""
    if len(paths) == 1:
        return paths[0]
    dirs = [posixpath.dirname(p).split("/") if posixpath.dirname(p) else [] for p in paths]
    prefix: list[str] = []
    for parts in zip(*dirs, strict=False):
        if len(set(parts)) == 1 and parts[0]:
            prefix.append(parts[0])
        else:
            break
    return "/".join(prefix) if prefix else "tests"


def _heuristic_affected_tests(root: Path, norm_paths: list[str]) -> list[dict[str, Any]]:
    """无代码索引时按命名约定在工作区中扫描可能受影响的测试文件。"""
    stems: list[str] = []
    for rel in norm_paths:
        p = Path(rel)
        stem = p.stem
        if stem and stem != "__init__":
            stems.append(stem.lower())

    found: dict[str, dict[str, Any]] = {}
    for file_path in sorted(root.rglob("*"), key=lambda x: x.as_posix()):
        if not file_path.is_file():
            continue
        rel = file_path.relative_to(root).as_posix()
        if is_sensitive_relative_path(rel):
            continue
        parts = rel.split("/")
        ignored = False
        for idx, part in enumerate(parts):
            is_dir = idx < len(parts) - 1
            if should_ignore_path(
                part, suffix=("" if is_dir else file_path.suffix.lower()), is_dir=is_dir
            ):
                ignored = True
                break
        if ignored:
            continue
        if not (
            affected_service.is_test_file(rel)
            or ".test." in file_path.name.lower()
            or ".spec." in file_path.name.lower()
        ):
            continue
        lower_name = file_path.name.lower()
        for stem in stems:
            if (
                lower_name == f"test_{stem}.py"
                or lower_name == f"{stem}_test.py"
                or lower_name.startswith(f"{stem}.test.")
                or lower_name.startswith(f"{stem}.spec.")
                or lower_name == f"{stem}test.java"
            ):
                found[rel] = {"path": rel, "distance": 1, "via": rel}
                break
    return list(found.values())


def _recommend_target_and_cmd(tests: list[dict[str, Any]]) -> tuple[str, list[str]]:
    if not tests:
        return "", []
    paths = [str(item["path"]) for item in tests if item.get("path")]
    if not paths:
        return "", []
    target = paths[0] if len(paths) == 1 else _common_parent(paths)
    if all(p.endswith(".py") for p in paths):
        return target, ["pytest", target]
    if any(p.endswith((".ts", ".tsx", ".js", ".jsx")) for p in paths):
        return target, ["npx", "vitest", "run", target]
    return target, []


@asynccontextmanager
async def _maybe_db_session(ctx: ExtensionContext):
    if ctx.db is not None:
        yield ctx.db
        return
    async with SessionLocal() as session:
        yield session


async def _exec_find_affected_tests(
    args: dict[str, Any], ctx: ExtensionContext
) -> ToolExecutionResult:
    raw_paths = args.get("paths")
    if not isinstance(raw_paths, list) or not raw_paths:
        return ToolExecutionResult.error_json("paths must be a non-empty list")

    root = Path(ctx.workspace_root).resolve()
    norm_paths: list[str] = []
    for raw in raw_paths:
        try:
            resolved = resolve_within(root, str(raw or ""))
        except (PathEscapeError, ValueError) as exc:
            return ToolExecutionResult.error_json(str(exc))
        norm_paths.append(resolved.relative_to(root).as_posix())

    depth = max(1, min(int(args.get("depth") or 3), 5))
    if ctx.index_job_id is not None:
        try:
            async with _maybe_db_session(ctx) as session:
                analysis = await affected_service.analyse(
                    session, ctx.index_job_id, root, norm_paths, depth=depth
                )
            tests = list(analysis.get("tests") or [])
            target, cmd = _recommend_target_and_cmd(tests)
            return ToolExecutionResult.ok_json(
                {
                    "ok": True,
                    "mode": "graph",
                    "tests": tests,
                    "recommended_target": target,
                    "recommended_command": cmd,
                    "truncated": bool(analysis.get("truncated", False)),
                }
            )
        except Exception:
            pass

    tests = _heuristic_affected_tests(root, norm_paths)
    target, cmd = _recommend_target_and_cmd(tests)
    return ToolExecutionResult.ok_json(
        {
            "ok": True,
            "mode": "heuristic",
            "tests": tests,
            "recommended_target": target,
            "recommended_command": cmd,
            "truncated": False,
        }
    )


async def _exec_run_tests(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    root = Path(ctx.workspace_root).resolve()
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
    if raw_cmd is not None:
        argv = _command_to_argv(raw_cmd, container_linux=container_linux)
    elif args.get("language"):
        lang_str = str(args["language"]).strip()
        target_raw = str(args.get("target") or "")
        try:
            if container_linux and lang_str.lower() == "java":
                # Linux Docker 容器内固定使用离线 Maven，避免注入宿主机 cmd.exe/mvn.cmd。
                validated_target = validate_target(target_raw)
                argv = ["mvn", "-B", "-o", "test"]
                if validated_target:
                    argv.append(f"-Dtest={validated_target}")
            else:
                argv = build_test_command(lang_str, target_raw)
        except ValueError as exc:
            return ToolExecutionResult.error_json(str(exc))
        if container_linux and argv and argv[0] == sys.executable:
            # 容器内无宿主机绝对路径解释器，回退使用镜像默认 python。
            argv = ["python", *argv[1:]]
    else:
        return ToolExecutionResult.error_json("command is required")

    if not argv:
        return ToolExecutionResult.error_json("command must not be empty")

    raw_timeout = args.get("timeout_s")
    try:
        timeout_s = float(raw_timeout if raw_timeout is not None else 120.0)
    except (TypeError, ValueError):
        timeout_s = 120.0
    if not math.isfinite(timeout_s) or timeout_s <= 0:
        timeout_s = 120.0
    timeout_s = max(5.0, min(timeout_s, 300.0))
    approved_once = consume_approved_dangerous_once(ctx, ("run_tests",))
    req = ExecutionRequest(
        origin=ExecutionOrigin.TEST,
        command=argv,
        cwd=root,
        workspace_root=Path(workspace_root),
        language=str(args["language"]).strip() if args.get("language") else None,
        timeout_s=timeout_s,
        require_isolation=require_isolation,
        allow_dangerous=bool(getattr(ctx, "allow_dangerous_commands", False)) or approved_once,
        abort_event=getattr(ctx, "abort_event", None),
        on_output=get_active_output_sink(),
    )
    try:
        res = await svc.execute(req)
    except SandboxUnavailableError as exc:
        return ToolExecutionResult.error_json(
            f"test execution failed: {exc}",
            extra={"error_code": "sandbox_unavailable", "isolation_required": True},
        )
    stdout_text = redact_secrets(res.stdout or "")
    stderr_text = redact_secrets(res.stderr or "")
    combined = redact_secrets("\n".join(p for p in (res.stdout, res.stderr) if p))
    sandbox_mode = getattr(res, "sandbox_mode", None) or (
        "docker" if res.enforcement == Enforcement.FULL else "subprocess"
    )

    payload: dict[str, Any] = {
        "ok": res.ok,
        "returncode": res.returncode,
        "timed_out": res.timed_out,
        "stdout": stdout_text,
        "stderr": stderr_text,
        "output": combined,
        "enforcement": res.enforcement.value,
        "sandbox_mode": sandbox_mode,
        "risk_level": res.risk_level.value,
        "duration_s": round(res.duration_s, 3),
        "log_path": res.log_path,
    }
    if res.warning:
        payload["warning"] = res.warning
    if res.isolation_reason:
        payload["isolation_reason"] = res.isolation_reason
    if not res.ok:
        payload["failure_summary"] = summarize_test_failure(stdout_text, stderr_text, root=root)

    details = {
        "returncode": res.returncode,
        "duration_s": round(res.duration_s, 3),
        "enforcement": res.enforcement.value,
        "risk_level": res.risk_level.value,
        "ok": res.ok,
        "log_path": res.log_path,
    }
    # 仅截断大文本字段，保持整包 JSON 紧凑在 8000 字符以内而不丢失顶层 ok / failure_summary / log_path
    payload["stdout"] = stdout_text[:2800]
    payload["stderr"] = stderr_text[:1500]
    payload["output"] = combined[:3000]
    return ToolExecutionResult(
        content=redact_secrets(json.dumps(payload, ensure_ascii=False)),
        is_error=not res.ok,
        details=details,
    )


async def _exec_web_fetch(args: dict[str, Any], _ctx: ExtensionContext) -> ToolExecutionResult:
    url = str(args.get("url") or "").strip()
    if not url:
        return ToolExecutionResult.error_json("url is required")
    max_chars = int(args.get("max_chars") or 12000)
    result = await execute_web_fetch(url, max_chars=max_chars)
    if not result.get("ok"):
        return ToolExecutionResult.error_json(str(result.get("error") or "web_fetch failed"))
    return ToolExecutionResult.ok_json(result)


class TestWebToolsExtension(Extension):
    """受影响测试推荐、结构化测试运行与安全网页抓取扩展。"""

    name = "test_web_tools"

    def setup(self, api: ExtensionAPI) -> None:
        api.register_tool(
            ToolDefinition(
                name="find_affected_tests",
                label="查找受影响测试",
                read_only=True,
                description="沿依赖图或命名约定查找修改文件所影响的测试文件与推荐执行命令。",
                parameters={
                    "type": "object",
                    "properties": {
                        "paths": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "被改动的文件相对路径列表",
                        },
                        "depth": {"type": "integer", "description": "依赖图追溯深度（1-5）"},
                    },
                    "required": ["paths"],
                },
                execute=_exec_find_affected_tests,
            )
        )
        api.register_tool(
            ToolDefinition(
                name="run_tests",
                label="运行测试",
                read_only=False,
                description="在工作区受控执行环境中运行测试命令（pytest/vitest/mvn），自动解析失败摘要。",
                parameters={
                    "type": "object",
                    "properties": {
                        "command": {
                            "description": "测试命令字符串（如 'python -m pytest tests/test_a.py'）或字符串数组（不要把数组再次编码为字符串）",
                        },
                        "timeout_s": {"type": "number", "description": "超时秒数，默认 120"},
                    },
                    "required": ["command"],
                },
                execute=_exec_run_tests,
            )
        )
        api.register_tool(
            ToolDefinition(
                name="web_fetch",
                label="网页抓取",
                read_only=True,
                description="只读抓取外部 HTTP/HTTPS 文档（内置 SSRF 内网地址阻断与脱敏）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "url": {"type": "string", "description": "公网 http/https 目标地址"},
                        "max_chars": {
                            "type": "integer",
                            "description": "最大返回字符数，默认 12000",
                        },
                    },
                    "required": ["url"],
                },
                execute=_exec_web_fetch,
            )
        )
