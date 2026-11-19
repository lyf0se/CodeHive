from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import BaseModel, Field
from fastapi.responses import StreamingResponse
from app.services.chat import session_runner
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import interactions
from app.core.db import get_db
from app.schemas.chat import (
    ChatRequest,
    ChatResponse,
    ContextStatsOut,
    ArchivedPurgeOut,
    ConversationOut,
    ConversationUpdate,
    InterjectRequest,
    MessageOut,
)
from app.services import chat_service, workspace_service
from app.services import ai_settings_service


class InteractionDecision(BaseModel):
    approved: bool | None = None
    answer: str | None = None

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["chat"])


def format_sse(event: str, payload: dict[str, Any], seq: int | str | None = None) -> str:
    """One Server-Sent Event frame. Data is single-line JSON with optional id."""
    id_part = f"id: {seq}\n" if seq is not None else ""
    return f"{id_part}event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.post("/chat", response_model=ChatResponse)
async def chat(
    workspace_id: uuid.UUID,
    payload: ChatRequest,
    db: AsyncSession = Depends(get_db),
) -> ChatResponse:
    # CR-14：多 worker 下先对齐 AI 配置（TTL 抽查，命中缓存时零额外开销）。
    await ai_settings_service.ensure_current(db)
    workspace = await workspace_service.get_workspace(db, workspace_id)
    return await chat_service.answer_question(db, workspace, payload)


@router.post("/chat/stream")
async def chat_stream(
    workspace_id: uuid.UUID,
    payload: ChatRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    await ai_settings_service.ensure_current(db)
    workspace = await workspace_service.get_workspace(db, workspace_id)
    prepared = await chat_service.prepare_chat(db, workspace, payload)

    header_last_id = request.headers.get("last-event-id") or request.headers.get("Last-Event-ID")
    last_event_id: int | None = None
    if header_last_id and header_last_id.isdigit():
        last_event_id = int(header_last_id)

    run = await session_runner.get_or_start_run(prepared)

    async def events() -> AsyncIterator[str]:
        async for seq, event, data in session_runner.subscribe_run(run, last_event_id=last_event_id):
            yield format_sse(event, data, seq=seq)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.post("/conversations/{conversation_id}/abort")
async def abort_conversation(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
) -> dict[str, bool]:
    aborted = await session_runner.abort_run(str(conversation_id))
    return {"aborted": aborted}


@router.get("/conversations", response_model=list[ConversationOut])
async def conversations(
    workspace_id: uuid.UUID,
    archived: bool = False,
    q: str = "",
    limit: int = 50,
    offset: int = 0,
    db: AsyncSession = Depends(get_db),
) -> list[ConversationOut]:
    await workspace_service.get_workspace(db, workspace_id)
    return await chat_service.list_conversations(
        db, workspace_id, archived, q, limit, offset
    )


@router.patch("/conversations/{conversation_id}", response_model=ConversationOut)
async def rename_conversation(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    payload: ConversationUpdate,
    db: AsyncSession = Depends(get_db),
) -> ConversationOut:
    await workspace_service.get_workspace(db, workspace_id)
    return await chat_service.rename_conversation(
        db, workspace_id, conversation_id, payload.title
    )


class ArchiveRequest(BaseModel):
    archived: bool = True


@router.post(
    "/conversations/{conversation_id}/archive", response_model=ConversationOut
)
async def archive_conversation(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    payload: ArchiveRequest,
    db: AsyncSession = Depends(get_db),
) -> ConversationOut:
    await workspace_service.get_workspace(db, workspace_id)
    return await chat_service.set_conversation_archived(
        db, workspace_id, conversation_id, payload.archived
    )


class GoalRequest(BaseModel):
    goal: str = Field(default="", max_length=2000)


class FeedbackRequest(BaseModel):
    conversation_id: uuid.UUID | None = None
    message: str = Field(min_length=1, max_length=4000)
    rating: str = Field(default="", max_length=32)


@router.post("/conversations/{conversation_id}/compact")
async def compact_conversation_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """把较早的对话压缩成摘要（写回 summary / summary_count）。"""
    await workspace_service.get_workspace(db, workspace_id)
    return await chat_service.compact_conversation(db, workspace_id, conversation_id)


@router.get("/conversations/{conversation_id}/export")
async def export_conversation_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    fmt: str = Query(default="md"),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """导出整段对话（md 或 json）。"""
    await workspace_service.get_workspace(db, workspace_id)
    content, media_type = await chat_service.export_conversation(
        db, workspace_id, conversation_id, fmt=fmt
    )
    return Response(
        content=content,
        media_type=f"{media_type}; charset=utf-8",
        headers={
            "Content-Disposition": f'attachment; filename="conversation-{conversation_id}.{fmt}"'
        },
    )


@router.put("/conversations/{conversation_id}/goal", response_model=ConversationOut)
async def set_goal_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    payload: GoalRequest,
    db: AsyncSession = Depends(get_db),
) -> ConversationOut:
    await workspace_service.get_workspace(db, workspace_id)
    conversation = await chat_service.set_conversation_goal(
        db, workspace_id, conversation_id, payload.goal
    )
    return chat_service._conversation_out(conversation)


