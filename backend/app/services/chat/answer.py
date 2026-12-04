"""非流式回答入口：复用极简 Harness 桥接层执行并返回结构化 ChatResponse。"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.bridge.chat_adapter import run_chat_once
from app.agent.bridge.session_runner import reserve_conversation_run
from app.models.workspace import Workspace
from app.schemas.chat import ChatRequest, ChatResponse, Citation

from .prepare import prepare_chat
from .types import PreparedChat, _changed_files_out


async def answer_question(
    db: AsyncSession, workspace: Workspace, payload: ChatRequest
) -> ChatResponse:
    """非流式回答；与分支切换等写操作共用会话级运行占位，全程互斥。"""
    if payload.conversation_id is None:
        # 新会话的 ID 由 prepare_chat 创建后才可知：先完成建会话/落用户消息，
        # 再在 run_chat_once 的整个执行期间占位，避免切分支等写操作与运行交错
        # （R4-P1-4）。
        prepared = await prepare_chat(db, workspace, payload)
        async with reserve_conversation_run(str(prepared.conversation_id)):
            return await _answer_prepared(prepared)
    # 与 POST /chat/stream 及分支切换共用同一占位：写 DB/运行期间互斥。
    async with reserve_conversation_run(str(payload.conversation_id)):
        prepared = await prepare_chat(db, workspace, payload)
        return await _answer_prepared(prepared)


async def _answer_prepared(prepared: PreparedChat) -> ChatResponse:
    result = await run_chat_once(prepared)
    citations = [
        c if isinstance(c, Citation) else Citation(**c) for c in (result.get("citations") or [])
    ]
    return ChatResponse(
        conversation_id=prepared.conversation_id,
        message_id=result.get("message_id") or None,
        content=str(result.get("content") or ""),
        citations=citations,
        unverified_refs=list(result.get("unverified_refs") or []),
        injection_warnings=prepared.injection_warnings,
        skill=prepared.skill,
        changed_files=_changed_files_out(result.get("changed_files") or []),
    )
