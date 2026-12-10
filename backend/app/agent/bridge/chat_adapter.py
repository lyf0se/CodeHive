"""聊天 SSE 适配器与新内核执行桥接。

把核心运行时事件（``AgentEvent``）翻译为前端侧栏兼容的 SSE 事件格式
（``meta / part / step / tool_update / delta / approval / question / compaction /
retry / auto_retry_start / auto_retry_end / persisted / done / error``）；
其中 ``tool_update`` 携带工具执行期的实时增量输出，字段为
``tool_call_id / tool_name / partial_output / sequence / stream``。
并在结束或取消时安全落库到现有 Postgres ``Message`` / ``Conversation`` 表。
"""

from __future__ import annotations

import asyncio
import inspect
import json
import logging
import re
import time
import uuid
from collections.abc import AsyncIterator, Sequence
from datetime import timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from app.services.chat.types import PreparedChat

from app.agent.compaction.text_utils import sanitize_model_text
from app.core import metrics
from app.core.config import settings
from app.core.db import SessionLocal
from app.core.security import redact_secrets
from app.ai.capabilities import calculate_usage_cost
from app.ai.runtime import current as current_ai_config
from app.ai.stream import HttpModelProvider, ModelProvider
from app.services.ai_settings_service import resolve_config_for_session
from app.ai.types import AgentMessage, LLMMessage, TextDelta, ThinkingDelta
from app.agent.agent import AgentRuntime
from app.agent.cache import CacheWarmingProvider, cache_stats_for, get_cache_manager
from app.agent.extensions.instructions import apply_system_prompt_layers
from app.agent.events import (
    AutoRetryEndEvent,
    AutoRetryStartEvent,
    CompactionEvent,
    ErrorEvent,
    MessageEndEvent,
    MessageUpdateEvent,
    RetryEvent,
    SteerAppliedEvent,
    ToolExecutionEndEvent,
    ToolExecutionStartEvent,
    ToolExecutionUpdateEvent,
    ToolsAddedEvent,
    ToolsRemovedEvent,
    TurnStartEvent,
)
from app.agent.pipeline import (
    ToolDeclaration,
    ToolDeclarationDelta,
    ToolDeclarationTracker,
    collect_tool_declarations,
    resolve_provider_capabilities,
)
from app.skills.prompts import compose_system_prompt, strip_tool_prompt_section
from app.agent.extensions.api import Extension
from app.agent.extensions.builtin import create_default_extensions
from app.agent.extensions.builtin.mcp_skills_ext import load_mcp_tools_into_registry
from app.agent.extensions.loader import mount_dynamic_extensions
from app.agent.extensions.ui_bridge import PendingRequest, UIBridge, get_ui_bridge
from app.agent.session.store import JsonlSessionStore, default_session_file
from app.agent.tools.base import (
    MAX_PROMPT_SNIPPET_CHARS,
    ToolRegistry,
    sanitize_tool_prompt_text,
)
from app.agent.tools.core_tools import register_core_tools
from app.agent.tools.deferred import create_tool_search_tool
from app.kb.citations import normalize_citations, verify_references
from app.kb.hot_graph import get_index_scheduler
from app.services import git_service

logger = logging.getLogger(__name__)

# 单条 tool_update SSE 载荷上限：上游沙箱发射器已按字节限流，这里再做一层
# 防御性截断与脱敏，保证任何来源的增量都不会以明文/超大块进入 SSE。
TOOL_UPDATE_PARTIAL_MAX_CHARS = 8 * 1024
TOOL_UPDATE_PARTIAL_OMITTED_MARKER = "... [实时输出已截断，仅显示最新片段] ...\n"


def _bounded_tool_update_text(text: str) -> str:
    redacted = redact_secrets(str(text or ""))
    if len(redacted) <= TOOL_UPDATE_PARTIAL_MAX_CHARS:
        return redacted
    budget = max(0, TOOL_UPDATE_PARTIAL_MAX_CHARS - len(TOOL_UPDATE_PARTIAL_OMITTED_MARKER))
    return TOOL_UPDATE_PARTIAL_OMITTED_MARKER + redacted[-budget:] if budget else ""


def _tool_declaration_meta(tracker: ToolDeclarationTracker) -> dict[str, Any]:
    """会话元数据：本轮工具声明版本与工具名集合，供重连后对齐。"""
    return {
        "version": tracker.version,
        "tools": [item.name for item in tracker.snapshot()],
    }


def _tool_event_payload(event: ToolsAddedEvent | ToolsRemovedEvent) -> dict[str, Any]:
    """工具声明事件的 SSE 载荷：只含 name/snippet，不重复完整工具 Schema。"""
    return {
        "tools": [dict(item) for item in event.tools],
        "reason": event.reason,
        "version": event.version,
    }


def _tool_declaration_sse(
    delta: ToolDeclarationDelta,
    version: int,
) -> list[tuple[str, dict[str, Any]]]:
    """把工具声明增量转成既有 SSE 事件通道；无变化时返回空列表。"""
    output: list[tuple[str, dict[str, Any]]] = []
    if delta.added:
        added_event = ToolsAddedEvent(
            tools=tuple(item.event_payload() for item in delta.added),
            reason=delta.reason,
            version=version,
        )
        output.append((added_event.kind, _tool_event_payload(added_event)))
    if delta.removed:
        removed_event = ToolsRemovedEvent(
            tools=tuple(item.event_payload() for item in delta.removed),
            reason=delta.reason,
            version=version,
        )
        output.append((removed_event.kind, _tool_event_payload(removed_event)))
    return output


async def _save_assistant_db(*args: Any, **kwargs: Any) -> Any:
    from app.services.chat.persist import _save_assistant

    return await _save_assistant(*args, **kwargs)


def _fallback_hits_answer(hits: list[Any]) -> str:
    from app.services.chat.prepare import _fallback_answer

    return _fallback_answer(hits)


def _merge_chat_citations(base: list[Any], extra: list[dict[str, Any]]) -> list[Any]:
    from app.services.chat.prepare import _merge_citations

    return _merge_citations(base, extra)


def _hydrate_session_images(
    messages: Sequence[AgentMessage],
    *,
    workspace_id: Any = None,
) -> list[AgentMessage]:
    """为从 JSONL 会话树恢复的消息回填仅存引用的图片附件 Base64 数据。"""
    if workspace_id is None:
        return list(messages)
    from app.ai.types import ImageBlock
    from app.services.chat.attachments import load_image_block

    hydrated: list[AgentMessage] = []
    for msg in messages:
        has_unloaded_img = msg.role == "user" and any(
            isinstance(b, ImageBlock) and not b.data and b.attachment_id for b in msg.blocks
        )
        if not has_unloaded_img:
            hydrated.append(msg)
            continue
        new_blocks = []
        changed = False
        for blk in msg.blocks:
            if isinstance(blk, ImageBlock) and not blk.data and blk.attachment_id:
                loaded = load_image_block(workspace_id, {"id": blk.attachment_id, "name": blk.name})
                if loaded is not None:
                    new_blocks.append(loaded)
                    changed = True
                    continue
            new_blocks.append(blk)
        if not changed:
            hydrated.append(msg)
        else:
            hydrated.append(
                AgentMessage(
                    id=msg.id,
                    role=msg.role,
                    blocks=new_blocks,
                    timestamp=msg.timestamp,
                    custom_type=msg.custom_type,
                    metadata=dict(msg.metadata),
                    model_visible=msg.model_visible,
                )
            )
    return hydrated


