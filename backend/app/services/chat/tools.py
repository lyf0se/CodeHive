"""工具循环：MCP/内建工具执行、子代理、插话与审批策略。

由 ``app/services/chat_service.py`` 纯移动拆分而来（CR-01/F3）；
依赖方向：types / prepare（_attach_hook_notes）。
"""

from __future__ import annotations

import asyncio
import json
import logging
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from app.agents import hooks, interactions, interjections, subagents
from app.agents.chat_tools import (
    BUILTIN_NAMES,
    BUILTIN_SCHEMAS,
    SUBAGENT_SCHEMA,
    run_builtin,
    summarize_arguments,
    tool_message_content,
    tool_summary,
)
from app.agents.gateway import LLMGateway
from app.agents.instructions import render_instructions
from app.agents.text_utils import FINAL_ANSWER_NUDGE, sanitize_model_text
from app.core.config import settings
from app.core.db import SessionLocal

from .prepare import _attach_hook_notes
from .types import PreparedChat

logger = logging.getLogger(__name__)

ALWAYS_AVAILABLE_TOOLS = {"ask_user", "todo_write"}


TOOL_ALIASES = {
    "read": "read_file",
    "readfile": "read_file",
    "read_file": "read_file",
    "grep": "grep",
    "glob": "search_code",
    "search": "search_code",
    "search_code": "search_code",
    "explore": "explore_code",
    "explore_code": "explore_code",
    "ls": "list_dir",
    "list": "list_dir",
    "list_dir": "list_dir",
    "todowrite": "todo_write",
    "todo_write": "todo_write",
    "askuserquestion": "ask_user",
    "ask_user": "ask_user",
    "remember": "remember",
    "search_memory": "search_memory",
    "memory_search": "search_memory",
    "get_memory": "get_memory",
    "memory_get": "get_memory",
    "task": "run_subagent",
    "run_subagent": "run_subagent",
}


