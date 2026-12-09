"""会话持久化：消息落库与会话 CRUD / 插话 / 历史裁剪。

由 ``app/services/chat_service.py`` 纯移动拆分而来（CR-01/F3）；
依赖方向：types。
"""

from __future__ import annotations

import logging
import shutil
import uuid
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.session.store import JsonlSessionStore, default_session_file
from app.agent.session.tree import SessionEntry
from app.ai.runtime import current as current_ai
from app.core.errors import AppError, ConflictError, NotFoundError
from app.kb.patch import diff_file_changes
from app.models.agent import AgentRun
from app.models.chat import Conversation, Message
from app.models.enums import MessageRole
from app.models.workspace import Workspace
from app.schemas.chat import (
    ChangedFileOut,
    ChatRequest,
    Citation,
    ContextStatsOut,
    ConversationModelUpdate,
    ConversationOut,
    MessageOut,
)

from .attachments import extract_attachments_from_steps
from .types import (
    HISTORY_ITEM_CHARS,
    HISTORY_MESSAGES,
    HISTORY_TOTAL_CHARS,
    _changed_files_out,
)

logger = logging.getLogger(__name__)


def trim_history(rows: list[Any]) -> list[dict[str, Any]]:
    """把历史消息裁剪成可直接拼进 prompt 的最近几轮。

    rows 按时间从旧到新；保留最新的消息，按字符预算丢弃更早的，
    并保证序列以 user 开头（模型对 assistant 开头的对话不稳定）。
    """
    kept: list[dict[str, Any]] = []
    budget = HISTORY_TOTAL_CHARS
    for row in reversed(rows[-HISTORY_MESSAGES:]):
        content = str(getattr(row, "content", "") or "").strip()
        role = str(getattr(row, "role", "user"))
        att_list: list[dict[str, Any]] = []
        if role == MessageRole.USER.value:
            att_list, _ = extract_attachments_from_steps(getattr(row, "steps", None))
        if not content and not att_list:
            continue
        content = content[:HISTORY_ITEM_CHARS]
        if len(content) > budget:
            content = content[:budget]
        if not content and not att_list:
            break
        entry: dict[str, Any] = {"role": role, "content": content}
        row_id = getattr(row, "id", None)
        if row_id is not None:
            entry["message_id"] = str(row_id)
        if att_list:
            entry["attachments"] = att_list
        kept.append(entry)
        budget -= max(0, len(content))
        if budget <= 0:
            break
    kept.reverse()
    while kept and kept[0]["role"] != "user":
        kept.pop(0)
    return kept


async def _conversation_for(
    db: AsyncSession, workspace: Workspace, payload: ChatRequest
) -> Conversation:
    if payload.conversation_id is not None:
        conversation = await db.get(Conversation, payload.conversation_id)
        if conversation is None or conversation.workspace_id != workspace.id:
            raise NotFoundError(
                "conversation_not_found",
                f"conversation {payload.conversation_id} not found",
            )
        return conversation
    raw_title = payload.message.strip()[:60]
    if not raw_title and getattr(payload, "attachments", None):
        first_att = payload.attachments[0]
        att_name = str(getattr(first_att, "name", "") or "").strip()
        raw_title = f"[图片] {att_name}"[:60] if att_name else "图片对话"
    conversation = Conversation(
        workspace_id=workspace.id,
        title=raw_title or "新会话",
    )
    db.add(conversation)
    await db.flush()
    return conversation


def _safe_run_path(value: Any) -> str:
    text = str(value or "").strip().replace("\\", "/")
    if not text:
        return ""
    pure = PurePosixPath(text)
    if pure.is_absolute() or ".." in pure.parts:
        return ""
    return pure.as_posix()


def _run_changed_files(run: AgentRun) -> list[ChangedFileOut]:
    """从运行结果里的 patch 推导文件与状态，供会话消息展示。"""
    patch = (run.result or {}).get("patch")
    if not isinstance(patch, dict):
        return []
    try:
        diff = str(patch.get("diff") or "")
        changes = diff_file_changes(diff) if diff else []
        if changes:
            return [
                ChangedFileOut(
                    path=item["path"],
                    status=item.get("status") or "M",
                    old_path=item.get("old_path") or "",
                    additions=int(item.get("additions") or 0),
                    deletions=int(item.get("deletions") or 0),
                )
                for item in changes
            ]
        # diff 解析失败时退回 patch.files，至少让用户看到涉及的文件。
        result: list[ChangedFileOut] = []
        for raw in patch.get("files") or []:
            path = _safe_run_path(raw)
            if path and all(item.path != path for item in result):
                result.append(ChangedFileOut(path=path, status="M"))
        return result
    except Exception:
        logger.warning("could not derive run changed files", exc_info=True)
        return []


