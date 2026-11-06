from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import JSON, Boolean, Index, Integer, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import CreatedAtMixin, TimestampMixin, new_uuid


class KnowledgeSnapshot(Base, TimestampMixin):
    """知识库快照（KB generation）持久行；``snapshot_id`` 是跨流水线引用的业务键。

    ``versions`` / ``stats`` 只存版本号与计数等小对象，不存源码正文；
    大对象统一走 ``artifacts`` 的 ``artifact_id + hash`` 引用（docs/25 §6.1）。
    """

    __tablename__ = "knowledge_snapshots"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=new_uuid)
    snapshot_id: Mapped[str] = mapped_column(String, nullable=False)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    git_head: Mapped[str | None] = mapped_column(String, nullable=True)
    versions: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    stats: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    freshness: Mapped[str] = mapped_column(String(16), nullable=False, default="fresh")

    __table_args__ = (
        UniqueConstraint("snapshot_id", name="uq_knowledge_snapshots_snapshot_id"),
        Index("ix_knowledge_snapshots_workspace_active", "workspace_id", "active"),
    )


class QueryPlanRecord(Base, CreatedAtMixin):
    """冻结的 ``QueryPlan`` 持久行；与 ``EvidencePackRecord`` 一起满足不变量 K7。"""

    __tablename__ = "query_plans"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=new_uuid)
    query_id: Mapped[str] = mapped_column(String, nullable=False)
    intent: Mapped[str] = mapped_column(String(16), nullable=False)
    snapshot_id: Mapped[str] = mapped_column(String, nullable=False)
    plan: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)

    __table_args__ = (
        UniqueConstraint("query_id", name="uq_query_plans_query_id"),
        Index("ix_query_plans_snapshot", "snapshot_id", "created_at"),
    )


class EvidencePackRecord(Base, CreatedAtMixin):
    """认知证据包持久行；``item_refs`` 只存引用/哈希，不重复存大对象（docs/25:540）。"""

    __tablename__ = "evidence_packs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=new_uuid)
    pack_id: Mapped[str] = mapped_column(String, nullable=False)
    query_id: Mapped[str] = mapped_column(String, nullable=False)
    snapshot_id: Mapped[str] = mapped_column(String, nullable=False)
    query_plan: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    item_refs: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    token_estimate: Mapped[int] = mapped_column(Integer, nullable=False, default=0)

    __table_args__ = (
        UniqueConstraint("pack_id", name="uq_evidence_packs_pack_id"),
        Index("ix_evidence_packs_snapshot", "snapshot_id", "created_at"),
        Index("ix_evidence_packs_query", "query_id"),
    )


class CommandInboxRecord(Base, CreatedAtMixin):
    """幂等命令收件箱持久行；``command_id`` 唯一，重投递不得二次执行。"""

    __tablename__ = "command_inbox"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=new_uuid)
    command_id: Mapped[str] = mapped_column(String, nullable=False)
    session_id: Mapped[str] = mapped_column(String, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    result: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)

    __table_args__ = (
        UniqueConstraint("command_id", name="uq_command_inbox_command_id"),
        Index("ix_command_inbox_session_status", "session_id", "status", "created_at"),
    )


class ArtifactRecord(Base, CreatedAtMixin):
    """产物登记持久行；patch/report/evidence/answer 都只在此存引用与哈希。"""

    __tablename__ = "artifacts"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=new_uuid)
    artifact_id: Mapped[str] = mapped_column(String, nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_ref: Mapped[str | None] = mapped_column(String, nullable=True)
    produced_by: Mapped[str | None] = mapped_column(String, nullable=True)
    derived_from: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    size_bytes: Mapped[int | None] = mapped_column(Integer, nullable=True)

    __table_args__ = (
        UniqueConstraint("artifact_id", name="uq_artifacts_artifact_id"),
        Index("ix_artifacts_kind", "kind", "created_at"),
    )
