"""新增模型鉴权方式与角色模型路由持久化列

Revision ID: a1f4c8e2d903
Revises: d8e2a4c6b9f1
Create Date: 2026-11-20 12:40:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "a1f4c8e2d903"
down_revision: Union[str, Sequence[str], None] = "d8e2a4c6b9f1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """升级数据库结构：为 ai_settings 增加 llm_auth_type 与 llm_role_models。"""
    op.add_column(
        "ai_settings",
        sa.Column(
            "llm_auth_type",
            sa.String(length=24),
            nullable=False,
            server_default="api_key",
        ),
    )
    op.add_column(
        "ai_settings",
        sa.Column(
            "llm_role_models",
            sa.Text(),
            nullable=False,
            server_default="",
        ),
    )
    op.alter_column("ai_settings", "llm_auth_type", server_default=None)
    op.alter_column("ai_settings", "llm_role_models", server_default=None)


def downgrade() -> None:
    """回滚数据库结构：移除 ai_settings 的 llm_auth_type 与 llm_role_models。"""
    op.drop_column("ai_settings", "llm_role_models")
    op.drop_column("ai_settings", "llm_auth_type")
