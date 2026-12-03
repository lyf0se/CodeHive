"""会话附加能力：上下文压缩、导出、长期目标、反馈。

对应输入框「+」菜单里的 压缩 / 下载日志 / 目标 / 反馈 四项。
压缩复用已有的 conversation.summary / summary_count 字段（不改表）；
导出把整段对话渲染成 Markdown 或 JSON；目标存在 conversation.goal；
反馈追加到工作区的 .codehive/feedback.jsonl。
"""

from __future__ import annotations

import json
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.compaction.compaction import SUMMARY_SYSTEM, summarize as summarize_conversation
from app.core.errors import AppError
from app.models.chat import Conversation, Message
from app.models.workspace import Workspace

# 保留旧常量名供外部引用；/compact 与 Agent 自动压缩共用同一套交接单提示词。
COMPACT_SYSTEM = SUMMARY_SYSTEM


async def _conversation(
    db: AsyncSession, workspace_id: uuid.UUID, conversation_id: uuid.UUID
) -> Conversation:
    conversation = await db.get(Conversation, conversation_id)
    if conversation is None or conversation.workspace_id != workspace_id:
        raise AppError(404, "conversation_not_found", "Conversation not found")
    return conversation


async def _messages(db: AsyncSession, conversation_id: uuid.UUID) -> list[Message]:
    rows = await db.execute(
        select(Message)
        .where(Message.conversation_id == conversation_id)
        .order_by(Message.created_at, Message.id)
    )
    return list(rows.scalars().all())


async def compact_conversation(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    *,
    keep_recent: int = 4,
    custom_instructions: str = "",
) -> dict[str, Any]:
    """把除最近若干条之外的对话压缩成统一工程交接摘要，写回 DB 并同步会话树。

    复用 ``compaction.summarize()``：传入已有摘要做增量合并，并通过
    ``custom_instructions`` 透传 ``/compact <instructions>`` 的额外关注点。
    """
    from app.agent.compaction.context_stats import approx_tokens
    from app.agent.session.store import JsonlSessionStore, default_session_file
    from app.ai.gateway import LLMGateway

    conversation = await _conversation(db, workspace_id, conversation_id)
    workspace = await db.get(Workspace, workspace_id)
    messages = await _messages(db, conversation_id)
    if len(messages) <= keep_recent:
        return {
            "compacted": 0,
            "summary_count": conversation.summary_count,
            "summary": conversation.summary,
            "reason": "too_short",
        }

    head = messages[: len(messages) - keep_recent]
    # 只增量压缩尚未覆盖的 head 片段，避免重复摘要既有内容。
    start_offset = min(int(conversation.summary_count or 0), len(head))
    delta_head = head[start_offset:]
    if not delta_head:
        return {
            "compacted": 0,
            "summary_count": conversation.summary_count,
            "summary": conversation.summary,
            "reason": "already_compacted",
        }

    result = await summarize_conversation(
        LLMGateway(),
        conversation.summary or "",
        delta_head,
        custom_instructions=custom_instructions,
    )
    summary = (result.text or "").strip()
    if not summary:
        raise AppError(502, "compact_failed", "The model returned an empty summary")

    conversation.summary = summary
    conversation.summary_count = len(head)
    await db.commit()

    if workspace is not None and workspace.root_path:
        try:
            sess_path = default_session_file(
                str(conversation_id), workspace_root=Path(workspace.root_path)
            )
            if sess_path.is_file():
                store = JsonlSessionStore(sess_path, session_id=str(conversation_id))
                kept_messages = messages[len(messages) - keep_recent :]
                first_kept_id = ""
                branch = store.tree.get_branch()
                for kept_msg in kept_messages:
                    matched_entry = store.tree.find_entry_for_db_message(str(kept_msg.id))
                    if matched_entry is not None:
                        first_kept_id = matched_entry.id
                        break
                if not first_kept_id and branch:
                    msg_entries = [
                        e
                        for e in branch
                        if e.kind == "message"
                        and isinstance(e.payload.get("message"), dict)
                        and e.payload["message"].get("role") in {"user", "assistant"}
                    ]
                    if msg_entries:
                        anchor = msg_entries[max(0, len(msg_entries) - len(kept_messages))]
                        first_kept_id = anchor.id
                    else:
                        first_kept_id = branch[-1].id

                from app.agent.compaction.compaction import FileOps
                from app.agent.session.tree import deserialize_message

                # 手动 /compact 也必须延续文件台账：继承上一份带 file_ops 的压缩
                # 锚点，并合并本次被压缩区间消息的工具调用，避免下一次自动压缩
                # 因空锚点清零台账。仅在命中真正含 file_ops 的锚点时才锁定起算
                # 边界；跨越无 file_ops 的旧锚点不锁边界，否则会漏扫二者之间的
                # 文件操作（S1-R2）。
                file_ops = FileOps()
                previous_kept_id = ""
                previous_anchor_idx = -1
                for idx in range(len(branch) - 1, -1, -1):
                    entry = branch[idx]
                    if entry.kind != "compaction":
                        continue
                    payload_ops = entry.payload.get("file_ops")
                    if not payload_ops:
                        # 旧版/空台账锚点：不能作为起算边界，继续向前找。
                        continue
                    previous_anchor_idx = idx
                    previous_kept_id = str(entry.payload.get("first_kept_entry_id") or "")
                    file_ops.merge(FileOps.from_dict(payload_ops))
                    break
                start_idx = 0
                if previous_kept_id:
                    start_idx = next(
                        (i for i, e in enumerate(branch) if e.id == previous_kept_id),
                        previous_anchor_idx + 1,
                    )
                elif previous_anchor_idx >= 0:
                    start_idx = previous_anchor_idx + 1
                end_idx = next(
                    (i for i, e in enumerate(branch) if e.id == first_kept_id),
                    len(branch),
                )
                # 与 SessionTree.build_messages 对齐：context_edit 是 append-only 的，
                # 后一次覆盖前一次；必须扫描整条 branch —— 只扫 [start_idx, end_idx)
                # 会漏掉位于 end_idx 之后、针对区间内消息的 omission（R3-5）。
                context_edits: dict[str, Any] = {}
                for entry in branch:
                    if entry.kind != "context_edit":
                        continue
                    target_id = str(entry.payload.get("target_message_id") or "")
                    if target_id:
                        context_edits[target_id] = entry.payload.get("replacement")
                omitted_ids = {
                    target_id
                    for target_id, replacement in context_edits.items()
                    if replacement is None
                }
                compressed_messages = [
                    deserialize_message(entry.payload["message"])
                    for entry in branch[start_idx:end_idx]
                    if entry.kind == "message"
                    and isinstance(entry.payload.get("message"), dict)
                    and str(entry.payload["message"].get("id") or "") not in omitted_ids
                ]
                file_ops.record_messages(compressed_messages)

                store.append_compaction(
                    summary=summary,
                    first_kept_entry_id=first_kept_id,
                    tokens_before=sum(approx_tokens(m.content or "") for m in messages),
                    file_ops=file_ops.to_dict(),
                )
        except Exception:
            pass

    return {
        "compacted": len(delta_head),
        "summary_count": conversation.summary_count,
        "summary": summary,
        "reason": "",
    }


