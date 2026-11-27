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

from app.agents import context_budget, hooks, interactions, interjections, subagents
from app.agents.approval_session import get_session_approvals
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
from app.agents.verification import VerificationTracker
from app.core.config import settings
from app.core.db import SessionLocal
from app.harness.execution import CommandRiskLevel, classify_command
from app.services.checkpoint_service import start_turn_checkpoint

from .prepare import _attach_hook_notes
from .types import PreparedChat

logger = logging.getLogger(__name__)

ALWAYS_AVAILABLE_TOOLS = {"ask_user", "todo_write"}


TOOL_ALIASES = {
    "read": "read_file",
    "readfile": "read_file",
    "read_file": "read_file",
    "grep": "grep",
    "glob": "glob",
    "find_files": "glob",
    "list_skills": "list_skills",
    "skills": "list_skills",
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
    "run_tests": "run_tests",
    "test": "run_tests",
    "pytest": "run_tests",
    "edit": "edit_file",
    "edit_file": "edit_file",
    "write": "write_file",
    "write_file": "write_file",
    "run": "run_command",
    "run_command": "run_command",
    "pwsh": "pwsh",
    "powershell": "pwsh",
    "git_bash": "pwsh",
    "cmd": "pwsh",
    "terminal": "pwsh",
    "find_affected_tests": "find_affected_tests",
    "affected_tests": "find_affected_tests",
    "lsp_definition": "lsp_definition",
    "definition": "lsp_definition",
    "lsp_references": "lsp_references",
    "references": "lsp_references",
    "web_fetch": "web_fetch",
    "webfetch": "web_fetch",
    "fetch_url": "web_fetch",
    "read_url": "web_fetch",
}


async def _run_fork_skill(
    gateway: LLMGateway, prepared: PreparedChat
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """`context: fork`：技能正文不进主上下文，交给只读子代理跑完再回流。"""
    skill = prepared.fork_skill
    if skill is None:
        return
    step_id = f"subagent-{uuid.uuid4().hex[:8]}"
    yield (
        "step",
        {
            "id": step_id,
            "tool": "run_subagent",
            "status": "running",
            "args": skill.name,
        },
    )
    root = Path(prepared.root)
    result = await subagents.run_task(
        gateway,
        root=root,
        index_job_id=prepared.index_job_id,
        prompt=f"{prepared.skill_body}\n\n问题：{prepared.question}",
        description=skill.name,
        extra_system=render_instructions(root),
    )
    yield (
        "step",
        {
            "id": step_id,
            "tool": "run_subagent",
            "status": "done" if result.ok else "error",
            "summary": f"{result.rounds} rounds / {len(result.steps)} tool calls",
        },
    )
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
        "pwsh",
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
    hidden = set() if settings.memory_v2_enabled else {"search_memory", "get_memory"}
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
    human_gate_passed: bool = False,
    turn_checkpoint_id: str | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    try:
        parsed = json.loads(arguments or "{}")
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"invalid arguments: {exc}"}, []
    if not isinstance(parsed, dict):
        return {"ok": False, "error": "arguments must be an object"}, []

    if name in BUILTIN_NAMES:
        async with SessionLocal() as tool_db:
            builtin_kwargs: dict[str, Any] = {
                "db": tool_db,
                "index_job_id": prepared.index_job_id,
                "root": Path(prepared.root),
                "workspace_id": prepared.workspace_id,
                "conversation_id": prepared.conversation_id,
                "human_gate_passed": human_gate_passed,
                "workspace_root": (
                    Path(prepared.workspace_root) if prepared.workspace_root else None
                ),
                "require_isolation": bool(prepared.require_isolation),
                "terminal_shell": str(getattr(prepared, "terminal_shell", None) or "powershell"),
            }
            if turn_checkpoint_id is not None:
                builtin_kwargs["turn_checkpoint_id"] = turn_checkpoint_id
            return await run_builtin(name, parsed, **builtin_kwargs)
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
                    f"用户在你执行任务时插话，请把它作为新的用户要求纳入本轮：\n{item['text']}"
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


