"""Codemode 扩展（#27）：注册 ``run_codemode`` 工具并通过主循环守卫链受控执行编排脚本。"""

from __future__ import annotations

from typing import Any

from app.agent.extensions.api import Extension, ExtensionAPI, ExtensionContext
from app.agent.tools.base import ToolDefinition, ToolExecutionResult
from app.agent.tools.codemode import DEFAULT_MAX_TOOL_CALLS, DEFAULT_TIMEOUT_S, execute_codemode
from app.core.config import settings


def _fallback_list_tools(ctx: ExtensionContext) -> list[dict[str, Any]]:
    """从上下文读取当前已激活且允许暴露给 Codemode 的非延迟工具摘要。"""
    registry = ctx.state.get("_codemode_registry") or ctx.state.get("_tool_registry")
    if registry is None:
        return []
    if hasattr(registry, "all_definitions"):
        defs = registry.all_definitions()
    elif hasattr(registry, "all"):
        defs = registry.all()
    else:
        return []
    allowed_raw = ctx.state.get("_allowed_tools")
    allowed_set = {str(x) for x in allowed_raw} if allowed_raw is not None else None
    out: list[dict[str, Any]] = []
    for tool in defs:
        if tool.name == "run_codemode":
            continue
        if allowed_set is not None and tool.name not in allowed_set:
            continue
        is_def = (
            registry.is_deferred(tool.name)
            if hasattr(registry, "is_deferred")
            else bool(getattr(tool, "deferred", False))
        )
        if is_def:
            continue
        out.append(
            {
                "name": tool.name,
                "description": tool.description,
                "read_only": bool(tool.read_only),
                "parameters": tool.parameters,
            }
        )
    return out


class CodemodeExtension(Extension):
    """注册受控脚本编排工具 ``run_codemode``（默认关闭，需显式启用 ``codemode_enabled``）。"""

    name = "codemode"

    def setup(self, api: ExtensionAPI) -> None:
        if not getattr(settings, "codemode_enabled", False):
            return

        async def _run_codemode(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
            if not getattr(settings, "codemode_enabled", False):
                return ToolExecutionResult.error_json("Codemode 已禁用，无法执行编排脚本")
            code = str(args.get("code") or "")
            raw_max_calls = args.get("max_calls")
            max_calls = int(
                raw_max_calls
                if raw_max_calls is not None
                else getattr(settings, "codemode_max_calls", DEFAULT_MAX_TOOL_CALLS)
            )
            raw_timeout = args.get("timeout_s")
            timeout_s = float(
                raw_timeout
                if raw_timeout is not None
                else getattr(settings, "codemode_timeout_s", DEFAULT_TIMEOUT_S)
            )

            # 严禁回退直调：必须经由 run_agent_loop 注入的受控守卫管线执行嵌套工具。
            invoker = ctx.state.get("_codemode_invoker")
            if invoker is None:
                return ToolExecutionResult.error_json(
                    "run_codemode 仅可在受控 Agent 工具守卫管线内执行（缺少 _codemode_invoker）"
                )
            registry = ctx.state.get("_codemode_registry") or ctx.state.get("_tool_registry")

            def _is_read_only(name: str) -> bool:
                if registry is None or not hasattr(registry, "is_read_only"):
                    return False
                return bool(registry.is_read_only(name))

            outcome = await execute_codemode(
                code,
                invoker=invoker,
                available_tools=lambda: _fallback_list_tools(ctx),
                is_read_only=_is_read_only,
                abort_event=ctx.abort_event,
                timeout_s=timeout_s,
                max_calls=max_calls,
            )
            if outcome.get("ok"):
                return ToolExecutionResult.ok_json(outcome)
            return ToolExecutionResult.error_json(
                str(outcome.get("error") or "Codemode 脚本执行失败"),
                extra=outcome,
            )

        api.register_tool(
            ToolDefinition(
                name="run_codemode",
                label="编排脚本 (Codemode)",
                description=(
                    "在独立受限 Python 子进程沙箱内执行异步工具编排脚本。"
                    "脚本内可使用 `await tools.<name>(...)`、`await tools.call(name, **args)`、"
                    "`await tools.batch([...])` 与 `tools.list()` 批量聚合多步骤操作，"
                    "仅将 return 值与精简统计回传上下文。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "code": {
                            "type": "string",
                            "description": "异步 Python 脚本体（无需定义外层函数，可直接 await 与 return）",
                        },
                        "max_calls": {
                            "type": "integer",
                            "minimum": 1,
                            "maximum": 100,
                            "description": "本次脚本允许的最大嵌套工具调用次数",
                        },
                        "timeout_s": {
                            "type": "number",
                            "minimum": 1,
                            "maximum": 120,
                            "description": "本次脚本执行超时时间（秒）",
                        },
                    },
                    "required": ["code"],
                    "additionalProperties": False,
                },
                read_only=False,
                execute=_run_codemode,
            )
        )