async def _save_assistant(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    content: str,
    citations: list[Citation],
    stats: dict[str, int] | None = None,
    steps: list[dict[str, Any]] | None = None,
    todos: list[dict[str, Any]] | None = None,
    changed_files: list[dict[str, Any]] | None = None,
    *,
    context_stats: dict[str, Any] | None = None,
    existing_message_id: uuid.UUID | None = None,
) -> Message:
    stats_dict = dict(stats or {})
    msg_tokens_in = int(stats_dict.pop("turn_tokens_in", stats_dict.get("tokens_in", 0)) or 0)
    msg_tokens_out = int(stats_dict.pop("turn_tokens_out", stats_dict.get("tokens_out", 0)) or 0)
    # 消息级缓存与费用：只认本轮用量标记。会话累计 tokens_in/out 无法证明本条
    # 消息真的消耗了 Token——"会话已有累计 + 本轮无用量"时若据此回退，会把历史
    # 累计重复记到新消息上，usage_service 按消息求和即重复计费。
    turn_has_usage = bool(stats_dict.pop("turn_usage", False))
    msg_cache_read = int(
        stats_dict.pop(
            "turn_cache_read_tokens",
            stats_dict.get("cache_read_tokens", 0) if turn_has_usage else 0,
        )
        or 0
    )
    msg_cache_write = int(
        stats_dict.pop(
            "turn_cache_write_tokens",
            stats_dict.get("cache_write_tokens", 0) if turn_has_usage else 0,
        )
        or 0
    )
    msg_cost_usd = round(
        float(
            stats_dict.pop(
                "turn_cost_usd",
                stats_dict.get("cost_usd", 0.0) if turn_has_usage else 0.0,
            )
            or 0.0
        ),
        6,
    )
    assistant_message: Message | None = None
    if existing_message_id is not None:
        candidate = await db.get(Message, existing_message_id)
        if candidate is not None and candidate.conversation_id == conversation_id:
            candidate.content = content
            candidate.citations = [citation.model_dump() for citation in citations]
            candidate.steps = steps or []
            candidate.todos = todos or []
            candidate.changed_files = changed_files or []
            candidate.tokens_in = msg_tokens_in
            candidate.tokens_out = msg_tokens_out
            candidate.cache_read_tokens = msg_cache_read
            candidate.cache_write_tokens = msg_cache_write
            candidate.cost_usd = msg_cost_usd
            assistant_message = candidate
    if assistant_message is None:
        assistant_message = Message(
            conversation_id=conversation_id,
            role=MessageRole.ASSISTANT.value,
            content=content,
            citations=[citation.model_dump() for citation in citations],
            steps=steps or [],
            todos=todos or [],
            changed_files=changed_files or [],
            tokens_in=msg_tokens_in,
            tokens_out=msg_tokens_out,
            cache_read_tokens=msg_cache_read,
            cache_write_tokens=msg_cache_write,
            cost_usd=msg_cost_usd,
        )
        db.add(assistant_message)
    conversation = await db.get(Conversation, conversation_id)
    if conversation is not None:
        conversation.updated_at = datetime.now(timezone.utc)
        if context_stats is not None:
            # 部分答案只落本轮增量到消息行；会话累计统计需另行传入完整口径，
            # 否则 context_stats 会停留在上一轮（R4-P1-5）。
            prev = dict(conversation.context_stats or {})
            merged = dict(context_stats)
            if isinstance(prev.get("session_model"), dict) and "session_model" not in merged:
                merged["session_model"] = dict(prev["session_model"])
            conversation.context_stats = merged
        elif stats_dict:
            prev = dict(conversation.context_stats or {})
            merged = dict(stats_dict)
            if isinstance(prev.get("session_model"), dict) and "session_model" not in merged:
                merged["session_model"] = dict(prev["session_model"])
            conversation.context_stats = merged
    await db.commit()
    await db.refresh(assistant_message)
    return assistant_message


def _conversation_out(item: Conversation) -> ConversationOut:
    raw_stats = dict(getattr(item, "context_stats", None) or {})
    session_model = (
        raw_stats.get("session_model") if isinstance(raw_stats.get("session_model"), dict) else {}
    )
    return ConversationOut(
        id=item.id,
        title=item.title,
        goal=getattr(item, "goal", "") or "",
        created_at=item.created_at.isoformat(),
        updated_at=item.updated_at.isoformat(),
        archived_at=item.archived_at.isoformat() if item.archived_at else None,
        model_profile_id=str(session_model.get("profile_id") or ""),
        model_provider=str(session_model.get("provider") or ""),
        model_id=str(session_model.get("model") or ""),
        thinking_level=str(session_model.get("thinking_level") or ""),
    )


async def list_conversations(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    archived: bool = False,
    query: str = "",
    limit: int = 50,
    offset: int = 0,
) -> list[ConversationOut]:
    stmt = select(Conversation).where(Conversation.workspace_id == workspace_id)
    stmt = stmt.where(
        Conversation.archived_at.is_not(None) if archived else Conversation.archived_at.is_(None)
    )
    if query.strip():
        stmt = stmt.where(Conversation.title.ilike(f"%{query.strip()[:100]}%"))
    rows = (
        await db.execute(
            stmt.order_by(Conversation.updated_at.desc())
            .limit(max(1, min(limit, 100)))
            .offset(max(0, offset))
        )
    ).scalars()
    return [_conversation_out(item) for item in rows]


async def rename_conversation(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    title: str,
) -> ConversationOut:
    conversation = await _conversation_for_workspace(db, workspace_id, conversation_id)
    conversation.title = title.strip()[:200]
    await db.commit()
    await db.refresh(conversation)
    return _conversation_out(conversation)


async def set_conversation_archived(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    archived: bool,
) -> ConversationOut:
    conversation = await _conversation_for_workspace(db, workspace_id, conversation_id)
    conversation.archived_at = datetime.now(timezone.utc) if archived else None
    await db.commit()
    await db.refresh(conversation)
    if archived:
        # 归档后不会再有新请求：结束该会话的缓存预热并释放消息快照。
        try:
            from app.agent.cache import close_cache_manager

            close_cache_manager(str(conversation_id))
        except Exception:
            logger.debug(
                "close_cache_manager failed during archive: %s", conversation_id, exc_info=True
            )
    return _conversation_out(conversation)


