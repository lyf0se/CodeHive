"""会话分叉：把一段对话复制成新会话，便于从某个节点探索另一条路。

对应快捷键 Ctrl+Alt+F。只复制到指定消息（含）为止，默认复制整段对话；
新会话不继承归档状态与上下文压缩摘要，避免把旧的裁剪结果带过去。
"""

from __future__ import annotations

import copy
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError
from app.models.chat import Conversation, Message

from .persist import (
    _branch_display_items,
    _branch_item_key,
    _db_message_links,
    _entry_db_message_id,
    _load_session_store,
    _prepend_legacy_prefix,
)


async def fork_conversation(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    conversation_id: uuid.UUID,
    *,
    message_id: uuid.UUID | None = None,
    workspace_root: Path | str | None = None,
) -> Conversation:
    """复制会话（可截断到某条消息）并返回新会话；若存在 JSONL 会话树则同步派生分支。

    存在会话树时只复制**当前活跃分支**上的消息，而不是整张 DB 表；截断点也
    按分支顺序定位，支持 ``branch_summary`` 的伪消息 ID（R4-P1-5）。
    """
    original = await db.get(Conversation, conversation_id)
    if original is None or original.workspace_id != workspace_id:
        raise AppError(404, "conversation_not_found", "Conversation not found")

    statement = select(Message).where(Message.conversation_id == conversation_id)
    statement = statement.order_by(Message.created_at, Message.id)
    db_messages = list((await db.execute(statement)).scalars().all())

    store = _load_session_store(conversation_id, workspace_root) if workspace_root else None
    branch_ids: list[uuid.UUID] | None = None
    summary_cutoff_entry_id = ""
    if store is not None:
        items = _branch_display_items(store, conversation_id)
        if items:
            items = await _prepend_legacy_prefix(db, conversation_id, items)
            ordered_ids = [value for kind, value in items if kind == "db"]
            if message_id is None:
                branch_ids = ordered_ids
            else:
                pivot = str(message_id)
                db_index = next(
                    (idx for idx, mid in enumerate(ordered_ids) if str(mid) == pivot),
                    None,
                )
                if db_index is not None:
                    branch_ids = ordered_ids[: db_index + 1]
                else:
                    item_index = next(
                        (
                            idx
                            for idx, item in enumerate(items)
                            if _branch_item_key(conversation_id, item) == pivot
                        ),
                        None,
                    )
                    if item_index is None:
                        raise AppError(
                            404, "message_not_found", "Message not found on the active branch"
                        )
                    branch_ids = [value for kind, value in items[:item_index] if kind == "db"]
                    if items[item_index][0] == "summary":
                        summary_cutoff_entry_id = str(items[item_index][1].id)

    rows_by_id = {message.id: message for message in db_messages}
    if branch_ids is None:
        messages = db_messages
    else:
        messages = [rows_by_id[mid] for mid in branch_ids if mid in rows_by_id]

    cutoff: Message | None = None
    if message_id is not None:
        cutoff = next((item for item in messages if item.id == message_id), None)
        if cutoff is not None:
            messages = messages[: messages.index(cutoff) + 1]
        elif branch_ids is None:
            # 无会话树时退化为原来的 DB 全表截断语义。
            raise AppError(404, "message_not_found", "Message not found in this conversation")

    title = original.title if original.title.startswith("分叉 ·") else f"分叉 · {original.title}"
    forked = Conversation(
        workspace_id=workspace_id,
        title=title[:200],
        summary="",
        summary_count=0,
    )
    db.add(forked)
    await db.flush()

    cloned_pairs: list[tuple[str, Message]] = []
    for message in messages:
        cloned = Message(
            conversation_id=forked.id,
            role=message.role,
            content=message.content,
            citations=list(message.citations or []),
            steps=list(message.steps or []),
            todos=list(message.todos or []),
            changed_files=list(message.changed_files or []),
            agent_run_id=None,
            tokens_in=0,
            tokens_out=0,
            # 保留原始时间戳，分叉后的对话顺序与原会话一致。
            created_at=message.created_at,
            updated_at=message.updated_at,
        )
        db.add(cloned)
        cloned_pairs.append((str(message.id), cloned))
    await db.flush()
    old_to_new_id = {old_id: str(cloned.id) for old_id, cloned in cloned_pairs}
    await db.commit()
    await db.refresh(forked)

    if workspace_root:
        try:
            from app.agent.session.store import JsonlSessionStore, default_session_file

            root = Path(workspace_root).resolve()
            src_path = default_session_file(str(conversation_id), workspace_root=root)
            if src_path.is_file() and src_path.stat().st_size > 0:
                src_store = JsonlSessionStore(
                    src_path,
                    session_id=str(conversation_id),
                    conversation_id=str(conversation_id),
                    workspace_id=str(workspace_id),
                )
                links = _db_message_links(src_store)
                branch_entries = src_store.tree.get_branch()
                if message_id is not None and summary_cutoff_entry_id:
                    # 摘要是分支投影里的伪消息：按节点位置截断，包含摘要节点本身。
                    cutoff_idx = next(
                        (
                            idx
                            for idx, entry in enumerate(branch_entries)
                            if entry.id == summary_cutoff_entry_id
                        ),
                        None,
                    )
                    branch_entries = (
                        branch_entries[: cutoff_idx + 1] if cutoff_idx is not None else []
                    )
                elif message_id is not None:
                    target_mid = str(message_id)
                    cutoff_idx: int | None = next(
                        (
                            i
                            for i, entry in enumerate(branch_entries)
                            if entry.kind == "message"
                            and (
                                _entry_db_message_id(entry) == message_id
                                or links.get(entry.id) == message_id
                            )
                        ),
                        None,
                    )
                    if cutoff_idx is not None:
                        if (
                            cutoff_idx + 1 < len(branch_entries)
                            and branch_entries[cutoff_idx + 1].kind == "custom"
                            and branch_entries[cutoff_idx + 1].payload.get("type")
                            == "db_message_link"
                            and str(branch_entries[cutoff_idx + 1].payload.get("entry_id") or "")
                            == branch_entries[cutoff_idx].id
                        ):
                            cutoff_idx += 1
                    else:
                        cutoff_entry = src_store.tree.find_entry_for_db_message(target_mid)
                        if cutoff_entry is not None:
                            cutoff_idx = next(
                                (
                                    i
                                    for i, e in enumerate(branch_entries)
                                    if e.id == cutoff_entry.id
                                ),
                                None,
                            )
                            if (
                                cutoff_idx is not None
                                and cutoff_idx + 1 < len(branch_entries)
                                and branch_entries[cutoff_idx + 1].kind == "custom"
                                and branch_entries[cutoff_idx + 1].payload.get("type")
                                == "db_message_link"
                                and str(
                                    branch_entries[cutoff_idx + 1].payload.get("entry_id") or ""
                                )
                                == cutoff_entry.id
                            ):
                                cutoff_idx += 1
                        else:
                            # 兼容旧版未记录 message_id 的历史 JSONL：按截至 cutoff 的同角色序号回退定位
                            target_role = cutoff.role if cutoff is not None else ""
                            target_ord = sum(1 for item in messages if item.role == target_role)
                            matched_ord = 0
                            for idx, entry in enumerate(branch_entries):
                                if entry.kind != "message":
                                    continue
                                raw_msg = entry.payload.get("message") or {}
                                if isinstance(raw_msg, dict) and raw_msg.get("role") == target_role:
                                    matched_ord += 1
                                    if matched_ord == target_ord:
                                        cutoff_idx = idx
                                        break
                    branch_entries = (
                        branch_entries[: cutoff_idx + 1] if cutoff_idx is not None else []
                    )
                if branch_entries:
                    dst_path = default_session_file(str(forked.id), workspace_root=root)
                    dst_store = JsonlSessionStore(
                        dst_path,
                        session_id=str(forked.id),
                        conversation_id=str(forked.id),
                        workspace_id=str(workspace_id),
                    )
                    old_entry_to_new: dict[str, str] = {}
                    for entry in branch_entries:
                        payload_copy = copy.deepcopy(entry.payload)
                        if entry.kind == "message":
                            raw_msg = payload_copy.get("message")
                            if isinstance(raw_msg, dict):
                                meta = raw_msg.get("metadata")
                                direct_mid = (
                                    str(meta.get("message_id") or "")
                                    if isinstance(meta, dict)
                                    else ""
                                )
                                linked_mid = links.get(entry.id)
                                old_mid = direct_mid or (
                                    str(linked_mid) if linked_mid is not None else ""
                                )
                                if old_mid and old_mid in old_to_new_id:
                                    if not isinstance(meta, dict):
                                        meta = {}
                                        raw_msg["metadata"] = meta
                                    meta["message_id"] = old_to_new_id[old_mid]
                        elif (
                            entry.kind == "custom" and payload_copy.get("type") == "db_message_link"
                        ):
                            old_mid = str(payload_copy.get("message_id") or "")
                            old_eid = str(payload_copy.get("entry_id") or "")
                            if (old_eid and old_eid not in old_entry_to_new) or (
                                old_mid and old_mid not in old_to_new_id
                            ):
                                continue
                            if old_mid in old_to_new_id:
                                payload_copy["message_id"] = old_to_new_id[old_mid]
                            if old_eid in old_entry_to_new:
                                payload_copy["entry_id"] = old_entry_to_new[old_eid]
                        elif entry.kind == "compaction":
                            old_kept = str(payload_copy.get("first_kept_entry_id") or "")
                            if old_kept in old_entry_to_new:
                                payload_copy["first_kept_entry_id"] = old_entry_to_new[old_kept]
                        elif entry.kind == "branch_summary":
                            old_target = str(payload_copy.get("target_entry_id") or "")
                            if old_target in old_entry_to_new:
                                payload_copy["target_entry_id"] = old_entry_to_new[old_target]
                            old_from = str(payload_copy.get("from_entry_id") or "")
                            if old_from in old_entry_to_new:
                                payload_copy["from_entry_id"] = old_entry_to_new[old_from]
                        created = dst_store.append(entry.kind, payload_copy)
                        old_entry_to_new[entry.id] = created.id
        except Exception:
            pass

    return forked
