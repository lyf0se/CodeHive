"""add ai_model_entries directory

Revision ID: c7d1e5a93b42
Revises: 9f2b6c4d8a10
Create Date: 2026-11-04 13:40:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'c7d1e5a93b42'
down_revision: Union[str, Sequence[str], None] = '9f2b6c4d8a10'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.create_table(
        'ai_model_entries',
        sa.Column('id', sa.Uuid(), primary_key=True),
        sa.Column('provider_id', sa.String(length=48), nullable=False),
        sa.Column('model_id', sa.String(length=160), nullable=False),
        sa.Column('display_name', sa.String(length=160), nullable=False, server_default=''),
        sa.Column('modality', sa.String(length=16), nullable=False, server_default='chat'),
        sa.Column('context_tokens', sa.Integer(), nullable=True),
        sa.Column('max_output_tokens', sa.Integer(), nullable=True),
        sa.Column('enabled', sa.Boolean(), nullable=False, server_default=sa.text('true')),
        sa.Column('source', sa.String(length=16), nullable=False, server_default='manual'),
        sa.Column('meta', sa.JSON(), nullable=False, server_default=sa.text("'{}'::json")),
        sa.Column('created_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column('updated_at', sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint('provider_id', 'model_id', name='uq_ai_model_provider_model'),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_table('ai_model_entries')
