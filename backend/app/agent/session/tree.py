"""Append-Only 树状会话引擎。

所有消息、压缩锚点、分支切换摘要均作为不可变节点追加写入，通过 ``parent_id`` 构成有向树，
通过移动 ``leaf_id`` 原生支持分支探索、步骤回溯与无损压缩恢复。
"""

from __future__ import annotations

import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Literal

from app.ai.types import (
    AgentMessage,
    ContentBlock,
    ImageBlock,
    TextBlock,
    ThinkingBlock,
    ToolCallBlock,
    ToolResultBlock,
)

EntryKind = Literal[
    "message",
    "compaction",
    "branch_summary",
    "context_edit",
    "model_change",
    "thinking_level_change",
    "custom",
]


def serialize_block(block: ContentBlock) -> dict[str, Any]:
    if isinstance(block, TextBlock):
        return {"kind": "text", "text": block.text}
    if isinstance(block, ImageBlock):
        # 会话树日志仅持久化轻量附件引用，不把完整 Base64 字节写入 jsonl。
        return {
            "kind": "image",
            "mime_type": block.mime_type,
            "name": block.name,
            "attachment_id": block.attachment_id,
        }
    if isinstance(block, ThinkingBlock):
        payload: dict[str, Any] = {
            "kind": "thinking",
            "thinking": block.thinking,
            "signature": block.signature,
        }
        # 只写非默认字段：旧版 CodeHive 读取时仍能按 thinking/signature 正常解析，
        # 新版本读取旧 JSONL 时则由反序列化默认值补齐。
        if block.redacted:
            payload["redacted"] = True
        if block.redacted_data:
            payload["redacted_data"] = block.redacted_data
        if block.encrypted_content:
            payload["encrypted_content"] = block.encrypted_content
        if block.reasoning_id:
            payload["reasoning_id"] = block.reasoning_id
        return payload
    if isinstance(block, ToolCallBlock):
        return {
            "kind": "tool_call",
            "id": block.id,
            "name": block.name,
            "arguments": block.arguments,
            "raw_arguments": block.raw_arguments,
            "arguments_error": block.arguments_error,
        }
    return {
        "kind": "tool_result",
        "tool_call_id": block.tool_call_id,
        "tool_name": block.tool_name,
        "content": block.content,
        "is_error": block.is_error,
        "details": block.details,
        # 图片数据不落 JSONL（体积大且属临时附件），仅记录元信息用于审计；
        # 需要重放图片时由附件通道回填，避免会话文件膨胀。
        "images": [
            {"mime_type": img.mime_type, "name": img.name, "attachment_id": img.attachment_id}
            for img in block.images
        ],
    }


def deserialize_block(raw: dict[str, Any]) -> ContentBlock:
    kind = str(raw.get("kind") or "text")
    if kind == "image":
        return ImageBlock(
            mime_type=str(raw.get("mime_type") or "image/png"),
            data="",
            name=str(raw.get("name") or ""),
            attachment_id=str(raw.get("attachment_id") or ""),
        )
    if kind == "thinking":
        return ThinkingBlock(
            thinking=str(raw.get("thinking") or ""),
            signature=str(raw.get("signature") or ""),
            redacted=bool(raw.get("redacted", False)),
            redacted_data=str(raw.get("redacted_data") or ""),
            encrypted_content=str(raw.get("encrypted_content") or ""),
            reasoning_id=str(raw.get("reasoning_id") or ""),
        )
    if kind == "tool_call":
        args = raw.get("arguments")
        return ToolCallBlock(
            id=str(raw.get("id") or ""),
            name=str(raw.get("name") or ""),
            arguments=args if isinstance(args, dict) else {},
            raw_arguments=str(raw.get("raw_arguments") or ""),
            arguments_error=str(raw.get("arguments_error") or ""),
        )
    if kind == "tool_result":
        details = raw.get("details")
        images = tuple(
            ImageBlock(
                mime_type=str(item.get("mime_type") or "image/png"),
                data="",
                name=str(item.get("name") or ""),
                attachment_id=str(item.get("attachment_id") or ""),
            )
            for item in (raw.get("images") or [])
            if isinstance(item, dict)
        )
        return ToolResultBlock(
            tool_call_id=str(raw.get("tool_call_id") or ""),
            tool_name=str(raw.get("tool_name") or ""),
            content=str(raw.get("content") or ""),
            is_error=bool(raw.get("is_error", False)),
            details=details if isinstance(details, dict) else {},
            images=images,
        )
    return TextBlock(text=str(raw.get("text") or ""))


