"""写后实时诊断与 LSP 符号导航扩展（DiagnosticsExtension）。

能力：
1. 注册只读工具 ``lsp_definition`` 与 ``lsp_references``；
2. 在 ``write_file`` / ``edit_file`` / ``apply_patch`` 成功后，自动运行
   AST/JSON + 常驻 LSP + 轻量 CLI Linter 三段式诊断（受仓库信任门约束），
   将诊断结果注入工具输出与 ``details["diagnostics"]``。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from app.agent.extensions.api import (
    Extension,
    ExtensionAPI,
    ExtensionContext,
    ToolResultPatch,
)
from app.agent.tools.base import ToolDefinition, ToolExecutionResult
from app.agent.tools.diagnostics import check_file_diagnostics_async
from app.agent.tools.lsp_client import get_lsp_manager
from app.ai.types import ToolCallBlock, ToolResultBlock
from app.core.config import settings
from app.core.security import PathEscapeError, is_sensitive_relative_path, resolve_within

from .approval import extract_write_paths

logger = logging.getLogger(__name__)


def _resolve_trusted_file(ctx: ExtensionContext, raw_path: str) -> tuple[Path, str] | None:
    cleaned = str(raw_path or "").strip()
    if not cleaned:
        return None
    target = resolve_within(ctx.workspace_root, cleaned)
    rel = target.relative_to(ctx.workspace_root.resolve()).as_posix()
    if is_sensitive_relative_path(rel):
        raise PermissionError(f"access to sensitive path is denied: {rel}")
    return target, rel


def _parse_positive_int(raw: Any, label: str, default: int = 1) -> int:
    """校验 1-based 行列号参数（拒绝 bool 与 <= 0 的值）。"""
    if raw is None:
        return default
    if isinstance(raw, bool):
        raise ValueError(f"{label} must be a positive integer")
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} must be a positive integer") from exc
    if val < 1:
        raise ValueError(f"{label} must be >= 1")
    return val


async def _exec_lsp_definition(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    try:
        resolved = _resolve_trusted_file(ctx, str(args.get("path") or ""))
    except (PathEscapeError, PermissionError, ValueError) as exc:
        return ToolExecutionResult.error_json(str(exc))
    if resolved is None:
        return ToolExecutionResult.error_json("path is required")

    target, rel = resolved
    if not target.is_file():
        return ToolExecutionResult.error_json(f"file not found: {rel}")

    try:
        line = _parse_positive_int(args.get("line"), "line")
        raw_col = args.get("col") if args.get("col") is not None else args.get("character")
        col = _parse_positive_int(raw_col, "col")
    except ValueError as exc:
        return ToolExecutionResult.error_json(str(exc))

    if not ctx.is_repo_trusted or not settings.lsp_enabled:
        return ToolExecutionResult.ok_json(
            {
                "ok": True,
                "path": rel,
                "count": 0,
                "locations": [],
                "hint": "workspace not trusted for LSP or LSP disabled; try explore_code or grep",
                "note": "workspace not trusted for LSP or LSP disabled",
            }
        )

    locations = await get_lsp_manager().goto_definition(
        ctx.workspace_root, target, line, col, trust_root=ctx.trust_root
    )
    payload: dict[str, Any] = {
        "ok": True,
        "path": rel,
        "line": line,
        "col": col,
        "count": len(locations),
        "locations": locations,
    }
    if not locations:
        payload["hint"] = "no symbol locations found; try explore_code or grep"
    return ToolExecutionResult.ok_json(payload)


async def _exec_lsp_references(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    try:
        resolved = _resolve_trusted_file(ctx, str(args.get("path") or ""))
    except (PathEscapeError, PermissionError, ValueError) as exc:
        return ToolExecutionResult.error_json(str(exc))
    if resolved is None:
        return ToolExecutionResult.error_json("path is required")

    target, rel = resolved
    if not target.is_file():
        return ToolExecutionResult.error_json(f"file not found: {rel}")

    try:
        line = _parse_positive_int(args.get("line"), "line")
        raw_col = args.get("col") if args.get("col") is not None else args.get("character")
        col = _parse_positive_int(raw_col, "col")
    except ValueError as exc:
        return ToolExecutionResult.error_json(str(exc))

    if not ctx.is_repo_trusted or not settings.lsp_enabled:
        return ToolExecutionResult.ok_json(
            {
                "ok": True,
                "path": rel,
                "count": 0,
                "locations": [],
                "hint": "workspace not trusted for LSP or LSP disabled; try explore_code or grep",
                "note": "workspace not trusted for LSP or LSP disabled",
            }
        )

    include_decl = bool(args.get("include_declaration", False))
    locations = await get_lsp_manager().find_references(
        ctx.workspace_root,
        target,
        line,
        col,
        include_declaration=include_decl,
        trust_root=ctx.trust_root,
    )
    payload: dict[str, Any] = {
        "ok": True,
        "path": rel,
        "line": line,
        "col": col,
        "count": len(locations),
        "locations": locations,
    }
    if not locations:
        payload["hint"] = "no symbol locations found; try explore_code or grep"
    return ToolExecutionResult.ok_json(payload)


def _attach_diagnostics_to_content(
    content: str, diagnostics: list[dict[str, Any]]
) -> str:
    try:
        parsed = json.loads(content)
        if isinstance(parsed, dict):
            parsed["diagnostics"] = diagnostics
            return json.dumps(parsed, ensure_ascii=False)
    except json.JSONDecodeError:
        pass
    lines = [
        f"- {d.get('file', '')}:{d.get('line', 1)} [{d.get('source', 'diag')}] {d.get('message', '')}"
        for d in diagnostics
    ]
    return f"{content}\n\n[diagnostics]\n" + "\n".join(lines)


class DiagnosticsExtension(Extension):
    """写后实时静态/LSP 诊断及只读符号跳转工具扩展。"""

    name = "diagnostics"

    def setup(self, api: ExtensionAPI) -> None:
        api.register_tool(
            ToolDefinition(
                name="lsp_definition",
                label="跳转定义",
                read_only=True,
                description="查询指定文件行列处符号的定义位置（只读 LSP）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "相对工作区文件路径"},
                        "line": {"type": "integer", "description": "1-based 行号"},
                        "col": {"type": "integer", "description": "1-based 列号"},
                    },
                    "required": ["path", "line", "col"],
                },
                execute=_exec_lsp_definition,
            )
        )
        api.register_tool(
            ToolDefinition(
                name="lsp_references",
                label="查找引用",
                read_only=True,
                description="查找指定文件行列处符号在工作区内的全部引用（只读 LSP）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "path": {"type": "string", "description": "相对工作区文件路径"},
                        "line": {"type": "integer", "description": "1-based 行号"},
                        "col": {"type": "integer", "description": "1-based 列号"},
                        "include_declaration": {
                            "type": "boolean",
                            "description": "是否包含声明自身，默认 false",
                        },
                    },
                    "required": ["path", "line", "col"],
                },
                execute=_exec_lsp_references,
            )
        )

        async def _on_tool_result(
            call: ToolCallBlock, result: ToolResultBlock, ctx: ExtensionContext
        ) -> ToolResultPatch | None:
            if result.is_error or call.name not in {"write_file", "edit_file", "apply_patch"}:
                return None

            paths = extract_write_paths(call.name, call.arguments) or []
            if not paths:
                return None

            all_diags: list[dict[str, Any]] = []
            for rel in paths:
                try:
                    target = resolve_within(ctx.workspace_root, rel)
                except (PathEscapeError, ValueError):
                    continue
                if not target.is_file():
                    continue
                try:
                    text = target.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
                diags = await check_file_diagnostics_async(
                    target,
                    text,
                    root=ctx.workspace_root,
                    trust_root=ctx.trust_root,
                    enable_cli=ctx.is_repo_trusted,
                    enable_lsp=bool(ctx.is_repo_trusted and settings.lsp_enabled),
                )
                all_diags.extend(diags)

            if not all_diags:
                return None

            limited = all_diags[:10]
            updated_content = _attach_diagnostics_to_content(result.content, limited)
            return ToolResultPatch(
                content=updated_content,
                details={"diagnostics": limited},
            )

        api.on("tool_result", _on_tool_result, name="diagnostics_after_write")