async def _abort_conversation_runtime(conv_id_str: str) -> None:
    """删除会话前先中止运行中任务与挂起交互，并清理会话级审批及读锁缓存。"""
    try:
        from app.agent.bridge.session_runner import abort_run

        await abort_run(conv_id_str)
    except Exception:
        logger.debug("abort_run failed during conversation cleanup: %s", conv_id_str, exc_info=True)
    try:
        from app.agent.extensions.ui_bridge import get_ui_bridge

        get_ui_bridge().cancel_conversation(conv_id_str)
    except Exception:
        pass
    try:
        from app.agent.extensions.builtin.approval import get_session_approvals

        get_session_approvals().clear(conv_id_str)
    except Exception:
        pass
    try:
        from app.agent.extensions.builtin.guard_ext import clear_read_records

        clear_read_records(conv_id_str)
    except Exception:
        pass
    try:
        # 删除/归档清理：取消已调度与在途的 Prompt Cache 预热，并从进程注册表移除，
        # 避免 manager 与完整消息快照随会话生命周期滞留。
        from app.agent.cache import close_cache_manager

        close_cache_manager(conv_id_str)
    except Exception:
        logger.debug(
            "close_cache_manager failed during conversation cleanup: %s",
            conv_id_str,
            exc_info=True,
        )


async def _cleanup_conversation_artifacts(conv_id_str: str, ws_root: Path | None) -> None:
    """数据库提交删除后，尽力清理关联 Worktree、分支、路径召回缓存、JSONL 会话文件与检查点目录。"""
    try:
        from app.agent.extensions.builtin.memory_ext import clear_path_recall_cache

        clear_path_recall_cache(conv_id_str)
    except Exception:
        pass
    if ws_root is not None:
        try:
            from app.services import worktree_session

            await worktree_session.discard_conversation_worktree(ws_root, conv_id_str)
        except Exception:
            logger.warning(
                "discard_conversation_worktree failed during delete: %s",
                conv_id_str,
                exc_info=True,
            )
    try:
        from app.services.execution_root import unbind_execution_root

        unbind_execution_root(conv_id_str)
    except Exception:
        pass
    if ws_root is None:
        return
    try:
        from app.agent.session.store import default_session_file

        default_session_file(conv_id_str, workspace_root=ws_root).unlink(missing_ok=True)
    except Exception:
        pass
    try:
        cp_dir = ws_root / ".codehive" / "checkpoints" / conv_id_str
        shutil.rmtree(cp_dir, ignore_errors=True)
    except Exception:
        pass


async def delete_conversation(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    *,
    force: bool = False,
) -> None:
    conversation = await _conversation_for_workspace(db, workspace_id, conversation_id)
    if not force and conversation.archived_at is None:
        raise ConflictError(
            "conversation_not_archived", "archive the conversation before deleting it"
        )
    conv_id_str = str(conversation_id)
    await _abort_conversation_runtime(conv_id_str)
    ws = await db.get(Workspace, workspace_id)
    ws_root = Path(ws.root_path).resolve() if ws is not None and ws.root_path else None
    await db.delete(conversation)
    await db.commit()
    await _cleanup_conversation_artifacts(conv_id_str, ws_root)


async def update_conversation_model(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    payload: ConversationModelUpdate,
) -> ConversationOut:
    """持久化设置单个对话绑定的模型与思考强度（不影响其他对话）。"""
    from app.ai.capabilities import clamp_thinking_level, resolve_capabilities
    from app.ai.registry import ModelRegistry

    conversation = await _conversation_for_workspace(db, workspace_id, conversation_id)
    base_cfg = current_ai()
    registry = ModelRegistry.from_config(base_cfg)
    raw_stats = dict(conversation.context_stats or {})
    prev = (
        dict(raw_stats.get("session_model"))
        if isinstance(raw_stats.get("session_model"), dict)
        else {}
    )
    pid = payload.profile_id.strip() or str(prev.get("profile_id") or base_cfg.llm_profile_id or "")
    prov = payload.provider.strip() or str(prev.get("provider") or base_cfg.llm_provider or "")
    mid = payload.model.strip() or str(prev.get("model") or base_cfg.llm_model or "")

    hit = registry.find(profile_id=pid, provider=prov, model_id=mid) if mid else None
    # 先按 registry 命中结果归一化（模型别名/简写可能解析为不同 canonical id），
    # 再比较是否真正切换模型，避免“看起来没变”却换了实际模型而不清理旧预热。
    if hit is not None:
        pid = hit.profile_id
        prov = hit.provider
        mid = hit.model_id
    # provider 也纳入比较：同一模型名换供应商（如官方直连 ↔ 兼容网关）会使用
    # 不同端点与凭据，旧预热必须关闭，否则会继续向旧供应商后台计费（S2-P1-3）。
    prev_provider = str(prev.get("provider") or "") or str(base_cfg.llm_provider or "")
    model_changed = (
        mid != str(prev.get("model") or "")
        or pid != str(prev.get("profile_id") or "")
        or prov != prev_provider
    )
    if model_changed:
        # 切换会话模型时关闭旧预热：WarmRequest 重放闭包持有旧模型的
        # CacheWarmingProvider，不取消会继续用旧模型计费（S2-P1-3）。
        from app.agent.cache import close_cache_manager

        try:
            close_cache_manager(str(conversation_id))
        except Exception:  # noqa: BLE001 - 清理旁路，绝不影响模型切换
            logger.warning(
                "切换模型时关闭缓存预热失败：conversation=%s", conversation_id, exc_info=True
            )
    raw_thinking = (
        payload.thinking_level
        if payload.thinking_level is not None
        else (
            (hit.thinking_level if hit else base_cfg.llm_thinking_level)
            if model_changed
            else (
                str(prev.get("thinking_level") or "")
                or (hit.thinking_level if hit else base_cfg.llm_thinking_level)
            )
        )
    )
    if hit is not None:
        effective_thinking = clamp_thinking_level(hit.capabilities, raw_thinking)
    else:
        caps = resolve_capabilities(
            mid or base_cfg.llm_model, provider=prov or base_cfg.llm_provider
        )
        effective_thinking = clamp_thinking_level(caps, raw_thinking)

    raw_stats["session_model"] = {
        "profile_id": pid,
        "provider": prov,
        "model": mid,
        "thinking_level": effective_thinking,
    }
    conversation.context_stats = raw_stats
    conversation.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(conversation)
    return _conversation_out(conversation)


