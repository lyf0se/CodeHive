"""Harness v2 H7 第二刀 · benchmark v2 分表（``benchmark_runs_v2``）。

docs/25 §9.2：旧 benchmark CSV 与 ``benchmark_runs`` 保持不动；v2 结果另以
``harness_version=v2`` 隔离，不能与 v1 数字混算（I12，docs/25 §11.1）。
本模块只**新增**一张 v2 专用表，不触碰 :class:`app.models.benchmark.BenchmarkRun`
（旧表零改动，I12 的表级隔离由「分表 + harness_version 列」共同承载）：

- 列名就叫 ``harness_version``，锁定 docs/25 §11.2 Benchmark 行的
  「v2 单独记录 harness_version、spec_hash、snapshot_id、policy_id」；
- ``run_uid`` 是唯一业务键（``uq_benchmark_runs_v2_run_uid``），形状
  ``v2-<arm>-<case>-<hash>``，防重跑混入；
- 跨方言类型（Uuid/String/Float/JSON/DateTime），无外键——v2 行只通过
  ``spec_id`` / ``snapshot_id`` / ``policy_id`` 以字符串引用冻结对象，
  旧结果保留期间引用对象可能已不存在。
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import JSON, Float, Index, String, UniqueConstraint, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.models.base import CreatedAtMixin, new_uuid


class BenchmarkRunV2(Base, CreatedAtMixin):
    """v2 benchmark 单 case 结果行（docs/25 §9.2 ``harness_version=v2`` 分区）。

    - ``mrr`` / ``top1`` / ``latency_ms`` 是常用指标的物化列（缺则 ``None``）；
      ``metrics`` 原样保留完整指标 dict，不做裁剪——物化列只是读路径便利，
      唯一事实是 ``metrics``。
    - ``harness_version`` 带 Python 端 ``default="v2"``；写入方
      :class:`app.harness.benchmark_v2.BenchmarkV2Store` 仍显式传 ``"v2"``，
      不依赖 default（显式优先于隐式，I12 锁死）。
    """

    __tablename__ = "benchmark_runs_v2"

    id: Mapped[uuid.UUID] = mapped_column(Uuid, primary_key=True, default=new_uuid)
    run_uid: Mapped[str] = mapped_column(String, nullable=False)
    harness_version: Mapped[str] = mapped_column(String(8), nullable=False, default="v2")
    agent_mode: Mapped[str] = mapped_column(String(16), nullable=False)
    preset: Mapped[str] = mapped_column(String(16), nullable=False)
    spec_id: Mapped[str] = mapped_column(String, nullable=False)
    spec_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    snapshot_id: Mapped[str | None] = mapped_column(String, nullable=True)
    policy_id: Mapped[str | None] = mapped_column(String, nullable=True)
    case_id: Mapped[str] = mapped_column(String, nullable=False)
    arm: Mapped[str] = mapped_column(String, nullable=False)
    mrr: Mapped[float | None] = mapped_column(Float, nullable=True)
    top1: Mapped[float | None] = mapped_column(Float, nullable=True)
    latency_ms: Mapped[float | None] = mapped_column(Float, nullable=True)
    metrics: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    notes: Mapped[str | None] = mapped_column(String, nullable=True)

    __table_args__ = (
        UniqueConstraint("run_uid", name="uq_benchmark_runs_v2_run_uid"),
        Index("ix_benchmark_runs_v2_arm", "arm", "created_at"),
        Index("ix_benchmark_runs_v2_version", "harness_version", "created_at"),
    )