async def _run_fork_skill(
    gateway: LLMGateway, prepared: PreparedChat
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """`context: fork`：技能正文不进主上下文，交给只读子代理跑完再回流。"""
    skill = prepared.fork_skill
    if skill is None:
        return
    step_id = f"subagent-{uuid.uuid4().hex[:8]}"
    yield "step", {
        "id": step_id,
        "tool": "run_subagent",
        "status": "running",
        "args": skill.name,
    }
    root = Path(prepared.root)
    result = await subagents.run_task(
        gateway,
        root=root,
        index_job_id=prepared.index_job_id,
        prompt=f"{prepared.skill_body}\n\n问题：{prepared.question}",
        description=skill.name,
        extra_system=render_instructions(root),
    )
    yield "step", {
        "id": step_id,
        "tool": "run_subagent",
        "status": "done" if result.ok else "error",
        "summary": f"{result.rounds} rounds / {len(result.steps)} tool calls",
    }
    text = sanitize_model_text(result.content or result.error)
    if text:
        yield "delta", {"text": text}


# 计划模式下禁止使用的能力：会改动工作区或执行进程。
PLAN_MODE_BLOCKED = frozenset(
    {
        "write_file",
        "apply_patch",
        "edit_file",
        "patch",
        "run_command",
        "run_tests",
        "run_python",
        "shell",
        "remember",
    }
)


async def _chat_tool_set(
    root: Path, allowed: list[str] | None = None, *, plan_mode: bool = False
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """按技能的 `allowed-tools` 过滤工具；为空表示不限制。

    计划模式（对齐 DSH 的 /plan：只读研究 + 输出计划）下再剔除所有写文件、
    执行命令与写记忆的工具，模型只能读取与思考。
    """
    names = _allowed_tool_names(allowed or [])
    lower_allowed = {item.strip().lower() for item in allowed or []}
    hidden = (
        set()
        if settings.memory_v2_enabled
        else {"search_memory", "get_memory"}
    )
    blocked = PLAN_MODE_BLOCKED if plan_mode else frozenset()
    tools: list[dict[str, Any]] = [
        schema
        for schema in BUILTIN_SCHEMAS
        if schema["function"]["name"] not in hidden
        and schema["function"]["name"] not in blocked
        and (
            names is None
            or schema["function"]["name"] in names
            or schema["function"]["name"] in ALWAYS_AVAILABLE_TOOLS
        )
    ]
    if not plan_mode and (names is None or "run_subagent" in names):
        tools.append(SUBAGENT_SCHEMA)

    mapping: dict[str, Any] = {}
    try:
        from app.mcp.registry import chat_tools

        mcp_tools, mcp_mapping = await chat_tools(root)
    except Exception:
        logger.warning("mcp tools unavailable", exc_info=True)
        return tools, mapping

    allow_all_mcp = names is None or "mcp" in lower_allowed
    for schema in mcp_tools:
        name = schema["function"]["name"]
        entry = mcp_mapping.get(name)
        server = entry[0].name.lower() if entry else ""
        if allow_all_mcp or name in (names or set()) or server in lower_allowed:
            tools.append(schema)
            mapping[name] = entry
    return tools, mapping


def _allowed_tool_names(allowed: list[str]) -> set[str] | None:
    if not allowed:
        return None
    names: set[str] = set()
    for raw in allowed:
        key = raw.strip().lower()
        if not key:
            continue
        if key in {"*", "all"}:
            return None
        if key in {"bash", "shell"}:
            # 只表示允许技能里的 !command，不是模型可调用的工具。
            continue
        names.add(TOOL_ALIASES.get(key, raw.strip()))
    return names


async def _execute_tool(
    name: str,
    arguments: str,
    prepared: PreparedChat,
    mapping: dict[str, Any],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    try:
        parsed = json.loads(arguments or "{}")
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"invalid arguments: {exc}"}, []
    if not isinstance(parsed, dict):
        return {"ok": False, "error": "arguments must be an object"}, []

    if name in BUILTIN_NAMES:
        async with SessionLocal() as tool_db:
            return await run_builtin(
                name,
                parsed,
                db=tool_db,
                index_job_id=prepared.index_job_id,
                root=Path(prepared.root),
                workspace_id=prepared.workspace_id,
            )
    if name in mapping:
        from app.mcp.registry import call_chat_tool

        result = await call_chat_tool(mapping, name, arguments)
        return result, []
    return {"ok": False, "error": f"unknown tool: {name}"}, []


def _apply_interjections(
    messages: list[dict[str, Any]],
    stream: interjections.InterjectionStream,
) -> list[dict[str, Any]]:
    items = interjections.drain(stream)
    for item in items:
        messages.append(
            {
                "role": "user",
                "content": (
                    "用户在你执行任务时插话，请把它作为新的用户要求纳入本轮：\n"
                    f"{item['text']}"
                ),
            }
        )
    return items


def _interjection_step(item: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    return (
        "step",
        {
            "id": item["id"],
            "tool": "interjection",
            "status": "done",
            "summary": str(item.get("text") or "")[:120],
        },
    )


async def _run_tool_loop(
    gateway: LLMGateway,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    mapping: dict[str, Any],
    prepared: PreparedChat,
    extra_citations: list[dict[str, Any]],
    stream: interjections.InterjectionStream | None = None,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    for _ in range(max(1, settings.agent_max_tool_rounds)):
        if stream is not None:
            interjections.set_accepting(stream, True)
            for item in _apply_interjections(messages, stream):
                yield _interjection_step(item)
        result = await gateway.complete_with_tools(
            messages, tools, tool_choice="auto", temperature=0, role="chat"
        )
        # CR-09：工具循环每轮的 usage 累计进 context_stats（随消息落库）。
        stats = prepared.context_stats
        stats["tokens_in"] = stats.get("tokens_in", 0) + result.tokens_in
        stats["tokens_out"] = stats.get("tokens_out", 0) + result.tokens_out
        # 推理模型的思考过程：交给上层记录/展示（按到达顺序记为 reasoning part）。
        if result.reasoning:
            yield "part", {"kind": "reasoning", "text": result.reasoning}
        # 与工具调用同一轮返回的正文：要保留在对话里（思考→说一句→调工具→再说）。
        if result.content and result.tool_calls:
            yield "part", {"kind": "text", "text": result.content}
        calls = result.tool_calls or []
        if not calls:
            injected = (
                _apply_interjections(messages, stream)
                if stream is not None
                else []
            )
            if injected:
                for item in injected:
                    yield _interjection_step(item)
                continue
            if stream is not None:
                interjections.set_accepting(stream, False)
            if result.content.strip():
                prepared.tool_answer = sanitize_model_text(result.content.strip())
            return
        messages.append(
            {
                "role": "assistant",
                "content": result.content or None,
                "tool_calls": [
                    {
                        "id": call.id,
                        "type": "function",
                        "function": {"name": call.name, "arguments": call.arguments},
                    }
                    for call in calls
                ],
            }
        )
        for call in calls:
            yield "step", {
                "id": call.id,
                "tool": call.name,
                "status": "running",
                "args": summarize_arguments(call.arguments),
            }

        # 同一批里的多个子代理并发执行，结果按 tool_call_id 回收。
        subagent_tasks = {
            call.id: asyncio.create_task(_run_subagent(gateway, call, prepared))
            for call in calls
            if call.name == "run_subagent"
        }
        try:
            for call in calls:
                pre_hook = await hooks.pre_tool(
                    Path(prepared.root), call.name, call.arguments
                )
                if not pre_hook.allowed:
                    output = {
                        "ok": False,
                        "error": f"blocked by hook: {pre_hook.reason}",
                    }
                    yield "step", {
                        "id": call.id,
                        "tool": call.name,
                        "status": "error",
                        "summary": f"blocked by hook: {pre_hook.reason}"[:160],
                    }
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "content": tool_message_content(call.name, output),
                        }
                    )
                    continue

                if call.id in subagent_tasks:
                    output = await subagent_tasks[call.id]
                    output = await _attach_hook_notes(
                        prepared, call, output, pre_hook.notes
                    )
                    yield "step", {
                        "id": call.id,
                        "tool": call.name,
                        "status": "done" if output.get("ok") else "error",
                        "summary": tool_summary(output),
                    }
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "content": tool_message_content(call.name, output),
                        }
                    )
                    continue

                if call.name == "ask_user":
                    try:
                        arguments = json.loads(call.arguments or "{}")
                    except json.JSONDecodeError:
                        arguments = {}
                    question = str(arguments.get("question") or "").strip()
                    options = [
                        str(item).strip()
                        for item in (arguments.get("options") or [])
                        if str(item).strip()
                    ][:4]
                    if not question:
                        output = {"ok": False, "error": "question is required"}
                    else:
                        item = interactions.create(
                            "question", {"question": question, "options": options}
                        )
                        yield "question", {
                            "id": item.id,
                            "question": question,
                            "options": options,
                            "allow_free_text": bool(
                                arguments.get("allow_free_text", True)
                            ),
                        }
                        decision = await interactions.wait(item)
                        if decision is None:
                            output = {"ok": False, "error": "user did not answer in time"}
                        else:
                            answer = str(decision.get("answer") or "").strip()
                            output = (
                                {"ok": True, "answer": answer}
                                if answer
                                else {
                                    "ok": False,
                                    "error": "user cancelled the question",
                                }
                            )
                    yield "step", {
                        "id": call.id,
                        "tool": call.name,
                        "status": "done" if output.get("ok") else "error",
                        "summary": tool_summary(output),
                    }
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "content": tool_message_content(call.name, output),
                        }
                    )
                    continue

                if (
                    stream is not None
                    and _builtin_approval_required(
                        call.name, call.arguments, prepared.approval_mode
                    )
                ):
                    item = interactions.create(
                        "approval", {"tool": call.name, "args": call.arguments}
                    )
                    yield "approval", {
                        "id": item.id,
                        "tool": call.name,
                        "args": summarize_arguments(call.arguments),
                    }
                    decision = await interactions.wait(item)
                    if not decision or not decision.get("approved"):
                        output = {
                            "ok": False,
                            "error": "user rejected the tool call",
                        }
                        yield "step", {
                            "id": call.id,
                            "tool": call.name,
                            "status": "error",
                            "summary": "rejected",
                        }
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call.id,
                                "content": tool_message_content(call.name, output),
                            }
                        )
                        continue

                if _approval_required(call.name, mapping, prepared.approval_mode):
                    entry = mapping[call.name]
                    item = interactions.create(
                        "approval", {"tool": call.name, "args": call.arguments}
                    )
                    yield "approval", {
                        "id": item.id,
                        "tool": call.name,
                        "args": summarize_arguments(call.arguments),
                        "server": entry[0].name,
                    }
                    decision = await interactions.wait(item)
                    if not decision or not decision.get("approved"):
                        output = {"ok": False, "error": "user rejected the tool call"}
                        yield "step", {
                            "id": call.id,
                            "tool": call.name,
                            "status": "error",
                            "summary": "rejected",
                        }
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call.id,
                                "content": tool_message_content(call.name, output),
                            }
                        )
                        continue

                if call.name == "remember" and prepared.approval_mode != "full":
                    # 审计发现 AgentMemory.CoreMemory.SystemPromptInjection：
                    # 模型写入长期记忆（并可能进入 core memory / memory.md，
                    # 以 role=system 回注）必须经用户确认；full 模式视为用户
                    # 已整体授权。
                    item = interactions.create(
                        "approval", {"tool": "remember", "args": call.arguments}
                    )
                    yield "approval", {
                        "id": item.id,
                        "tool": "remember",
                        "args": summarize_arguments(call.arguments),
                        "server": "memory",
                    }
                    decision = await interactions.wait(item)
                    if not decision or not decision.get("approved"):
                        output = {
                            "ok": False,
                            "error": "user rejected the memory write",
                        }
                        yield "step", {
                            "id": call.id,
                            "tool": call.name,
                            "status": "error",
                            "summary": "rejected",
                        }
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": call.id,
                                "content": tool_message_content(call.name, output),
                            }
                        )
                        continue

                output, citations = await _execute_tool(
                    call.name, call.arguments, prepared, mapping
                )
                output = await _attach_hook_notes(
                    prepared, call, output, pre_hook.notes
                )
                extra_citations.extend(citations)
                yield "step", {
                    "id": call.id,
                    "tool": call.name,
                    "status": "done" if output.get("ok") else "error",
                    "summary": tool_summary(output),
                }
                if call.name == "todo_write" and output.get("ok"):
                    yield "todo", {"items": output.get("items") or []}
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": tool_message_content(call.name, output),
                    }
                )
        finally:
            for task in subagent_tasks.values():
                if not task.done():
                    task.cancel()

    # 轮次用尽：先把最后一批插话喂给模型，再强制作答。
    if stream is not None:
        for item in _apply_interjections(messages, stream):
            yield _interjection_step(item)
        interjections.set_accepting(stream, False)

    # 轮次用尽：强制模型基于已有结果作答（tool_choice="none"），否则部分网关
    # 会继续要求调用工具，最终正文为空。
    if not prepared.tool_answer:
        try:
            messages.append({"role": "system", "content": FINAL_ANSWER_NUDGE})
            final = await gateway.complete_with_tools(
                messages, tools, tool_choice="none", temperature=0, role="chat"
            )
            text = sanitize_model_text(final.content.strip())
            if text:
                prepared.tool_answer = text
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("final answer after tool rounds failed", exc_info=True)