def serialize_message(msg: AgentMessage) -> dict[str, Any]:
    return {
        "id": msg.id,
        "role": msg.role,
        "blocks": [serialize_block(b) for b in msg.blocks],
        "timestamp": msg.timestamp,
        "custom_type": msg.custom_type,
        "metadata": msg.metadata,
        "model_visible": msg.model_visible,
    }


def deserialize_message(raw: dict[str, Any]) -> AgentMessage:
    role = str(raw.get("role") or "user")
    if role not in {"user", "assistant", "tool_result", "custom"}:
        role = "custom"
    raw_blocks = raw.get("blocks") or []
    blocks = [deserialize_block(b) for b in raw_blocks if isinstance(b, dict)]
    meta = raw.get("metadata")
    return AgentMessage(
        id=str(raw.get("id") or f"msg-{uuid.uuid4().hex[:12]}"),
        role=role,  # type: ignore[arg-type]
        blocks=blocks,
        timestamp=float(raw.get("timestamp") or time.time()),
        custom_type=str(raw.get("custom_type") or ""),
        metadata=meta if isinstance(meta, dict) else {},
        model_visible=bool(raw.get("model_visible", True)),
    )


def _apply_context_replacement(message: AgentMessage, replacement: str) -> AgentMessage:
    """按 ``context_edit.replacement`` 替换消息可见正文，保留工具调用与元数据。"""
    if message.role == "tool_result":
        blocks: list[ContentBlock] = [
            ToolResultBlock(
                tool_call_id=block.tool_call_id,
                tool_name=block.tool_name,
                content=replacement,
                is_error=block.is_error,
                details=dict(block.details),
                images=block.images,
            )
            if isinstance(block, ToolResultBlock)
            else block
            for block in message.blocks
        ]
    elif message.role == "assistant":
        # 保留 thinking / tool_calls，只替换文本正文，避免破坏工具配对。
        blocks = [block for block in message.blocks if not isinstance(block, TextBlock)]
        if replacement:
            blocks.insert(0, TextBlock(text=replacement))
    else:
        blocks = [TextBlock(text=replacement)] if replacement else []
    return AgentMessage(
        id=message.id,
        role=message.role,
        blocks=blocks,
        timestamp=message.timestamp,
        custom_type=message.custom_type,
        metadata=dict(message.metadata),
        model_visible=message.model_visible,
    )


@dataclass(frozen=True, slots=True)
class SessionEntry:
    """会话树中的单个不可变追加记录。"""

    id: str
    parent_id: str | None
    seq: int
    kind: EntryKind
    payload: dict[str, Any] = field(default_factory=dict)
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "parent_id": self.parent_id,
            "seq": self.seq,
            "kind": self.kind,
            "payload": self.payload,
            "created_at": self.created_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> SessionEntry:
        kind = str(raw.get("kind") or "custom")
        if kind not in {
            "message",
            "compaction",
            "branch_summary",
            "context_edit",
            "model_change",
            "thinking_level_change",
            "custom",
        }:
            kind = "custom"
        payload = raw.get("payload")
        return cls(
            id=str(raw["id"]),
            parent_id=str(raw["parent_id"]) if raw.get("parent_id") else None,
            seq=int(raw.get("seq") or 0),
            kind=kind,  # type: ignore[arg-type]
            payload=payload if isinstance(payload, dict) else {},
            created_at=float(raw.get("created_at") or time.time()),
        )