def _resolve_context_window(gateway: Any) -> int:
    """从网关安全解析模型上下文窗口上限；在 Mock 或旧网关替身上自动回退 128_000。"""
    cap_fn = getattr(gateway, "capabilities_for", None)
    if callable(cap_fn):
        try:
            caps = cap_fn("chat")
            cw = getattr(caps, "context_window", None)
            if isinstance(cw, int) and not isinstance(cw, bool) and cw > 0:
                return cw
        except Exception:
            logger.debug("failed to resolve context window from gateway", exc_info=True)
    return 128_000


def _mask_stale_tool_observations(
    messages: list[dict[str, Any]], keep_recent_rounds: int = 2
) -> None:
    """单轮内滑动窗口折叠：将早于最近 N 轮的超长工具输出压缩为紧凑占位符。"""
    assistant_indices = [i for i, m in enumerate(messages) if m.get("role") == "assistant"]
    if len(assistant_indices) <= keep_recent_rounds:
        return
    cutoff_idx = assistant_indices[-keep_recent_rounds]
    for i in range(cutoff_idx):
        msg = messages[i]
        if msg.get("role") == "tool":
            content_str = str(msg.get("content") or "")
            if len(content_str) > 1200:
                first_line = content_str.splitlines()[0][:200] if content_str else ""
                msg["content"] = json.dumps(
                    {
                        "ok": True,
                        "_masked": True,
                        "summary": f"{first_line}... [Earlier tool output folded ({len(content_str)} chars); re-read if exact lines needed]",
                    },
                    ensure_ascii=False,
                )