def _resolve_initial_session_messages(
    prepared: PreparedChat,
    runtime: AgentRuntime,
    db_conv_msgs: list[AgentMessage],
) -> list[AgentMessage]:
    """统一以 JSONL SessionTree 作为模型上下文真相，并确保 user 消息与无损分支同步落盘。"""
    if not db_conv_msgs:
        return []
    user_msg_id = str(getattr(prepared, "user_message_id", "") or "").strip()
    has_current_user = db_conv_msgs[-1].role == "user"
    db_history = db_conv_msgs[:-1] if has_current_user else list(db_conv_msgs)
    current_user = db_conv_msgs[-1] if has_current_user else None
    if current_user is not None and user_msg_id and not current_user.metadata.get("message_id"):
        current_user.metadata["message_id"] = user_msg_id

    store = getattr(runtime, "session_store", None)
    if store is None:
        return db_conv_msgs

    branched_to_target = False
    if getattr(prepared, "is_edit_or_regenerate", False) and user_msg_id:
        target_entry = runtime.session.find_entry_for_db_message(user_msg_id)
        if target_entry is not None:
            store.branch(target_entry.parent_id)
            branched_to_target = True
    elif user_msg_id:
        # 若上次运行中途报错或取消导致尾部残留同 ID 的孤立 user 节点，先回退再追加以避免重复。
        last_msg = runtime.session.last_message_entry()
        if last_msg is not None:
            raw_msg = last_msg.payload.get("message") or {}
            meta = raw_msg.get("metadata") if isinstance(raw_msg, dict) else {}
            if (
                isinstance(raw_msg, dict)
                and raw_msg.get("role") == "user"
                and isinstance(meta, dict)
                and str(meta.get("message_id") or "") == user_msg_id
            ):
                store.branch(last_msg.parent_id)
                branched_to_target = True

    session_history = _hydrate_session_images(
        runtime.session.build_messages(), workspace_id=prepared.workspace_id
    )
    if session_history or branched_to_target:
        resolved_history = session_history
    else:
        for hist_msg in db_history:
            runtime._append_to_session(hist_msg)
        resolved_history = db_history

    if current_user is not None:
        runtime._append_to_session(current_user)
        return [*resolved_history, current_user]
    return resolved_history


def _split_prepared_messages(
    raw_messages: list[dict[str, Any]],
    *,
    workspace_id: Any = None,
) -> tuple[str, list[AgentMessage]]:
    """把 ``PreparedChat.messages`` 拆分为顶层 ``system_prompt`` 与内部 ``AgentMessage`` 列表。"""
    from app.services.chat.attachments import load_image_block

    system_parts: list[str] = []
    conv_messages: list[AgentMessage] = []
    for item in raw_messages:
        role = str(item.get("role") or "user")
        content = str(item.get("content") or "")
        if role == "system":
            if content.strip():
                system_parts.append(content.strip())
            continue
        msg_id = str(item.get("message_id") or "").strip()
        meta = {"message_id": msg_id} if msg_id else {}
        if role == "assistant":
            conv_messages.append(AgentMessage.assistant(text=content, metadata=meta))
        else:
            raw_atts = item.get("attachments")
            img_blocks = []
            if workspace_id is not None and isinstance(raw_atts, list):
                for att in raw_atts:
                    if isinstance(att, dict):
                        blk = load_image_block(workspace_id, att)
                        if blk is not None:
                            img_blocks.append(blk)
            conv_messages.append(
                AgentMessage.user(content, images=img_blocks or None, metadata=meta)
            )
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


def _effective_allowed_tools(
    registry: ToolRegistry,
    allowed_tools: Sequence[str] | None,
) -> list[str]:
    """当技能白名单包含未激活延迟工具时，自动纳入 ``tool_search`` 防死锁。"""
    base = [str(item).strip() for item in (allowed_tools or []) if str(item).strip()]
    if not base:
        return []
    if (
        registry.deferred_names(base)
        and registry.get("tool_search") is not None
        and "tool_search" not in base
    ):
        base.append("tool_search")
    return base


def _resolve_session_provider(
    prepared: PreparedChat,
    provider: ModelProvider | None = None,
) -> ModelProvider:
    """按会话模型/供应商/思考深度构造统一 Provider，确保运行与计费口径一致。"""
    if provider is not None:
        return provider
    session_cfg = resolve_config_for_session(
        current_ai_config(),
        profile_id=getattr(prepared, "model_profile_id", ""),
        provider=getattr(prepared, "model_provider", ""),
        model=getattr(prepared, "model_id", ""),
        thinking_level=getattr(prepared, "thinking_level", None),
    )
    try:
        return HttpModelProvider(config=session_cfg)
    except TypeError:
        return HttpModelProvider()


def _open_session_store(
    session_path: Path,
    *,
    session_id: str,
    conversation_id: str,
    workspace_id: str,
) -> JsonlSessionStore:
    """构造 JsonlSessionStore，并在其支持时传入 conversation_id 与 workspace_id（S4-P1-9）。"""
    kwargs: dict[str, Any] = {"session_id": session_id}
    try:
        params = inspect.signature(JsonlSessionStore).parameters
        accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    except (TypeError, ValueError):
        params = {}
        accepts_kwargs = False
    if "conversation_id" in params or accepts_kwargs:
        kwargs["conversation_id"] = conversation_id
    if "workspace_id" in params or accepts_kwargs:
        kwargs["workspace_id"] = workspace_id
    return JsonlSessionStore(session_path, **kwargs)


def build_chat_runtime(
    prepared: PreparedChat,
    *,
    provider: ModelProvider | None = None,
    ui_bridge: UIBridge | None = None,
    extensions: Sequence[Extension] | None = None,
) -> AgentRuntime:
    """基于 ``PreparedChat`` 构造隔离的 ``AgentRuntime`` 实例（默认挂载 M2 工程保障扩展）。"""
    root = Path(prepared.root or ".").resolve()
    # Worktree 会话的 JSONL 树统一存储在主工作区目录下，确保历史与恢复视图一致。
    session_root = Path(getattr(prepared, "workspace_root", "") or prepared.root or ".").resolve()
    conv_id = str(prepared.conversation_id)
    ws_id = str(getattr(prepared, "workspace_id", "") or "")
    session_path = default_session_file(conv_id, workspace_root=session_root)
    session_store = _open_session_store(
        session_path,
        session_id=conv_id,
        conversation_id=conv_id,
        workspace_id=ws_id,
    )
    registry = register_core_tools(ToolRegistry())
    system_prompt, _ = _split_prepared_messages(
        prepared.messages, workspace_id=prepared.workspace_id
    )
    # 分层系统提示（审计 #15）：SYSTEM.md 替换基础提示、APPEND_SYSTEM.md 追加；
    # 项目层受信任门约束，未信任时回退全局层。指令文件仍由扩展链在运行期注入。
    # Worktree 会话的信任标记登记在主工作区，必须用 workspace_root_origin 判定。
    trust_root = getattr(prepared, "workspace_root", None) or prepared.root
    base_system_prompt = apply_system_prompt_layers(
        root, system_prompt, trust_root=Path(trust_root or ".").resolve()
    )
    active_extensions = list(extensions) if extensions is not None else create_default_extensions()
    active_provider = _resolve_session_provider(prepared, provider)
    # Prompt Cache 生命周期管理（审计 #26）：包装会话 Provider，记录缓存失配归因
    # 并在 TTL 90% 处安排 maxTokens:1 预热；开关关闭/无 TTL 时包装层自动停用预热。
    cache_provider = (
        active_provider
        if isinstance(active_provider, CacheWarmingProvider)
        else CacheWarmingProvider(active_provider, conversation_id=conv_id)
    )

    runtime = AgentRuntime(
        workspace_root=root,
        provider=cache_provider,
        session_store=session_store,
        registry=registry,
        extensions=active_extensions,
        system_prompt=base_system_prompt,
        conversation_id=conv_id,
        workspace_id=ws_id,
        ui_bridge=ui_bridge or get_ui_bridge(),
        max_rounds=max(1, int(settings.agent_max_tool_rounds)),
    )
    if extensions is None:
        # 挂载用户级 ~/.codehive/extensions 与受信任项目级 .codehive/extensions 动态扩展。
        mount_dynamic_extensions(runtime.extensions, Path(trust_root or ".").resolve())
        if (
            runtime.registry.deferred_names(getattr(prepared, "allowed_tools", None))
            and runtime.registry.get("tool_search") is None
        ):
            runtime.registry.register(
                create_tool_search_tool(
                    runtime.registry,
                    allowed_names=getattr(prepared, "allowed_tools", None) or None,
                )
            )
    # 必须在 AgentRuntime 初始化（ExtensionRunner.setup 注册扩展工具）之后组装工具段落，
    # 否则 remember/search_memory/list_skills 等扩展工具会被遗漏（S4-P1-15）。
    # 记录不含工具段落的基础提示：MCP 工具加载后据此原位重建，避免重复拼接。
    runtime._system_prompt_base = base_system_prompt
    effective_allowed = _effective_allowed_tools(
        runtime.registry, getattr(prepared, "allowed_tools", None)
    )
    runtime.system_prompt = compose_system_prompt(
        base_system_prompt,
        runtime.registry,
        effective_allowed or None,
    )
    return runtime


