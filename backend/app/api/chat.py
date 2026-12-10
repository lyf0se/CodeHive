from __future__ import annotations

import json
import re
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.compaction.plan_transition import build_execute_plan_prompt, extract_plan_todos
from app.agent.session.store import JsonlSessionStore, default_session_file
from app.core.db import get_db
from app.core.errors import AppError
from app.agent.extensions.builtin.approval import get_session_approvals
from app.agent.extensions.ui_bridge import get_ui_bridge
from app.models.chat import Message
from app.models.enums import MessageRole
from app.schemas.chat import (
    ApprovePlanRequest,
    ArchivedPurgeOut,
    BranchOut,
    BranchRequest,
    ChatAttachmentOut,
    ChatAttachmentUploadIn,
    ChatRequest,
    ChatResponse,
    ContextStatsOut,
    ConversationModelUpdate,
    ConversationOut,
    ConversationTraceOut,
    ConversationUpdate,
    InterjectRequest,
    MessageOut,
    TreeEntryOut,
    WorktreeEnableRequest,
    WorktreeMergeRequest,
)
from app.services import (
    ai_settings_service,
    chat_service,
    checkpoint_service,
    workspace_service,
    worktree_session,
)
from app.services.chat import attachments as chat_attachments
from app.services.chat import session_runner
from app.services.chat.persist import (
    _branch_display_items,
    _load_session_store,
    latest_branch_message,
)
from app.services.execution_root import resolve_execution_root


class InteractionDecision(BaseModel):
    approved: bool | None = None
    answer: str | None = None
    scope: Literal["once", "session"] | None = None


class RestoreCheckpointRequest(BaseModel):
    """检查点回滚可选参数：指定 paths 时仅回滚对应文件。"""

    paths: list[str] | None = None


router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["chat"])

_SSE_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


class NodeLabelRequest(BaseModel):
    """设置节点书签；空字符串表示清除。"""

    label: str = Field(default="", max_length=100)


class SessionInfoRequest(BaseModel):
    """写入命名节点（会话/里程碑）。"""

    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    parent_entry_id: str | None = Field(default=None, max_length=64)


class TreeEntryV3Out(TreeEntryOut):
    """在既有树节点契约上补充 label、session_info、message_id 与 is_tool_turn（向后兼容新增字段）。"""

    label: str = ""
    session_info: dict[str, str] | None = None
    message_id: str | None = None
    is_tool_turn: bool = False


class ConversationTreeV3Out(BaseModel):
    """带节点书签/命名节点的会话树输出。"""

    active_entry_id: str | None = None
    nodes: list[TreeEntryV3Out] = Field(default_factory=list)


def _open_session_store(
    conversation_id: uuid.UUID,
    workspace: Any,
    *,
    create: bool = False,
) -> JsonlSessionStore | None:
    """加载（或按需创建）会话 JSONL 存储；路径与树服务保持一致。"""
    root = Path(workspace.root_path).resolve() if workspace.root_path else None
    path = default_session_file(str(conversation_id), workspace_root=root)
    if not create and (not path.is_file() or path.stat().st_size <= 0):
        return None
    return JsonlSessionStore(
        path,
        session_id=str(conversation_id),
        conversation_id=str(conversation_id),
        workspace_id=str(workspace.id),
    )


