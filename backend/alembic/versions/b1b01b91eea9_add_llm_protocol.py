"""add llm protocol

Revision ID: b1b01b91eea9
Revises: d4a9f2b7c615
Create Date: 2026-11-05 10:42:21.010684

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b1b01b91eea9'
down_revision: Union[str, Sequence[str], None] = 'd4a9f2b7c615'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "ai_settings",
        sa.Column("llm_protocol", sa.String(length=24), nullable=False, server_default="openai"),
    )
    op.alter_column("ai_settings", "llm_protocol", server_default=None)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("ai_settings", "llm_protocol")