async def conversation_context(
    db: AsyncSession, workspace_id: uuid.UUID, conversation_id: uuid.UUID
) -> ContextStatsOut:
    from app.ai import model_directory
    from app.ai.registry import ModelRegistry

    conversation = await _conversation_for_workspace(db, workspace_id, conversation_id)
    stats = dict(conversation.context_stats or {})
    used = int(stats.pop("total", 0) or 0)
    tokens_in = int(stats.pop("tokens_in", 0) or 0)
    tokens_out = int(stats.pop("tokens_out", 0) or 0)
    cache_read_tokens = int(stats.pop("cache_read_tokens", 0) or 0)
    cache_write_tokens = int(stats.pop("cache_write_tokens", 0) or 0)
    # 1h 缓存写只是 cache_write_tokens 的子集，仅用于计费拆分，不属于展示分项。
    stats.pop("cache_write_1h_tokens", None)
    cost_usd = round(float(stats.pop("cost_usd", 0.0) or 0.0), 6)
    # Prompt Cache 归因统计是浮点美元值：若混入 breakdown 会被 int() 截断为 0，
    # 且这些累计字段本就不属于 token 分项，展示时单独剔除。
    for _cache_cost_key in (
        "cache_miss_cost_usd",
        "cache_warm_cost_usd",
        "cache_cost_usd",
    ):
        stats.pop(_cache_cost_key, None)
    session_model = stats.pop("session_model", None)
    session_model_dict = session_model if isinstance(session_model, dict) else {}

    base_cfg = current_ai()
    active_model = str(session_model_dict.get("model") or base_cfg.llm_model)
    limit = await model_directory.effective_context_window(db)
    if session_model_dict.get("model"):
        hit = ModelRegistry.from_config(base_cfg).find(
            profile_id=str(session_model_dict.get("profile_id") or ""),
            provider=str(session_model_dict.get("provider") or ""),
            model_id=active_model,
        )
        if hit is not None:
            limit = hit.capabilities.context_window

    breakdown = {
        key: int(value)
        for key, value in stats.items()
        if isinstance(value, (int, float)) and not isinstance(value, bool)
    }
    return ContextStatsOut(
        conversation_id=conversation.id,
        model=active_model,
        # CR·模型配置：优先用模型目录登记的上下文长度，回退全局默认。
        limit=limit,
        used=used,
        # CR-09：token 用量（工具循环 + 最终回答，实际计费口径）。
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cache_read_tokens=cache_read_tokens,
        cache_write_tokens=cache_write_tokens,
        cost_usd=cost_usd,
        breakdown=breakdown,
        updated_at=conversation.updated_at.isoformat(),
    )


async def purge_archived_conversations(
    db: AsyncSession, workspace_id: uuid.UUID, older_than_days: int = 30
) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, older_than_days))
    conv_ids = list(
        (
            await db.execute(
                select(Conversation.id).where(
                    Conversation.workspace_id == workspace_id,
                    Conversation.archived_at.is_not(None),
                    Conversation.archived_at < cutoff,
                )
            )
        )
        .scalars()
        .all()
    )
    if not conv_ids:
        return 0
    for cid in conv_ids:
        await _abort_conversation_runtime(str(cid))
    ws = await db.get(Workspace, workspace_id)
    ws_root = Path(ws.root_path).resolve() if ws is not None and ws.root_path else None
    result = await db.execute(delete(Conversation).where(Conversation.id.in_(conv_ids)))
    await db.commit()
    for cid in conv_ids:
        await _cleanup_conversation_artifacts(str(cid), ws_root)
    return int(result.rowcount or 0)


async def _conversation_for_workspace(
    db: AsyncSession, workspace_id: uuid.UUID, conversation_id: uuid.UUID
) -> Conversation:
    conversation = await db.get(Conversation, conversation_id)
    if conversation is None or conversation.workspace_id != workspace_id:
        raise NotFoundError("conversation_not_found", f"conversation {conversation_id} not found")
    return conversation


async def _inject_user_message(
    db: AsyncSession,
    workspace: Workspace,
    conversation_id: uuid.UUID,
    text: str,
    *,
    inject: Callable[[str, str, str], bool],
    empty_message: str,
    conflict_message: str,
) -> Message:
    """向活跃会话注入一条用户消息并落库；``inject`` 返回 False 表示没有可注入的运行。

    ``interject``（插话）与 ``follow_up``（排队续发）共用本实现，差异只在错误文案与注入函数。
    """
    text = text.strip()
    if not text:
        raise AppError(400, "empty_message", empty_message)
    conversation = await _conversation_for_workspace(db, workspace.id, conversation_id)
    msg_id = uuid.uuid4()
    if not inject(str(conversation.id), text, str(msg_id)):
        raise ConflictError("no_active_stream", conflict_message)
    message = Message(
        id=msg_id,
        conversation_id=conversation.id,
        role=MessageRole.USER.value,
        content=text,
        citations=[],
        steps=[],
        todos=[],
        changed_files=[],
    )
    db.add(message)
    conversation.updated_at = datetime.now(timezone.utc)
    await db.commit()
    await db.refresh(message)
    return message


