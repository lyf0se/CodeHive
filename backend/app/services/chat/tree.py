"""会话树导航：树视图、分支切换与可选 branch_summary 生成。

会话树以工作区 ``.codehive/sessions/<conversation_id>.jsonl`` 为唯一真相，
本模块只负责读取树结构、切换 ``branch_cursor`` 游标，并在切换时按需
把被放弃的分支路径压缩成 ``branch_summary`` 节点（``SessionTree.build_messages``
已能在回放时把该摘要注入为 system-reminder）。
"""

from __future__ import annotations

import asyncio
import logging
import threading
import uuid
import weakref
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.compaction import compaction
from app.agent.compaction.text_utils import sanitize_model_text
from app.agent.session.store import JsonlSessionStore, default_session_file
from app.agent.session.tree import SessionEntry, deserialize_message
from app.ai.gateway import LLMGateway
from app.core.errors import AppError, ConflictError, NotFoundError
from app.core.security import redact_secrets
from app.models.chat import Conversation
from app.models.workspace import Workspace
from app.services.chat.persist import (
    _conversation_for_workspace,
    _db_message_links,
    _entry_db_message_id,
)

logger = logging.getLogger(__name__)

# 树节点预览截断长度：只用于 UI 展示，不参与模型上下文。
PREVIEW_MAX_CHARS = 160
# branch_summary 正文上限：与压缩摘要保持一致，避免单节点膨胀 JSONL。
BRANCH_SUMMARY_MAX_CHARS = compaction.MAX_SUMMARY_CHARS
# 分支摘要是切换链路上的可选增强，必须有独立超时：上游卡住时不能拖住切换本身。
BRANCH_SUMMARY_TIMEOUT_SECONDS = 30.0
# 分支摘要的额外关注点：明确告诉模型这是被放弃的探索分支。
BRANCH_SUMMARY_FOCUS = (
    "这是用户在会话树中切换分支时被放弃的一条探索分支。请总结该分支中已完成的工作、"
    "关键文件与符号、已尝试但失败的方案，以及对后续继续有价值的结论；"
    "不要把它当作当前主线，也不要编造未出现过的内容。"
)

# 会话级分支切换锁：同一进程内把“读取游标 → 生成摘要 → 写游标/摘要节点”
# 串行化，避免两次切换交错写出互相覆盖的 branch_cursor。
# 多进程部署仍依赖各自进程锁，跨进程写竞争由 JSONL append-only 语义兜底。
# 外层按事件循环、内层按会话弱引用持有锁：分支切换结束后锁可被回收，避免
# 长期运行进程按会话数无限累积（S3-P2-2）；使用期间仍有强引用，互斥不受影响。
_BRANCH_LOCKS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, weakref.WeakValueDictionary[str, asyncio.Lock]
] = weakref.WeakKeyDictionary()
_BRANCH_LOCKS_GUARD = threading.Lock()


def _conversation_branch_lock(conversation_id: uuid.UUID) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    key = str(conversation_id)
    with _BRANCH_LOCKS_GUARD:
        locks = _BRANCH_LOCKS.get(loop)
        if locks is None:
            locks = weakref.WeakValueDictionary()
            _BRANCH_LOCKS[loop] = locks
        lock = locks.get(key)
        if lock is None:
            lock = asyncio.Lock()
            locks[key] = lock
        return lock


# 切换被运行中会话拒绝时的统一文案：预检、占位竞争与写盘前复检共用。
RUNNING_CONFLICT_MESSAGE = "当前会话正在生成回答，请先中断或等待完成后再切换分支"


def _truncate(text: str, limit: int = PREVIEW_MAX_CHARS) -> str:
    """按字符截断预览文本，超长时保留 ``…`` 标记。"""
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 1)] + "…"


def _truncate_preserving_lines(text: str, limit: int) -> str:
    """按字符截断但保留换行结构；用于多行摘要正文，不能压平成单行。"""
    cleaned = str(text or "").strip()
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 1)] + "…"


def _entry_role(entry: SessionEntry) -> str | None:
    """返回消息节点的角色；非消息节点没有角色语义。"""
    if entry.kind != "message":
        return None
    raw_message = entry.payload.get("message")
    if not isinstance(raw_message, dict):
        return None
    return str(raw_message.get("role") or "") or None


