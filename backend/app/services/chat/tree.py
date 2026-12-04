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
from pathlib import Path

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.compaction import compaction
from app.agent.session.store import JsonlSessionStore, default_session_file
from app.agent.session.tree import SessionEntry, deserialize_message
from app.ai.gateway import LLMGateway
from app.core.errors import AppError, ConflictError, NotFoundError
from app.models.workspace import Workspace
from app.services.chat.persist import _conversation_for_workspace

logger = logging.getLogger(__name__)

# 树节点预览截断长度：只用于 UI 展示，不参与模型上下文。
PREVIEW_MAX_CHARS = 160
# branch_summary 正文上限：与压缩摘要保持一致，避免单节点膨胀 JSONL。
BRANCH_SUMMARY_MAX_CHARS = compaction.MAX_SUMMARY_CHARS
# 分支摘要的额外关注点：明确告诉模型这是被放弃的探索分支。
BRANCH_SUMMARY_FOCUS = (
    "这是用户在会话树中切换分支时被放弃的一条探索分支。请总结该分支中已完成的工作、"
    "关键文件与符号、已尝试但失败的方案，以及对后续继续有价值的结论；"
    "不要把它当作当前主线，也不要编造未出现过的内容。"
)

# 会话级分支切换锁：同一进程内把“读取游标 → 生成摘要 → 写游标/摘要节点”
# 串行化，避免两次切换交错写出互相覆盖的 branch_cursor。
# 多进程部署仍依赖各自进程锁，跨进程写竞争由 JSONL append-only 语义兜底。
_BRANCH_LOCKS: dict[tuple[int, str], asyncio.Lock] = {}
_BRANCH_LOCKS_GUARD = threading.Lock()


def _conversation_branch_lock(conversation_id: uuid.UUID) -> asyncio.Lock:
    key = (id(asyncio.get_running_loop()), str(conversation_id))
    with _BRANCH_LOCKS_GUARD:
        lock = _BRANCH_LOCKS.get(key)
        if lock is None:
            lock = asyncio.Lock()
            _BRANCH_LOCKS[key] = lock
        return lock


def _truncate(text: str, limit: int = PREVIEW_MAX_CHARS) -> str:
    """按字符截断预览文本，超长时保留 ``…`` 标记。"""
    cleaned = " ".join(str(text or "").split())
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
    return JsonlSessionStore(session_path, session_id=str(conversation.id))


async def conversation_tree(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
) -> dict[str, object]:
    """返回整棵会话树的扁平节点列表与当前活跃节点。"""
    store = await _load_store(db, workspace_id, conversation_id)
    nodes = [
        {
            "id": entry.id,
            "parent_id": entry.parent_id,
            "kind": entry.kind,
            "role": _entry_role(entry),
            "preview": _entry_preview(entry),
            "created_at": entry.created_at,
        }
        for entry in store.tree.entries
    ]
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
    return _truncate("\n".join(lines), BRANCH_SUMMARY_MAX_CHARS)


async def _generate_branch_summary(segment: list[SessionEntry]) -> tuple[str, str]:
    """复用压缩摘要链路生成分支摘要；失败时降级为确定性文本。"""
    messages = [
        deserialize_message(entry.payload["message"])
        for entry in segment
        if entry.kind == "message" and isinstance(entry.payload.get("message"), dict)
    ]
    fallback = _fallback_branch_summary(segment)
    if not messages:
        return fallback, "fallback"
    gateway = LLMGateway()
    if not gateway.configured:
        return fallback, "fallback"
    try:
        result = await compaction.summarize(
            gateway,
            "",
            messages,
            custom_instructions=BRANCH_SUMMARY_FOCUS,
        )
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
    """把会话的活跃分支游标切换到 ``entry_id``，可选写入 branch_summary。"""
    target_id = str(entry_id or "").strip()
    if not target_id:
        raise AppError(400, "invalid_entry_id", "entry_id 不能为空")
    async with _conversation_branch_lock(conversation_id):
        return await _switch_branch_locked(
            db, workspace_id, conversation_id, target_id, summary=summary
        )


async def _switch_branch_locked(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    target_id: str,
    *,
    summary: bool,
) -> dict[str, object]:
    """持有会话级分支锁后的实际切换逻辑。"""
    store = await _load_store(db, workspace_id, conversation_id)
    # 运行中的 AgentRuntime 持有自己的 SessionTree 与 JSONL 写句柄，
    # 此时切换分支会与后续追加写入竞争，明确拒绝而不是静默覆盖。
    from app.agent.bridge.session_runner import get_run

    run = get_run(str(conversation_id))
    if run is not None and not run.finished:
        raise ConflictError(
            "conversation_running",
            "当前会话正在生成回答，请先中断或等待完成后再切换分支",
        )
    if not store.tree.has_entry(target_id):
        raise NotFoundError("entry_not_found", f"entry {target_id} not found in session tree")

    old_leaf_id = store.tree.leaf_id
    segment = _abandoned_segment(store, target_id, old_leaf_id)
    summary_text = ""
    generated_by = ""
    if summary and segment:
        summary_text, generated_by = await _generate_branch_summary(segment)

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

    return {
        "conversation_id": str(conversation_id),
        "entry_id": target_id,
        "summary_added": summary_added,
    }