async def _node_session_store(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    *,
    create: bool = False,
) -> JsonlSessionStore:
    """校验工作区/会话归属后返回会话树存储。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    await chat_service._conversation_for_workspace(db, workspace.id, conversation_id)
    store = _open_session_store(conversation_id, workspace, create=create)
    if store is None:
        raise AppError(404, "session_not_found", "会话树尚未创建")
    return store


def _safe_export_filename(conversation_id: uuid.UUID, fmt: str) -> str:
    """生成 Content-Disposition 文件名：仅保留安全 ASCII 字符，防止头注入。"""
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", f"conversation-{conversation_id}").strip("-._")
    suffix = re.sub(r"[^a-z0-9]+", "", fmt.lower()) or "txt"
    return f"{base or 'conversation'}.{suffix}"


def format_sse(event: str, payload: dict[str, Any], seq: int | str | None = None) -> str:
    """One Server-Sent Event frame. Data is single-line JSON with optional id."""
    id_part = f"id: {seq}\n" if seq is not None else ""
    return f"{id_part}event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


def _resolve_last_event_id(request: Request, *, after_seq: int | None = None) -> int | None:
    """从显式查询参数或请求头 `Last-Event-ID` 解析重连起始序号。"""
    if after_seq is not None:
        return after_seq
    header_last_id = request.headers.get("last-event-id") or request.headers.get("Last-Event-ID")
    if header_last_id:
        cleaned = header_last_id.strip()
        if cleaned.isdigit():
            return int(cleaned)
    return None


def _sse_streaming_response(
    run: session_runner.SessionRun, *, last_event_id: int | None = None
) -> StreamingResponse:
    """将 SessionRun 订阅封装为标准 SSE StreamingResponse。"""

    async def events() -> AsyncIterator[str]:
        async for seq, event, data in session_runner.subscribe_run(
            run, last_event_id=last_event_id
        ):
            yield format_sse(event, data, seq=seq)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


def _empty_sse_response() -> StreamingResponse:
    """无活跃或未追平事件时立即结束的空 SSE 流响应。"""

    async def empty_events() -> AsyncIterator[str]:
        if False:
            yield ""

    return StreamingResponse(
        empty_events(),
        media_type="text/event-stream",
        headers=_SSE_HEADERS,
    )


@router.post("/chat/attachments", response_model=ChatAttachmentOut)
async def upload_chat_attachment(
    workspace_id: uuid.UUID,
    payload: ChatAttachmentUploadIn,
    db: AsyncSession = Depends(get_db),
) -> ChatAttachmentOut:
    """校验并持久化上传的对话多模态图片附件。"""
    await workspace_service.get_workspace(db, workspace_id)
    saved = chat_attachments.save_attachment(
        workspace_id,
        name=payload.name,
        mime_type=payload.mime_type,
        data_url=payload.data_url,
    )
    return ChatAttachmentOut(**saved)


@router.get("/chat/attachments/{attachment_id}")
async def get_chat_attachment(
    workspace_id: uuid.UUID,
    attachment_id: str,
    db: AsyncSession = Depends(get_db),
) -> FileResponse:
    """按工作区与附件 ID 读取对话图片二进制流。"""
    await workspace_service.get_workspace(db, workspace_id)
    path, mime_type, _name = chat_attachments.get_attachment_file(workspace_id, attachment_id)
    return FileResponse(
        path,
        media_type=mime_type,
        headers={"Cache-Control": "private, max-age=3600"},
    )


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
    if payload.conversation_id is not None:
        conv_key = str(payload.conversation_id)
        existing = session_runner.get_run(conv_key)
        if existing is not None and not existing.finished:
            last_event_id = _resolve_last_event_id(request)
            if last_event_id is not None:
                return _sse_streaming_response(existing, last_event_id=last_event_id)
        async with session_runner.reserve_conversation_run(conv_key):
            prepared = await chat_service.prepare_chat(db, workspace, payload)
            run = await session_runner.get_or_start_run(prepared)
        return _sse_streaming_response(run, last_event_id=None)

    prepared = await chat_service.prepare_chat(db, workspace, payload)
    run = await session_runner.get_or_start_run(prepared)
    return _sse_streaming_response(run, last_event_id=None)


@router.get("/conversations/{conversation_id}/status")
async def conversation_status(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """查询会话后台运行状态、挂起交互卡片、会话级放行规则与执行根目录信息。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    conv_id = str(conversation_id)
    status = session_runner.get_run_status(conv_id)
    exec_root = resolve_execution_root(
        workspace.root_path,
        workspace_id=workspace.id,
        conversation_id=conversation_id,
    )
    return {
        **status,
        "pending_interactions": get_ui_bridge().list_pending(conv_id),
        "session_approval_rules": get_session_approvals().list_rules(conv_id),
        "execution_root": exec_root.to_dict(),
    }


