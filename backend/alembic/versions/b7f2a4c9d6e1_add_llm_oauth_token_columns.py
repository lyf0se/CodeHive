"""新增 ai_settings 的 OAuth 登录令牌持久化列

依赖 s3-b 分支的迁移 ``2d8e36e0f41d``（messages 缓存/费用列）：
按评审约定的「先 s3-b 后 s3-d」合并顺序，把本迁移接在其后形成单链，
避免二者同时以 ``a8e3d9c1f206`` 为父节点产生双 head。
单独检出本分支时 ``alembic`` 需要 s3-b 的迁移文件同时存在。

Revision ID: b7f2a4c9d6e1
Revises: 2d8e36e0f41d
Create Date: 2026-12-04 10:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# Alembic 修订标识
revision: str = "b7f2a4c9d6e1"
down_revision: Union[str, Sequence[str], None] = "2d8e36e0f41d"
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
    # 使用 batch 模式改写列默认值：SQLite 不支持直接 ALTER COLUMN，
    # batch_alter_table 会以“重建表”方式兼容升降级。
    with op.batch_alter_table("ai_settings") as batch_op:
        batch_op.alter_column("llm_oauth_access_token", server_default=None)
        batch_op.alter_column("llm_oauth_refresh_token", server_default=None)
        batch_op.alter_column("llm_oauth_scope", server_default=None)
        batch_op.alter_column("llm_oauth_provider", server_default=None)


def downgrade() -> None:
    """回滚：移除 ai_settings 的 OAuth 令牌持久化列。"""
    with op.batch_alter_table("ai_settings") as batch_op:
        batch_op.drop_column("llm_oauth_provider")
        batch_op.drop_column("llm_oauth_scope")
        batch_op.drop_column("llm_oauth_expires_at")
        batch_op.drop_column("llm_oauth_refresh_token")
        batch_op.drop_column("llm_oauth_access_token")