@router.post("/feedback", status_code=201)
async def feedback_route(
    workspace_id: uuid.UUID,
    payload: FeedbackRequest,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """记录一条会话反馈（追加到 .codehive/feedback.jsonl）。"""
    path = await chat_service.record_feedback(
        db,
        workspace_id,
        payload.conversation_id,
        message=payload.message,
        rating=payload.rating,
    )
    return {"ok": True, "path": str(path)}


class ForkRequest(BaseModel):
    message_id: uuid.UUID | None = None


@router.post("/conversations/{conversation_id}/fork", response_model=ConversationOut)
async def fork_conversation_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    payload: ForkRequest | None = None,
    db: AsyncSession = Depends(get_db),
) -> ConversationOut:
    """把会话（或到某条消息为止）复制成新会话，用于从该点探索另一条路。"""
    await workspace_service.get_workspace(db, workspace_id)
    forked = await chat_service.fork_conversation(
        db, workspace_id, conversation_id, message_id=payload.message_id if payload else None
    )
    return chat_service._conversation_out(forked)


@router.delete("/conversations/archived", response_model=ArchivedPurgeOut)
async def purge_archived(
    workspace_id: uuid.UUID,
    older_than_days: int = 30,
    db: AsyncSession = Depends(get_db),
) -> ArchivedPurgeOut:
    """清理超过保留期的归档会话（默认 30 天）。"""
    await workspace_service.get_workspace(db, workspace_id)
    deleted = await chat_service.purge_archived_conversations(
        db, workspace_id, older_than_days
    )
    return ArchivedPurgeOut(deleted=deleted)


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> None:
    await workspace_service.get_workspace(db, workspace_id)
    await chat_service.delete_conversation(db, workspace_id, conversation_id)


@router.get(
    "/conversations/{conversation_id}/context", response_model=ContextStatsOut
)
async def conversation_context(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> ContextStatsOut:
    await workspace_service.get_workspace(db, workspace_id)
    return await chat_service.conversation_context(db, workspace_id, conversation_id)


@router.get(
    "/conversations/{conversation_id}/messages",
    response_model=list[MessageOut],
)
async def messages(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    limit: int = 200,
    before: uuid.UUID | None = None,
    db: AsyncSession = Depends(get_db),
) -> list[MessageOut]:
    """消息列表；游标分页（CR-18）：``before`` 传当前已知最老一条的 id。"""
    await workspace_service.get_workspace(db, workspace_id)
    return await chat_service.list_messages(
        db, workspace_id, conversation_id, limit=limit, before=before
    )


@router.post("/chat/interject")
async def interject(
    workspace_id: uuid.UUID,
    payload: InterjectRequest,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """在运行中的工具循环里插入一条用户消息；没有活跃循环时返回 409。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    message = await chat_service.interject(
        db, workspace, payload.conversation_id, payload.message.strip()
    )
    return {"ok": True, "message_id": str(message.id)}


@router.post("/chat/interactions/{interaction_id}")
async def resolve_interaction(
    workspace_id: uuid.UUID,
    interaction_id: str,
    payload: InteractionDecision,
) -> dict[str, bool]:
    """前端回传工具审批或 ask_user 的回答。"""
    ok = interactions.resolve(interaction_id, payload.approved, payload.answer)
    return {"ok": ok}


@router.get("/conversations/{conversation_id}/checkpoints")
async def list_checkpoints_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    """列出当前会话的所有工作区检查点。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    from app.services import checkpoint_service
    from pathlib import Path
    return checkpoint_service.list_checkpoints(Path(workspace.root_path), str(conversation_id))


@router.post("/conversations/{conversation_id}/checkpoints/{checkpoint_id}/restore")
async def restore_checkpoint_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    checkpoint_id: str,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """一键回滚工作区文件至指定检查点。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    from app.services import checkpoint_service
    from pathlib import Path
    try:
        restored = checkpoint_service.restore_checkpoint(
            Path(workspace.root_path), str(conversation_id), checkpoint_id
        )
        return {"ok": True, "restored_files": restored, "checkpoint_id": checkpoint_id}
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc))
