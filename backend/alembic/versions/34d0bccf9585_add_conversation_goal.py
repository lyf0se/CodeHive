"""add conversation goal

Revision ID: 34d0bccf9585
Revises: b1b01b91eea9
Create Date: 2026-11-05 13:58:00.507055

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = '34d0bccf9585'
down_revision: Union[str, Sequence[str], None] = 'b1b01b91eea9'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        "conversations",
        sa.Column("goal", sa.Text(), nullable=False, server_default=""),
    )
    op.alter_column("conversations", "goal", server_default=None)


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column("conversations", "goal")
