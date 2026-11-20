"""新增多模型套餐 llm_profiles 持久化列

Revision ID: c3f8a1b2e405
Revises: b2e5d9c3f104
Create Date: 2026-11-20 17:06:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "c3f8a1b2e405"
down_revision: Union[str, Sequence[str], None] = "b2e5d9c3f104"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """升级数据库结构：为 ai_settings 增加 llm_profiles JSON 文本列。"""
    op.add_column(
        "ai_settings",
        sa.Column(
            "llm_profiles",
            sa.Text(),
            nullable=False,
            server_default="",
        ),
    )
    op.alter_column("ai_settings", "llm_profiles", server_default=None)


def downgrade() -> None:
    """回滚数据库结构：移除 ai_settings 的 llm_profiles 列。"""
    op.drop_column("ai_settings", "llm_profiles")
