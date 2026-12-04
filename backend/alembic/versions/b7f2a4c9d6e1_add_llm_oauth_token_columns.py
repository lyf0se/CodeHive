"""新增 ai_settings 的 OAuth 登录令牌持久化列

Revision ID: b7f2a4c9d6e1
Revises: a8e3d9c1f206
Create Date: 2026-12-04 10:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# Alembic 修订标识
revision: str = "b7f2a4c9d6e1"
down_revision: Union[str, Sequence[str], None] = "a8e3d9c1f206"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """为 ai_settings 增加 OAuth 访问/刷新令牌、过期时间、scope 与 Provider 列。"""
    op.add_column(
        "ai_settings",
        sa.Column("llm_oauth_access_token", sa.Text(), nullable=False, server_default=""),
    )
    op.add_column(
        "ai_settings",
        sa.Column("llm_oauth_refresh_token", sa.Text(), nullable=False, server_default=""),
    )
    op.add_column(
        "ai_settings",
        sa.Column("llm_oauth_expires_at", sa.Float(), nullable=True),
    )
    op.add_column(
        "ai_settings",
        sa.Column(
            "llm_oauth_scope",
            sa.String(length=400),
            nullable=False,
            server_default="",
        ),
    )
    op.add_column(
        "ai_settings",
        sa.Column(
            "llm_oauth_provider",
            sa.String(length=48),
            nullable=False,
            server_default="",
        ),
    )
    op.alter_column("ai_settings", "llm_oauth_access_token", server_default=None)
    op.alter_column("ai_settings", "llm_oauth_refresh_token", server_default=None)
    op.alter_column("ai_settings", "llm_oauth_scope", server_default=None)
    op.alter_column("ai_settings", "llm_oauth_provider", server_default=None)


def downgrade() -> None:
    """回滚：移除 ai_settings 的 OAuth 令牌持久化列。"""
    op.drop_column("ai_settings", "llm_oauth_provider")
    op.drop_column("ai_settings", "llm_oauth_scope")
    op.drop_column("ai_settings", "llm_oauth_expires_at")
    op.drop_column("ai_settings", "llm_oauth_refresh_token")
    op.drop_column("ai_settings", "llm_oauth_access_token")