async def interject(
    db: AsyncSession,
    workspace: Workspace,
    conversation_id: uuid.UUID,
    text: str,
) -> Message:
    """把用户插话加入运行中的工具循环，并作为 user 消息落库。"""
    from app.agent.bridge.session_runner import steer_run

    return await _inject_user_message(
        db,
        workspace,
        conversation_id,
        text,
        inject=lambda conv_id, body, msg_id: steer_run(conv_id, body, message_id=msg_id),
        empty_message="插话内容不能为空",
        conflict_message="当前没有可插话的回答",
    )


async def follow_up(
    db: AsyncSession,
    workspace: Workspace,
    conversation_id: uuid.UUID,
    text: str,
) -> Message:
    """把后续指令加入活跃会话的 follow_up 队列，当前轮次完成后自动续跑，并先行落库 user 消息。"""
    from app.agent.bridge.session_runner import follow_up_run

    return await _inject_user_message(
        db,
        workspace,
        conversation_id,
        text,
        inject=lambda conv_id, body, msg_id: follow_up_run(conv_id, body, message_id=msg_id),
        empty_message="消息内容不能为空",
        conflict_message="当前没有可排队续发的回答",
    )


_BRANCH_SUMMARY_PREFIX = "分支切换背景摘要：\n"

# 只读会话树缓存：键为 JSONL 路径，值为（mtime_ns, size, store）。
# 只读调用方（列消息、取分支、轨迹）不修改树，可共享同一实例；文件被追加或
# 重写后 (mtime_ns, size) 变化即失效。写入方一律直接构造 JsonlSessionStore，
# 不经过这里，因此缓存不会与写入状态脱节。
_SESSION_STORE_CACHE: dict[str, tuple[int, int, JsonlSessionStore]] = {}
_SESSION_STORE_CACHE_MAX = 128


def _load_session_store(
    conversation_id: uuid.UUID, workspace_root: str | Path | None
) -> JsonlSessionStore | None:
    """加载会话 JSONL 树；文件不存在或不可读时返回 ``None``（走 DB 全量回退）。

    同一文件在未变化时复用上一次解析出的内存树：长会话每次列消息都重解析整份
    JSONL 是这三个只读接口的主要开销（400 条消息约 20ms）。
    """
    if not workspace_root:
        return None
    try:
        path = default_session_file(
            str(conversation_id), workspace_root=Path(workspace_root).resolve()
        )
        st = path.stat()
        if not path.is_file() or st.st_size <= 0:
            return None
        key = str(path)
        stamp = (st.st_mtime_ns, st.st_size)
        cached = _SESSION_STORE_CACHE.get(key)
        if cached is not None and (cached[0], cached[1]) == stamp:
            return cached[2]
        store = JsonlSessionStore(path, session_id=str(conversation_id))
        if len(_SESSION_STORE_CACHE) >= _SESSION_STORE_CACHE_MAX:
            _SESSION_STORE_CACHE.clear()
        _SESSION_STORE_CACHE[key] = (stamp[0], stamp[1], store)
        return store
    except FileNotFoundError:
        return None
    except Exception:
        logger.warning("could not load session tree for %s", conversation_id, exc_info=True)
        return None


def _entry_db_message_id(entry: SessionEntry) -> uuid.UUID | None:
    """从树节点提取关联的 DB 消息 ID（用户消息 metadata 或 db_message_link）。"""
    raw = entry.payload.get("message") if entry.kind == "message" else entry.payload
    if not isinstance(raw, dict):
        return None
    if entry.kind == "message":
        meta = raw.get("metadata")
        raw_id = str(meta.get("message_id") or "") if isinstance(meta, dict) else ""
    elif entry.kind == "custom" and raw.get("type") in {"db_message_link", "db_draft_link"}:
        raw_id = str(raw.get("message_id") or "")
    else:
        return None
    try:
        return uuid.UUID(raw_id) if raw_id else None
    except ValueError:
        return None


def _db_message_links(store: JsonlSessionStore) -> dict[str, uuid.UUID]:
    """构建 ``entry_id -> message_id`` 反查表（来自整棵树的 ``db_message_link``）。

    真实助手消息入 JSONL 时，``e_asst.metadata`` 不含 ``message_id``，而是随后
    追加子节点 ``e_link``（``kind="custom", type="db_message_link"``）。用户在
    会话树中切换分支到 ``e_asst`` 后分支路径会终止于该消息节点（不含子节点），
    因此必须先从整棵树反查关联，再按分支顺序投影（R4-P0-2）；follow_up 场景
    下 ``e_link`` 还可能被追加到后续用户消息之后，整树反查同时修复顺序倒置。
    """
    links: dict[str, uuid.UUID] = {}
    for entry in store.tree.entries:
        if entry.kind != "custom" or entry.payload.get("type") != "db_message_link":
            continue
        entry_id = str(entry.payload.get("entry_id") or "")
        raw_id = str(entry.payload.get("message_id") or "")
        if not entry_id or not raw_id:
            continue
        try:
            links[entry_id] = uuid.UUID(raw_id)
        except ValueError:
            continue
    return links


