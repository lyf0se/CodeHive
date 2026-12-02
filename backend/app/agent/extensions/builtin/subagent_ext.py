"""隔离只读子代理扩展（SubagentExtension）。

支持以 ``explorer`` / ``locator`` / ``verifier`` 三角色派发只读子代理，
子代理严格限制于只读工具白名单、最多 4 轮、输入 ≤8,000 字符、回传 ≤6,000 字符，
复用内核 ``AgentRuntime`` 运行并返回压缩比与越权调用审计指标。
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from app.agent.agent import AgentRuntime
from app.agent.events import ErrorEvent, MessageEndEvent, ToolExecutionEndEvent
from app.agent.extensions.api import Extension, ExtensionAPI, ExtensionContext
from app.agent.tools.base import ToolDefinition, ToolExecutionResult, ToolRegistry
from app.agent.tools.core_tools import create_core_tools
from app.ai.stream import HttpModelProvider, ModelProvider

from .diagnostics_ext import DiagnosticsExtension
from .kb_tools_ext import KBToolsExtension
from .test_web_tools_ext import TestWebToolsExtension

SUBAGENT_MAX_ROUNDS = 4
SUBAGENT_MAX_INPUT_CHARS = 8000
SUBAGENT_MAX_OUTPUT_CHARS = 6000

SUBAGENT_READONLY_TOOLS: tuple[str, ...] = (
    "read_file",
    "list_dir",
    "glob",
    "grep",
    "explore_code",
    "search_code",
    "find_affected_tests",
    "lsp_definition",
    "lsp_references",
    "web_fetch",
)

_ROLE_PROMPTS: dict[str, str] = {
    "explorer": "你是只读代码探索子代理（explorer）。只使用只读工具定位架构、调用链和关键源码位置，最后输出简明结构化结论。",
    "locator": "你是只读文件与符号定位子代理（locator）。快速找出相关文件路径、函数名与行号清单，不做猜测。",
    "verifier": "你是只读验证审查子代理（verifier）。核查代码改动、引用位置、受影响测试清单与静态诊断，禁止修改任何文件。",
}

SUBAGENT_TOOL_SCHEMA: dict[str, Any] = {
    "type": "function",
    "function": {
        "name": "run_subagent",
        "description": (
            "派发隔离的只读子代理（explorer / locator / verifier）并发或专注调查特定模块，"
            "子代理最多运行 4 轮且无法执行任何写盘或副作用命令。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "交给子代理的调研任务描述"},
                "agent_type": {
                    "type": "string",
                    "enum": ["explorer", "locator", "verifier"],
                    "description": "子代理角色类型，默认 explorer",
                },
                "context": {"type": "string", "description": "补充上下文（截断至 8000 字符）"},
            },
            "required": ["task"],
        },
    },
}


def build_readonly_registry() -> ToolRegistry:
    """构造仅包含 ``SUBAGENT_READONLY_TOOLS`` 的只读工具注册表。"""
    full = ToolRegistry()
    for t in create_core_tools():
        full.register(t)
    # 借用只读扩展上的执行器再白名单过滤
    from app.agent.extensions.runner import ExtensionRunner

    ExtensionRunner(full, [KBToolsExtension(), TestWebToolsExtension(), DiagnosticsExtension()])
    readonly = ToolRegistry()
    for name in SUBAGENT_READONLY_TOOLS:
        tool = full.get(name)
        if tool is not None:
            readonly.register(tool)
    return readonly


def _summarize_step_result(raw_content: str, is_error: bool) -> str:
    """将工具结果压缩为结构化简短摘要，供子代理 steps 指标展示。"""
    text = str(raw_content or "")
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        parsed = None
    if isinstance(parsed, dict):
        if parsed.get("error"):
            return str(parsed["error"])[:120]
        if "locations" in parsed and isinstance(parsed["locations"], list):
            return f"{len(parsed['locations'])} locations"
        if "tests" in parsed and isinstance(parsed["tests"], list):
            return f"{len(parsed['tests'])} affected tests"
        if "files" in parsed and isinstance(parsed["files"], list):
            return f"{len(parsed['files'])} files"
        if parsed.get("path"):
            return str(parsed["path"])[:120]
        if "returncode" in parsed:
            return f"exit={parsed['returncode']}"
        if "content" in parsed:
            return f"{len(str(parsed['content']))} chars"
        return "ok" if parsed.get("ok") else ("failed" if is_error else "done")
    return text[:120] or ("failed" if is_error else "done")


async def run_subagent_task(
    *,
    task: str,
    workspace_root: Path,
    workspace_root_origin: Path | None = None,
    provider: ModelProvider,
    agent_type: str = "explorer",
    context: str = "",
    db: Any | None = None,
    index_job_id: Any | None = None,
    conversation_id: str = "",
    max_rounds: int = SUBAGENT_MAX_ROUNDS,
    abort_event: asyncio.Event | None = None,
) -> dict[str, Any]:
    """运行隔离只读子代理并返回结论与压缩统计指标。"""
    role_key = str(agent_type or "explorer").strip().lower()
    if role_key not in _ROLE_PROMPTS:
        role_key = "explorer"

    trimmed_task = str(task or "").strip()[:SUBAGENT_MAX_INPUT_CHARS]
    trimmed_ctx = str(context or "").strip()
    if trimmed_ctx:
        budget = max(0, SUBAGENT_MAX_INPUT_CHARS - len(trimmed_task) - 16)
        prompt_text = (
            f"{trimmed_task}\n\n上下文：\n{trimmed_ctx[:budget]}" if budget else trimmed_task
        )
    else:
        prompt_text = trimmed_task

    reg = build_readonly_registry()
    runtime = AgentRuntime(
        workspace_root=Path(workspace_root).resolve(),
        provider=provider,
        registry=reg,
        extensions=(),
        system_prompt=_ROLE_PROMPTS[role_key],
        conversation_id=conversation_id or f"sub-{role_key}",
        max_rounds=max(1, min(int(max_rounds), SUBAGENT_MAX_ROUNDS)),
    )

    rounds = 0
    tool_calls = 0
    raw_chars = 0
    rejected_tools: list[str] = []
    steps: list[dict[str, str]] = []
    final_text = ""
    last_error = ""

    watch_abort_task: asyncio.Task[None] | None = None
    if abort_event is not None:
        if abort_event.is_set():
            runtime.abort()
        else:

            async def _bridge_abort() -> None:
                await abort_event.wait()
                runtime.abort()

            watch_abort_task = asyncio.create_task(_bridge_abort())

    try:
        async for ev in runtime.prompt(
            prompt_text,
            approval_mode="full",
            plan_mode=True,
            allowed_tools=list(SUBAGENT_READONLY_TOOLS),
            persist_user_to_session=False,
            db=db,
            index_job_id=index_job_id,
            workspace_root_origin=workspace_root_origin,
        ):
            if isinstance(ev, MessageEndEvent):
                rounds += 1
                txt = ev.message.text_content().strip()
                if txt:
                    final_text = txt
            elif isinstance(ev, ToolExecutionEndEvent):
                tool_calls += 1
                raw_chars += len(ev.result.content or "")
                if ev.result.is_error and "unknown tool:" in (ev.result.content or ""):
                    rejected_tools.append(ev.tool_call.name)
                steps.append(
                    {
                        "tool": ev.tool_call.name,
                        "summary": _summarize_step_result(
                            ev.result.content or "", ev.result.is_error
                        ),
                    }
                )
            elif isinstance(ev, ErrorEvent):
                last_error = str(ev.error or "subagent error")
    finally:
        if watch_abort_task is not None:
            watch_abort_task.cancel()
            try:
                await watch_abort_task
            except (asyncio.CancelledError, Exception):
                pass

    summary = final_text[:SUBAGENT_MAX_OUTPUT_CHARS]
    summary_chars = len(summary)
    compression_ratio = round(raw_chars / max(1, summary_chars), 2) if raw_chars else 1.0
    ok = not last_error or bool(summary)
    payload: dict[str, Any] = {
        "ok": ok,
        "agent_type": role_key,
        "summary": summary,
        "rounds": rounds,
        "tool_calls": tool_calls,
        "raw_chars": raw_chars,
        "summary_chars": summary_chars,
        "compression_ratio": compression_ratio,
        "rejected_tools": rejected_tools,
        "steps": steps,
    }
    if last_error:
        payload["error"] = last_error
    return payload


async def _exec_run_subagent(args: dict[str, Any], ctx: ExtensionContext) -> ToolExecutionResult:
    task = str(args.get("task") or "").strip()
    if not task:
        return ToolExecutionResult.error_json("task is required")
    agent_type = str(args.get("agent_type") or "explorer")
    context = str(args.get("context") or "")

    provider = ctx.state.get("provider")
    if not isinstance(provider, ModelProvider):
        provider = HttpModelProvider()

    res = await run_subagent_task(
        task=task,
        workspace_root=ctx.workspace_root,
        workspace_root_origin=ctx.trust_root,
        provider=provider,
        agent_type=agent_type,
        context=context,
        db=ctx.db,
        index_job_id=ctx.index_job_id,
        conversation_id=ctx.conversation_id,
        abort_event=getattr(ctx, "abort_event", None),
    )
    if not res.get("ok") and res.get("error"):
        return ToolExecutionResult.error_json(str(res["error"]), details=res)
    return ToolExecutionResult.ok_json(res)


class SubagentExtension(Extension):
    """注册只读隔离 ``run_subagent`` 工具的内置扩展。"""

    name = "subagent"

    def setup(self, api: ExtensionAPI) -> None:
        fn_meta = SUBAGENT_TOOL_SCHEMA["function"]
        api.register_tool(
            ToolDefinition(
                name=fn_meta["name"],
                label="只读子代理",
                read_only=True,
                description=fn_meta["description"],
                parameters=fn_meta["parameters"],
                execute=_exec_run_subagent,
            )
        )
