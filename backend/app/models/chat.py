from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    JSON,
    Numeric,
    String,
    Text,
    Uuid,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import TimestampMixin, new_uuid
from app.models.enums import MessageRole


class Conversation(Base, TimestampMixin):
    __tablename__ = "conversations"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="新会话")
    # 长期任务目标（输入框「+ → 目标」写入，随会话注入提示词）。
    goal: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # 上下文压缩：summary 覆盖前 summary_count 条消息（按时间从旧到新）。
    summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    summary_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 归档会话不在侧栏出现，只能在设置里查看/恢复/删除。
    archived_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # 最近一次请求的上下文用量（按类别统计，供前端展示）。
    context_stats: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    __table_args__ = (Index("ix_conversations_workspace", "workspace_id", "updated_at"),)


class Message(Base, TimestampMixin):
    __tablename__ = "messages"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=new_uuid)
    conversation_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("conversations.id", ondelete="CASCADE"), nullable=False
    )
    role: Mapped[str] = mapped_column(String(16), nullable=False, default=MessageRole.USER.value)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    citations: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    # 工具步骤与任务清单随回答落库，刷新/重开会话后仍能看到执行过程。
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    todos: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    # 本轮对话期间工作区新增/修改/删除的文件（含状态码），回答下方展示。
    changed_files: Mapped[list[dict[str, Any]]] = mapped_column(JSON, nullable=False, default=list)
    agent_run_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    # 本轮的 LLM 用量（CR-09 采集，Phase 4 仪表盘聚合用）；用户消息恒为 0。
    tokens_in: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    tokens_out: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    # 审计 #11：按消息落库 Prompt Cache 命中/写入与费用明细，供仪表盘聚合。
    # server_default 与既有迁移 2d8e36e0f41d 保持一致，避免 alembic check 产生
    # 额外的默认值 diff（S3-P2-1）。
    cache_read_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    cache_write_tokens: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    cost_usd: Mapped[float] = mapped_column(
        Numeric(12, 6), nullable=False, default=0, server_default=text("0")
    )

    __table_args__ = (Index("ix_messages_conversation", "conversation_id", "created_at"),)