def _branch_display_items(
    store: JsonlSessionStore, conversation_id: uuid.UUID
) -> list[tuple[str, uuid.UUID | SessionEntry]]:
    """按当前分支顺序组装展示项：DB 消息与 branch_summary 摘要节点。

    返回 ``("db", message_id)`` 与 ``("summary", SessionEntry)`` 的混排列表；
    同一 DB 消息可能同时出现在消息节点与 db_message_link 中，按首次出现去重。
    消息节点优先使用直写 ID，缺失时用整树反查的 ``db_message_link`` 关联 ID，
    保证切换到真实助手节点后该回答仍可见且顺序正确。
    """
    links = _db_message_links(store)
    items: list[tuple[str, uuid.UUID | SessionEntry]] = []
    seen: set[uuid.UUID] = set()
    for entry in store.tree.get_branch():
        message_id = _entry_db_message_id(entry)
        if message_id is None and entry.kind == "message":
            message_id = links.get(entry.id)
        if message_id is not None:
            if message_id not in seen:
                seen.add(message_id)
                items.append(("db", message_id))
            continue
        if entry.kind == "branch_summary" and str(entry.payload.get("summary") or "").strip():
            items.append(("summary", entry))
    return items


def _branch_summary_message_id(conversation_id: uuid.UUID, entry_id: str) -> uuid.UUID:
    """为 branch_summary 生成稳定伪消息 ID，供前端定位与分页游标使用。"""
    return uuid.uuid5(uuid.NAMESPACE_URL, f"codehive:branch-summary:{conversation_id}:{entry_id}")


def _branch_item_key(conversation_id: uuid.UUID, item: tuple[str, Any]) -> str:
    kind, value = item
    if kind == "db":
        return str(value)
    return str(_branch_summary_message_id(conversation_id, value.id))


def _message_out(
    item: Message,
    run: AgentRun | None,
    *,
    normalize_running_steps: bool = False,
) -> MessageOut:
    """把 DB 消息行转换为 API 输出（分页与分支过滤共用）。"""
    changed = _run_changed_files(run) if run is not None else []
    if not changed:
        changed = _changed_files_out(item.changed_files)
    att_list, clean_steps = extract_attachments_from_steps(item.steps)
    if normalize_running_steps and clean_steps:
        # 后台运行已不在时，草稿残留的 running 步骤归一化为 error，避免刷新后永远转圈。
        clean_steps = [
            {**step, "status": "error"} if step.get("status") == "running" else step
            for step in clean_steps
        ]
    return MessageOut(
        id=item.id,
        role=item.role,
        content=item.content,
        attachments=att_list if item.role == MessageRole.USER.value else [],
        citations=[Citation(**citation) for citation in item.citations or []],
        steps=clean_steps,
        todos=item.todos or [],
        changed_files=changed,
        agent_run_id=item.agent_run_id,
        run_status=run.status if run is not None else None,
        created_at=item.created_at.isoformat(),
        cache_read_tokens=int(item.cache_read_tokens or 0),
        cache_write_tokens=int(item.cache_write_tokens or 0),
        cost_usd=round(float(item.cost_usd or 0.0), 6),
    )


def _branch_summary_out(conversation_id: uuid.UUID, entry: SessionEntry) -> MessageOut:
    """把 branch_summary 节点投影成一条只读的 assistant 消息，供刷新后展示。"""
    return MessageOut(
        id=_branch_summary_message_id(conversation_id, entry.id),
        role=MessageRole.ASSISTANT.value,
        content=f"{_BRANCH_SUMMARY_PREFIX}{str(entry.payload.get('summary') or '').strip()}",
        created_at=datetime.fromtimestamp(entry.created_at, tz=timezone.utc).isoformat(),
    )


async def _list_branch_messages(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    items: list[tuple[str, Any]],
    *,
    limit: int,
    before: uuid.UUID | None,
) -> list[MessageOut]:
    """按分支路径分页：游标既可以是 DB 消息 ID，也可以是摘要的伪消息 ID。

    游标不在当前分支时返回空页而不是回退到最新页；分支上已被删除的 DB 消息
    不占用 ``limit`` 配额，继续向前补齐可见消息（R4-P1-5）。
    """
    if before is not None:
        pivot = str(before)
        index = next(
            (
                idx
                for idx, item in enumerate(items)
                if _branch_item_key(conversation_id, item) == pivot
            ),
            None,
        )
        candidates = items[:index] if index is not None else []
    else:
        candidates = items
    # 从最新一侧按块向前扫描，只把真实存在（或摘要）的条目计入配额。
    page: list[tuple[str, Any]] = []
    cursor = len(candidates)
    while cursor > 0 and len(page) < limit:
        start = max(0, cursor - limit)
        chunk = candidates[start:cursor]
        chunk_db_ids = [value for kind, value in chunk if kind == "db"]
        existing: set[uuid.UUID] = set()
        if chunk_db_ids:
            existing = set(
                (await db.execute(select(Message.id).where(Message.id.in_(chunk_db_ids)))).scalars()
            )
        for kind, value in reversed(chunk):
            if len(page) >= limit:
                break
            if kind == "summary" or value in existing:
                page.append((kind, value))
        cursor = start
    page.reverse()
    db_ids = [value for kind, value in page if kind == "db"]
    rows: dict[uuid.UUID, Message] = {}
    runs: dict[uuid.UUID, AgentRun] = {}
    if db_ids:
        rows = {
            row.id: row
            for row in (await db.execute(select(Message).where(Message.id.in_(db_ids)))).scalars()
        }
        run_ids = [row.agent_run_id for row in rows.values() if row.agent_run_id is not None]
        if run_ids:
            runs = {
                run.id: run
                for run in (
                    await db.execute(select(AgentRun).where(AgentRun.id.in_(run_ids)))
                ).scalars()
            }
    from app.agent.bridge.session_runner import has_active_run

    normalize_steps = not has_active_run(str(conversation_id))
    result: list[MessageOut] = []
    for kind, value in page:
        if kind == "summary":
            result.append(_branch_summary_out(conversation_id, value))
            continue
        row = rows.get(value)
        if row is None:
            # 分支路径引用的 DB 消息已被删除（如旧版编辑清理），跳过而不是报错。
            continue
        result.append(
            _message_out(
                row,
                runs.get(row.agent_run_id) if row.agent_run_id else None,
                normalize_running_steps=normalize_steps,
            )
        )
    return result


