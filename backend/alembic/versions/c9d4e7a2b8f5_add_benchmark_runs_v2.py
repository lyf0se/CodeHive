"""add benchmark runs v2 table

Revision ID: c9d4e7a2b8f5
Revises: e5b0c9d2a7f1
Create Date: 2026-11-06 00:40:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c9d4e7a2b8f5'
down_revision: Union[str, Sequence[str], None] = 'e5b0c9d2a7f1'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # docs/25 §9.2：v2 benchmark 结果以 harness_version=v2 分表隔离（I12），
    # 旧表 benchmark_runs 不做任何改动，本迁移只新增 benchmark_runs_v2。
    op.create_table(
        'benchmark_runs_v2',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('run_uid', sa.String(), nullable=False),
        sa.Column('harness_version', sa.String(length=8), nullable=False),
        sa.Column('agent_mode', sa.String(length=16), nullable=False),
        sa.Column('preset', sa.String(length=16), nullable=False),
        sa.Column('spec_id', sa.String(), nullable=False),
        sa.Column('spec_hash', sa.String(length=64), nullable=False),
        sa.Column('snapshot_id', sa.String(), nullable=True),
        sa.Column('policy_id', sa.String(), nullable=True),
        sa.Column('case_id', sa.String(), nullable=False),
        sa.Column('arm', sa.String(), nullable=False),
        sa.Column('mrr', sa.Float(), nullable=True),
        sa.Column('top1', sa.Float(), nullable=True),
        sa.Column('latency_ms', sa.Float(), nullable=True),
        sa.Column('metrics', sa.JSON(), nullable=False),
        sa.Column('notes', sa.String(), nullable=True),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('run_uid', name='uq_benchmark_runs_v2_run_uid'),
    )
    op.create_index(
        'ix_benchmark_runs_v2_arm',
        'benchmark_runs_v2',
        ['arm', 'created_at'],
        unique=False,
    )
    op.create_index(
        'ix_benchmark_runs_v2_version',
        'benchmark_runs_v2',
        ['harness_version', 'created_at'],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_benchmark_runs_v2_version', table_name='benchmark_runs_v2')
    op.drop_index('ix_benchmark_runs_v2_arm', table_name='benchmark_runs_v2')
    op.drop_table('benchmark_runs_v2')
