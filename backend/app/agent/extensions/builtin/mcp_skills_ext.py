"""MCP 外部工具桥接、Skills 技能发现与项目/用户 Hooks 扩展（MCPSkillsExtension）。"""

from __future__ import annotations

import json
import logging
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from app.agent.extensions import hooks
from app.agent.extensions.api import (
    Extension,
    ExtensionAPI,
    ExtensionContext,
    ToolCallDecision,
    ToolResultPatch,
)
from app.agent.tools.base import (
    ToolDefinition,
    ToolExecutionResult,
    ToolRegistry,
    sanitize_tool_prompt_text,
)
from app.agent.tools.deferred import create_tool_search_tool
from app.ai.types import ToolCallBlock, ToolResultBlock
from app.core.config import settings
from app.mcp import registry as mcp_registry
from app.skills.registry import discover_skills

from .approval import tool_is_read_only

logger = logging.getLogger(__name__)

_CLAUDE_TOOL_ALIASES: dict[str, str] = {
    "read": "read_file",
    "write": "write_file",
    "edit": "edit_file",
    "multiedit": "apply_patch",
    "apply_patch": "apply_patch",
    "bash": "bash",
    "run_command": "bash",
    "grep": "grep",
    "glob": "glob",
    "ls": "list_dir",
    "list_dir": "list_dir",
    "webfetch": "web_fetch",
    "web_fetch": "web_fetch",
    "todowrite": "todo_write",
    "todo_write": "todo_write",
    "task": "run_subagent",
    "run_subagent": "run_subagent",
    "askuserquestion": "ask_user",
    "ask_user": "ask_user",
}


def allowed_tool_names(
    skill_allowed: Sequence[str] | None,
    available: Sequence[str] = (),
) -> list[str]:
    """将技能或配置中的允许工具名（兼容 Claude Code 风格名称）映射并过滤为真实工具名。"""
    if not skill_allowed:
        return list(available)
    available_set = set(available) if available else None
    resolved: list[str] = []
    for raw in skill_allowed:
        token = str(raw or "").strip()
        if not token:
            continue
        mapped = _CLAUDE_TOOL_ALIASES.get(token.lower(), token)
        if available_set is not None and mapped not in available_set:
            continue
        if mapped not in resolved:
            resolved.append(mapped)
    return resolved


async def load_mcp_tools_into_registry(
    root: Path,
    registry: ToolRegistry,
    *,
    allowed_names: Sequence[str] | None = None,
    register_tool_search: bool = False,
) -> dict[str, tuple[Any, str]]:
    """探测已启用且受信任的 MCP 工具并注册进当前运行 ``ToolRegistry``，返回工具映射表。"""
    if not settings.mcp_enabled:
        return {}
    try:
        schemas, mapping = await mcp_registry.chat_tools(root)
    except Exception:
        logger.debug("load_mcp_tools_into_registry failed", exc_info=True)
        return {}

    valid_items: list[tuple[str, dict[str, Any]]] = []
    for schema in schemas:
        fn = schema.get("function") or {}
        tool_name = str(fn.get("name") or "").strip()
        if not tool_name or tool_name not in mapping:
            continue
        valid_items.append((tool_name, fn))

    defer_mcp = bool(
        settings.deferred_tools_enabled
        and len(valid_items) > max(1, int(settings.deferred_tools_threshold))
    )
    for tool_name, fn in valid_items:

        async def _exec_mcp(
            args: dict[str, Any], _ctx: ExtensionContext, *, _name: str = tool_name
        ) -> ToolExecutionResult:
            res = await mcp_registry.call_chat_tool(
                mapping, _name, json.dumps(args, ensure_ascii=False)
            )
            if not res.get("ok"):
                return ToolExecutionResult.error_json(str(res.get("error") or "mcp error"))
            return ToolExecutionResult.ok_json(res)

        server_obj = mapping.get(tool_name)
        server_name = str(
            getattr(server_obj[0], "name", "")
            if isinstance(server_obj, tuple) and server_obj
            else ""
        )
        registry.register(
            ToolDefinition(
                name=tool_name,
                label=tool_name,
                read_only=tool_is_read_only(tool_name),
                deferred=defer_mcp,
                tags=("mcp", server_name) if server_name else ("mcp",),
                description=sanitize_tool_prompt_text(fn.get("description") or "", max_chars=500),
                parameters=fn.get("parameters") or {"type": "object", "properties": {}},
                execute=_exec_mcp,
                source="mcp",
            )
        )
    if (
        register_tool_search
        and registry.deferred_names(allowed_names)
        and registry.get("tool_search") is None
    ):
        registry.register(create_tool_search_tool(registry, allowed_names=allowed_names or None))
    return mapping


