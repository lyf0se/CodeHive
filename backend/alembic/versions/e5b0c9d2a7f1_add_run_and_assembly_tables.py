"""add run and assembly tables

Revision ID: e5b0c9d2a7f1
Revises: c4e8b2f6a1d9
Create Date: 2026-11-06 00:05:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'e5b0c9d2a7f1'
down_revision: Union[str, Sequence[str], None] = 'c4e8b2f6a1d9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # 列序与 ORM metadata 逐列一致：TimestampMixin 把 updated_at 排在被继承的
    # created_at 之前（declarative 按 MRO 正序收集混入列），此处照实记录。
    op.create_table(
        'run_specs',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('spec_id', sa.String(), nullable=False),
        sa.Column('run_id', sa.String(), nullable=False),
        sa.Column('preset', sa.String(length=16), nullable=False),
        sa.Column('workspace_id', sa.Uuid(), nullable=True),
        sa.Column('session_id', sa.Uuid(), nullable=True),
        sa.Column('snapshot_id', sa.String(), nullable=True),
        sa.Column('policy_id', sa.String(), nullable=True),
        sa.Column('frozen_spec', sa.JSON(), nullable=False),
        sa.Column('content_hash', sa.String(length=64), nullable=False),
        sa.Column('frozen_at', sa.DateTime(timezone=True), nullable=True),
        sa.Column('superseded_by', sa.String(), nullable=True),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('spec_id', name='uq_run_specs_spec_id'),
    )
    op.create_index('ix_run_specs_run', 'run_specs', ['run_id'], unique=False)
    op.create_table(
        'run_nodes',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('run_id', sa.String(), nullable=False),
        sa.Column('node_id', sa.String(), nullable=False),
        sa.Column('instance_id', sa.String(), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('spec_id', sa.String(), nullable=True),
        sa.Column('policy_id', sa.String(), nullable=True),
        sa.Column('budget', sa.JSON(), nullable=False),
        sa.Column('usage', sa.JSON(), nullable=False),
        sa.Column('result_artifact_id', sa.String(), nullable=True),
        sa.Column('error', sa.String(), nullable=True),
        sa.Column(
            'updated_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'run_id', 'node_id', 'instance_id', name='uq_run_nodes_instance'
        ),
    )
    op.create_index(
        'ix_run_nodes_run', 'run_nodes', ['run_id', 'node_id'], unique=False
    )
    op.create_table(
        'workspace_changes',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('change_id', sa.String(), nullable=False),
        sa.Column('run_id', sa.String(), nullable=True),
        sa.Column('patch_id', sa.String(), nullable=True),
        sa.Column('workspace_id', sa.Uuid(), nullable=True),
        sa.Column('applied_seq', sa.Integer(), nullable=True),
        sa.Column('file_paths', sa.JSON(), nullable=False),
        sa.Column('content_hash', sa.String(length=64), nullable=True),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('change_id', name='uq_workspace_changes_change_id'),
    )
    op.create_index(
        'ix_workspace_changes_run', 'workspace_changes', ['run_id'], unique=False
    )
    op.create_table(
        'assembly_runs',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('assembly_id', sa.String(), nullable=False),
        sa.Column('profile', sa.String(length=32), nullable=False),
        sa.Column('providers', sa.JSON(), nullable=False),
        sa.Column('config_hash', sa.String(length=64), nullable=False),
        sa.Column('enforcement', sa.String(length=16), nullable=False),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('assembly_id', name='uq_assembly_runs_assembly_id'),
    )
    op.create_index(
        'ix_assembly_runs_created', 'assembly_runs', ['created_at'], unique=False
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_assembly_runs_created', table_name='assembly_runs')
    op.drop_table('assembly_runs')
    op.drop_index('ix_workspace_changes_run', table_name='workspace_changes')
    op.drop_table('workspace_changes')
    op.drop_index('ix_run_nodes_run', table_name='run_nodes')
    op.drop_table('run_nodes')
    op.drop_index('ix_run_specs_run', table_name='run_specs')
    op.drop_table('run_specs')