async def _run_subagent(
    gateway: LLMGateway, call: Any, prepared: PreparedChat
) -> dict[str, Any]:
    try:
        arguments = json.loads(call.arguments or "{}")
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"invalid arguments: {exc}"}
    if not isinstance(arguments, dict):
        return {"ok": False, "error": "arguments must be an object"}
    prompt = str(arguments.get("prompt") or "").strip()
    if not prompt:
        return {"ok": False, "error": "prompt is required"}
    result = await subagents.run_task(
        gateway,
        root=Path(prepared.root),
        index_job_id=prepared.index_job_id,
        prompt=prompt,
        description=str(arguments.get("description") or "").strip()[:120],
        extra_system=render_instructions(Path(prepared.root)),
    )
    return result.as_tool_output()


_READ_ONLY_TOOL_PREFIXES = (
    "get",
    "list",
    "search",
    "read",
    "query",
    "fetch",
    "describe",
    "show",
    "find",
    "lookup",
    "count",
    "check",
    "inspect",
)


def _tool_is_read_only(name: str) -> bool:
    # MCP 工具名是 ``server__tool``，只看工具本身的名字。
    tool = name.split("__", 1)[-1] if "__" in name else name
    return tool.lower().startswith(_READ_ONLY_TOOL_PREFIXES)