def _turn_usage_stats(
    *,
    tokens_in: int = 0,
    tokens_out: int = 0,
    cache_read_tokens: int = 0,
    cache_write_tokens: int = 0,
    cost_usd: float = 0.0,
) -> dict[str, Any]:
    """构造单个 Turn 的增量用量统计，供消息级落库使用。

    只包含本轮增量（``turn_*`` 与 ``turn_usage``），不携带会话累计的
    ``tokens_in`` / ``cost_usd`` 等字段；否则 follow_up 或断流部分落库时
    会把前序轮次重复计入单条消息（P1-10）。
    """
    has_usage = bool(tokens_in or tokens_out or cache_read_tokens or cache_write_tokens or cost_usd)
    stats: dict[str, Any] = {
        "turn_tokens_in": max(0, int(tokens_in)),
        "turn_tokens_out": max(0, int(tokens_out)),
        "turn_usage": has_usage,
    }
    if has_usage:
        stats["turn_cache_read_tokens"] = max(0, int(cache_read_tokens))
        stats["turn_cache_write_tokens"] = max(0, int(cache_write_tokens))
        stats["turn_cost_usd"] = round(max(0.0, float(cost_usd)), 6)
    return stats


def _session_has_db_message(store: JsonlSessionStore, message_id: str) -> bool:
    """整棵会话树（含其他分支）是否已关联指定 DB 消息。"""
    from app.services.chat.persist import _entry_db_message_id

    try:
        target = uuid.UUID(str(message_id))
    except (TypeError, ValueError):
        return False
    return any(_entry_db_message_id(entry) == target for entry in store.tree.entries)


def _append_turn_messages_to_session(
    prepared: PreparedChat,
    store: JsonlSessionStore | None,
    append_message: Any,
    *,
    message_id: str,
    content: str,
) -> None:
    """在已有会话树上补写本轮 user/assistant 消息节点。

    直接答复（/memory）、未配置 LLM 的兜底回答与中断的部分答案都不经过
    Agent 运行时的消息入树链路；补节点后 ``list_messages`` 的分支投影才能
    看到它们（R4-P1-5）。
    """
    if store is None or _session_has_db_message(store, message_id):
        return
    user_id = str(getattr(prepared, "user_message_id", "") or "")
    if user_id and not _session_has_db_message(store, user_id):
        _, conv_msgs = _split_prepared_messages(
            prepared.messages, workspace_id=prepared.workspace_id
        )
        current_user = conv_msgs[-1] if conv_msgs and conv_msgs[-1].role == "user" else None
        if current_user is not None:
            current_user.metadata["message_id"] = user_id
            append_message(current_user)
    append_message(
        AgentMessage.assistant(text=str(content or ""), metadata={"message_id": message_id})
    )


def _attach_persisted_answer(
    prepared: PreparedChat,
    runtime: AgentRuntime | None,
    *,
    message_id: str,
    content: str,
    target_entry_id: str = "",
    last_assistant_fallback: bool = True,
) -> None:
    """把已落库的回答挂回 JSONL 会话树，保证分支消息视图可见（R4-P1-5）。"""
    conv_id = str(getattr(prepared, "conversation_id", "") or "")
    msg_id = str(message_id or "")
    if not conv_id or not msg_id:
        return
    if runtime is not None:
        store = getattr(runtime, "session_store", None)
        entry_id = target_entry_id
        if not entry_id and last_assistant_fallback:
            last_asst = runtime.session.last_message_entry(role="assistant")
            entry_id = last_asst.id if last_asst is not None else ""
        if entry_id:
            # 真实助手节点已存在：只补 db_message_link，不重复写正文。
            if runtime.session.find_entry_for_db_message(msg_id) is None:
                runtime._append_entry(
                    "custom",
                    {"type": "db_message_link", "entry_id": entry_id, "message_id": msg_id},
                )
            return
        append_message = getattr(runtime, "_append_to_session", None)
        if store is not None and callable(append_message):
            _append_turn_messages_to_session(
                prepared,
                store,
                append_message,
                message_id=msg_id,
                content=content,
            )
        return
    # 无运行时（直接答复/无 LLM 兜底）：仅在会话已建树时补节点；否则
    # list_messages 会走 DB 全量回退，自然可见。
    try:
        root = Path(getattr(prepared, "workspace_root", "") or prepared.root or ".").resolve()
        path = default_session_file(conv_id, workspace_root=root)
        if not path.is_file() or path.stat().st_size <= 0:
            return
        store = _open_session_store(
            path,
            session_id=conv_id,
            conversation_id=conv_id,
            workspace_id=str(getattr(prepared, "workspace_id", "") or ""),
        )
        _append_turn_messages_to_session(
            prepared,
            store,
            store.append_message,
            message_id=msg_id,
            content=content,
        )
    except Exception:
        logger.warning("could not attach persisted answer to session tree", exc_info=True)


