"""add approval consumption columns

Revision ID: d8e2a4c6b9f1
Revises: c9d4e7a2b8f5
Create Date: 2026-11-06 10:55:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = 'd8e2a4c6b9f1'
down_revision: Union[str, Sequence[str], None] = 'c9d4e7a2b8f5'
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """Upgrade schema."""
    # allowed-once 的原子消费：consumed_at 非空即表示执行权已被认领；
    # consumed_by 记录消费方（worker / run 标识），仅用于审计。
    # 两列都可空，存量行默认未消费，不改变既有 fail-closed 语义。
    op.add_column(
        'approval_requests',
        sa.Column('consumed_at', sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        'approval_requests',
        sa.Column('consumed_by', sa.String(), nullable=True),
    )


def downgrade() -> None:
    """Downgrade schema."""
    op.drop_column('approval_requests', 'consumed_by')
    op.drop_column('approval_requests', 'consumed_at')