async def latest_branch_message(
    db: AsyncSession,
    workspace_root: str | Path | None,
    conversation_id: uuid.UUID,
    role: str,
) -> Message | None:
    """返回当前分支上最后一条指定角色的 DB 消息；无会话树或未关联时返回 ``None``。"""
    store = _load_session_store(conversation_id, workspace_root)
    if store is None:
        return None
    links = _db_message_links(store)
    for entry in reversed(store.tree.get_branch()):
        message_id = _entry_db_message_id(entry)
        if message_id is None and entry.kind == "message":
            message_id = links.get(entry.id)
        if message_id is None:
            continue
        message = await db.get(Message, message_id)
        if (
            message is not None
            and message.conversation_id == conversation_id
            and message.role == role
        ):
            return message
    return None


async def latest_branch_user_message(
    db: AsyncSession,
    workspace_root: str | Path | None,
    conversation_id: uuid.UUID,
) -> Message | None:
    """返回当前分支上最后一条用户消息；无会话树或未关联时返回 ``None``。"""
    return await latest_branch_message(db, workspace_root, conversation_id, MessageRole.USER.value)


async def branch_message_ids(
    db: AsyncSession,
    workspace_root: str | Path | None,
    conversation_id: uuid.UUID,
) -> list[uuid.UUID] | None:
    """返回当前分支展示的 DB 消息 ID（按分支顺序）；无会话树时返回 ``None``。"""
    store = _load_session_store(conversation_id, workspace_root)
    if store is None:
        return None
    items = _branch_display_items(store, conversation_id)
    if not items:
        return None
    items = await _prepend_legacy_prefix(db, conversation_id, items)
    return [value for kind, value in items if kind == "db"]


async def branch_messages_after(
    db: AsyncSession,
    workspace_root: str | Path | None,
    conversation_id: uuid.UUID,
    target: Message,
) -> list[uuid.UUID] | None:
    """列出 ``target`` 所在分支上位于其后的 DB 消息 ID。

    返回 ``None`` 表示会话树缺失，调用方可回退为按时间清理。目标不在当前
    活跃分支时，沿其所属分支计算后续消息，绝不回退到全表时间戳删除，避免
    编辑/重生成一个分支时误删其他分支的 DB 记录（R4-P1-5）。
    """
    store = _load_session_store(conversation_id, workspace_root)
    if store is None:
        return None
    links = _db_message_links(store)
    branch_db_ids = [
        value for kind, value in _branch_display_items(store, conversation_id) if kind == "db"
    ]
    if target.id in branch_db_ids:
        # 目标在当前分支（按整树 db_message_link 归位后的逻辑顺序）：
        # 只清理当前分支上严格位于 target 之后的消息，既避免 follow_up 中
        # 后置的祖先 link 误删前轮回答，也能清理切分支到助手节点后的旧回答。
        idx = branch_db_ids.index(target.id)
        return branch_db_ids[idx + 1 :]
    # 目标不在当前分支：优先按消息节点自身（直写 metadata 或整树 link 反查）
    # 在整棵树中定位，再清理该节点子树里的 DB 消息，绝不回退全表时间戳删除。
    target_entry = next(
        (
            entry
            for entry in store.tree.entries
            if entry.kind == "message"
            and (_entry_db_message_id(entry) == target.id or links.get(entry.id) == target.id)
        ),
        None,
    ) or next(
        (entry for entry in store.tree.entries if _entry_db_message_id(entry) == target.id),
        None,
    )
    if target_entry is not None:
        return _descendant_db_message_ids(store, target_entry.id, exclude=target.id, links=links)
    # 目标未写入会话树：只有树建立之前的旧消息才能确定位于分支之前。
    first_db_id = branch_db_ids[0] if branch_db_ids else None
    first_row = await db.get(Message, first_db_id) if first_db_id is not None else None
    if (
        first_row is not None
        and target.created_at is not None
        and first_row.created_at is not None
        and target.created_at >= first_row.created_at
    ):
        # 无法确定目标在分支中的位置：保守地不清理任何分支消息。
        return []
    return [message_id for message_id in branch_db_ids if message_id != target.id]