async def _persist_turn_assistant(
    prepared: PreparedChat,
    runtime: AgentRuntime | None,
    content: str,
    steps: list[dict[str, Any]],
    todos: list[dict[str, Any]],
    tool_citations: list[dict[str, Any]],
    turn_checkpoint_id: str,
    *,
    follow_up_triggers: Sequence[AgentMessage] = (),
    target_asst_entry_id: str = "",
    existing_message_id: uuid.UUID | None = None,
    turn_tokens_in: int = 0,
    turn_tokens_out: int = 0,
    turn_cache_read_tokens: int = 0,
    turn_cache_write_tokens: int = 0,
    turn_cost_usd: float = 0.0,
) -> tuple[Any, dict[str, Any]]:
    """落库单个 Turn 的助手回答、绑定 SessionTree 的 DB ID 关联并对齐 follow_up 用户消息时间。"""
    clean_content = sanitize_model_text(content)
    citations = _merge_chat_citations(prepared.citations, tool_citations)
    changed_files: list[dict[str, Any]] = []
    rewritten: list[Any] = []
    unverified_refs: list[str] = []

    async with SessionLocal() as session:
        if prepared.index_job_id and prepared.root:
            clean_content, rewritten = await normalize_citations(
                session, prepared.index_job_id, clean_content, Path(prepared.root)
            )
            check = await verify_references(
                session, prepared.index_job_id, clean_content, Path(prepared.root)
            )
            unverified_refs = list(check.unverified)
        changed_files = await _collect_changed_files_safe(prepared)
        # 会话级累计仍由 context_stats 承载；单条消息只取本轮增量，避免
        # follow_up 多轮时把前序用量重复记到当前消息（P1-10）。
        save_stats = dict(prepared.context_stats)
        save_stats.update(
            _turn_usage_stats(
                tokens_in=turn_tokens_in,
                tokens_out=turn_tokens_out,
                cache_read_tokens=turn_cache_read_tokens,
                cache_write_tokens=turn_cache_write_tokens,
                cost_usd=turn_cost_usd,
            )
        )
        message = await _save_assistant_db(
            session,
            prepared.conversation_id,
            clean_content,
            citations,
            save_stats,
            steps=steps,
            todos=todos,
            changed_files=changed_files,
            existing_message_id=existing_message_id,
        )
        # 若后续 follow_up 用户消息先行写入 Postgres，将其时间戳推进到上一轮助手回复之后保证排序正确。
        if follow_up_triggers and hasattr(session, "get") and hasattr(session, "commit"):
            from app.models.chat import Message as ChatMessageModel

            base_ts = getattr(message, "created_at", None)
            adjusted = False
            if base_ts is not None:
                for idx, trig in enumerate(follow_up_triggers):
                    raw_mid = str((trig.metadata or {}).get("message_id") or "").strip()
                    if not raw_mid:
                        continue
                    try:
                        trig_uuid = uuid.UUID(raw_mid)
                    except ValueError:
                        continue
                    db_trig = await session.get(ChatMessageModel, trig_uuid)
                    target_ts = base_ts + timedelta(milliseconds=idx + 1)
                    if db_trig is not None and (
                        db_trig.created_at is None or db_trig.created_at <= base_ts
                    ):
                        db_trig.created_at = target_ts
                        adjusted = True
            if adjusted:
                await session.commit()

    msg_id = str(getattr(message, "id", "") or "")
    _attach_persisted_answer(
        prepared,
        runtime,
        message_id=msg_id,
        content=clean_content,
        target_entry_id=target_asst_entry_id,
    )

    done_payload: dict[str, Any] = {
        "conversation_id": str(prepared.conversation_id),
        "message_id": msg_id,
        "citations": [c.model_dump() for c in citations],
        "unverified_refs": unverified_refs,
        "content": clean_content,
        "rewritten_refs": len(rewritten),
        "changed_files": changed_files,
    }
    if turn_checkpoint_id:
        done_payload["turn_checkpoint_id"] = turn_checkpoint_id
    return message, done_payload


async def _collect_changed_files_safe(prepared: PreparedChat) -> list[dict[str, Any]]:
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
    *,
    turn_tokens_in: int = 0,
    turn_tokens_out: int = 0,
    turn_cache_read_tokens: int = 0,
    turn_cache_write_tokens: int = 0,
    turn_cost_usd: float = 0.0,
    runtime: AgentRuntime | None = None,
    target_entry_id: str = "",
    existing_message_id: uuid.UUID | None = None,
) -> None:
    if already_persisted or not prepared.conversation_id:
        return
    clean = sanitize_model_text(content)
    if not clean.strip() and not steps:
        return
    clean = f"{clean}\n\n_(连接中断，回答可能不完整)_"
    normalized_steps = [
        {**s, "status": "error" if s.get("status") == "running" else s.get("status")} for s in steps
    ]
    # 只落本轮增量：直接传 prepared.context_stats 会把前序 follow_up 轮次的
    # tokens_in/out 重复记到这条部分答案上，且丢掉本轮 cache/cost（P1-10）。
    partial_stats = _turn_usage_stats(
        tokens_in=turn_tokens_in,
        tokens_out=turn_tokens_out,
        cache_read_tokens=turn_cache_read_tokens,
        cache_write_tokens=turn_cache_write_tokens,
        cost_usd=turn_cost_usd,
    )
    try:
        async with SessionLocal() as session:
            saved = await _save_assistant_db(
                session,
                prepared.conversation_id,
                clean,
                prepared.citations,
                partial_stats,
                steps=normalized_steps,
                todos=[],
                changed_files=[],
                # 消息行只落本轮增量；会话累计统计用 prepared 的完整口径单独更新，
                # 避免中途取消后 context_stats 停留在上一轮（R4-P1-5）。
                context_stats=dict(prepared.context_stats) if prepared.context_stats else None,
                existing_message_id=existing_message_id,
            )
        _attach_persisted_answer(
            prepared,
            runtime,
            message_id=str(getattr(saved, "id", "") or ""),
            content=clean,
            target_entry_id=target_entry_id,
            # 部分答案可能没有任何已完成的助手节点：不要误挂到上一轮回答上。
            last_assistant_fallback=False,
        )
    except Exception:
        logger.warning("persist partial answer failed", exc_info=True)


_DRAFT_CHECKPOINT_INTERVAL_S = 2.0


def _compose_live_steps(
    steps: Sequence[dict[str, Any]],
    round_thinking_chunks: Sequence[str],
    round_thinking_start: float | None,
    round_seq: int,
    *,
    mark_interrupted: bool = False,
) -> list[dict[str, Any]]:
    """拼装运行期快照步骤：保留已完成/运行中步骤，并捕获尚未结算的思考文本。"""
    snapshot = [
        (
            {**item, "status": "error"}
            if mark_interrupted and item.get("status") == "running"
            else dict(item)
        )
        for item in steps
    ]
    thinking_text = "".join(round_thinking_chunks)
    if thinking_text.strip():
        dur = round(
            max(0.01, time.perf_counter() - (round_thinking_start or time.perf_counter())),
            2,
        )
        snapshot.append(
            {
                "id": f"think-{round_seq}",
                "tool": "thinking",
                "kind": "reasoning",
                "text": thinking_text,
                "status": "error" if mark_interrupted else "running",
                "duration_s": dur,
            }
        )
    return snapshot


async def _checkpoint_draft_assistant(
    prepared: PreparedChat,
    runtime: AgentRuntime | None,
    draft_message_id: uuid.UUID | None,
    content: str,
    live_steps: list[dict[str, Any]],
    todos: list[dict[str, Any]],
    tool_citations: list[dict[str, Any]],
    *,
    turn_tokens_in: int = 0,
    turn_tokens_out: int = 0,
    turn_cache_read_tokens: int = 0,
    turn_cache_write_tokens: int = 0,
    turn_cost_usd: float = 0.0,
) -> uuid.UUID | None:
    """运行期增量落库草稿助手消息，确保刷新或异常中断时不丢失思考与工具步骤。"""
    if not prepared.conversation_id:
        return draft_message_id
    clean = sanitize_model_text(content)
    if not clean.strip() and not live_steps and not todos:
        return draft_message_id

    citations = _merge_chat_citations(prepared.citations, tool_citations)
    partial_stats = _turn_usage_stats(
        tokens_in=turn_tokens_in,
        tokens_out=turn_tokens_out,
        cache_read_tokens=turn_cache_read_tokens,
        cache_write_tokens=turn_cache_write_tokens,
        cost_usd=turn_cost_usd,
    )
    try:
        async with SessionLocal() as session:
            saved = await _save_assistant_db(
                session,
                prepared.conversation_id,
                clean,
                citations,
                partial_stats,
                steps=live_steps,
                todos=todos,
                changed_files=[],
                context_stats=dict(prepared.context_stats) if prepared.context_stats else None,
                existing_message_id=draft_message_id,
            )
        saved_id = getattr(saved, "id", None)
        if saved_id is None:
            return draft_message_id
        # 仅首次创建草稿时向 JSONL 会话树写入一条轻量草稿关联，确保分支视图即时可见且不污染上下文。
        if runtime is not None:
            store = getattr(runtime, "session_store", None)
            user_id = str(getattr(prepared, "user_message_id", "") or "")
            if (
                store is not None
                and not _session_has_db_message(store, str(saved_id))
                and (not user_id or _session_has_db_message(store, user_id))
            ):
                runtime._append_entry(
                    "custom",
                    {"type": "db_draft_link", "message_id": str(saved_id)},
                )
        return saved_id
    except Exception:
        logger.debug("checkpoint draft assistant failed", exc_info=True)
        return draft_message_id