def _parse_tool_args(raw: str) -> dict[str, Any]:
    """安全解析工具参数 JSON 对象，异常时返回空字典。"""
    try:
        parsed = json.loads(raw or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (ValueError, TypeError):
        return {}


def _extract_tool_target(
    tool_name: str, parsed_args: dict[str, Any], output: dict[str, Any]
) -> str:
    """提取用于按目标聚合工具报错的目标标识。"""
    for key in ("path", "file_path", "query", "pattern", "url"):
        val = parsed_args.get(key)
        if isinstance(val, str) and val.strip():
            return val.strip()
    out_paths = output.get("paths")
    if isinstance(out_paths, list) and out_paths:
        return str(out_paths[0])
    arg_paths = parsed_args.get("paths")
    if isinstance(arg_paths, list) and arg_paths:
        return ",".join(str(item) for item in arg_paths)
    cmd = parsed_args.get("command")
    if cmd is not None:
        return cmd if isinstance(cmd, str) else json.dumps(cmd, ensure_ascii=False)
    if tool_name in {"apply_patch", "patch"}:
        return "patch"
    return ""


def _is_user_rejection(output: dict[str, Any]) -> bool:
    """判断工具失败是否源于用户审批拒绝，此类情况不计入模型反复犯错熔断。"""
    err = str(output.get("error") or "").lower()
    return "user rejected" in err or "blocked by hook" in err


def _record_tracker_outcome(
    tracker: VerificationTracker,
    call: Any,
    output: dict[str, Any],
) -> str | None:
    """将单次工具执行结果同步给 VerificationTracker，并在命中熔断时返回提示消息。"""
    tool_name = str(getattr(call, "name", "") or "")
    raw_args = str(getattr(call, "arguments", "") or "")
    parsed_args = _parse_tool_args(raw_args)
    target = _extract_tool_target(tool_name, parsed_args, output)
    ok = bool(output.get("ok"))

    if tool_name in {"edit_file", "write_file", "apply_patch", "patch"}:
        if ok:
            raw_paths = output.get("paths")
            written_paths = (
                [str(p) for p in raw_paths if str(p).strip()]
                if isinstance(raw_paths, list) and raw_paths
                else ([target] if target else [""])
            )
            diags = (
                output.get("diagnostics") if isinstance(output.get("diagnostics"), list) else None
            )
            for path in written_paths:
                if diags and any(isinstance(d, dict) and "path" in d for d in diags):
                    file_diags = [
                        d for d in diags if isinstance(d, dict) and str(d.get("path") or "") == path
                    ]
                else:
                    file_diags = diags
                tracker.record_edit(path, diagnostics=file_diags)
                tracker.clear_tool_error(tool_name, path)
            if target:
                tracker.clear_tool_error(tool_name, target)
            return None
        if output.get("pending_approval") or _is_user_rejection(output):
            return None
        return tracker.record_tool_error(
            tool_name, target, str(output.get("error") or "write failed")
        )

    if tool_name in {"run_tests", "run_command", "pwsh"}:
        stderr_text = str(output.get("stderr") or "")
        if not ok and not stderr_text and not output.get("stdout"):
            stderr_text = str(output.get("error") or "")
        return tracker.record_verification(
            tool_name,
            raw_args,
            ok=ok,
            stdout=str(output.get("stdout") or ""),
            stderr=stderr_text,
        )

    if ok:
        tracker.clear_tool_error(tool_name, target)
        return None
    if output.get("pending_approval") or _is_user_rejection(output):
        return None
    return tracker.record_tool_error(tool_name, target, str(output.get("error") or "tool failed"))


async def _run_tool_loop(
    gateway: LLMGateway,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]],
    mapping: dict[str, Any],
    prepared: PreparedChat,
    extra_citations: list[dict[str, Any]],
    stream: interjections.InterjectionStream | None = None,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    max_rounds = max(1, settings.agent_max_tool_rounds)
    tracker = VerificationTracker(root=Path(prepared.root))
    for round_idx in range(1, max_rounds + 1):
        window = _resolve_context_window(gateway)
        context_budget.prune_tool_observations(messages, context_window=window)
        compacted_messages, _compacted = await context_budget.compact_loop_messages(
            gateway, messages, context_window=window
        )
        if _compacted:
            messages[:] = compacted_messages
        if stream is not None:
            interjections.set_accepting(stream, True)
            for item in _apply_interjections(messages, stream):
                yield _interjection_step(item)
        result = None
        has_yielded_reasoning = False
        buffered_content: list[str] = []

        if hasattr(gateway, "stream_with_tools"):
            async for event_kind, event_data in gateway.stream_with_tools(
                messages, tools, tool_choice="auto", temperature=0, role="chat"
            ):
                if event_kind == "reasoning":
                    has_yielded_reasoning = True
                    yield "part", {"kind": "reasoning", "text": event_data}
                elif event_kind == "content":
                    buffered_content.append(event_data)
                elif event_kind == "result":
                    result = event_data

        if result is None:
            result = await gateway.complete_with_tools(
                messages, tools, tool_choice="auto", temperature=0, role="chat"
            )
            if not has_yielded_reasoning and result.reasoning:
                yield "part", {"kind": "reasoning", "text": result.reasoning}

        # CR-09：工具循环每轮的 usage 累计进 context_stats（随消息落库）。
        stats = prepared.context_stats
        stats["tokens_in"] = stats.get("tokens_in", 0) + result.tokens_in
        stats["tokens_out"] = stats.get("tokens_out", 0) + result.tokens_out

        calls = result.tool_calls or []
        if calls:
            # 与工具调用同一轮返回的正文：直接推送
            if result.content and result.content.strip():
                yield "part", {"kind": "text", "text": result.content.strip()}
        else:
            injected = _apply_interjections(messages, stream) if stream is not None else []
            if injected:
                for item in injected:
                    yield _interjection_step(item)
                continue
            # 交付前软门禁：本轮成功编辑过代码且尚未验证时唤醒一轮验证（最后一轮跳过防死锁）
            if round_idx < max_rounds:
                nudge = tracker.soft_completion_nudge()
                if nudge:
                    messages.append({"role": "system", "content": nudge})
                    continue
            if stream is not None:
                interjections.set_accepting(stream, False)
            if result.content and result.content.strip():
                prepared.tool_answer = sanitize_model_text(result.content.strip())
                if buffered_content:
                    for piece in buffered_content:
                        clean_piece = sanitize_model_text(piece)
                        if clean_piece:
                            yield "delta", {"text": clean_piece}
                else:
                    yield "delta", {"text": prepared.tool_answer}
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
            yield (
                "step",
                {
                    "id": call.id,
                    "tool": call.name,
                    "status": "running",
                    "args": summarize_arguments(call.arguments),
                },
            )
            await asyncio.sleep(0.03)

        # 同一批里的多个子代理并发执行，结果按 tool_call_id 回收。
        subagent_tasks = {
            call.id: asyncio.create_task(_run_subagent(gateway, call, prepared))
            for call in calls
            if call.name == "run_subagent"
        }
        pending_doom_msgs: list[str] = []
        try:
            for call in calls:
                pre_hook = await hooks.pre_tool(Path(prepared.root), call.name, call.arguments)
                if not pre_hook.allowed:
                    output = {
                        "ok": False,
                        "error": f"blocked by hook: {pre_hook.reason}",
                    }
                    yield (
                        "step",
                        {
                            "id": call.id,
                            "tool": call.name,
                            "status": "error",
                            "summary": f"blocked by hook: {pre_hook.reason}"[:160],
                        },
                    )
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
                    output = await _attach_hook_notes(prepared, call, output, pre_hook.notes)
                    yield (
                        "step",
                        {
                            "id": call.id,
                            "tool": call.name,
                            "status": "done" if output.get("ok") else "error",
                            "summary": tool_summary(output),
                            "agent_type": output.get("agent_type"),
                            "metrics": output.get("metrics"),
                        },
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "content": tool_message_content(call.name, output),
                        }
                    )
                    doom_msg = _record_tracker_outcome(tracker, call, output)
                    if doom_msg:
                        pending_doom_msgs.append(doom_msg)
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
                            "question",
                            {"question": question, "options": options},
                            conversation_id=str(prepared.conversation_id or ""),
                            workspace_id=str(prepared.workspace_id or ""),
                        )
                        yield (
                            "question",
                            {
                                "id": item.id,
                                "question": question,
                                "options": options,
                                "allow_free_text": bool(arguments.get("allow_free_text", True)),
                            },
                        )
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
                    yield (
                        "step",
                        {
                            "id": call.id,
                            "tool": call.name,
                            "status": "done" if output.get("ok") else "error",
                            "summary": tool_summary(output),
                        },
                    )
                    messages.append(
                        {
                            "role": "tool",
                            "tool_call_id": call.id,
                            "content": tool_message_content(call.name, output),
                        }
                    )
                    continue

                needs_builtin_approval = _builtin_approval_required(
                    call.name, call.arguments, prepared.approval_mode
                )
                human_gate_passed = prepared.approval_mode == "full" or not needs_builtin_approval
                if needs_builtin_approval:
                    approval_args = _build_write_diff_preview(
                        Path(prepared.root), call.name, call.arguments
                    ) or summarize_arguments(call.arguments)
                    already_allowed, item, sse_payload = await _prepare_approval_gate(
                        tool_name=call.name,
                        arguments=call.arguments,
                        display_args=approval_args,
                        prepared=prepared,
                    )
                    if already_allowed:
                        human_gate_passed = True
                    else:
                        assert item is not None and sse_payload is not None
                        yield "approval", sse_payload
                        approved, reject_output = await _await_approval_decision(
                            item=item,
                            tool_name=call.name,
                            arguments=call.arguments,
                            prepared=prepared,
                        )
                        if not approved:
                            assert reject_output is not None
                            yield (
                                "step",
                                {
                                    "id": call.id,
                                    "tool": call.name,
                                    "status": "error",
                                    "summary": "rejected",
                                },
                            )
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": call.id,
                                    "content": tool_message_content(call.name, reject_output),
                                }
                            )
                            continue
                        human_gate_passed = True

                if _approval_required(call.name, mapping, prepared.approval_mode):
                    entry = mapping[call.name]
                    server_name = entry[0].name
                    allow_mcp_session = not bool(getattr(entry[0], "require_approval", False))
                    already_allowed, item, sse_payload = await _prepare_approval_gate(
                        tool_name=call.name,
                        arguments=call.arguments,
                        display_args=summarize_arguments(call.arguments),
                        prepared=prepared,
                        server=server_name,
                        allow_session=allow_mcp_session,
                    )
                    if not already_allowed:
                        assert item is not None and sse_payload is not None
                        yield "approval", sse_payload
                        approved, reject_output = await _await_approval_decision(
                            item=item,
                            tool_name=call.name,
                            arguments=call.arguments,
                            prepared=prepared,
                            allow_session=allow_mcp_session,
                        )
                        if not approved:
                            assert reject_output is not None
                            yield (
                                "step",
                                {
                                    "id": call.id,
                                    "tool": call.name,
                                    "status": "error",
                                    "summary": "rejected",
                                },
                            )
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": call.id,
                                    "content": tool_message_content(call.name, reject_output),
                                }
                            )
                            continue

                if call.name == "remember" and prepared.approval_mode != "full":
                    # 审计发现 AgentMemory.CoreMemory.SystemPromptInjection：
                    # 模型写入长期记忆（并可能进入 core memory / memory.md，
                    # 以 role=system 回注）必须经用户确认；full 模式视为用户
                    # 已整体授权。
                    already_allowed, item, sse_payload = await _prepare_approval_gate(
                        tool_name="remember",
                        arguments=call.arguments,
                        display_args=summarize_arguments(call.arguments),
                        prepared=prepared,
                        server="memory",
                    )
                    if not already_allowed:
                        assert item is not None and sse_payload is not None
                        yield "approval", sse_payload
                        approved, reject_output = await _await_approval_decision(
                            item=item,
                            tool_name="remember",
                            arguments=call.arguments,
                            prepared=prepared,
                            reject_prefix="user rejected the memory write",
                        )
                        if not approved:
                            assert reject_output is not None
                            yield (
                                "step",
                                {
                                    "id": call.id,
                                    "tool": call.name,
                                    "status": "error",
                                    "summary": "rejected",
                                },
                            )
                            messages.append(
                                {
                                    "role": "tool",
                                    "tool_call_id": call.id,
                                    "content": tool_message_content(call.name, reject_output),
                                }
                            )
                            continue

                turn_checkpoint_id: str | None = None
                if human_gate_passed and call.name in _FILE_WRITE_TOOLS:
                    turn_checkpoint_id = _ensure_turn_checkpoint(prepared) or None

                output, citations = await _execute_tool(
                    call.name,
                    call.arguments,
                    prepared,
                    mapping,
                    human_gate_passed=human_gate_passed,
                    turn_checkpoint_id=turn_checkpoint_id,
                )
                output = await _attach_hook_notes(prepared, call, output, pre_hook.notes)
                extra_citations.extend(citations)
                step_payload = {
                    "id": call.id,
                    "tool": call.name,
                    "status": "done" if output.get("ok") else "error",
                    "summary": tool_summary(output),
                }
                if output.get("checkpoint_id"):
                    step_payload["checkpoint_id"] = output["checkpoint_id"]
                if output.get("diff"):
                    step_payload["diff"] = output["diff"]
                if output.get("diagnostics"):
                    step_payload["diagnostics"] = output["diagnostics"]
                if output.get("enforcement"):
                    step_payload["enforcement"] = output["enforcement"]
                if output.get("duration_s") is not None:
                    step_payload["duration_s"] = output["duration_s"]
                if output.get("returncode") is not None:
                    step_payload["returncode"] = output["returncode"]
                yield "step", step_payload
                if call.name == "todo_write" and output.get("ok"):
                    yield "todo", {"items": output.get("items") or []}
                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": call.id,
                        "content": tool_message_content(call.name, output),
                    }
                )
                doom_msg = _record_tracker_outcome(tracker, call, output)
                if doom_msg:
                    pending_doom_msgs.append(doom_msg)
        finally:
            for task in subagent_tasks.values():
                if not task.done():
                    task.cancel()

        # 必须在整批 tool_calls 对应的 role="tool" 消息全部写入后再追加 system 熔断消息，
        # 避免打断 assistant(tool_calls) -> tool 的严格配对约束。
        for doom_msg in dict.fromkeys(pending_doom_msgs):
            messages.append({"role": "system", "content": doom_msg})
            yield (
                "step",
                {
                    "id": f"guard-{uuid.uuid4().hex[:8]}",
                    "tool": "doom_loop_guard",
                    "status": "done",
                    "summary": "检测到连续重复失败，已触发防死循环熔断提醒",
                },
            )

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