class SessionTree:
    """基于有向树的会话历史管理器。"""

    def __init__(self, session_id: str = "") -> None:
        self.session_id = session_id or uuid.uuid4().hex
        self._entries: list[SessionEntry] = []
        self._by_id: dict[str, SessionEntry] = {}
        self._leaf_id: str | None = None

    @property
    def leaf_id(self) -> str | None:
        return self._leaf_id

    @property
    def entries(self) -> list[SessionEntry]:
        return list(self._entries)

    def __len__(self) -> int:
        return len(self._entries)

    def has_entry(self, entry_id: str) -> bool:
        """判断指定节点 ID 是否存在于当前会话树中。"""
        return str(entry_id or "") in self._by_id

    def load_entry(self, entry: SessionEntry) -> None:
        """从存储加载已有节点（保持原 id/seq/parent_id，并将游标推到最新节点）。"""
        if entry.id in self._by_id:
            return
        self._entries.append(entry)
        self._by_id[entry.id] = entry
        self._leaf_id = entry.id

    def append(
        self,
        kind: EntryKind,
        payload: dict[str, Any],
        *,
        parent_id: str | None = None,
        entry_id: str | None = None,
    ) -> SessionEntry:
        """向当前分支（或指定父节点）追加新节点并推进 ``leaf_id``。"""
        resolved_parent = self._leaf_id if parent_id is None else parent_id
        if resolved_parent is not None and resolved_parent not in self._by_id:
            raise KeyError(f"parent entry not found: {resolved_parent}")
        seq = (self._entries[-1].seq + 1) if self._entries else 1
        entry = SessionEntry(
            id=entry_id or f"ent-{uuid.uuid4().hex[:12]}",
            parent_id=resolved_parent,
            seq=seq,
            kind=kind,
            payload=dict(payload),
        )
        self._entries.append(entry)
        self._by_id[entry.id] = entry
        self._leaf_id = entry.id
        return entry

    def append_message(
        self, message: AgentMessage, *, parent_id: str | None = None
    ) -> SessionEntry:
        return self.append("message", {"message": serialize_message(message)}, parent_id=parent_id)

    def append_compaction(
        self,
        *,
        summary: str,
        first_kept_entry_id: str,
        tokens_before: int = 0,
        file_ops: dict[str, Any] | None = None,
        parent_id: str | None = None,
    ) -> SessionEntry:
        payload: dict[str, Any] = {
            "summary": summary,
            "first_kept_entry_id": first_kept_entry_id,
            "tokens_before": tokens_before,
        }
        if file_ops:
            # 结构化文件台账随压缩锚点持久化，供后续压缩累积合并。
            payload["file_ops"] = file_ops
        return self.append("compaction", payload, parent_id=parent_id)

    def append_context_edit(
        self,
        *,
        target_message_id: str,
        replacement: str | None = None,
        parent_id: str | None = None,
    ) -> SessionEntry:
        """追加一条 append-only 上下文编辑。

        ``replacement`` 为 ``None`` 表示把目标消息从模型投影中省略（原文仍保留在
        会话历史中）；传字符串则只替换该消息的可见正文。后追加的编辑覆盖先前的编辑。
        """
        return self.append(
            "context_edit",
            {
                "target_message_id": str(target_message_id or ""),
                "replacement": replacement,
            },
            parent_id=parent_id,
        )

    def branch(self, target_entry_id: str | None) -> str | None:
        """将当前活跃游标切换至任意历史节点（``None`` 表示从根重新分支）。"""
        if target_entry_id is not None and target_entry_id not in self._by_id:
            raise KeyError(f"target entry not found: {target_entry_id}")
        self._leaf_id = target_entry_id
        return self._leaf_id

    def rewind(self, target_entry_id: str | None) -> str | None:
        """语义别名：回溯当前路径指针到历史节点，后续追加将自动形成新分支。"""
        return self.branch(target_entry_id)

    def get_branch(self, leaf_id: str | None = None) -> list[SessionEntry]:
        """返回从根节点到 ``leaf_id`` 的有序路径。"""
        cursor = self._leaf_id if leaf_id is None else leaf_id
        path: list[SessionEntry] = []
        visited: set[str] = set()
        while cursor is not None:
            if cursor in visited:
                break
            visited.add(cursor)
            entry = self._by_id.get(cursor)
            if entry is None:
                break
            path.append(entry)
            cursor = entry.parent_id
        path.reverse()
        return path

    def last_message_entry(
        self, *, role: str | None = None, leaf_id: str | None = None
    ) -> SessionEntry | None:
        """返回当前分支中最后一条消息节点（可按 role 过滤）。"""
        for entry in reversed(self.get_branch(leaf_id)):
            if entry.kind != "message":
                continue
            raw_msg = entry.payload.get("message")
            if role is None or (isinstance(raw_msg, dict) and raw_msg.get("role") == role):
                return entry
        return None

    def find_entry_for_db_message(
        self, message_id: str, leaf_id: str | None = None
    ) -> SessionEntry | None:
        """根据数据库 Message ID 在当前分支定位对应的消息节点（兼容直写 metadata 与 db_message_link）。"""
        target_id = str(message_id or "").strip()
        if not target_id:
            return None
        branch_entries = self.get_branch(leaf_id)
        for entry in reversed(branch_entries):
            if entry.kind == "message":
                raw_msg = entry.payload.get("message")
                meta = raw_msg.get("metadata") if isinstance(raw_msg, dict) else {}
                if isinstance(meta, dict) and str(meta.get("message_id") or "") == target_id:
                    return entry
            elif entry.kind == "custom" and entry.payload.get("type") == "db_message_link":
                if str(entry.payload.get("message_id") or "") == target_id:
                    linked_id = str(entry.payload.get("entry_id") or "")
                    if linked_id and linked_id in self._by_id:
                        return self._by_id[linked_id]
        return None

    def build_messages(self, leaf_id: str | None = None) -> list[AgentMessage]:
        """从当前分支重建模型上下文：应用 ``context_edit`` 后按最新压缩锚点重建。"""
        branch_entries = self.get_branch(leaf_id)
        if not branch_entries:
            return []

        # 收集每个目标消息的最新一次上下文编辑（append-only，后者覆盖前者）。
        context_edits: dict[str, Any] = {}
        for entry in branch_entries:
            if entry.kind == "context_edit":
                target_id = str(entry.payload.get("target_message_id") or "")
                if target_id:
                    context_edits[target_id] = entry.payload.get("replacement")

        compaction_idx = -1
        for idx, entry in enumerate(branch_entries):
            if entry.kind == "compaction":
                compaction_idx = idx

        messages: list[AgentMessage] = []
        start_idx = 0
        if compaction_idx >= 0:
            comp_entry = branch_entries[compaction_idx]
            summary = str(comp_entry.payload.get("summary") or "").strip()
            if summary:
                comp_msg = AgentMessage.reminder(
                    f"此前对话历史已被压缩为以下工程交接摘要，请在此基础上继续工作：\n{summary}",
                    source="compaction",
                )
                comp_msg.metadata["compaction"] = True
                messages.append(comp_msg)
            first_kept_id = str(comp_entry.payload.get("first_kept_entry_id") or "")
            kept_idx = next(
                (i for i, e in enumerate(branch_entries) if e.id == first_kept_id),
                compaction_idx + 1,
            )
            start_idx = max(kept_idx, 0)
            # compaction 节点本身在 kept_idx 之后时跳过，避免重复处理
            if start_idx == compaction_idx:
                start_idx += 1

        for idx in range(start_idx, len(branch_entries)):
            entry = branch_entries[idx]
            if entry.kind == "message":
                raw_msg = entry.payload.get("message")
                if isinstance(raw_msg, dict):
                    message = deserialize_message(raw_msg)
                    if message.id in context_edits:
                        replacement = context_edits[message.id]
                        if replacement is None:
                            # 省略失败尝试：模型上下文不再包含该消息，但 JSONL 原文保留。
                            continue
                        if isinstance(replacement, str):
                            message = _apply_context_replacement(message, replacement)
                    messages.append(message)
            elif entry.kind == "branch_summary":
                summary = str(entry.payload.get("summary") or "").strip()
                if summary:
                    messages.append(
                        AgentMessage.reminder(
                            f"分支切换背景摘要：\n{summary}",
                            source="branch_summary",
                        )
                    )
        return messages
