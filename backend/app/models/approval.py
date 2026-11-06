from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Index, Integer, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import TimestampMixin, new_uuid


class ApprovalRequestRecord(Base, TimestampMixin):
    """持久审批请求行（docs/25 §9.1 ``approval_requests``）。

    ``request_id`` 是跨流水线引用的业务键且全局唯一：同一次审批在重投递、
    刷新、多 worker 场景下只能对应一行。``payload`` 只存请求上下文摘要，
    不塞源码 / patch 等大对象（大对象走 ``artifacts`` 的 ``artifact_id + hash``）。

    ``status`` 只有 ``pending`` / ``decided`` 两态；``outcome`` 只在 decided
    后写入，取值见 H0 ``ApprovalOutcome``。超时由 ``outcome="unavailable"``
    表达，**不是允许**。
    """

    __tablename__ = "approval_requests"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=new_uuid)
    request_id: Mapped[str] = mapped_column(String, nullable=False)
    stream_id: Mapped[str] = mapped_column(String, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    outcome: Mapped[str | None] = mapped_column(String(32), nullable=True)
    payload: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    policy_id: Mapped[str | None] = mapped_column(String, nullable=True)
    asked_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    decided_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # allowed-once 的原子消费戳：落盘执行前由 ``ApprovalStore.consume`` 条件
    # UPDATE 认领；非空即表示该审批的执行权已被某个 worker / run 取走，
    # 其余并发 worker 不得再执行（exactly-once 的持久化依据）。
    consumed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    # 消费方标识（worker / run），仅用于审计与排障，不参与幂等判断。
    consumed_by: Mapped[str | None] = mapped_column(String, nullable=True)

    __table_args__ = (
        UniqueConstraint("request_id", name="uq_approval_requests_request_id"),
        Index(
            "ix_approval_requests_stream_status", "stream_id", "status", "created_at"
        ),
    )