def _entry_preview(entry: SessionEntry) -> str:
    """为树节点生成一段可读预览：正文优先，其次工具调用/思考，最后是节点类型。"""
    if entry.kind == "message":
        raw_message = entry.payload.get("message")
        if not isinstance(raw_message, dict):
            return ""
        message = deserialize_message(raw_message)
        text = message.text_content().strip()
        if not text:
            calls = message.tool_calls()
            if calls:
                text = "、".join(call.name for call in calls if call.name)
        if not text:
            text = message.thinking_content().strip()
        return _truncate(text)
    if entry.kind in {"compaction", "branch_summary"}:
        return _truncate(str(entry.payload.get("summary") or ""))
    if entry.kind == "context_edit":
        replacement = entry.payload.get("replacement")
        if replacement is None:
            return "省略一条历史消息"
        return _truncate(str(replacement))
    if entry.kind == "model_change":
        return _truncate(str(entry.payload.get("model") or ""))
    if entry.kind == "thinking_level_change":
        return _truncate(str(entry.payload.get("thinking_level") or ""))
    if entry.kind == "session_info":
        return _truncate(str(entry.payload.get("title") or ""))
    if entry.kind == "custom":
        payload_type = str(entry.payload.get("type") or "").strip()
        # db_message_link 是内部关联记录，不对前端展示文本。
        return "" if payload_type == "db_message_link" else _truncate(payload_type)
    return ""


async def _load_store(
    db: AsyncSession, workspace_id: uuid.UUID, conversation_id: uuid.UUID
) -> JsonlSessionStore:
    """校验会话归属并加载对应 JSONL 会话树（文件不存在时返回空树）。"""
    conversation = await _conversation_for_workspace(db, workspace_id, conversation_id)
    workspace = await db.get(Workspace, workspace_id)
    if workspace is None:
        raise NotFoundError("workspace_not_found", f"workspace {workspace_id} not found")
    session_path = default_session_file(
        str(conversation.id),
        workspace_root=Path(workspace.root_path).resolve(),
    )
    return JsonlSessionStore(
        session_path,
        session_id=str(conversation.id),
        conversation_id=str(conversation.id),
        workspace_id=str(workspace_id),
    )


def _entry_is_tool_turn(entry: SessionEntry) -> bool:
    """判断节点是否为仅发起工具调用、无可见回答正文的中间助手步。"""
    if entry.kind != "message":
        return False
    raw_message = entry.payload.get("message")
    if not isinstance(raw_message, dict):
        return False
    message = deserialize_message(raw_message)
    if message.role != "assistant":
        return False
    return bool(message.tool_calls()) and not message.text_content().strip()


async def conversation_tree(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
) -> dict[str, object]:
    """返回整棵会话树的扁平节点列表与当前活跃节点（单次读盘含 label 与 session_info）。"""
    store = await _load_store(db, workspace_id, conversation_id)
    links = _db_message_links(store)
    nodes = []
    for entry in store.tree.entries:
        session_info: dict[str, str] | None = None
        if entry.kind == "session_info":
            session_info = {
                "title": str(entry.payload.get("title") or ""),
                "description": str(entry.payload.get("description") or ""),
            }
        message_id = _entry_db_message_id(entry)
        if message_id is None and entry.kind == "message":
            message_id = links.get(entry.id)
        nodes.append(
            {
                "id": entry.id,
                "parent_id": entry.parent_id,
                "kind": entry.kind,
                "role": _entry_role(entry),
                "preview": _entry_preview(entry),
                "created_at": entry.created_at,
                "label": store.tree.label_for(entry),
                "session_info": session_info,
                "message_id": str(message_id) if message_id is not None else None,
                "is_tool_turn": _entry_is_tool_turn(entry),
            }
        )
    return {"active_entry_id": store.tree.leaf_id, "nodes": nodes}


def _abandoned_segment(
    store: JsonlSessionStore, target_entry_id: str, old_leaf_id: str | None
) -> list[SessionEntry]:
    """计算从共同祖先之后、到旧活跃节点为止的被放弃路径。

    目标是旧路径上的祖先时，结果就是 ``target → old_leaf``（不含 target）；
    目标是另一条分支时，取两条路径分叉点之后属于旧分支的那一段。
    """
    if old_leaf_id is None:
        return []
    target_path_ids = {entry.id for entry in store.tree.get_branch(target_entry_id)}
    segment: list[SessionEntry] = []
    for entry in store.tree.get_branch(old_leaf_id):
        if entry.id in target_path_ids:
            segment = []
            continue
        segment.append(entry)
    return segment


