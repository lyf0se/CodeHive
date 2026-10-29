from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import ForeignKey, Index, JSON, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import CreatedAtMixin, new_uuid
from app.models.enums import TestStatus


class TestRun(Base, CreatedAtMixin):
    __tablename__ = "test_runs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=new_uuid)
    workspace_id: Mapped[uuid.UUID] = mapped_column(
        Uuid, ForeignKey("workspaces.id", ondelete="CASCADE"), nullable=False
    )
    agent_run_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid, ForeignKey("agent_runs.id", ondelete="SET NULL"), nullable=True
    )
    language: Mapped[str] = mapped_column(String(32), nullable=False)
    # run = 用户直接运行的仓库测试；generated = 生成后立即执行的测试草稿
    kind: Mapped[str] = mapped_column(String(16), nullable=False, default="run")
    command: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=TestStatus.ERROR.value
    )
    exit_code: Mapped[int | None] = mapped_column(nullable=True)
    stdout: Mapped[str] = mapped_column(Text, nullable=False, default="")
    stderr: Mapped[str] = mapped_column(Text, nullable=False, default="")
    duration_ms: Mapped[int] = mapped_column(nullable=False, default=0)
    summary: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    # 生成类运行的产物：target、test_path、test_code、generation_status
    artifact: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)

    __table_args__ = (Index("ix_test_runs_workspace", "workspace_id", "created_at"),)
