from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import Boolean, Integer, String, UniqueConstraint
from sqlalchemy.dialects.postgresql import JSON
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import TimestampMixin


class AIModelEntry(Base, TimestampMixin):
    """模型目录：每个供应商下已登记的模型与元数据（CR·模型配置）。

    全局表（不分工作区）。modality 区分 chat / vision / embedding /
    classifier / image；context_tokens / max_output_tokens 供用量统计与
    输出上限使用；source 记录条目来源（preset 内置 | fetched 远端拉取 | manual 手工）。
    """

    __tablename__ = "ai_model_entries"
    __table_args__ = (
        UniqueConstraint("provider_id", "model_id", name="uq_ai_model_provider_model"),
    )

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=lambda: uuid.uuid4())
    provider_id: Mapped[str] = mapped_column(String(48), nullable=False)
    model_id: Mapped[str] = mapped_column(String(160), nullable=False)
    display_name: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    modality: Mapped[str] = mapped_column(String(16), nullable=False, default="chat")
    context_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    max_output_tokens: Mapped[int | None] = mapped_column(Integer, nullable=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    source: Mapped[str] = mapped_column(String(16), nullable=False, default="manual")
    meta: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