@router.get("/conversations/{conversation_id}/stream")
async def stream_conversation(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    request: Request,
    after_seq: int | None = Query(default=None, ge=0),
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """断线重连后按序号增量订阅已有会话流；无活跃或未追平事件时直接返回空流。"""
    await workspace_service.get_workspace(db, workspace_id)
    last_event_id = _resolve_last_event_id(request, after_seq=after_seq)
    run = session_runner.get_run(str(conversation_id))
    last_seq = run.events[-1][0] if (run and run.events) else 0
    if run is None or (run.finished and last_seq <= (last_event_id or 0)):
        return _empty_sse_response()
    return _sse_streaming_response(run, last_event_id=last_event_id)


@router.get("/conversations/{conversation_id}/tree", response_model=ConversationTreeV3Out)
async def conversation_tree_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> ConversationTreeV3Out:
    """返回会话树的扁平节点列表与当前活跃节点（单次读盘含 label 与 session_info）。"""
    await workspace_service.get_workspace(db, workspace_id)
    payload = await chat_service.conversation_tree(db, workspace_id, conversation_id)
    nodes = [TreeEntryV3Out(**raw_node) for raw_node in payload.get("nodes", [])]
    return ConversationTreeV3Out(
        active_entry_id=payload.get("active_entry_id"),
        nodes=nodes,
    )


@router.post("/conversations/{conversation_id}/branch", response_model=BranchOut)
async def switch_conversation_branch_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    payload: BranchRequest,
    db: AsyncSession = Depends(get_db),
) -> BranchOut:
    """把会话活跃游标切换到指定分支节点，可选生成 branch_summary 摘要。"""
    await workspace_service.get_workspace(db, workspace_id)
    return BranchOut(
        **await chat_service.switch_conversation_branch(
            db,
            workspace_id,
            conversation_id,
            payload.entry_id,
            summary=payload.summary,
        )
    )


@router.put("/conversations/{conversation_id}/entries/{entry_id}/label")
async def set_node_label_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    entry_id: str,
    payload: NodeLabelRequest,
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """设置节点书签；``label`` 为空字符串时等同于清除（运行中会话返回 409）。"""
    from app.agent.bridge import session_runner as bridge_session_runner
    from app.core.errors import ConflictError
    from app.services.chat.tree import RUNNING_CONFLICT_MESSAGE, _conversation_branch_lock

    # 先校验工作区与会话归属再抢锁/判 409，防止跨工作区探测运行态。
    workspace = await workspace_service.get_workspace(db, workspace_id)
    await chat_service._conversation_for_workspace(db, workspace.id, conversation_id)

    conv_key = str(conversation_id)
    async with _conversation_branch_lock(conversation_id):
        if bridge_session_runner.conversation_in_flight(conv_key):
            raise ConflictError("conversation_running", RUNNING_CONFLICT_MESSAGE)
        try:
            async with bridge_session_runner.reserve_conversation_run(conv_key):
                store = await _node_session_store(db, workspace_id, conversation_id)
                try:
                    label = await store.aset_entry_label(entry_id, payload.label)
                except KeyError as exc:
                    raise AppError(404, "entry_not_found", f"entry {entry_id} not found") from exc
                return {"entry_id": entry_id, "label": label}
        except ConflictError as exc:
            if exc.code == "stream_already_running":
                raise ConflictError("conversation_running", RUNNING_CONFLICT_MESSAGE) from exc
            raise


@router.delete("/conversations/{conversation_id}/entries/{entry_id}/label")
async def clear_node_label_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    entry_id: str,
    db: AsyncSession = Depends(get_db),
) -> dict[str, str]:
    """清除节点书签（运行中会话返回 409）。"""
    from app.agent.bridge import session_runner as bridge_session_runner
    from app.core.errors import ConflictError
    from app.services.chat.tree import RUNNING_CONFLICT_MESSAGE, _conversation_branch_lock

    workspace = await workspace_service.get_workspace(db, workspace_id)
    await chat_service._conversation_for_workspace(db, workspace.id, conversation_id)

    conv_key = str(conversation_id)
    async with _conversation_branch_lock(conversation_id):
        if bridge_session_runner.conversation_in_flight(conv_key):
            raise ConflictError("conversation_running", RUNNING_CONFLICT_MESSAGE)
        try:
            async with bridge_session_runner.reserve_conversation_run(conv_key):
                store = await _node_session_store(db, workspace_id, conversation_id)
                try:
                    await store.aset_entry_label(entry_id, "")
                except KeyError as exc:
                    raise AppError(404, "entry_not_found", f"entry {entry_id} not found") from exc
                return {"entry_id": entry_id, "label": ""}
        except ConflictError as exc:
            if exc.code == "stream_already_running":
                raise ConflictError("conversation_running", RUNNING_CONFLICT_MESSAGE) from exc
            raise