_TITLE_SYSTEM_PROMPT = (
    "你是会话标题生成器。请根据用户的第一条消息，提炼一个简洁清晰的标题"
    "（与用户语言一致，中文不超过 16 字，英文不超过 6 词）。"
    "只输出标题纯文本，不要加引号、书名号、句号、编号或任何解释。"
)
_TITLE_PREFIX_RE = re.compile(r"^(?:(?:标题|title)\s*[:：]|[#*\-•>]+\s*)", re.IGNORECASE)
_TITLE_QUOTE_PAIRS = (
    ('"', '"'),
    ("'", "'"),
    ("“", "”"),
    ("‘", "’"),
    ("「", "」"),
    ("『", "』"),
    ("《", "》"),
    ("【", "】"),
)
_BACKGROUND_TITLE_TASKS: set[asyncio.Task[Any]] = set()


def _sanitize_generated_title(raw: str, *, max_len: int = 32) -> str:
    """清洗模型生成的标题：取首行、剥去前缀/引号/句末标点并限制长度。"""
    text = ""
    for line in str(raw or "").replace("\r\n", "\n").split("\n"):
        candidate = line.strip()
        if candidate:
            text = candidate
            break
    if not text:
        return ""
    while True:
        stripped = _TITLE_PREFIX_RE.sub("", text).strip()
        if stripped == text:
            break
        text = stripped
    changed = True
    while changed:
        changed = False
        no_punct = text.rstrip("。.!?！？；;:：,，").strip()
        if no_punct != text:
            text = no_punct
            changed = True
        if len(text) >= 2:
            for left, right in _TITLE_QUOTE_PAIRS:
                if text.startswith(left) and text.endswith(right):
                    text = text[len(left) : len(text) - len(right)].strip()
                    changed = True
                    break
    text = re.sub(r"\s+", " ", text).strip()
    if not text:
        return ""
    if len(text) > max_len:
        text = text[:max_len].strip()
    return text


async def _generate_conversation_title(
    provider: ModelProvider,
    user_message: str,
    *,
    session_id: str = "",
) -> str:
    """调用当前模型静默提炼一句简洁的会话标题；失败或超时返回空串。"""
    cleaned_input = (user_message or "").strip()
    if not cleaned_input or not getattr(provider, "configured", False):
        return ""

    async def _collect() -> str:
        parts: list[str] = []
        async for ev in provider.stream(
            [LLMMessage(role="user", content=cleaned_input[:800])],
            system_prompt=_TITLE_SYSTEM_PROMPT,
            tools=None,
            tool_choice=None,
            temperature=0.2,
            max_tokens=48,
            thinking_level="off",
            reason="conversation_title",
            session_id=session_id,
        ):
            if isinstance(ev, TextDelta) and ev.delta:
                parts.append(ev.delta)
            elif getattr(ev, "error", None):
                return ""
        return "".join(parts)

    try:
        raw = await asyncio.wait_for(_collect(), timeout=15.0)
    except Exception:
        logger.debug("generate conversation title failed", exc_info=True)
        return ""
    return _sanitize_generated_title(raw)


async def _maybe_update_conversation_title(
    prepared: PreparedChat,
    provider: ModelProvider,
) -> str | None:
    """新会话首轮并发生成标题并做 CAS 防覆盖落库（不覆盖用户手动重命名）。"""
    if not getattr(prepared, "is_new_conversation", False) or not prepared.conversation_id:
        return None
    question = (getattr(prepared, "question", "") or "").strip()
    if not question:
        return None
    new_title = await _generate_conversation_title(
        provider,
        question,
        session_id=str(prepared.conversation_id),
    )
    initial_title = getattr(prepared, "initial_title", "") or ""
    if not new_title or new_title == initial_title:
        return None
    try:
        from app.models.chat import Conversation

        async with SessionLocal() as session:
            conv = await session.get(Conversation, prepared.conversation_id)
            if conv is None:
                return None
            if initial_title and conv.title != initial_title:
                return None
            conv.title = new_title
            await session.commit()
        return new_title
    except Exception:
        logger.debug("persist generated conversation title failed", exc_info=True)
        return None