# 会改动工作区或执行进程的内置工具：与 MCP 工具一样按权限模式区分。
_WRITE_TOOLS = frozenset({"write_file", "apply_patch", "edit_file", "patch"})
_EXEC_TOOLS = frozenset({"run_command", "run_tests", "run_python", "shell"})


def _builtin_approval_required(name: str, arguments: str, mode: str) -> bool:
    """内置工具是否需要人工批准。

    - ask：写文件、执行命令/测试都要确认（默认最保守）；
    - auto：仅危险命令（删除、强推、sudo 等）确认；
    - full：不确认。
    只读工具（read_file / search_code / 记忆读取等）从不拦截。
    """
    if name not in _WRITE_TOOLS and name not in _EXEC_TOOLS:
        return False
    if mode == "full":
        return False
    if mode == "auto":
        if name not in _EXEC_TOOLS:
            return False
        from app.skills.commands import is_dangerous_command

        try:
            command = str(json.loads(arguments or "{}").get("command") or "")
        except (ValueError, TypeError, AttributeError):
            command = ""
        return is_dangerous_command(command)
    return True


def _approval_required(
    name: str, mapping: dict[str, Any], mode: str = "ask"
) -> bool:
    """MCP 工具是否需要人工批准；ask 全问，auto 只问风险操作，full 不问。"""
    entry = mapping.get(name)
    if entry is None:
        return False
    server = entry[0]
    # 审计发现 8：服务器声明的 requireApproval 此前从未被消费——现在真正
    # 落地：声明了 requireApproval 的服务器，任何模式下都逐次确认。
    if bool(getattr(server, "require_approval", False)):
        return True
    if mode == "full":
        return False
    if mode == "auto":
        return not _tool_is_read_only(name)
    return True