async def _run_subagent(gateway: LLMGateway, call: Any, prepared: PreparedChat) -> dict[str, Any]:
    try:
        arguments = json.loads(call.arguments or "{}")
    except json.JSONDecodeError as exc:
        return {"ok": False, "error": f"invalid arguments: {exc}"}
    if not isinstance(arguments, dict):
        return {"ok": False, "error": "arguments must be an object"}
    prompt = str(arguments.get("prompt") or "").strip()
    if not prompt:
        return {"ok": False, "error": "prompt is required"}
    agent_type = str(arguments.get("agent_type") or "explorer").strip().lower()
    result = await subagents.run_task(
        gateway,
        root=Path(prepared.root),
        index_job_id=prepared.index_job_id,
        prompt=prompt,
        description=str(arguments.get("description") or "").strip()[:120],
        extra_system=render_instructions(Path(prepared.root)),
        agent_type=agent_type,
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
_FILE_WRITE_TOOLS = frozenset({"edit_file", "write_file", "apply_patch"})
_EXEC_TOOLS = frozenset({"run_command", "pwsh", "run_tests", "run_python", "shell"})


def _ensure_turn_checkpoint(prepared: PreparedChat) -> str:
    """在轮次内首个真实写文件工具放行执行时懒创建整轮检查点，避免纯只读轮次产生空快照。"""
    if prepared.turn_checkpoint_id:
        return prepared.turn_checkpoint_id
    conv_key = str(prepared.conversation_id or prepared.workspace_id or prepared.root)
    try:
        prepared.turn_checkpoint_id = start_turn_checkpoint(
            Path(prepared.root),
            conv_key,
            label=(prepared.question or "")[:80],
        )
    except Exception:
        logger.warning("failed to start turn checkpoint", exc_info=True)
        return ""
    return prepared.turn_checkpoint_id


def _resolve_approval_risk_level(tool_name: str, arguments: str) -> str:
    """为审批弹窗事件计算风险分级标识。"""
    if tool_name in {"run_command", "run_tests", "pwsh"}:
        cmd, malformed = _extract_command_arg(arguments)
        if malformed:
            return CommandRiskLevel.DANGEROUS.value
        if (
            cmd is None
            or (isinstance(cmd, str) and not cmd.strip())
            or (isinstance(cmd, list) and not cmd)
        ):
            return CommandRiskLevel.STANDARD.value
        return classify_command(cmd).value
    return CommandRiskLevel.STANDARD.value


def _build_write_diff_preview(root: Path, tool_name: str, arguments: str) -> str:
    """为写类工具构造审批展示用的 unified diff 预览，失败时安全返回空字符串。"""
    if tool_name not in _WRITE_TOOLS:
        return ""
    try:
        from app.harness.sandbox import PatchOverlay, ReadOnlyView

        ov = PatchOverlay(base=ReadOnlyView(root))
        parsed_args = json.loads(arguments or "{}")
        if not isinstance(parsed_args, dict):
            return ""
        if tool_name == "edit_file":
            return ov.edit(
                parsed_args.get("path", ""),
                parsed_args.get("old_string", ""),
                parsed_args.get("new_string", ""),
                replace_all=bool(parsed_args.get("replace_all", False)),
            )
        if tool_name == "write_file":
            ov.write(parsed_args.get("path", ""), parsed_args.get("content", ""))
            return ov.unified_diff()
        if tool_name == "apply_patch":
            ov.apply_patch(parsed_args.get("patch", ""))
            return ov.unified_diff()
    except Exception:
        return ""
    return ""


async def _prepare_approval_gate(
    *,
    tool_name: str,
    arguments: str,
    display_args: str,
    prepared: PreparedChat,
    server: str | None = None,
    allow_session: bool = True,
) -> tuple[bool, interactions.PendingInteraction | None, dict[str, Any] | None]:
    """检查会话级同类放行白名单；未命中时创建并安全双写挂起审批项。"""
    conv_id = str(prepared.conversation_id or "")
    ws_id = str(prepared.workspace_id or "")
    approvals = get_session_approvals()
    if allow_session and conv_id and approvals.is_allowed_in_session(conv_id, tool_name, arguments):
        return True, None, None

    risk_level = _resolve_approval_risk_level(tool_name, arguments)
    can_allow_session = bool(
        allow_session and conv_id and approvals.can_allow_session(tool_name, arguments)
    )
    payload: dict[str, Any] = {
        "tool": tool_name,
        "args": display_args,
        "can_allow_session": can_allow_session,
        "risk_level": risk_level,
    }
    if server:
        payload["server"] = server

    item = interactions.create(
        "approval",
        dict(payload),
        conversation_id=conv_id,
        workspace_id=ws_id,
    )
    await interactions.persist_approval_request_safely(
        item.id,
        conversation_id=conv_id,
        workspace_id=ws_id,
        tool_name=tool_name,
        arguments=arguments,
        risk_level=risk_level,
    )
    return False, item, {"id": item.id, **payload}


async def _await_approval_decision(
    *,
    item: interactions.PendingInteraction,
    tool_name: str,
    arguments: str,
    prepared: PreparedChat,
    allow_session: bool = True,
    reject_prefix: str = "user rejected the tool call",
) -> tuple[bool, dict[str, Any] | None]:
    """等待人工审批结果，安全双写决定并在 scope=='session' 时登记会话白名单。"""
    decision = await interactions.wait(item)
    approved = bool(decision and decision.get("approved"))
    reason = str(decision.get("answer") or "").strip() if decision else ""
    scope_raw = decision.get("scope") if isinstance(decision, dict) else None
    scope = str(scope_raw) if scope_raw in {"once", "session"} else "once"

    await interactions.persist_approval_decision_safely(
        item.id,
        approved=approved,
        reason=reason,
        scope=scope,
    )

    if approved:
        conv_id = str(prepared.conversation_id or "")
        if allow_session and scope == "session" and conv_id:
            get_session_approvals().allow_for_session(conv_id, tool_name, arguments)
        return True, None

    err_msg = f"{reject_prefix}: {reason}" if reason else reject_prefix
    return False, {"ok": False, "error": err_msg}


def _extract_command_arg(arguments: str) -> tuple[str | list[str] | None, bool]:
    """从工具参数 JSON 中提取 ``command`` 字段，同时标记参数是否畸形。"""
    if not arguments or not arguments.strip():
        return None, False
    try:
        raw = json.loads(arguments)
    except (ValueError, TypeError):
        return None, True
    if not isinstance(raw, dict):
        return None, True
    cmd = raw.get("command")
    if cmd is None:
        return None, False
    if isinstance(cmd, list):
        return [str(item) for item in cmd], False
    if isinstance(cmd, str):
        return cmd, False
    return str(cmd), False


def _builtin_approval_required(name: str, arguments: str, mode: str) -> bool:
    """内置工具是否需要人工批准。

    结合 ``classify_command`` 三级风险分级与会话权限模式：
    - 写工具（_WRITE_TOOLS）：``ask`` 询问，``auto``/``full`` 免批；
    - 执行工具（_EXEC_TOOLS）：
      - ``full``：一律免批；
      - ``READ_ONLY``（只读探测命令）：``ask`` / ``auto`` / ``full`` 下均免批；
      - ``DANGEROUS``（破坏性/链式命令）：``ask`` / ``auto`` 下均强制审批；
      - ``STANDARD``（含命令为空）：``ask`` 询问，``auto`` / ``full`` 免批。
    """
    if name not in _WRITE_TOOLS and name not in _EXEC_TOOLS:
        return False
    if mode == "full":
        return False
    if name in _WRITE_TOOLS:
        return mode == "ask"

    cmd, malformed = _extract_command_arg(arguments)
    if malformed:
        # auto 模式下畸形 JSON 不崩溃且沿用既有免拦截容错，执行期会按参数非法拒绝。
        return mode == "ask"

    if (
        cmd is None
        or (isinstance(cmd, str) and not cmd.strip())
        or (isinstance(cmd, list) and not cmd)
    ):
        risk = CommandRiskLevel.STANDARD
    else:
        risk = classify_command(cmd)

    if risk == CommandRiskLevel.READ_ONLY:
        return False
    if risk == CommandRiskLevel.DANGEROUS:
        return True
    return mode == "ask"


def _approval_required(name: str, mapping: dict[str, Any], mode: str = "ask") -> bool:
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