def _descendant_db_message_ids(
    store: JsonlSessionStore,
    root_entry_id: str,
    *,
    exclude: uuid.UUID,
    links: dict[str, uuid.UUID] | None = None,
) -> list[uuid.UUID]:
    """列出 ``root_entry_id`` 子树（不含自身）关联的 DB 消息 ID，按首次出现去重。"""
    links_map = links if links is not None else _db_message_links(store)
    entry_ids = {entry.id for entry in store.tree.entries}
    children: dict[str, list[SessionEntry]] = {}
    for entry in store.tree.entries:
        if entry.parent_id:
            children.setdefault(entry.parent_id, []).append(entry)
    ids: list[uuid.UUID] = []
    seen: set[uuid.UUID] = set()
    stack = list(children.get(root_entry_id, []))
    while stack:
        entry = stack.pop()
        message_id: uuid.UUID | None = None
        if entry.kind == "message":
            message_id = _entry_db_message_id(entry) or links_map.get(entry.id)
        elif entry.kind == "custom" and entry.payload.get("type") == "db_message_link":
            linked_entry_id = str(entry.payload.get("entry_id") or "")
            # 若目标 message 节点存在于树中（如 follow_up 中后置的祖先 link），
            # 归属由目标节点所属子树决定，不得在此误当成当前子树的后续消息。
            if not linked_entry_id or linked_entry_id not in entry_ids:
                message_id = _entry_db_message_id(entry)
        else:
            message_id = _entry_db_message_id(entry)
        if message_id is not None and message_id != exclude and message_id not in seen:
            seen.add(message_id)
            ids.append(message_id)
        stack.extend(children.get(entry.id, []))
    return ids


async def _prepend_legacy_prefix(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    items: list[tuple[str, Any]],
) -> list[tuple[str, Any]]:
    """把会话树建立之前的历史 DB 消息补到分支视图最前面。

    旧会话首次生成 JSONL 时只会把最近窗口的消息写入树，更早的 DB 历史没有
    节点关联。若严格只显示分支节点，用户升级后会“丢失”全部旧消息；这里以
    分支首个已关联消息为水位，把时间上更早的 DB 消息按原顺序补回。
    """
    first_db_id = next((value for kind, value in items if kind == "db"), None)
    linked = {value for kind, value in items if kind == "db"}
    if first_db_id is None:
        # 分支视图只剩摘要节点（旧 JSONL 未记录 message 关联）：摘要生成前的
        # 全部 DB 历史都必须补回，不能因为生成 branch_summary 而整段隐藏。
        older_ids = (
            await db.execute(
                select(Message.id)
                .where(Message.conversation_id == conversation_id)
                .order_by(Message.created_at.asc(), Message.id.asc())
            )
        ).scalars()
        return [("db", message_id) for message_id in older_ids if message_id not in linked] + items
    first_row = await db.get(Message, first_db_id)
    if first_row is None:
        return items
    older_ids = (
        await db.execute(
            select(Message.id)
            .where(
                Message.conversation_id == conversation_id,
                or_(
                    Message.created_at < first_row.created_at,
                    and_(
                        Message.created_at == first_row.created_at,
                        Message.id < first_row.id,
                    ),
                ),
            )
            .order_by(Message.created_at.asc(), Message.id.asc())
        )
    ).scalars()
    prefix = [("db", message_id) for message_id in older_ids if message_id not in linked]
    return prefix + items


async def list_messages(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    *,
    limit: int = 200,
    before: uuid.UUID | None = None,
) -> list[MessageOut]:
    """会话消息列表，按时间升序返回。

    游标分页（CR-18）：不给 ``before`` 时返回**最新** ``limit`` 条（长会话
    截断时保留最近上下文）；给 ``before`` 时返回该消息之前的一页。

    分支视图：会话存在 JSONL 会话树时，只返回**当前分支路径**上的消息，并在
    原位置插入 ``branch_summary`` 摘要伪消息；否则（旧会话/无树）退回按 DB
    时间排序的全量视图。游标可以是 DB 消息 id 或摘要伪消息 id。
    """
    conversation = await db.get(Conversation, conversation_id)
    if conversation is None or conversation.workspace_id != workspace_id:
        raise NotFoundError("conversation_not_found", f"conversation {conversation_id} not found")
    page_limit = max(1, min(limit, 200))
    workspace = await db.get(Workspace, workspace_id)
    store = _load_session_store(
        conversation_id, workspace.root_path if workspace is not None else None
    )
    if store is not None:
        items = _branch_display_items(store, conversation_id)
        if items:
            items = await _prepend_legacy_prefix(db, conversation_id, items)
            return await _list_branch_messages(
                db, conversation_id, items, limit=page_limit, before=before
            )
    statement = select(Message).where(Message.conversation_id == conversation_id)
    if before is not None:
        cursor = await db.get(Message, before)
        if cursor is not None and cursor.conversation_id == conversation_id:
            statement = statement.where(
                or_(
                    Message.created_at < cursor.created_at,
                    and_(
                        Message.created_at == cursor.created_at,
                        Message.id < cursor.id,
                    ),
                )
            )
    rows = list(
        (
            await db.execute(
                statement.order_by(Message.created_at.desc(), Message.id.desc()).limit(page_limit)
            )
        ).scalars()
    )
    rows.reverse()
    run_ids = [item.agent_run_id for item in rows if item.agent_run_id is not None]
    runs: dict[uuid.UUID, AgentRun] = {}
    if run_ids:
        runs = {
            run.id: run
            for run in (
                await db.execute(select(AgentRun).where(AgentRun.id.in_(run_ids)))
            ).scalars()
        }
    from app.agent.bridge.session_runner import has_active_run

    normalize_steps = not has_active_run(str(conversation_id))
    return [
        _message_out(
            item,
            runs.get(item.agent_run_id) if item.agent_run_id else None,
            normalize_running_steps=normalize_steps,
        )
        for item in rows
    ]


def clip_preview(text: Any, limit: int) -> str:
    """把任意文本压成单行预览，超长时保留 ``…`` 标记（会话树与轨迹投影共用）。"""
    cleaned = " ".join(str(text or "").split())
    if len(cleaned) <= limit:
        return cleaned
    return cleaned[: max(0, limit - 1)] + "…"
