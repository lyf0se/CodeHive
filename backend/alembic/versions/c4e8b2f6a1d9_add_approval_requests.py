"""add approval requests table

Revision ID: c4e8b2f6a1d9
Revises: a7d3f9c1e5b8
Create Date: 2026-11-05 23:35:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c4e8b2f6a1d9'
down_revision: Union[str, Sequence[str], None] = 'a7d3f9c1e5b8'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # 列序与 ORM metadata 逐列一致：TimestampMixin 把 updated_at 排在被继承的
    # created_at 之前（declarative 按 MRO 正序收集混入列），此处照实记录。
    op.create_table(
        'approval_requests',
        sa.Column('id', sa.Uuid(), nullable=False),
        sa.Column('request_id', sa.String(), nullable=False),
        sa.Column('stream_id', sa.String(), nullable=False),
        sa.Column('kind', sa.String(length=32), nullable=False),
        sa.Column('status', sa.String(length=16), nullable=False),
        sa.Column('outcome', sa.String(length=32), nullable=True),
        sa.Column('payload', sa.JSON(), nullable=False),
        sa.Column('policy_id', sa.String(), nullable=True),
        sa.Column('asked_seq', sa.Integer(), nullable=False),
        sa.Column('decided_seq', sa.Integer(), nullable=True),
        sa.Column('expires_at', sa.DateTime(timezone=True), nullable=True),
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
        sa.UniqueConstraint('request_id', name='uq_approval_requests_request_id'),
    )
    op.create_index(
        'ix_approval_requests_stream_status',
        'approval_requests',
        ['stream_id', 'status', 'created_at'],
        unique=False,
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_index(
        'ix_approval_requests_stream_status', table_name='approval_requests'
    )
    op.drop_table('approval_requests')
