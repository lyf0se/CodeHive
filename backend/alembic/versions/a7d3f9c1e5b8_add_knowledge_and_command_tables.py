"""add knowledge and command tables

Revision ID: a7d3f9c1e5b8
Revises: f1c8e3a5d7b2
Create Date: 2026-11-05 23:20:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'a7d3f9c1e5b8'
down_revision: Union[str, Sequence[str], None] = 'f1c8e3a5d7b2'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # 列序与 ORM metadata 逐列一致：TimestampMixin 把 updated_at 排在被继承的
    # created_at 之前（declarative 按 MRO 正序收集混入列），此处照实记录。
    op.create_table(
        'knowledge_snapshots',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('snapshot_id', sa.String(), nullable=False),
        sa.Column('workspace_id', sa.Uuid(), nullable=True),
        sa.Column('git_head', sa.String(), nullable=True),
        sa.Column('versions', sa.JSON(), nullable=False),
        sa.Column('stats', sa.JSON(), nullable=False),
        sa.Column('active', sa.Boolean(), nullable=False),
        sa.Column('freshness', sa.String(length=16), nullable=False),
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
        sa.UniqueConstraint('snapshot_id', name='uq_knowledge_snapshots_snapshot_id'),
    )
    op.create_index(
        'ix_knowledge_snapshots_workspace_active',
        'knowledge_snapshots',
        ['workspace_id', 'active'],
        unique=False,
    )
    op.create_table(
        'query_plans',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('query_id', sa.String(), nullable=False),
        sa.Column('intent', sa.String(length=16), nullable=False),
        sa.Column('snapshot_id', sa.String(), nullable=False),
        sa.Column('plan', sa.JSON(), nullable=False),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('query_id', name='uq_query_plans_query_id'),
    )
    op.create_index(
        'ix_query_plans_snapshot',
        'query_plans',
        ['snapshot_id', 'created_at'],
        unique=False,
    )
    op.create_table(
        'evidence_packs',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('pack_id', sa.String(), nullable=False),
        sa.Column('query_id', sa.String(), nullable=False),
        sa.Column('snapshot_id', sa.String(), nullable=False),
        sa.Column('query_plan', sa.JSON(), nullable=False),
        sa.Column('item_refs', sa.JSON(), nullable=False),
        sa.Column('content_hash', sa.String(length=64), nullable=False),
        sa.Column('token_estimate', sa.Integer(), nullable=False),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('pack_id', name='uq_evidence_packs_pack_id'),
    )
    op.create_index(
        'ix_evidence_packs_snapshot',
        'evidence_packs',
        ['snapshot_id', 'created_at'],
        unique=False,
    )
    op.create_index(
        'ix_evidence_packs_query',
        'evidence_packs',
        ['query_id'],
        unique=False,
    )
    op.create_table(
        'command_inbox',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('command_id', sa.String(), nullable=False),
        sa.Column('session_id', sa.String(), nullable=False),
        sa.Column('kind', sa.String(length=32), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('result', sa.JSON(), nullable=True),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('command_id', name='uq_command_inbox_command_id'),
    )
    op.create_index(
        'ix_command_inbox_session_status',
        'command_inbox',
        ['session_id', 'status', 'created_at'],
        unique=False,
    )
    op.create_table(
        'artifacts',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('artifact_id', sa.String(), nullable=False),
        sa.Column('kind', sa.String(length=32), nullable=False),
        sa.Column('content_hash', sa.String(length=64), nullable=False),
        sa.Column('storage_ref', sa.String(), nullable=True),
        sa.Column('produced_by', sa.String(), nullable=True),
        sa.Column('derived_from', sa.JSON(), nullable=False),
        sa.Column('size_bytes', sa.Integer(), nullable=True),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('artifact_id', name='uq_artifacts_artifact_id'),
    )
    op.create_index(
        'ix_artifacts_kind',
        'artifacts',
        ['kind', 'created_at'],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index('ix_artifacts_kind', table_name='artifacts')
    op.drop_table('artifacts')
    op.drop_index(
        'ix_command_inbox_session_status', table_name='command_inbox'
    )
    op.drop_table('command_inbox')
    op.drop_index('ix_evidence_packs_query', table_name='evidence_packs')
    op.drop_index('ix_evidence_packs_snapshot', table_name='evidence_packs')
    op.drop_table('evidence_packs')
    op.drop_index('ix_query_plans_snapshot', table_name='query_plans')
    op.drop_table('query_plans')
    op.drop_index(
        'ix_knowledge_snapshots_workspace_active', table_name='knowledge_snapshots'
    )
    op.drop_table('knowledge_snapshots')
