"""add import binding columns

Revision ID: b3f7a1c9d2e4
Revises: 4a6808939039
Create Date: 2026-11-02 00:00:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'b3f7a1c9d2e4'
down_revision: Union[str, Sequence[str], None] = '4a6808939039'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    op.add_column(
        'file_imports',
        sa.Column('module', sa.Text(), nullable=False, server_default=sa.text("''")),
    )
    op.add_column(
        'file_imports',
        sa.Column('local_name', sa.Text(), nullable=False, server_default=sa.text("''")),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('file_imports', 'local_name')
    op.drop_column('file_imports', 'module')
