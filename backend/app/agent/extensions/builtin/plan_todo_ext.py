"""计划模式守卫、任务清单（todo_write）与用户提问（ask_user）扩展（PlanTodoExtension）。"""

from __future__ import annotations

from typing import Any

from app.agent.extensions.api import (
    Extension,
    ExtensionAPI,
    ExtensionContext,
    ToolCallDecision,
)
from app.agent.tools.base import ToolDefinition, ToolExecutionResult
from app.ai.types import ToolCallBlock

PLAN_MODE_BLOCKED = frozenset(
    {
        "write_file",
        "edit_file",
        "apply_patch",
        "bash",
        "run_command",
        "pwsh",
        "run_tests",
        "remember",
        "run_codemode",
    }
)
_VALID_TODO_STATUS = frozenset({"pending", "in_progress", "completed"})
_MAX_TODOS = 12


async def _exec_todo_write(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    raw_items = args.get("items")
    if not isinstance(raw_items, list):
        return ToolExecutionResult.error_json("items must be a list")

    cleaned: list[dict[str, str]] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        status = str(item.get("status") or "pending").strip().lower()
        if status not in _VALID_TODO_STATUS:
            status = "pending"
        cleaned.append({"content": content[:300], "status": status})
        if len(cleaned) >= _MAX_TODOS:
            break

    ctx.state["todos"] = cleaned
    if ctx.emit_event is not None:
        ctx.emit_event("todo", {"items": list(cleaned)})
    return ToolExecutionResult.ok_json({"ok": True, "items": cleaned, "count": len(cleaned)})


async def _exec_ask_user(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    question = str(args.get("question") or "").strip()
    if not question:
        return ToolExecutionResult.error_json("question is required")

    raw_opts = args.get("options")
    options = (
        [str(opt).strip() for opt in raw_opts if str(opt).strip()][:4]
        if isinstance(raw_opts, list)
        else []
    )
    decision = await ctx.ui.request(
        "question",
        {"question": question, "options": options},
        conversation_id=ctx.conversation_id,
        workspace_id=ctx.workspace_id,
    )
    if decision is None:
        return ToolExecutionResult.error_json("question timed out waiting for user response")
    if decision.get("cancelled"):
        return ToolExecutionResult.error_json("question cancelled by abort")
    answer = str(decision.get("answer") or "").strip()
    return ToolExecutionResult.ok_json({"ok": True, "question": question, "answer": answer})


class PlanTodoExtension(Extension):
    """任务清单更新、人类提问交互与 /plan 只读模式守卫扩展。"""

    name = "plan_todo"

    def setup(self, api: ExtensionAPI) -> None:
        bound_registry = getattr(api, "_registry", None)
        api.register_tool(
            ToolDefinition(
                name="todo_write",
                label="更新待办",
                read_only=True,
                description="维护当前任务清单（最多 12 条，支持 pending / in_progress / completed）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "items": {
                            "type": "array",
                            "items": {
                                "type": "object",
                                "properties": {
                                    "content": {"type": "string", "description": "待办事项内容"},
                                    "status": {
                                        "type": "string",
                                        "enum": ["pending", "in_progress", "completed"],
                                    },
                                },
                                "required": ["content"],
                            },
                        }
                    },
                    "required": ["items"],
                },
                execute=_exec_todo_write,
            )
        )
        api.register_tool(
            ToolDefinition(
                name="ask_user",
                label="向用户提问",
                read_only=True,
                description="遇到关键需求歧义或不可逆决策时暂停循环向用户提问（最多 4 个预设选项）。",
                parameters={
                    "type": "object",
                    "properties": {
                        "question": {"type": "string", "description": "简洁明确的问题描述"},
                        "options": {
                            "type": "array",
                            "items": {"type": "string"},
                            "description": "可选快捷答案选项（最多 4 项）",
                        },
                    },
                    "required": ["question"],
                },
                execute=_exec_ask_user,
            )
        )

        async def _on_tool_call(call: ToolCallBlock, ctx: ExtensionContext) -> ToolCallDecision:
            if ctx.plan_mode:
                if call.name in PLAN_MODE_BLOCKED:
                    return ToolCallDecision(
                        block=True,
                        reason=f"plan mode forbids mutating or execution tool '{call.name}'",
                    )
                registry = bound_registry or (
                    ctx.state.get("_tool_registry")
                    if isinstance(getattr(ctx, "state", None), dict)
                    else None
                )
                tool_def = registry.get(call.name) if registry is not None else None
                if tool_def is not None and not tool_def.read_only:
                    return ToolCallDecision(
                        block=True,
                        reason=f"plan mode forbids non-read-only tool '{call.name}'",
                    )
            return ToolCallDecision(block=False)

        api.on("tool_call", _on_tool_call, name="plan_mode_guard")
