"""聊天 SSE 适配器与新内核执行桥接。

把核心运行时事件（``AgentEvent``）翻译为前端侧栏兼容的 SSE 事件格式
（``meta / part / step / delta / approval / question / compaction / retry /
auto_retry_start / auto_retry_end / persisted / done / error``），
并在结束或取消时安全落库到现有 Postgres ``Message`` / ``Conversation`` 表。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.services.chat.types import PreparedChat

from app.agent.compaction.text_utils import sanitize_model_text
from app.core import metrics
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.security import redact_secrets
from app.ai.stream import HttpModelProvider, ModelProvider
from app.ai.types import AgentMessage, TextDelta, ThinkingDelta
from app.agent.agent import AgentRuntime
from app.agent.events import (
    AutoRetryEndEvent,
    AutoRetryStartEvent,
    CompactionEvent,
    ErrorEvent,
    MessageEndEvent,
    MessageUpdateEvent,
    RetryEvent,
    ToolExecutionEndEvent,
    ToolExecutionStartEvent,
)
from app.agent.extensions.api import Extension
from app.agent.extensions.builtin import create_default_extensions
from app.agent.extensions.builtin.mcp_skills_ext import load_mcp_tools_into_registry
from app.agent.extensions.ui_bridge import PendingRequest, UIBridge, get_ui_bridge
from app.agent.session.store import JsonlSessionStore, default_session_file
from app.agent.tools.base import ToolRegistry
from app.agent.tools.core_tools import register_core_tools
from app.kb.citations import normalize_citations, verify_references
from app.kb.hot_graph import get_index_scheduler
from app.services import git_service

logger = logging.getLogger(__name__)


async def _save_assistant_db(*args: Any, **kwargs: Any) -> Any:
    from app.services.chat.persist import _save_assistant

    return await _save_assistant(*args, **kwargs)


def _fallback_hits_answer(hits: list[Any]) -> str:
    from app.services.chat.prepare import _fallback_answer

    return _fallback_answer(hits)


def _merge_chat_citations(base: list[Any], extra: list[dict[str, Any]]) -> list[Any]:
    from app.services.chat.prepare import _merge_citations

    return _merge_citations(base, extra)


def _split_prepared_messages(
    raw_messages: list[dict[str, Any]],
) -> tuple[str, list[AgentMessage]]:
    """把 ``PreparedChat.messages`` 拆分为顶层 ``system_prompt`` 与内部 ``AgentMessage`` 列表。"""
    system_parts: list[str] = []
    conv_messages: list[AgentMessage] = []
    for item in raw_messages:
        role = str(item.get("role") or "user")
        content = str(item.get("content") or "")
        if role == "system":
            if content.strip():
                system_parts.append(content.strip())
            continue
        if role == "assistant":
            conv_messages.append(AgentMessage.assistant(text=content))
        else:
            conv_messages.append(AgentMessage.user(content))
    return "\n\n".join(system_parts), conv_messages


def _summarize_tool_args(args: dict[str, Any]) -> str:
    if not args:
        return ""
    parts: list[str] = []
    for key in ("path", "command", "query", "shell", "url"):
        if args.get(key):
            parts.append(f"{key}={str(args[key])[:80]}")
    if parts:
        return ", ".join(parts)[:180]
    raw = json.dumps(args, ensure_ascii=False)
    return raw[:180]


def _extract_tool_output_preview(content: str) -> str:
    """从工具输出提取紧凑的可读预览，供前端单步展开查看详情。"""
    raw = str(content or "").strip()
    if not raw:
        return ""
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        return redact_secrets(raw)[:1200]
    if not isinstance(obj, dict):
        return redact_secrets(raw)[:1200]
    for key in ("output", "stdout", "stderr", "error", "blocked_reason", "content", "summary"):
        val = obj.get(key)
        if isinstance(val, str) and val.strip():
            return redact_secrets(val.strip())[:1200]
    return redact_secrets(json.dumps(obj, ensure_ascii=False, indent=2))[:1200]


def _summarize_tool_result(content: str, is_error: bool) -> str:
    try:
        obj = json.loads(content)
    except json.JSONDecodeError:
        return (content or ("error" if is_error else "done"))[:160]
    if not isinstance(obj, dict):
        return str(obj)[:160]
    if obj.get("error"):
        return str(obj["error"])[:160]
    if obj.get("blocked_reason"):
        return str(obj["blocked_reason"])[:160]
    if obj.get("path"):
        return f"{obj['path']}"[:160]
    if "returncode" in obj:
        return f"exit={obj['returncode']}"
    return ("error" if is_error else "ok")[:160]


def build_chat_runtime(
    prepared: PreparedChat,
    *,
    provider: ModelProvider | None = None,
    ui_bridge: UIBridge | None = None,
    extensions: Sequence[Extension] | None = None,
) -> AgentRuntime:
    """基于 ``PreparedChat`` 构造隔离的 ``AgentRuntime`` 实例（默认挂载 M2 工程保障扩展）。"""
    root = Path(prepared.root or ".").resolve()
    conv_id = str(prepared.conversation_id)
    session_path = default_session_file(conv_id, workspace_root=root)
    session_store = JsonlSessionStore(session_path, session_id=conv_id)
    registry = register_core_tools(ToolRegistry())
    system_prompt, _ = _split_prepared_messages(prepared.messages)
    active_extensions = (
        list(extensions) if extensions is not None else create_default_extensions()
    )

    return AgentRuntime(
        workspace_root=root,
        provider=provider or HttpModelProvider(),
        session_store=session_store,
        registry=registry,
        extensions=active_extensions,
        system_prompt=system_prompt,
        conversation_id=conv_id,
        workspace_id=str(prepared.workspace_id or ""),
        ui_bridge=ui_bridge or get_ui_bridge(),
        max_rounds=max(1, int(settings.agent_max_tool_rounds)),
    )


async def _collect_changed_files_safe(prepared: PreparedChat) -> list[dict[str, str]]:
    if not prepared.root or prepared.changes_before is None:
        return []
    try:
        return await git_service.changes_since(Path(prepared.root), prepared.changes_before)
    except Exception:
        logger.debug("collect changed files failed", exc_info=True)
        return []


async def _persist_partial_answer(
    prepared: PreparedChat,
    content: str,
    steps: list[dict[str, Any]],
    already_persisted: bool,
) -> None:
    if already_persisted or not prepared.conversation_id:
        return
    clean = sanitize_model_text(content)
    if not clean.strip() and not steps:
        return
    clean = f"{clean}\n\n_(连接中断，回答可能不完整)_"
    normalized_steps = [
        {**s, "status": "error" if s.get("status") == "running" else s.get("status")}
        for s in steps
    ]
    try:
        async with SessionLocal() as session:
            await _save_assistant_db(
                session,
                prepared.conversation_id,
                clean,
                prepared.citations,
                prepared.context_stats,
                steps=normalized_steps,
                todos=[],
                changed_files=[],
            )
    except Exception:
        logger.warning("persist partial answer failed", exc_info=True)


async def stream_chat_events(
    prepared: PreparedChat,
    *,
    runtime: AgentRuntime | None = None,
    provider: ModelProvider | None = None,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """执行聊天问答并逐条产出兼容前端的 ``(event, payload)`` 流。"""
    active_provider = provider or HttpModelProvider()
    active_runtime = runtime or build_chat_runtime(prepared, provider=active_provider)

    yield (
        "meta",
        {
            "conversation_id": str(prepared.conversation_id),
            "citations": [c.model_dump() for c in prepared.citations],
            "injection_warnings": prepared.injection_warnings,
            "skill": prepared.skill,
            "compacted": prepared.compacted,
        },
    )

    content = prepared.direct_answer or ""
    steps: list[dict[str, Any]] = []
    tool_citations: list[dict[str, Any]] = []
    todos: list[dict[str, Any]] = [dict(t) for t in (prepared.initial_todos or [])]
    turn_checkpoint_id = ""
    persisted = False

    if todos:
        yield "todo", {"items": list(todos)}

    # 如果已有直接答复（例如 /memory 等快捷指令）或网关未配置，直接产出回答。
    if content:
        yield "delta", {"text": content}
    elif not active_provider.configured:
        content = _fallback_hits_answer(prepared.hits)
        yield "delta", {"text": content}
    else:
        _, initial_msgs = _split_prepared_messages(prepared.messages)
        merged_queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

        async def _emit_ui(req: PendingRequest) -> None:
            merged_queue.put_nowait(("ui", req))

        def _emit_custom(ev_name: str, ev_payload: dict[str, Any]) -> None:
            merged_queue.put_nowait(("custom", (ev_name, ev_payload)))

        active_runtime.ui.set_emitter(_emit_ui)
        last_assistant_text = ""

        async def _producer() -> None:
            try:
                mcp_mapping = await load_mcp_tools_into_registry(
                    active_runtime.workspace_root, active_runtime.registry
                )
                async for ev in active_runtime.prompt(
                    initial_messages=initial_msgs,
                    approval_mode=prepared.approval_mode,
                    plan_mode=prepared.plan_mode,
                    require_isolation=prepared.require_isolation,
                    allow_dangerous_commands=(prepared.approval_mode == "full"),
                    workspace_root_origin=Path(prepared.workspace_root or prepared.root or "."),
                    allowed_tools=prepared.allowed_tools or None,
                    persist_user_to_session=False,
                    index_job_id=prepared.index_job_id,
                    mcp_tools=mcp_mapping,
                    emit_event=_emit_custom,
                    thinking_level=prepared.thinking_level,
                ):
                    merged_queue.put_nowait(("agent", ev))
                merged_queue.put_nowait(("done", None))
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                merged_queue.put_nowait(("done", exc))

        producer_task = asyncio.create_task(_producer())
        round_seq = 0
        round_thinking_chunks: list[str] = []
        round_thinking_start: float | None = None
        round_text_chunks: list[str] = []
        last_tool_round_text = ""

        try:
            while True:
                kind, payload_obj = await merged_queue.get()
                if kind == "ui":
                    req: PendingRequest = payload_obj
                    ev_name = "question" if req.kind == "question" else "approval"
                    yield ev_name, {"id": req.id, **req.payload}
                    continue
                if kind == "custom":
                    custom_name, custom_payload = payload_obj
                    if custom_name == "todo" and isinstance(custom_payload.get("items"), list):
                        todos = list(custom_payload["items"])
                    yield custom_name, custom_payload
                    continue

                if kind == "done":
                    if payload_obj is not None:
                        raise payload_obj
                    break

                ev = payload_obj
                if isinstance(ev, MessageUpdateEvent):
                    se = ev.stream_event
                    if isinstance(se, ThinkingDelta) and se.delta:
                        if round_thinking_start is None:
                            round_thinking_start = time.perf_counter()
                        round_thinking_chunks.append(se.delta)
                        yield "part", {"kind": "reasoning", "text": se.delta}
                    elif isinstance(se, TextDelta) and se.delta:
                        round_text_chunks.append(se.delta)
                        content += se.delta
                        yield "delta", {"text": se.delta}
                elif isinstance(ev, MessageEndEvent):
                    if round_thinking_chunks:
                        think_dur = round(
                            max(0.01, time.perf_counter() - (round_thinking_start or time.perf_counter())),
                            2,
                        )
                        think_text = "".join(round_thinking_chunks)
                        think_step = {
                            "id": f"think-{round_seq}",
                            "tool": "thinking",
                            "kind": "reasoning",
                            "text": think_text,
                            "status": "done",
                            "duration_s": think_dur,
                        }
                        steps.append(think_step)
                        yield "step", dict(think_step)

                    txt = sanitize_model_text(ev.message.text_content())
                    if txt:
                        last_assistant_text = txt

                    if ev.message.tool_calls():
                        round_text = sanitize_model_text("".join(round_text_chunks) or txt).strip()
                        if round_text:
                            note_step = {
                                "id": f"note-{round_seq}",
                                "tool": "text",
                                "kind": "text",
                                "text": round_text,
                                "status": "done",
                            }
                            steps.append(note_step)
                            yield "part", {
                                "kind": "promote_text",
                                "id": note_step["id"],
                                "text": round_text,
                            }
                            last_tool_round_text = round_text
                        # 工具轮前的过渡性叙述已收编入交错工作流，不作为最终回答正文累计
                        content = ""
                    else:
                        if txt and not round_text_chunks:
                            content += txt
                            yield "delta", {"text": txt}
                        elif not content and txt:
                            content = txt

                    round_seq += 1
                    round_thinking_chunks.clear()
                    round_thinking_start = None
                    round_text_chunks.clear()

                    stats = prepared.context_stats
                    stats["tokens_in"] = stats.get("tokens_in", 0) + ev.usage.input_tokens
                    stats["tokens_out"] = stats.get("tokens_out", 0) + ev.usage.output_tokens
                    stats["cache_read_tokens"] = (
                        stats.get("cache_read_tokens", 0) + ev.usage.cache_read_tokens
                    )
                elif isinstance(ev, ToolExecutionStartEvent):
                    step_item = {
                        "id": ev.tool_call.id,
                        "tool": ev.tool_call.name,
                        "status": "running",
                        "args": _summarize_tool_args(ev.tool_call.arguments),
                    }
                    steps.append(step_item)
                    yield "step", dict(step_item)
                elif isinstance(ev, ToolExecutionEndEvent):
                    status = "error" if ev.result.is_error else "done"
                    summary = _summarize_tool_result(ev.result.content, ev.result.is_error)
                    output_preview = _extract_tool_output_preview(ev.result.content)
                    duration_s = round(ev.duration_s, 3)
                    step_payload: dict[str, Any] = {
                        "id": ev.tool_call.id,
                        "tool": ev.tool_call.name,
                        "status": status,
                        "summary": summary,
                        "duration_s": duration_s,
                    }
                    if output_preview:
                        step_payload["output"] = output_preview
                    for key in (
                        "diff",
                        "returncode",
                        "enforcement",
                        "diagnostics",
                        "checkpoint_id",
                    ):
                        if key in ev.result.details:
                            step_payload[key] = ev.result.details[key]
                    if ev.result.details.get("checkpoint_id"):
                        turn_checkpoint_id = str(ev.result.details["checkpoint_id"])
                    if isinstance(ev.result.details.get("citations"), list):
                        for cit in ev.result.details["citations"]:
                            if isinstance(cit, dict) and cit.get("path"):
                                tool_citations.append(cit)
                    for existing in reversed(steps):
                        if existing.get("id") == ev.tool_call.id:
                            existing["status"] = status
                            existing["summary"] = summary
                            existing["duration_s"] = duration_s
                            if output_preview:
                                existing["output"] = output_preview
                            for key in (
                                "diagnostics",
                                "checkpoint_id",
                                "diff",
                                "returncode",
                                "enforcement",
                            ):
                                if key in ev.result.details:
                                    existing[key] = ev.result.details[key]
                            break
                    yield "step", step_payload
                elif isinstance(ev, CompactionEvent):
                    yield "compaction", {
                        "status": ev.status,
                        "reason": ev.reason,
                        "applied": ev.applied,
                        "tokens_before": ev.tokens_before,
                        "tokens_after": ev.tokens_after,
                        "detail": ev.detail,
                    }
                elif isinstance(ev, RetryEvent):
                    # 失败尝试的流式正文已通过 delta 发出，重试前清空累计，
                    # 避免与恢复后的完整回答拼接；工具轮过渡文本也可能被
                    # done.content 的兜底回填，必须一并清理。
                    content = ""
                    last_assistant_text = ""
                    last_tool_round_text = ""
                    round_text_chunks.clear()
                    round_thinking_chunks.clear()
                    yield "retry", {"reason": ev.reason, "attempt": ev.attempt}
                elif isinstance(ev, AutoRetryStartEvent):
                    # mid-stream 断流同样可能已发出部分正文，重试前清空累计。
                    content = ""
                    last_assistant_text = ""
                    last_tool_round_text = ""
                    round_text_chunks.clear()
                    round_thinking_chunks.clear()
                    yield "auto_retry_start", {
                        "attempt": ev.attempt,
                        "max_attempts": ev.max_attempts,
                        "delay_s": ev.delay_s,
                        "reason": ev.reason,
                    }
                elif isinstance(ev, AutoRetryEndEvent):
                    yield "auto_retry_end", {
                        "attempt": ev.attempt,
                        "status": ev.status,
                        "error": ev.error,
                    }
                elif isinstance(ev, ErrorEvent):
                    yield "error", {"message": ev.error}
                    if not content:
                        content = f"模型请求失败：{ev.error}"

            if not content:
                content = last_assistant_text or last_tool_round_text
        except asyncio.CancelledError:
            producer_task.cancel()
            await asyncio.shield(_persist_partial_answer(prepared, content, steps, persisted))
            raise
        finally:
            if not producer_task.done():
                producer_task.cancel()
                try:
                    await producer_task
                except BaseException:
                    pass
            active_runtime.ui.set_emitter(None)

    if prepared.workspace_id is not None:
        try:
            await get_index_scheduler().flush_now(prepared.workspace_id)
        except Exception:
            logger.debug("flush index scheduler failed", exc_info=True)

    if not content:
        content = _fallback_hits_answer(prepared.hits)
        yield "delta", {"text": content}

    content = sanitize_model_text(content)
    citations = _merge_chat_citations(prepared.citations, tool_citations)
    changed_files: list[dict[str, str]] = []
    rewritten: list[Any] = []
    unverified_refs: list[str] = []

    try:
        async with SessionLocal() as session:
            if prepared.index_job_id and prepared.root:
                content, rewritten = await normalize_citations(
                    session, prepared.index_job_id, content, Path(prepared.root)
                )
                check = await verify_references(
                    session, prepared.index_job_id, content, Path(prepared.root)
                )
                unverified_refs = list(check.unverified)
            changed_files = await _collect_changed_files_safe(prepared)
            message = await _save_assistant_db(
                session,
                prepared.conversation_id,
                content,
                citations,
                prepared.context_stats,
                steps=steps,
                todos=todos,
                changed_files=changed_files,
            )
            persisted = True
    except Exception:
        metrics.record("chat.persist_failed")
        logger.exception("could not persist assistant message")
        yield "error", {"message": "回答已生成，但保存失败。"}
        return

    yield "persisted", {"message_id": str(message.id)}
    done_payload: dict[str, Any] = {
        "conversation_id": str(prepared.conversation_id),
        "message_id": str(message.id),
        "citations": [c.model_dump() for c in citations],
        "unverified_refs": unverified_refs,
        "content": content,
        "rewritten_refs": len(rewritten),
        "changed_files": changed_files,
    }
    if turn_checkpoint_id:
        done_payload["turn_checkpoint_id"] = turn_checkpoint_id
    yield ("done", done_payload)


async def run_chat_once(
    prepared: PreparedChat,
    *,
    provider: ModelProvider | None = None,
) -> dict[str, Any]:
    """非流式单次问答执行器，收集 ``stream_chat_events`` 结果并汇总返回。"""
    final_done: dict[str, Any] = {}
    steps: list[dict[str, Any]] = []
    collected_content = ""
    async for event, payload in stream_chat_events(prepared, provider=provider):
        if event == "delta":
            collected_content += str(payload.get("text") or "")
        elif event == "step":
            steps.append(payload)
        elif event == "done":
            final_done = payload
    if not final_done:
        final_done = {
            "conversation_id": str(prepared.conversation_id),
            "message_id": "",
            "citations": [c.model_dump() for c in prepared.citations],
            "unverified_refs": [],
            "content": collected_content,
            "rewritten_refs": 0,
            "changed_files": [],
        }
    final_done["steps"] = steps
    return final_done