async def _exec_list_skills(_args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    skills = discover_skills(ctx.trust_root)
    return ToolExecutionResult.ok_json(
        {
            "ok": True,
            "skills": [
                {
                    "name": s.name,
                    "description": s.description,
                    "source": s.source,
                    "allowed_tools": list(s.allowed_tools),
                }
                for s in skills
            ],
            "count": len(skills),
        }
    )


class MCPSkillsExtension(Extension):
    """Skills 列表工具、MCP 动态工具桥接与 pre_tool / post_tool Hooks 扩展。"""

    name = "mcp_skills"

    def setup(self, api: ExtensionAPI) -> None:
        api.register_tool(
            ToolDefinition(
                name="list_skills",
                label="列出技能",
                read_only=True,
                description="发现当前工作区与全局可用的 Skills 技能命令及权限说明。",
                parameters={"type": "object", "properties": {}},
                execute=_exec_list_skills,
                source="builtin",
            )
        )

        async def _on_tool_call(call: ToolCallBlock, ctx: ExtensionContext) -> ToolCallDecision:
            if not settings.hooks_enabled:
                return ToolCallDecision(block=False)
            if not hooks.has_hooks(ctx.trust_root):
                return ToolCallDecision(block=False)
            args_str = json.dumps(call.arguments, ensure_ascii=False)
            outcome = await hooks.pre_tool(ctx.trust_root, call.name, args_str)
            if not outcome.allowed:
                return ToolCallDecision(
                    block=True, reason=outcome.reason or "blocked by pre_tool hook"
                )
            if outcome.notes:
                by_call = ctx.state.setdefault("hook_notes_by_call", {})
                by_call.setdefault(call.id, []).extend(outcome.notes)
            return ToolCallDecision(block=False)

        async def _on_tool_result(
            call: ToolCallBlock, result: ToolResultBlock, ctx: ExtensionContext
        ) -> ToolResultPatch | None:
            by_call = ctx.state.get("hook_notes_by_call")
            pre_notes = list(by_call.pop(call.id, ())) if isinstance(by_call, dict) else []
            post_notes: list[str] = []
            if settings.hooks_enabled and hooks.has_hooks(ctx.trust_root):
                args_str = json.dumps(call.arguments, ensure_ascii=False)
                try:
                    parsed_raw = json.loads(result.content)
                    out_obj = (
                        parsed_raw if isinstance(parsed_raw, dict) else {"output": result.content}
                    )
                except json.JSONDecodeError:
                    out_obj = {"output": result.content}
                outcome = await hooks.post_tool(ctx.trust_root, call.name, args_str, out_obj)
                if outcome.notes:
                    post_notes = list(outcome.notes)

            all_notes = [*pre_notes, *post_notes]
            if not all_notes:
                return None

            # 若工具输出本身是 JSON 对象，则将钩子备注嵌入 _hook_notes 字段以维持合法 JSON。
            patched_content: str
            try:
                parsed = json.loads(result.content)
            except (json.JSONDecodeError, TypeError):
                parsed = None
            if isinstance(parsed, dict):
                existing = parsed.get("_hook_notes")
                merged_notes = [*existing, *all_notes] if isinstance(existing, list) else all_notes
                parsed["_hook_notes"] = merged_notes
                patched_content = json.dumps(parsed, ensure_ascii=False)
            else:
                note_block = "\n".join(all_notes)
                patched_content = f"{result.content}\n\n[hook_notes]\n{note_block}"
            return ToolResultPatch(
                content=patched_content,
                details={"hook_notes": all_notes},
            )

        api.on("tool_call", _on_tool_call, name="hooks_pre_tool")
        api.on("tool_result", _on_tool_result, name="hooks_post_tool")
