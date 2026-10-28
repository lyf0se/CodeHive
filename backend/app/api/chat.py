from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.schemas.chat import ChatRequest, ChatResponse, ConversationOut, MessageOut
from app.services import chat_service, workspace_service

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["chat"])


@router.post("/chat", response_model=ChatResponse)
async def chat(
    workspace_id: uuid.UUID,
    payload: ChatRequest,
    db: AsyncSession = Depends(get_db),
) -> ChatResponse:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    return await chat_service.answer_question(db, workspace, payload)


@router.get("/conversations", response_model=list[ConversationOut])
async def conversations(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> list[ConversationOut]:
    await workspace_service.get_workspace(db, workspace_id)
    return await chat_service.list_conversations(db, workspace_id)


@router.get(
    "/conversations/{conversation_id}/messages",
    response_model=list[MessageOut],
)
async def messages(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> list[MessageOut]:
    await workspace_service.get_workspace(db, workspace_id)
    return await chat_service.list_messages(db, workspace_id, conversation_id)