def _fallback_branch_summary(segment: list[SessionEntry]) -> str:
    """LLM 不可用或调用失败时的确定性摘要，保证分支切换本身不被阻断。"""
    lines = ["分支切换摘要（确定性生成）：用户在该分支中探索了以下内容。"]
    for entry in segment[-10:]:
        preview = _entry_preview(entry)
        if not preview:
            continue
        label = _entry_role(entry) or entry.kind
        lines.append(f"- {label}: {preview}")
    if len(lines) == 1:
        lines.append(f"- 该分支共有 {len(segment)} 个节点，没有可读的文本内容。")
    return _truncate_preserving_lines("\n".join(lines), BRANCH_SUMMARY_MAX_CHARS)


def _session_gateway(conversation: Conversation | None) -> LLMGateway:
    """按会话级模型配置（``context_stats.session_model``）构造网关。

    会话未显式选择模型时 ``resolve_config_for_session`` 直接返回全局配置，
    与旧行为兼容；一旦用户为会话切换过模型/供应商，摘要请求也必须走同一
    配置，避免摘要与主对话落在不同模型或计费主体上。
    """
    from app.ai.runtime import current as current_ai_config
    from app.services.ai_settings_service import resolve_config_for_session

    base = current_ai_config()
    raw = (getattr(conversation, "context_stats", None) or {}).get("session_model")
    session_model = raw if isinstance(raw, dict) else {}
    config = resolve_config_for_session(
        base,
        profile_id=str(session_model.get("profile_id") or ""),
        provider=str(session_model.get("provider") or ""),
        model=str(session_model.get("model") or ""),
        thinking_level=str(session_model.get("thinking_level") or "").strip() or None,
    )
    return LLMGateway(config=config)


async def _generate_branch_summary(
    segment: list[SessionEntry], *, gateway: LLMGateway | None = None
) -> tuple[str, str]:
    """复用压缩摘要链路生成分支摘要；失败或超时降级为确定性文本。"""
    messages = [
        deserialize_message(entry.payload["message"])
        for entry in segment
        if entry.kind == "message" and isinstance(entry.payload.get("message"), dict)
    ]
    fallback = _fallback_branch_summary(segment)
    if not messages:
        return fallback, "fallback"
    gateway = gateway or _session_gateway(None)
    if not gateway.configured:
        return fallback, "fallback"
    try:
        result = await asyncio.wait_for(
            compaction.summarize(
                gateway,
                "",
                messages,
                custom_instructions=BRANCH_SUMMARY_FOCUS,
            ),
            timeout=BRANCH_SUMMARY_TIMEOUT_SECONDS,
        )
    except TimeoutError:
        # 摘要只是切换的附带产物：上游卡住时必须按时降级，不能拖住分支切换。
        logger.warning(
            "branch summary generation timed out after %.1fs",
            BRANCH_SUMMARY_TIMEOUT_SECONDS,
        )
        return fallback, "fallback"
    except Exception:
        logger.warning("branch summary generation failed", exc_info=True)
        return fallback, "fallback"
    text = (result.text or "").strip()
    if not text:
        return fallback, "fallback"
    return text[:BRANCH_SUMMARY_MAX_CHARS], "llm"


async def switch_conversation_branch(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    entry_id: str,
    *,
    summary: bool = False,
) -> dict[str, object]:
    """把会话的活跃分支游标切换到 ``entry_id``，可选写入 branch_summary。

    与 ``POST /chat``（流式/非流式）通过 ``reserve_conversation_run`` 共用同一
    会话级占位：整个切换（含摘要生成与写盘）期间，新的对话启动会被拒绝；
    反之会话正在生成时切换会直接 409，避免运行中的运行器与游标写盘竞争。
    """
    target_id = str(entry_id or "").strip()
    if not target_id:
        raise AppError(400, "invalid_entry_id", "entry_id 不能为空")
    from app.agent.bridge import session_runner
    from app.services import ai_settings_service

    # 多 worker 下切换/摘要前先对齐 AI 配置（TTL 抽查，命中缓存时零额外开销）；
    # 否则摘要网关可能继续使用本进程的过期配置（R4-P1-4）。
    await ai_settings_service.ensure_current(db)
    conv_key = str(conversation_id)
    async with _conversation_branch_lock(conversation_id):
        # 快速失败：活跃运行或处于启动占位窗口时无需排队等锁。
        if session_runner.conversation_in_flight(conv_key):
            raise ConflictError("conversation_running", RUNNING_CONFLICT_MESSAGE)
        try:
            async with session_runner.reserve_conversation_run(conv_key):
                return await _switch_branch_locked(
                    db, workspace_id, conversation_id, target_id, summary=summary
                )
        except ConflictError as exc:
            # 占位竞争失败与运行中语义一致，统一返回 conversation_running。
            if exc.code == "stream_already_running":
                raise ConflictError("conversation_running", RUNNING_CONFLICT_MESSAGE) from exc
            raise


