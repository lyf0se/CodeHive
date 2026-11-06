from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, DateTime, Index, Integer, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import CreatedAtMixin, TimestampMixin, new_uuid


class RunSpecRecord(Base, CreatedAtMixin):
    """冻结 RunSpec 持久行（docs/25 §9.1 ``run_specs``「冻结图」）。

    不变量 I1：一个 Run 只绑一个冻结 RunSpec。``spec_id`` 是跨流水线引用的
    业务键且全局唯一；``frozen_spec`` 存 ``RunSpec.model_dump(mode="json")``
    的冻结结果，落库后不再改动——amend/supersede 生成新 ``spec_id`` 并在
    ``superseded_by`` 里记录后继，而不是改写旧行。
    """

    __tablename__ = "run_specs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=new_uuid)
    spec_id: Mapped[str] = mapped_column(String, nullable=False)
    run_id: Mapped[str] = mapped_column(String, nullable=False)
    preset: Mapped[str] = mapped_column(String(16), nullable=False)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    session_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    snapshot_id: Mapped[str | None] = mapped_column(String, nullable=True)
    policy_id: Mapped[str | None] = mapped_column(String, nullable=True)
    frozen_spec: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    frozen_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    superseded_by: Mapped[str | None] = mapped_column(String, nullable=True)

    __table_args__ = (
        UniqueConstraint("spec_id", name="uq_run_specs_spec_id"),
        Index("ix_run_specs_run", "run_id"),
    )


class RunNodeRecord(Base, TimestampMixin):
    """节点实例持久行（docs/25 §9.1 ``run_nodes``「site/instance」）。

    唯一键是 ``(run_id, node_id, instance_id)``：同一 site 的 bounded loop
    会产生多个 instance，各自成行、互不覆盖；``budget`` / ``usage`` 只存
    计数等小对象，节点产物走 ``result_artifact_id + artifacts.content_hash``
    引用，不在这里塞正文。
    """

    __tablename__ = "run_nodes"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=new_uuid)
    run_id: Mapped[str] = mapped_column(String, nullable=False)
    node_id: Mapped[str] = mapped_column(String, nullable=False)
    instance_id: Mapped[str] = mapped_column(String, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    spec_id: Mapped[str | None] = mapped_column(String, nullable=True)
    policy_id: Mapped[str | None] = mapped_column(String, nullable=True)
    budget: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    usage: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    result_artifact_id: Mapped[str | None] = mapped_column(String, nullable=True)
    error: Mapped[str | None] = mapped_column(String, nullable=True)

    __table_args__ = (
        UniqueConstraint(
            "run_id", "node_id", "instance_id", name="uq_run_nodes_instance"
        ),
        Index("ix_run_nodes_run", "run_id", "node_id"),
    )


class WorkspaceChangeRecord(Base, CreatedAtMixin):
    """落盘审计持久行（docs/25 §9.1 ``workspace_changes``）。

    ``change_id`` 是幂等键；``file_paths`` 只记录被改动文件的路径列表，
    **不存 patch 正文**（I7：ApplyGate 写真实工作区，patch 本体走
    PatchOverlay / ``artifacts`` 的 ``patch_id + content_hash`` 引用）。
    """

    __tablename__ = "workspace_changes"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=new_uuid)
    change_id: Mapped[str] = mapped_column(String, nullable=False)
    run_id: Mapped[str | None] = mapped_column(String, nullable=True)
    patch_id: Mapped[str | None] = mapped_column(String, nullable=True)
    workspace_id: Mapped[uuid.UUID | None] = mapped_column(Uuid, nullable=True)
    applied_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    file_paths: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    content_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)

    __table_args__ = (
        UniqueConstraint("change_id", name="uq_workspace_changes_change_id"),
        Index("ix_workspace_changes_run", "run_id"),
    )


class AssemblyRunRecord(Base, CreatedAtMixin):
    """可解释装配持久行（docs/25 §9.1 ``assembly_runs``）。

    ``assembly_id`` 是业务键；``providers`` 只存 provider/模型档位引用，
    ``config_hash`` 对 ``profile + providers + enforcement`` 的解析结果
    做指纹，保证同一次装配可复算、可对账。
    """

    __tablename__ = "assembly_runs"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=new_uuid)
    assembly_id: Mapped[str] = mapped_column(String, nullable=False)
    profile: Mapped[str] = mapped_column(String(32), nullable=False, default="default")
    providers: Mapped[list[Any]] = mapped_column(JSON, nullable=False, default=list)
    config_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    enforcement: Mapped[str] = mapped_column(String(16), nullable=False, default="full")

    __table_args__ = (
        UniqueConstraint("assembly_id", name="uq_assembly_runs_assembly_id"),
        Index("ix_assembly_runs_created", "created_at"),
    )
