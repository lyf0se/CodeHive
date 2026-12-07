"""Codemode 脚本化工具编排扩展（#27）。"""

from __future__ import annotations

import uuid
from typing import Any

from app.agent.extensions.api import Extension, ExtensionAPI, ExtensionContext
from app.agent.tools.base import ToolDefinition, ToolExecutionResult
from app.agent.tools.codemode import (
    DEFAULT_MAX_TOOL_CALLS,
    DEFAULT_TIMEOUT_S,
    execute_codemode,
)
from app.core.config import settings


def _fallback_list_tools(ctx: ExtensionContext) -> list[dict[str, Any]]:
    registry = ctx.state.get("_codemode_registry")
    if registry is None or not hasattr(registry, "all_definitions"):
        return []
    return [
        {
            "name": tool.name,
            "description": tool.description,
            "read_only": tool.read_only,
            "deferred": bool(getattr(tool, "deferred", False)),
        }
        for tool in registry.all_definitions()
        if tool.name != "run_codemode"
    ]


class CodemodeExtension(Extension):
    """注册 ``run_codemode`` 编排工具，支持单轮内异步批量编排多工具。"""

    name = "codemode"

    def setup(self, api: ExtensionAPI) -> None:
        if not getattr(settings, "codemode_enabled", True):
            return

        async def _run_codemode(
            args: dict[str, Any],
            ctx: ExtensionContext,
        ) -> ToolExecutionResult:
            code = str(args.get("code") or "")
            raw_timeout = args.get("timeout_s")
            timeout_s = (
                float(raw_timeout)
                if raw_timeout is not None
                else float(getattr(settings, "codemode_timeout_s", DEFAULT_TIMEOUT_S))
            )
            max_calls = int(getattr(settings, "codemode_max_calls", DEFAULT_MAX_TOOL_CALLS))

            invoker = ctx.state.get("_codemode_invoker")
            if invoker is None:
                # 脱离 run_agent_loop 直接单测工具时的最小回退：通过 registry 直接校验执行。
                registry = ctx.state.get("_codemode_registry")
                if registry is None:
                    return ToolExecutionResult.error_json(
                        "Codemode 运行时尚未绑定工具执行管线（缺少 _codemode_invoker）"
                    )

                async def _direct_invoker(tool_name: str, tool_args: dict[str, Any]) -> Any:
                    from app.agent.tools.schema_validation import validate_arguments
                    from app.ai.types import ToolResultBlock

                    tool_def = registry.get(tool_name)
                    if tool_def is None:
                        return ToolResultBlock(
                            tool_call_id=f"cm_{uuid.uuid4().hex[:8]}",
                            tool_name=tool_name,
                            content=f'{{"ok": false, "error": "unknown tool: {tool_name}"}}',
                            is_error=True,
                        )
                    vr = validate_arguments(tool_def.parameters, tool_args)
                    if not vr.ok:
                        return ToolResultBlock(
                            tool_call_id=f"cm_{uuid.uuid4().hex[:8]}",
                            tool_name=tool_name,
                            content=f'{{"ok": false, "error": "invalid args: {vr.issues}"}}',
                            is_error=True,
                        )
                    exec_res = await tool_def.execute(vr.arguments, ctx)
                    return ToolResultBlock(
                        tool_call_id=f"cm_{uuid.uuid4().hex[:8]}",
                        tool_name=tool_name,
                        content=exec_res.content,
                        is_error=exec_res.is_error,
                        details=dict(exec_res.details),
                    )

                invoker = _direct_invoker

            outcome = await execute_codemode(
                code,
                invoker=invoker,
                available_tools=lambda: _fallback_list_tools(ctx),
                timeout_s=timeout_s,
                max_calls=max_calls,
            )
            if outcome.get("ok"):
                return ToolExecutionResult.ok_json(outcome, details=outcome.get("stats") or {})
            return ToolExecutionResult.error_json(
                str(outcome.get("error") or "Codemode execution failed"),
                details=outcome,
            )

        api.register_tool(
            ToolDefinition(
                name="run_codemode",
                label="Codemode",
                read_only=False,
                description=(
                    "在受控 Python 异步沙箱中编排并批量调用多个可用工具（支持 await tools.<name>(...)、"
                    "await tools.batch([...]) 与局部聚合过滤），减少多轮往返和大输出入上下文。"
                ),
                parameters={
                    "type": "object",
                    "properties": {
                        "code": {
                            "type": "string",
                            "description": (
                                "异步函数体代码，可直接写 await tools.read_file(...) 与 return {...}；"
                                "仅允许导入 json/re/math/collections/itertools/functools/statistics/datetime/asyncio。"
                            ),
                        },
                        "timeout_s": {
                            "type": "number",
                            "description": "可选超时时间（秒），默认 30，上限 120。",
                        },
                    },
                    "required": ["code"],
                },
                execute=_run_codemode,
            )
        )