@router.post("/conversations/{conversation_id}/session-info", status_code=201)
async def create_session_info_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    payload: SessionInfoRequest,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """写入命名节点（会话/里程碑，运行中会话返回 409）。

    节点挂到 ``parent_entry_id`` 下；未指定时挂到当前活跃节点（空树则作为根节点）。
    该节点只用于命名与导航，不移动活跃游标，也不进入模型上下文。
    """
    from app.agent.bridge import session_runner as bridge_session_runner
    from app.core.errors import ConflictError
    from app.services.chat.tree import RUNNING_CONFLICT_MESSAGE, _conversation_branch_lock

    workspace = await workspace_service.get_workspace(db, workspace_id)
    await chat_service._conversation_for_workspace(db, workspace.id, conversation_id)

    conv_key = str(conversation_id)
    async with _conversation_branch_lock(conversation_id):
        if bridge_session_runner.conversation_in_flight(conv_key):
            raise ConflictError("conversation_running", RUNNING_CONFLICT_MESSAGE)
        try:
            async with bridge_session_runner.reserve_conversation_run(conv_key):
                store = await _node_session_store(db, workspace_id, conversation_id, create=True)
                try:
                    entry = await store.aappend_session_info(
                        title=payload.title,
                        description=payload.description,
                        parent_id=payload.parent_entry_id,
                    )
                except KeyError as exc:
                    raise AppError(404, "entry_not_found", str(exc)) from exc
                except ValueError as exc:
                    raise AppError(400, "invalid_session_info", str(exc)) from exc
                return {
                    "id": entry.id,
                    "parent_id": entry.parent_id,
                    "kind": entry.kind,
                    "title": str(entry.payload.get("title") or ""),
                    "description": str(entry.payload.get("description") or ""),
                    "label": store.entry_label(entry.id),
                    "created_at": entry.created_at,
                    "active_entry_id": store.tree.leaf_id,
                }
        except ConflictError as exc:
            if exc.code == "stream_already_running":
                raise ConflictError("conversation_running", RUNNING_CONFLICT_MESSAGE) from exc
            raise


