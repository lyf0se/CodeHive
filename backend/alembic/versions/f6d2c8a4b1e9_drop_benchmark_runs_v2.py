"""drop benchmark runs v2 table

模型层在 00eaeb4（chore: 裁剪 Harness v2 未接线内核）中删除了
``app/models/benchmarks_v2.py``，但建表迁移 c9d4e7a2b8f5 仍留在链上，
导致新升级的库带着一张模型里已不存在的死表——``alembic check``
因此检测到 remove_table 漂移。本迁移做数据库侧收尾：把这张表删掉，
让 schema 与模型重新一致。

Revision ID: f6d2c8a4b1e9
Revises: c3f8a1b2e405
Create Date: 2026-11-27 12:00:00.000000

"""

from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "f6d2c8a4b1e9"
down_revision: Union[str, Sequence[str], None] = "c3f8a1b2e405"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # 与 c9d4e7a2b8f5 的 downgrade 逐条对称：先索引后表。
    op.drop_index("ix_benchmark_runs_v2_version", table_name="benchmark_runs_v2")
    op.drop_index("ix_benchmark_runs_v2_arm", table_name="benchmark_runs_v2")
    op.drop_table("benchmark_runs_v2")


def downgrade() -> None:
    """Downgrade schema."""
    # 与 c9d4e7a2b8f5 的 upgrade 逐条对称，保证演练可完整回滚。
    op.create_table(
        "benchmark_runs_v2",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("run_uid", sa.String(), nullable=False),
        sa.Column("harness_version", sa.String(length=8), nullable=False),
        sa.Column("agent_mode", sa.String(length=16), nullable=False),
        sa.Column("preset", sa.String(length=16), nullable=False),
        sa.Column("spec_id", sa.String(), nullable=False),
        sa.Column("spec_hash", sa.String(length=64), nullable=False),
        sa.Column("snapshot_id", sa.String(), nullable=True),
        sa.Column("policy_id", sa.String(), nullable=True),
        sa.Column("case_id", sa.String(), nullable=False),
        sa.Column("arm", sa.String(), nullable=False),
        sa.Column("mrr", sa.Float(), nullable=True),
        sa.Column("top1", sa.Float(), nullable=True),
        sa.Column("latency_ms", sa.Float(), nullable=True),
        sa.Column("metrics", sa.JSON(), nullable=False),
        sa.Column("notes", sa.String(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("run_uid", name="uq_benchmark_runs_v2_run_uid"),
    )
    op.create_index(
        "ix_benchmark_runs_v2_arm",
        "benchmark_runs_v2",
        ["arm", "created_at"],
        unique=False,
    )
    op.create_index(
        "ix_benchmark_runs_v2_version",
        "benchmark_runs_v2",
        ["harness_version", "created_at"],
        unique=False,
    )
