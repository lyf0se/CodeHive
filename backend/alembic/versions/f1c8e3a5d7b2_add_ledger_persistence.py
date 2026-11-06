"""add ledger persistence

Revision ID: f1c8e3a5d7b2
Revises: 34d0bccf9585
Create Date: 2026-11-05 19:50:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'f1c8e3a5d7b2'
down_revision: Union[str, Sequence[str], None] = '34d0bccf9585'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'ledger_events',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('event_id', sa.String(), nullable=False),
        sa.Column('stream_id', sa.String(), nullable=False),
        sa.Column('stream_kind', sa.String(), nullable=False),
        sa.Column('seq', sa.Integer(), nullable=False),
        sa.Column('type', sa.String(), nullable=False),
        sa.Column('actor', sa.String(), nullable=False),
        sa.Column('workspace_id', sa.String(), nullable=False),
        sa.Column('snapshot_id', sa.String(), nullable=True),
        sa.Column('policy_id', sa.String(), nullable=True),
        sa.Column('causation_id', sa.String(), nullable=True),
        sa.Column('correlation_id', sa.String(), nullable=True),
        sa.Column('model_visible', sa.Boolean(), nullable=False),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column(
            'schema_version', sa.Integer(), server_default=sa.text('1'), nullable=False
        ),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint('event_id', name='uq_ledger_events_event_id'),
        sa.UniqueConstraint('stream_id', 'seq', name='uq_ledger_events_stream_seq'),
    )
    op.create_table(
        'projection_snapshots',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('stream_id', sa.String(), nullable=False),
        sa.Column('target', sa.String(), nullable=False),
        sa.Column('last_seq', sa.Integer(), nullable=False),
        sa.Column(
            'schema_version', sa.Integer(), server_default=sa.text('1'), nullable=False
        ),
        sa.Column('snapshot', sa.JSON(), nullable=False),
        sa.Column(
            'created_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.Column(
            'updated_at',
            sa.DateTime(timezone=True),
            server_default=sa.text('now()'),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint('id'),
        sa.UniqueConstraint(
            'stream_id', 'target', name='uq_projection_snapshots_stream_target'
        ),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('projection_snapshots')
    op.drop_table('ledger_events')