async def export_conversation(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    *,
    fmt: str = "md",
) -> tuple[str, str]:
    """导出整段对话，返回 (内容, 媒体类型)。"""
    conversation = await _conversation(db, workspace_id, conversation_id)
    messages = await _messages(db, conversation_id)

    if fmt == "json":
        payload = {
            "id": str(conversation.id),
            "title": conversation.title,
            "goal": conversation.goal,
            "summary": conversation.summary,
            "summary_count": conversation.summary_count,
            "created_at": conversation.created_at.isoformat(),
            "messages": [
                {
                    "role": item.role,
                    "content": item.content,
                    "created_at": item.created_at.isoformat(),
                    "citations": item.citations,
                }
                for item in messages
            ],
        }
        return json.dumps(payload, ensure_ascii=False, indent=2), "application/json"

    lines = [f"# {conversation.title}", ""]
    if conversation.goal:
        lines += [f"> 目标：{conversation.goal}", ""]
    for item in messages:
        who = {"user": "你", "assistant": "CodeHive", "system": "系统"}.get(item.role, item.role)
        lines += [f"## {who}", "", item.content, ""]
    return "\n".join(lines), "text/markdown"


async def set_conversation_goal(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    goal: str,
) -> Conversation:
    conversation = await _conversation(db, workspace_id, conversation_id)
    conversation.goal = goal.strip()[:2000]
    await db.commit()
    await db.refresh(conversation)
    return conversation


async def record_feedback(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID | None,
    *,
    message: str,
    rating: str = "",
) -> Path:
    """把反馈追加到工作区的 .codehive/feedback.jsonl（无需建表）。"""
    workspace = await db.get(Workspace, workspace_id)
    if workspace is None:
        raise AppError(404, "workspace_not_found", "Workspace not found")

    directory = Path(workspace.root_path) / ".codehive"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "feedback.jsonl"
    record = {
        "at": datetime.now(timezone.utc).isoformat(),
        "conversation_id": str(conversation_id) if conversation_id else None,
        "rating": rating,
        "message": message.strip()[:4000],
    }
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    return path