async def _switch_branch_locked(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    target_id: str,
    *,
    summary: bool,
) -> dict[str, object]:
    """持有会话级分支锁与运行占位后的实际切换逻辑。"""
    store = await _load_store(db, workspace_id, conversation_id)
    # 运行中的 AgentRuntime 持有自己的 SessionTree 与 JSONL 写句柄，
    # 此时切换分支会与后续追加写入竞争，明确拒绝而不是静默覆盖。
    from app.agent.bridge.session_runner import get_run

    run = get_run(str(conversation_id))
    if run is not None and not run.finished:
        raise ConflictError("conversation_running", RUNNING_CONFLICT_MESSAGE)
    if not store.tree.has_entry(target_id):
        raise NotFoundError("entry_not_found", f"entry {target_id} not found in session tree")
    target_entry = store.tree.get_entry(target_id)
    if target_entry is not None and target_entry.kind == "session_info":
        raise AppError(
            400,
            "invalid_branch_target",
            "不能将活跃分支游标切换到 session_info 注释节点",
        )

    old_leaf_id = store.tree.leaf_id
    segment = _abandoned_segment(store, target_id, old_leaf_id)
    summary_text = ""
    generated_by = ""
    summary_generated = False
    if summary and segment:
        conversation = await db.get(Conversation, conversation_id)
        summary_text, generated_by = await _generate_branch_summary(
            segment, gateway=_session_gateway(conversation)
        )
        summary_generated = True
        # 摘要写入 JSONL 前统一脱敏并清理工具调用残留文本，避免密钥或内部
        # 标记随摘要持久化并在后续上下文回放（S3-P2-2）。
        summary_text = redact_secrets(sanitize_model_text(summary_text)).strip()

    # 摘要生成可能耗时较长：写盘前再复检一次运行状态，避免占位泄漏或
    # 绕过占位直接启动的运行器在切换落盘时仍在追加 JSONL。
    run = get_run(str(conversation_id))
    if run is not None and not run.finished:
        raise ConflictError("conversation_running", RUNNING_CONFLICT_MESSAGE)

    if summary_generated:
        # 摘要生成最长 30s，期间 /compact 等并发操作可能已改写 JSONL 树。
        # 写盘前重读并校验活跃游标：变化则放弃本次写盘，避免用旧树状态
        # 覆盖新游标或把摘要挂到已经失效的分支上（R4-P1-4）。
        current_store = await _load_store(db, workspace_id, conversation_id)
        if current_store.tree.leaf_id != old_leaf_id:
            raise ConflictError(
                "conversation_tree_changed",
                "会话树在摘要生成期间发生变化，请重新切换分支",
            )
        if current_store.tree.has_entry(target_id):
            store = current_store

    store.branch(target_id)
    summary_added = False
    if summary_text:
        store.append(
            "branch_summary",
            {
                "summary": summary_text,
                "target_entry_id": target_id,
                "from_entry_id": old_leaf_id or "",
                "message_count": sum(1 for entry in segment if entry.kind == "message"),
                "generated_by": generated_by,
            },
            parent_id=target_id,
        )
        summary_added = True

    # 旧分支的预热前缀已失效：关闭会话级缓存管理器，停止基于旧上下文的预热任务。
    try:
        from app.agent.cache import close_cache_manager

        close_cache_manager(str(conversation_id))
    except Exception:
        logger.warning(
            "close_cache_manager failed after branch switch: %s", conversation_id, exc_info=True
        )

    return {
        "conversation_id": str(conversation_id),
        "entry_id": target_id,
        "summary_added": summary_added,
    }