@router.post("/conversations/{conversation_id}/approve-plan")
async def approve_plan(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    payload: ApprovePlanRequest,
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """批准 Plan 计划并在同一会话中转入执行模式流式输出。"""
    await ai_settings_service.ensure_current(db)
    workspace = await workspace_service.get_workspace(db, workspace_id)
    await chat_service._conversation_for_workspace(db, workspace.id, conversation_id)

    async with session_runner.reserve_conversation_run(str(conversation_id)):
        plan_text = payload.plan_text.strip()
        if not plan_text:
            # 计划必须来自当前活跃分支：切分支后 DB 里最新的助手消息可能属于
            # 另一条探索分支，直接取 DB 最新会执行错分支的计划（R4-P1-5）。
            latest_assistant = None
            store = _load_session_store(conversation_id, workspace.root_path)
            # 只有当前分支确实存在已关联的 DB 消息时才采用分支视图。旧版 JSONL
            # （message 节点无 metadata.message_id、也无 db_message_link）分支视图
            # 为空，此时整体回退 DB；新树即使当前分支没有 assistant，也不能回退
            # 到其他分支的计划，否则会跨分支执行（复审阻断项）。
            branch_has_db_messages = store is not None and any(
                kind == "db" for kind, _value in _branch_display_items(store, conversation_id)
            )
            if branch_has_db_messages:
                latest_assistant = await latest_branch_message(
                    db,
                    workspace.root_path,
                    conversation_id,
                    MessageRole.ASSISTANT.value,
                )
            if latest_assistant is None and not branch_has_db_messages:
                # 旧版 JSONL 定位不到任何消息关联：回退 DB 最新 assistant，与
                # regenerate 路径一致，避免把已有计划误判为 plan_not_found。
                latest_assistant = (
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
            plan_text = (
                str(latest_assistant.content or "").strip() if latest_assistant is not None else ""
            )
            if not plan_text:
                raise AppError(400, "plan_not_found", "会话中暂无可执行的计划内容")

        todos = extract_plan_todos(plan_text)
        execute_prompt = build_execute_plan_prompt(plan_text, todos, feedback=payload.feedback)
        chat_kwargs: dict[str, Any] = {
            "message": execute_prompt,
            "conversation_id": conversation_id,
            "plan_mode": False,
            "approval_mode": payload.approval_mode,
            "require_isolation": payload.require_isolation,
            "terminal_shell": payload.terminal_shell,
        }
        chat_payload = (
            ChatRequest(**chat_kwargs)
            if len(execute_prompt) <= 8000
            else ChatRequest.model_construct(**chat_kwargs)
        )
        prepared = await chat_service.prepare_chat(db, workspace, chat_payload)
        prepared.initial_todos = todos

        run = await session_runner.get_or_start_run(prepared)
    return _sse_streaming_response(run)


@router.post("/conversations/{conversation_id}/abort")
async def abort_conversation(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> dict[str, bool]:
    await workspace_service.get_workspace(db, workspace_id)
    await chat_service.list_messages(db, workspace_id, conversation_id, limit=1)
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
    return await chat_service.list_conversations(db, workspace_id, archived, q, limit, offset)


@router.patch("/conversations/{conversation_id}", response_model=ConversationOut)
async def rename_conversation(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    payload: ConversationUpdate,
    db: AsyncSession = Depends(get_db),
) -> ConversationOut:
    await workspace_service.get_workspace(db, workspace_id)
    return await chat_service.rename_conversation(db, workspace_id, conversation_id, payload.title)


@router.put("/conversations/{conversation_id}/model", response_model=ConversationOut)
async def update_conversation_model_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    payload: ConversationModelUpdate,
    db: AsyncSession = Depends(get_db),
) -> ConversationOut:
    await workspace_service.get_workspace(db, workspace_id)
    return await chat_service.update_conversation_model(db, workspace_id, conversation_id, payload)


class ArchiveRequest(BaseModel):
    archived: bool = True


@router.post("/conversations/{conversation_id}/archive", response_model=ConversationOut)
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


class CompactRequest(BaseModel):
    """``/compact`` 的可选自定义压缩指令。"""

    custom_instructions: str = Field(default="", max_length=2000)


@router.post("/conversations/{conversation_id}/compact")
async def compact_conversation_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    payload: CompactRequest | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict:
    """把较早的对话压缩成摘要（写回 summary / summary_count）。"""
    await workspace_service.get_workspace(db, workspace_id)
    return await chat_service.compact_conversation(
        db,
        workspace_id,
        conversation_id,
        custom_instructions=payload.custom_instructions if payload is not None else "",
    )


@router.get("/conversations/{conversation_id}/export")
async def export_conversation_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    fmt: Literal["md", "json", "html"] = Query(default="md"),
    db: AsyncSession = Depends(get_db),
) -> Response:
    """导出整段对话（md / json / 自包含 html）。"""
    await workspace_service.get_workspace(db, workspace_id)
    content, media_type = await chat_service.export_conversation(
        db, workspace_id, conversation_id, fmt=fmt
    )
    filename = _safe_export_filename(conversation_id, fmt)
    headers = {"Content-Disposition": f'attachment; filename="{filename}"'}
    if fmt == "html":
        from app.services.chat.extras import HTML_EXPORT_CSP

        headers["X-Content-Type-Options"] = "nosniff"
        headers["Cache-Control"] = "no-store"
        headers["Content-Security-Policy"] = HTML_EXPORT_CSP
    return Response(
        content=content,
        media_type=f"{media_type}; charset=utf-8",
        headers=headers,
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
    workspace = await workspace_service.get_workspace(db, workspace_id)
    forked = await chat_service.fork_conversation(
        db,
        workspace_id,
        conversation_id,
        message_id=payload.message_id if payload else None,
        workspace_root=workspace.root_path,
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
    deleted = await chat_service.purge_archived_conversations(db, workspace_id, older_than_days)
    return ArchivedPurgeOut(deleted=deleted)


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    force: bool = False,
    db: AsyncSession = Depends(get_db),
) -> None:
    await workspace_service.get_workspace(db, workspace_id)
    await chat_service.delete_conversation(db, workspace_id, conversation_id, force=force)


@router.get("/conversations/{conversation_id}/context", response_model=ContextStatsOut)
async def conversation_context(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> ContextStatsOut:
    await workspace_service.get_workspace(db, workspace_id)
    return await chat_service.conversation_context(db, workspace_id, conversation_id)


@router.get("/conversations/{conversation_id}/trace", response_model=ConversationTraceOut)
async def conversation_trace_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> ConversationTraceOut:
    """返回按轮次/步骤组织的会话运行轨迹、耗时与工具 Schema。"""
    await workspace_service.get_workspace(db, workspace_id)
    return await chat_service.conversation_trace(db, workspace_id, conversation_id)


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


@router.post("/chat/follow-up")
async def follow_up(
    workspace_id: uuid.UUID,
    payload: InterjectRequest,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """向运行中的会话队尾追加后续指令，当前轮结束后自动续跑；无活跃会话时返回 409。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    message = await chat_service.follow_up(
        db, workspace, payload.conversation_id, payload.message.strip()
    )
    return {"ok": True, "message_id": str(message.id)}


@router.post("/chat/interactions/{interaction_id}")
async def resolve_interaction(
    workspace_id: uuid.UUID,
    interaction_id: str,
    payload: InteractionDecision,
    db: AsyncSession = Depends(get_db),
) -> dict[str, bool]:
    """前端回传工具审批或 ask_user 的回答。"""
    await workspace_service.get_workspace(db, workspace_id)
    ok = get_ui_bridge().resolve(
        interaction_id,
        approved=payload.approved,
        answer=payload.answer,
        scope=payload.scope,
        workspace_id=str(workspace_id),
    )
    return {"ok": ok}


@router.get("/conversations/{conversation_id}/checkpoints")
async def list_checkpoints_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    """列出当前会话的所有工作区检查点。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    exec_root = resolve_execution_root(
        workspace.root_path,
        workspace_id=workspace.id,
        conversation_id=conversation_id,
    )
    return checkpoint_service.list_checkpoints(exec_root.root_path, str(conversation_id))


@router.get("/conversations/{conversation_id}/checkpoints/{checkpoint_id}/diff")
async def get_checkpoint_diff_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    checkpoint_id: str,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """获取指定检查点的写前快照与当前工作区之间的逐文件 Diff。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    exec_root = resolve_execution_root(
        workspace.root_path,
        workspace_id=workspace.id,
        conversation_id=conversation_id,
    )
    try:
        return checkpoint_service.get_checkpoint_diff(
            exec_root.root_path, str(conversation_id), checkpoint_id
        )
    except ValueError as exc:
        raise AppError(400, "invalid_checkpoint_id", str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.post("/conversations/{conversation_id}/checkpoints/{checkpoint_id}/restore")
async def restore_checkpoint_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    checkpoint_id: str,
    payload: RestoreCheckpointRequest | None = Body(default=None),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """一键回滚工作区文件至指定检查点（支持按 paths 单文件回滚并返回 redo 快照 ID）。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    exec_root = resolve_execution_root(
        workspace.root_path,
        workspace_id=workspace.id,
        conversation_id=conversation_id,
    )
    try:
        restored, redo_checkpoint_id = checkpoint_service.restore_checkpoint_with_redo(
            exec_root.root_path,
            str(conversation_id),
            checkpoint_id,
            paths=payload.paths if payload else None,
        )
        return {
            "ok": True,
            "restored": restored,
            "restored_files": restored,
            "checkpoint_id": checkpoint_id,
            "redo_checkpoint_id": redo_checkpoint_id,
        }
    except ValueError as exc:
        raise AppError(400, "invalid_checkpoint_id", str(exc)) from exc
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@router.get("/conversations/{conversation_id}/worktree")
async def get_conversation_worktree_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    include_diff: bool = True,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """查询会话当前 Git Worktree 隔离状态、变更文件与统一 Diff。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    await chat_service._conversation_for_workspace(db, workspace.id, conversation_id)
    return await worktree_session.get_conversation_worktree_status(
        workspace.root_path,
        conversation_id,
        include_diff=include_diff,
    )


@router.post("/conversations/{conversation_id}/worktree")
async def enable_conversation_worktree_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    payload: WorktreeEnableRequest | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """为指定会话开启并绑定 Git Worktree 隔离工作目录。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    await chat_service._conversation_for_workspace(db, workspace.id, conversation_id)
    return await worktree_session.enable_conversation_worktree(
        workspace.root_path,
        conversation_id,
        workspace_id=workspace.id,
        name=(payload.name.strip() or None) if payload else None,
        base=(payload.base.strip() if payload else ""),
    )


@router.post("/conversations/{conversation_id}/worktree/merge")
async def merge_conversation_worktree_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    payload: WorktreeMergeRequest | None = None,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """将 Worktree 中的会话改动安全合入主工作区。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    await chat_service._conversation_for_workspace(db, workspace.id, conversation_id)
    return await worktree_session.merge_conversation_worktree(
        workspace.root_path,
        conversation_id,
        cleanup=(payload.cleanup if payload else True),
    )


@router.delete("/conversations/{conversation_id}/worktree")
async def discard_conversation_worktree_route(
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    force: bool = True,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """丢弃会话关联的 Git Worktree 隔离工作区并清理残留分支与缓存。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    await chat_service._conversation_for_workspace(db, workspace.id, conversation_id)
    return await worktree_session.discard_conversation_worktree(
        workspace.root_path,
        conversation_id,
        force=force,
    )
