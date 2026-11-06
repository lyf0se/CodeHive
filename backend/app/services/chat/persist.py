"""会话持久化：消息落库与会话 CRUD / 插话 / 历史裁剪。

由 ``app/services/chat_service.py`` 纯移动拆分而来（CR-01/F3）；
依赖方向：types。
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import interjections
from app.ai.runtime import current as current_ai
from app.core.config import settings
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
    ConversationOut,
    MessageOut,
)

from .types import (
    HISTORY_ITEM_CHARS,
    HISTORY_MESSAGES,
    HISTORY_TOTAL_CHARS,
    _changed_files_out,
)

logger = logging.getLogger(__name__)

def trim_history(rows: list[Any]) -> list[dict[str, str]]:
    """把历史消息裁剪成可直接拼进 prompt 的最近几轮。

    rows 按时间从旧到新；保留最新的消息，按字符预算丢弃更早的，
    并保证序列以 user 开头（模型对 assistant 开头的对话不稳定）。
    """
    kept: list[dict[str, str]] = []
    budget = HISTORY_TOTAL_CHARS
    for row in reversed(rows[-HISTORY_MESSAGES:]):
        content = str(getattr(row, "content", "") or "").strip()
        if not content:
            continue
        content = content[:HISTORY_ITEM_CHARS]
        if len(content) > budget:
            content = content[:budget]
        if not content:
            break
        kept.append({"role": str(getattr(row, "role", "user")), "content": content})
        budget -= len(content)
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
    conversation = Conversation(
        workspace_id=workspace.id,
        title=payload.message.strip()[:60] or "新会话",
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
    changed_files: list[dict[str, str]] | None = None,
) -> Message:
    # H2 收口 6（docs/65）：feature flag 分支。默认 False = 现有 persist 直写，
    # 下面的默认路径**逐行行为不变**；True = 不直接插 Message 行，改由 ledger
    # 投影（MessageProjector.project）生成 messages 行，与 persist 互斥、不双写。
    if settings.chat_ledger_projection_writer:
        projected = await _save_assistant_via_projection(
            db,
            conversation_id,
            content,
            citations,
            stats,
            steps=steps,
            todos=todos,
            changed_files=changed_files,
        )
        if projected is not None:
            return projected
        # 投影路径不可用（缺少用户消息 / ledger 写入失败）时落回默认直插，
        # 保证消息不丢；这仍是单一写入，不会与投影产生双写。

    assistant_message = Message(
        conversation_id=conversation_id,
        role=MessageRole.ASSISTANT.value,
        content=content,
        citations=[citation.model_dump() for citation in citations],
        steps=steps or [],
        todos=todos or [],
        changed_files=changed_files or [],
        # CR-09/Phase 4：把本轮真实用量落到消息上，供 /metrics/usage 聚合。
        tokens_in=int((stats or {}).get("tokens_in", 0) or 0),
        tokens_out=int((stats or {}).get("tokens_out", 0) or 0),
    )
    db.add(assistant_message)
    conversation = await db.get(Conversation, conversation_id)
    if conversation is not None:
        conversation.updated_at = datetime.now(timezone.utc)
        if stats:
            conversation.context_stats = stats
    await db.commit()
    await db.refresh(assistant_message)
    return assistant_message


async def _save_assistant_via_projection(
    db: AsyncSession,
    conversation_id: uuid.UUID,
    content: str,
    citations: list[Citation],
    stats: dict[str, int] | None = None,
    *,
    steps: list[dict[str, Any]] | None = None,
    todos: list[dict[str, Any]] | None = None,
    changed_files: list[dict[str, str]] | None = None,
) -> Message | None:
    """True 模式下用「ledger 投影」写 assistant 行（docs/65，单一 writer）。

    流程：先 ``record_turn_safely(commit=False)`` 把本轮写成 2 条 session 事件
    （用户消息在 ``prepare_chat`` 已落库，此处事件若尚未写才写），再
    ``MessageProjector.project`` 从 ledger 重放生成 messages 行（用户行按位置
    matched、assistant 行 created）。投影生成行后，在同一事务内补齐事件
    payload 不携带的展示字段（citations / steps / todos / changed_files /
    tokens），使 True 模式与默认 writer 写出的行**字段一致**。

    返回新写入/匹配到的 assistant ``Message``（供上游 ``message.id`` 使用）；
    无法对齐（无用户消息 / ledger 写入失败）时返回 ``None``，由调用方落回默认
    直插。实体插入只由 projector 完成一次，故不存在双写。
    """
    from app.harness.messages_projection import MessageProjector

    from .ledger_hook import record_turn_safely

    conversation = await db.get(Conversation, conversation_id)
    if conversation is None:
        return None
    user_row = (
        await db.execute(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.role == MessageRole.USER.value,
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if user_row is None:
        # 没有用户消息时无法按位置对齐投影（会凭空造出 user 行）；落回默认直插。
        return None

    recorded = await record_turn_safely(
        db,
        conversation_id=conversation_id,
        workspace_id=conversation.workspace_id,
        question=user_row.content or "",
        answer=content,
        question_message_id=user_row.id,
        commit=False,
    )
    if not recorded:
        # ledger 不可用：不写投影、不留半轮事件，交回默认直插兜底。
        return None

    # 用「用户行的 created_at」作投影基准时间，使新建的 assistant 行与用户行
    # 落在同一时钟坐标系内（避免应用时钟与 DB 时钟偏差导致行序错乱）。
    await MessageProjector(db).project(
        str(conversation_id), created_at=user_row.created_at
    )

    assistant_row = (
        await db.execute(
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.role == MessageRole.ASSISTANT.value,
            )
            .order_by(Message.created_at.desc(), Message.id.desc())
            .limit(1)
        )
    ).scalar_one_or_none()
    if assistant_row is None:
        return None

    # 事件 payload 目前只带 text，projector 不重建这些展示字段；此处同事务补齐，
    # 与默认 writer 的字段保持一致（仍是 projector 的一次 INSERT，不是双写）。
    assistant_row.citations = [citation.model_dump() for citation in citations]
    assistant_row.steps = steps or []
    assistant_row.todos = todos or []
    assistant_row.changed_files = changed_files or []
    assistant_row.tokens_in = int((stats or {}).get("tokens_in", 0) or 0)
    assistant_row.tokens_out = int((stats or {}).get("tokens_out", 0) or 0)

    conversation.updated_at = datetime.now(timezone.utc)
    if stats:
        conversation.context_stats = stats

    await db.commit()
    await db.refresh(assistant_row)
    return assistant_row


def _conversation_out(item: Conversation) -> ConversationOut:
    return ConversationOut(
        id=item.id,
        title=item.title,
        goal=getattr(item, "goal", "") or "",
        created_at=item.created_at.isoformat(),
        updated_at=item.updated_at.isoformat(),
        archived_at=item.archived_at.isoformat() if item.archived_at else None,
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
        Conversation.archived_at.is_not(None)
        if archived
        else Conversation.archived_at.is_(None)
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
    conversation = await _conversation_for_workspace(
        db, workspace_id, conversation_id
    )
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
    return _conversation_out(conversation)


async def delete_conversation(
    db: AsyncSession, workspace_id: uuid.UUID, conversation_id: uuid.UUID
) -> None:
    conversation = await _conversation_for_workspace(db, workspace_id, conversation_id)
    if conversation.archived_at is None:
        raise ConflictError(
            "conversation_not_archived", "archive the conversation before deleting it"
        )
    await db.delete(conversation)
    await db.commit()


async def conversation_context(
    db: AsyncSession, workspace_id: uuid.UUID, conversation_id: uuid.UUID
) -> ContextStatsOut:
    from app.ai import model_directory

    conversation = await _conversation_for_workspace(db, workspace_id, conversation_id)
    stats = dict(conversation.context_stats or {})
    used = int(stats.pop("total", 0) or 0)
    return ContextStatsOut(
        conversation_id=conversation.id,
        model=current_ai().llm_model,
        # CR·模型配置：优先用模型目录登记的上下文长度，回退全局默认。
        limit=await model_directory.effective_context_window(db),
        used=used,
        # CR-09：token 用量（工具循环 + 最终回答，实际计费口径）。
        tokens_in=int(stats.pop("tokens_in", 0) or 0),
        tokens_out=int(stats.pop("tokens_out", 0) or 0),
        breakdown={key: int(value or 0) for key, value in stats.items()},
        updated_at=conversation.updated_at.isoformat(),
    )


async def purge_archived_conversations(
    db: AsyncSession, workspace_id: uuid.UUID, older_than_days: int = 30
) -> int:
    cutoff = datetime.now(timezone.utc) - timedelta(days=max(1, older_than_days))
    result = await db.execute(
        delete(Conversation).where(
            Conversation.workspace_id == workspace_id,
            Conversation.archived_at.is_not(None),
            Conversation.archived_at < cutoff,
        )
    )
    await db.commit()
    return int(result.rowcount or 0)


async def _conversation_for_workspace(
    db: AsyncSession, workspace_id: uuid.UUID, conversation_id: uuid.UUID
) -> Conversation:
    conversation = await db.get(Conversation, conversation_id)
    if conversation is None or conversation.workspace_id != workspace_id:
        raise NotFoundError(
            "conversation_not_found", f"conversation {conversation_id} not found"
        )
    return conversation


async def interject(
    db: AsyncSession,
    workspace: Workspace,
    conversation_id: uuid.UUID,
    text: str,
) -> Message:
    """把用户插话加入运行中的工具循环，并作为 user 消息落库。"""
    text = text.strip()
    if not text:
        raise AppError(400, "empty_message", "插话内容不能为空")
    conversation = await _conversation_for_workspace(db, workspace.id, conversation_id)
    if not interjections.push(str(conversation.id), text):
        raise ConflictError("no_active_stream", "当前没有可插话的回答")
    message = Message(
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
    游标用消息 id 解析出 ``(created_at, id)`` 元组比较——同秒写入的消息
    不会跳漏或重复。
    """
    conversation = await db.get(Conversation, conversation_id)
    if conversation is None or conversation.workspace_id != workspace_id:
        raise NotFoundError(
            "conversation_not_found", f"conversation {conversation_id} not found"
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
                statement.order_by(
                    Message.created_at.desc(), Message.id.desc()
                ).limit(max(1, min(limit, 200)))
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
    result: list[MessageOut] = []
    for item in rows:
        run = runs.get(item.agent_run_id) if item.agent_run_id else None
        changed = _run_changed_files(run) if run is not None else []
        if not changed:
            changed = _changed_files_out(item.changed_files)
        result.append(
            MessageOut(
                id=item.id,
                role=item.role,
                content=item.content,
                citations=[Citation(**citation) for citation in item.citations or []],
                steps=item.steps or [],
                todos=item.todos or [],
                changed_files=changed,
                agent_run_id=item.agent_run_id,
                run_status=run.status if run is not None else None,
                created_at=item.created_at.isoformat(),
            )
        )
    return result
