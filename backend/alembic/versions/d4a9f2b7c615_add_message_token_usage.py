"""add message token usage columns

Revision ID: d4a9f2b7c615
Revises: c7d1e5a93b42
Create Date: 2026-11-04 17:30:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd4a9f2b7c615'
down_revision: Union[str, Sequence[str], None] = 'c7d1e5a93b42'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'messages',
        sa.Column('tokens_in', sa.Integer(), nullable=False, server_default='0'),
    )
    op.add_column(
        'messages',
        sa.Column('tokens_out', sa.Integer(), nullable=False, server_default='0'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('messages', 'tokens_out')
    op.drop_column('messages', 'tokens_in')