async def stream_chat_events(
    prepared: PreparedChat,
    *,
    runtime: AgentRuntime | None = None,
    provider: ModelProvider | None = None,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """执行聊天问答并逐条产出兼容前端的 ``(event, payload)`` 流。"""
    if runtime is not None:
        active_runtime = runtime
        active_provider = (
            provider or getattr(runtime, "provider", None) or _resolve_session_provider(prepared)
        )
    else:
        active_provider = _resolve_session_provider(prepared, provider)
        active_runtime = build_chat_runtime(prepared, provider=active_provider)

    allowed_tools = _effective_allowed_tools(
        active_runtime.registry, getattr(prepared, "allowed_tools", None)
    )
    content = prepared.direct_answer or ""
    mcp_mapping: dict[str, Any] = {}
    if not content and active_provider.configured:
        # 先于 meta(v1) 加载 MCP 工具并原位重建提示段落，消除 meta(v1) 与 Turn1 tools_added(v2) 的撕裂。
        mcp_root = Path(getattr(prepared, "workspace_root", "") or prepared.root or ".").resolve()
        raw_allowed = list(getattr(prepared, "allowed_tools", None) or [])
        mcp_mapping = await load_mcp_tools_into_registry(
            mcp_root,
            active_runtime.registry,
        )
        if (
            active_runtime.registry.deferred_names(raw_allowed or None)
            and active_runtime.registry.get("tool_search") is None
        ):
            active_runtime.registry.register(
                create_tool_search_tool(
                    active_runtime.registry,
                    allowed_names=raw_allowed or None,
                )
            )
        allowed_tools = _effective_allowed_tools(active_runtime.registry, raw_allowed)
        base_prompt = getattr(active_runtime, "_system_prompt_base", None)
        if base_prompt is None:
            base_prompt = strip_tool_prompt_section(
                getattr(active_runtime, "system_prompt", "") or ""
            )
        active_runtime._system_prompt_base = base_prompt
        active_runtime.system_prompt = compose_system_prompt(
            base_prompt, active_runtime.registry, allowed_tools or None
        )

    declaration_tracker = ToolDeclarationTracker()
    declaration_tracker.update(
        collect_tool_declarations(active_runtime.registry, allowed_tools),
        reason="run_start",
    )
    declaration_meta = _tool_declaration_meta(declaration_tracker)
    if isinstance(getattr(prepared, "context_stats", None), dict):
        # 会话元数据：持久化本轮工具声明版本/工具名集合，重连后可直接对齐。
        prepared.context_stats["tool_declaration"] = declaration_meta

    yield (
        "meta",
        {
            "conversation_id": str(prepared.conversation_id),
            "citations": [c.model_dump() for c in prepared.citations],
            "injection_warnings": prepared.injection_warnings,
            "skill": prepared.skill,
            "compacted": prepared.compacted,
            "tool_declaration": declaration_meta,
        },
    )

    title_task: asyncio.Task[str | None] | None = None
    title_emitted = False
    if (
        getattr(prepared, "is_new_conversation", False)
        and active_provider.configured
        and (getattr(prepared, "question", "") or "").strip()
        and not content
    ):
        title_task = asyncio.create_task(
            _maybe_update_conversation_title(prepared, active_provider)
        )
        _BACKGROUND_TITLE_TASKS.add(title_task)
        title_task.add_done_callback(_BACKGROUND_TITLE_TASKS.discard)

    steps: list[dict[str, Any]] = []
    tool_citations: list[dict[str, Any]] = []
    todos: list[dict[str, Any]] = [dict(t) for t in (prepared.initial_todos or [])]
    turn_checkpoint_id = ""
    persisted = False
    draft_message_id: uuid.UUID | None = None
    last_checkpoint_at = 0.0
    last_turn_asst_entry_id = ""
    turn_tokens_in = 0
    turn_tokens_out = 0
    turn_cache_read_tokens = 0
    turn_cache_write_tokens = 0
    turn_cost_usd = 0.0

    if todos:
        yield "todo", {"items": list(todos)}

    # 如果已有直接答复（例如 /memory 等快捷指令）或网关未配置，直接产出回答。
    if content:
        yield "delta", {"text": content}
    elif not active_provider.configured:
        content = _fallback_hits_answer(prepared.hits)
        yield "delta", {"text": content}
    else:
        _, db_conv_msgs = _split_prepared_messages(
            prepared.messages, workspace_id=prepared.workspace_id
        )
        initial_msgs = _resolve_initial_session_messages(prepared, active_runtime, db_conv_msgs)
        merged_queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

        async def _emit_ui(req: PendingRequest) -> None:
            merged_queue.put_nowait(("ui", req))

        def _emit_custom(ev_name: str, ev_payload: dict[str, Any]) -> None:
            merged_queue.put_nowait(("custom", (ev_name, ev_payload)))

        conv_key = str(prepared.conversation_id or "")
        active_runtime.ui.register_emitter(conv_key, _emit_ui)
        last_assistant_text = ""

        async def _producer() -> None:
            try:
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
        if title_task is not None:

            def _push_title_event(done_task: asyncio.Task[str | None]) -> None:
                if done_task.cancelled():
                    return
                try:
                    generated = done_task.result()
                except BaseException:
                    return
                if generated:
                    merged_queue.put_nowait(
                        (
                            "custom",
                            (
                                "title_updated",
                                {
                                    "conversation_id": str(prepared.conversation_id),
                                    "title": generated,
                                },
                            ),
                        )
                    )

            title_task.add_done_callback(_push_title_event)
        round_seq = 0
        round_thinking_chunks: list[str] = []
        round_thinking_start: float | None = None
        round_text_chunks: list[str] = []
        last_tool_round_text = ""

        async def _flush_draft(*, force: bool = False) -> None:
            nonlocal draft_message_id, last_checkpoint_at
            now = time.monotonic()
            if not force and (now - last_checkpoint_at) < _DRAFT_CHECKPOINT_INTERVAL_S:
                return
            live_steps = _compose_live_steps(
                steps, round_thinking_chunks, round_thinking_start, round_seq
            )
            draft_message_id = await _checkpoint_draft_assistant(
                prepared,
                active_runtime
                if not prepared.direct_answer and active_provider.configured
                else None,
                draft_message_id,
                content,
                live_steps,
                todos,
                tool_citations,
                turn_tokens_in=turn_tokens_in,
                turn_tokens_out=turn_tokens_out,
                turn_cache_read_tokens=turn_cache_read_tokens,
                turn_cache_write_tokens=turn_cache_write_tokens,
                turn_cost_usd=turn_cost_usd,
            )
            last_checkpoint_at = time.monotonic()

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
                    if custom_name == "title_updated":
                        if title_emitted:
                            continue
                        title_emitted = True
                    yield custom_name, custom_payload
                    continue

                if kind == "done":
                    if payload_obj is not None:
                        raise payload_obj
                    break

                ev = payload_obj
                if isinstance(ev, TurnStartEvent):
                    # 工具集增量声明：同一 run 内相对上一轮发生变化才发事件；
                    # 版本与工具名集合同步写入会话元数据，便于重连后对齐。
                    declaration_delta = declaration_tracker.update(
                        collect_tool_declarations(active_runtime.registry, allowed_tools),
                        reason=f"turn_start:{ev.turn_index}",
                    )
                    declaration_meta = _tool_declaration_meta(declaration_tracker)
                    if isinstance(getattr(prepared, "context_stats", None), dict):
                        prepared.context_stats["tool_declaration"] = declaration_meta
                    for tool_event_name, tool_event_payload in _tool_declaration_sse(
                        declaration_delta, declaration_tracker.version
                    ):
                        yield tool_event_name, tool_event_payload
                    # 仅当新一轮由用户真实 follow_up 触发时才切分持久化与前端气泡；
                    # loop_guard 等内部 reminder（如 soft_verify_gate）归属同一助手回合，保留现有步骤与 checkpoint。
                    user_follow_ups = [
                        m
                        for m in ev.trigger_messages
                        if m.role == "user"
                        and str((m.metadata or {}).get("delivery") or "") == "follow_up"
                    ]
                    if ev.turn_index > 1 and user_follow_ups:
                        if not content:
                            content = last_assistant_text or last_tool_round_text
                        if prepared.workspace_id is not None:
                            try:
                                await get_index_scheduler().flush_now(prepared.workspace_id)
                            except Exception:
                                logger.debug("flush index scheduler failed", exc_info=True)
                        try:
                            turn_msg, turn_done_payload = await _persist_turn_assistant(
                                prepared,
                                active_runtime,
                                content,
                                steps,
                                todos,
                                tool_citations,
                                turn_checkpoint_id,
                                follow_up_triggers=user_follow_ups,
                                target_asst_entry_id=last_turn_asst_entry_id,
                                existing_message_id=draft_message_id,
                                turn_tokens_in=turn_tokens_in,
                                turn_tokens_out=turn_tokens_out,
                                turn_cache_read_tokens=turn_cache_read_tokens,
                                turn_cache_write_tokens=turn_cache_write_tokens,
                                turn_cost_usd=turn_cost_usd,
                            )
                        except Exception:
                            metrics.record("chat.persist_failed")
                            logger.exception("could not persist turn assistant message")
                            yield "error", {"message": "回答已生成，但保存失败。"}
                            return
                        yield (
                            "persisted",
                            {"message_id": str(turn_msg.id), "turn_index": ev.turn_index - 1},
                        )
                        yield "turn_done", turn_done_payload
                        trigger_ids = [
                            str((m.metadata or {}).get("message_id") or "")
                            for m in user_follow_ups
                            if str((m.metadata or {}).get("message_id") or "")
                        ]
                        yield (
                            "turn_start",
                            {"turn_index": ev.turn_index, "user_message_ids": trigger_ids},
                        )
                        content = ""
                        steps = []
                        tool_citations = []
                        turn_checkpoint_id = ""
                        persisted = False
                        draft_message_id = None
                        last_checkpoint_at = 0.0
                        round_seq = 0
                        round_thinking_chunks.clear()
                        round_thinking_start = None
                        round_text_chunks.clear()
                        last_assistant_text = ""
                        last_tool_round_text = ""
                        last_turn_asst_entry_id = ""
                        turn_tokens_in = 0
                        turn_tokens_out = 0
                        turn_cache_read_tokens = 0
                        turn_cache_write_tokens = 0
                        turn_cost_usd = 0.0
                        if prepared.root and prepared.changes_before is not None:
                            try:
                                prepared.changes_before = await git_service.worktree_snapshot(
                                    Path(prepared.root)
                                )
                            except Exception:
                                logger.debug("refresh worktree snapshot failed", exc_info=True)
                    elif ev.turn_index > 1 and content.strip():
                        # 内部续轮（如 soft_verify_gate）：先将上一轮已生成的主回答正文归档为 text step 并 promote，
                        # 避免续轮产生工具调用时将原有正文静默覆盖。
                        prior_text = sanitize_model_text(content).strip()
                        if prior_text:
                            prior_step = {
                                "id": f"note-turn-{ev.turn_index}-{round_seq}",
                                "tool": "text",
                                "kind": "text",
                                "text": prior_text,
                                "status": "done",
                            }
                            steps.append(prior_step)
                            yield (
                                "part",
                                {
                                    "kind": "promote_text",
                                    "id": prior_step["id"],
                                    "text": prior_text,
                                },
                            )
                            last_tool_round_text = prior_text
                        content = ""
                        await _flush_draft(force=False)
                    continue
                if isinstance(ev, MessageUpdateEvent):
                    se = ev.stream_event
                    if isinstance(se, ThinkingDelta) and se.delta:
                        if round_thinking_start is None:
                            round_thinking_start = time.perf_counter()
                        round_thinking_chunks.append(se.delta)
                        yield "part", {"kind": "reasoning", "text": se.delta}
                        await _flush_draft(force=False)
                    elif isinstance(se, TextDelta) and se.delta:
                        round_text_chunks.append(se.delta)
                        content += se.delta
                        yield "delta", {"text": se.delta}
                        await _flush_draft(force=False)
                elif isinstance(ev, MessageEndEvent):
                    if round_thinking_chunks:
                        think_dur = round(
                            max(
                                0.01,
                                time.perf_counter() - (round_thinking_start or time.perf_counter()),
                            ),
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
                        # 防丢双保险：若清零 content 前存在尚未归档的前序正文，先独立归档再清空。
                        prior_carry = sanitize_model_text(content).strip()
                        if not round_text and prior_carry:
                            carry_step = {
                                "id": f"note-carry-{round_seq}",
                                "tool": "text",
                                "kind": "text",
                                "text": prior_carry,
                                "status": "done",
                            }
                            steps.append(carry_step)
                            yield (
                                "part",
                                {
                                    "kind": "promote_text",
                                    "id": carry_step["id"],
                                    "text": prior_carry,
                                },
                            )
                            last_tool_round_text = prior_carry
                        if round_text:
                            note_step = {
                                "id": f"note-{round_seq}",
                                "tool": "text",
                                "kind": "text",
                                "text": round_text,
                                "status": "done",
                            }
                            steps.append(note_step)
                            yield (
                                "part",
                                {
                                    "kind": "promote_text",
                                    "id": note_step["id"],
                                    "text": round_text,
                                },
                            )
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

                    last_asst = active_runtime.session.last_message_entry(role="assistant")
                    if last_asst is not None:
                        last_turn_asst_entry_id = last_asst.id

                    stats = prepared.context_stats
                    stats["tokens_in"] = stats.get("tokens_in", 0) + ev.usage.input_tokens
                    stats["tokens_out"] = stats.get("tokens_out", 0) + ev.usage.output_tokens
                    turn_tokens_in += ev.usage.input_tokens
                    turn_tokens_out += ev.usage.output_tokens
                    stats["cache_read_tokens"] = (
                        stats.get("cache_read_tokens", 0) + ev.usage.cache_read_tokens
                    )
                    stats["cache_write_tokens"] = (
                        stats.get("cache_write_tokens", 0) + ev.usage.cache_write_tokens
                    )
                    stats["cache_write_1h_tokens"] = (
                        stats.get("cache_write_1h_tokens", 0) + ev.usage.cache_write_1h_tokens
                    )
                    turn_cache_read_tokens += ev.usage.cache_read_tokens
                    turn_cache_write_tokens += ev.usage.cache_write_tokens
                    if hasattr(active_provider, "capabilities_for"):
                        actual_model = str((ev.message.metadata or {}).get("model") or "").strip()
                        try:
                            caps_obj = resolve_provider_capabilities(
                                active_provider, role="chat", model=actual_model
                            )
                            cap_pricing = getattr(caps_obj, "pricing", None)
                        except Exception:
                            cap_pricing = None
                        if cap_pricing is not None:
                            cost_info = calculate_usage_cost(
                                cap_pricing,
                                input_tokens=ev.usage.input_tokens,
                                output_tokens=ev.usage.output_tokens,
                                cache_read_tokens=ev.usage.cache_read_tokens,
                                cache_write_tokens=ev.usage.cache_write_tokens,
                                cache_write_1h_tokens=ev.usage.cache_write_1h_tokens,
                                service_tier=ev.usage.service_tier or None,
                            )
                            stats["cost_usd"] = round(
                                float(stats.get("cost_usd") or 0.0) + cost_info["total_cost"],
                                6,
                            )
                            turn_cost_usd += cost_info["total_cost"]
                    # Prompt Cache 失配归因（审计 #26）：把会话累计的重复计费
                    # token / 美元与预热成本并入会话统计，供日志与历史视图读取。
                    cache_snapshot = cache_stats_for(str(prepared.conversation_id))
                    if cache_snapshot:
                        stats.update(cache_snapshot)
                    await _flush_draft(force=True)
                elif isinstance(ev, ToolExecutionStartEvent):
                    step_item = {
                        "id": ev.tool_call.id,
                        "tool": ev.tool_call.name,
                        "status": "running",
                        "args": _summarize_tool_args(ev.tool_call.arguments),
                    }
                    steps.append(step_item)
                    yield "step", dict(step_item)
                    await _flush_draft(force=True)
                elif isinstance(ev, ToolExecutionUpdateEvent):
                    # 工具执行期实时输出（bash / run_tests，约 100ms 节流）。
                    # SSE 契约：事件名 tool_update，字段：
                    #   tool_call_id: 工具调用 ID
                    #   tool_name: 工具名（bash / run_tests）
                    #   partial_output: 本次增量输出文本
                    #   sequence: 同一次调用内单调递增的块序号
                    #   stream: 来源流（stdout / stderr）
                    yield (
                        "tool_update",
                        {
                            "tool_call_id": ev.tool_call_id,
                            "tool_name": ev.tool_name,
                            "partial_output": _bounded_tool_update_text(ev.partial_output),
                            "sequence": ev.sequence,
                            "stream": ev.stream,
                        },
                    )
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
                    await _flush_draft(force=True)
                elif isinstance(ev, (ToolsAddedEvent, ToolsRemovedEvent)):
                    # 将直通工具增删事件纳入 tracker，保持声明版本与元数据单调一致，避免后续重复推送。
                    merged_by_name = {item.name: item for item in declaration_tracker.snapshot()}
                    registry_by_name = {
                        item.name: item
                        for item in collect_tool_declarations(
                            active_runtime.registry, allowed_tools
                        )
                    }
                    if isinstance(ev, ToolsAddedEvent):
                        for tool_item in ev.tools:
                            tname = str(tool_item.get("name") or "").strip()
                            if not tname:
                                continue
                            if allowed_tools and tname not in allowed_tools:
                                continue
                            merged_by_name[tname] = registry_by_name.get(
                                tname,
                                ToolDeclaration(
                                    name=tname,
                                    snippet=sanitize_tool_prompt_text(
                                        tool_item.get("snippet") or "",
                                        max_chars=MAX_PROMPT_SNIPPET_CHARS,
                                    ),
                                    source="external",
                                    is_builtin=False,
                                ),
                            )
                    else:
                        for tool_item in ev.tools:
                            tname = str(tool_item.get("name") or "").strip()
                            if tname:
                                merged_by_name.pop(tname, None)
                    declaration_delta = declaration_tracker.update(
                        list(merged_by_name.values()),
                        reason=ev.reason or ev.kind,
                    )
                    declaration_meta = _tool_declaration_meta(declaration_tracker)
                    if isinstance(getattr(prepared, "context_stats", None), dict):
                        prepared.context_stats["tool_declaration"] = declaration_meta
                    for tool_event_name, tool_event_payload in _tool_declaration_sse(
                        declaration_delta, declaration_tracker.version
                    ):
                        yield tool_event_name, tool_event_payload
                elif isinstance(ev, CompactionEvent):
                    if ev.status == "end" and ev.applied:
                        # 压缩改写了上下文前缀，下一轮不是“重复计费”，重置归因基线。
                        cache_manager = get_cache_manager(
                            str(prepared.conversation_id), create=False
                        )
                        if cache_manager is not None:
                            cache_manager.note_context_reset()
                    yield (
                        "compaction",
                        {
                            "status": ev.status,
                            "reason": ev.reason,
                            "applied": ev.applied,
                            "tokens_before": ev.tokens_before,
                            "tokens_after": ev.tokens_after,
                            "detail": ev.detail,
                        },
                    )
                elif isinstance(ev, RetryEvent):
                    # 失败尝试的流式正文已通过 delta 发出，重试前清空累计，
                    # 避免与恢复后的完整回答拼接；工具轮过渡文本也可能被
                    # done.content 的兜底回填，必须一并清理。
                    content = ""
                    last_assistant_text = ""
                    last_tool_round_text = ""
                    round_text_chunks.clear()
                    round_thinking_chunks.clear()
                    # 必须同时重置计时起点，否则重试退避时长会计入下一轮思考耗时。
                    round_thinking_start = None
                    yield "retry", {"reason": ev.reason, "attempt": ev.attempt}
                elif isinstance(ev, AutoRetryStartEvent):
                    # mid-stream 断流同样可能已发出部分正文，重试前清空累计。
                    content = ""
                    last_assistant_text = ""
                    last_tool_round_text = ""
                    round_text_chunks.clear()
                    round_thinking_chunks.clear()
                    # 退避等待不属于思考耗时，重试起点必须同时清空计时。
                    round_thinking_start = None
                    yield (
                        "auto_retry_start",
                        {
                            "attempt": ev.attempt,
                            "max_attempts": ev.max_attempts,
                            "delay_s": ev.delay_s,
                            "reason": ev.reason,
                        },
                    )
                elif isinstance(ev, AutoRetryEndEvent):
                    yield (
                        "auto_retry_end",
                        {
                            "attempt": ev.attempt,
                            "status": ev.status,
                            "error": ev.error,
                        },
                    )
                elif isinstance(ev, SteerAppliedEvent):
                    msg_ids = list(ev.message_ids)
                    texts = list(ev.texts)
                    summary = "；".join(t for t in texts if t)
                    steer_text = (
                        f"已收到你的插话，正在调整方向：{summary}"
                        if summary
                        else "已收到你的插话，正在调整方向"
                    )
                    steer_step = {
                        "id": f"steer-{round_seq}-{len(steps)}",
                        "tool": "user_steer",
                        "kind": "text",
                        "text": steer_text,
                        "status": "done",
                    }
                    steps.append(steer_step)
                    yield "step", dict(steer_step)
                    yield "steer_applied", {"message_ids": msg_ids, "texts": texts}
                    await _flush_draft(force=False)
                elif isinstance(ev, ErrorEvent):
                    yield "error", {"message": ev.error}
                    if not content:
                        content = f"模型请求失败：{ev.error}"

            if not content:
                content = last_assistant_text or last_tool_round_text
        except asyncio.CancelledError:
            producer_task.cancel()
            interrupted_steps = _compose_live_steps(
                steps,
                round_thinking_chunks,
                round_thinking_start,
                round_seq,
                mark_interrupted=True,
            )
            await asyncio.shield(
                _persist_partial_answer(
                    prepared,
                    content,
                    interrupted_steps,
                    persisted,
                    turn_tokens_in=turn_tokens_in,
                    turn_tokens_out=turn_tokens_out,
                    turn_cache_read_tokens=turn_cache_read_tokens,
                    turn_cache_write_tokens=turn_cache_write_tokens,
                    turn_cost_usd=turn_cost_usd,
                    runtime=(
                        active_runtime
                        if not prepared.direct_answer and active_provider.configured
                        else None
                    ),
                    target_entry_id=last_turn_asst_entry_id,
                    existing_message_id=draft_message_id,
                )
            )
            raise
        finally:
            if not producer_task.done():
                producer_task.cancel()
                try:
                    await producer_task
                except BaseException:
                    pass
            active_runtime.ui.unregister_emitter(str(prepared.conversation_id or ""), _emit_ui)

    if prepared.workspace_id is not None:
        try:
            await get_index_scheduler().flush_now(prepared.workspace_id)
        except Exception:
            logger.debug("flush index scheduler failed", exc_info=True)

    if not content:
        content = _fallback_hits_answer(prepared.hits)
        yield "delta", {"text": content}

    content = sanitize_model_text(content)
    try:
        message, done_payload = await _persist_turn_assistant(
            prepared,
            active_runtime if not prepared.direct_answer and active_provider.configured else None,
            content,
            steps,
            todos,
            tool_citations,
            turn_checkpoint_id,
            target_asst_entry_id=last_turn_asst_entry_id,
            existing_message_id=draft_message_id,
            turn_tokens_in=turn_tokens_in,
            turn_tokens_out=turn_tokens_out,
            turn_cache_read_tokens=turn_cache_read_tokens,
            turn_cache_write_tokens=turn_cache_write_tokens,
            turn_cost_usd=turn_cost_usd,
        )
        persisted = True
    except Exception:
        metrics.record("chat.persist_failed")
        logger.exception("could not persist assistant message")
        yield "error", {"message": "回答已生成，但保存失败。"}
        return

    if title_task is not None and not title_emitted:
        generated_title: str | None = None
        if title_task.done():
            if not title_task.cancelled():
                try:
                    generated_title = title_task.result()
                except BaseException:
                    generated_title = None
        else:
            try:
                generated_title = await asyncio.wait_for(asyncio.shield(title_task), timeout=1.5)
            except (asyncio.TimeoutError, BaseException):
                generated_title = None
        if generated_title:
            title_emitted = True
            yield (
                "title_updated",
                {
                    "conversation_id": str(prepared.conversation_id),
                    "title": generated_title,
                },
            )

    yield "persisted", {"message_id": str(message.id)}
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
        elif event in {"retry", "auto_retry_start"}:
            # 失败尝试的正文已被服务端丢弃，非流式兜底同样不能残留拼接。
            # steps 不在此清空：重试只发生在工具执行之前（流错误 / 断流 / 超窗与
            # length 恢复），失败尝试不会产生工具步骤；而此前已完成轮次的工具
            # 步骤必须保留，与流式路径的 discardFailedAttempt 语义保持一致。
            collected_content = ""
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
