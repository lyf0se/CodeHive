"""新增 ai_settings 的 OAuth 凭据归属 base_url 列

OAuth 令牌必须与登录时的 provider + base_url 绑定：仅比较当前配置的
base_url 可被“先改 base、再切 oauth”的两步操作绕过，把令牌发往攻击者
选择的主机。本迁移只新增列，不回填历史行——历史令牌缺少可信的登录
base 记录，升级后需重新登录以建立归属，避免把已被改写的当前 base
误认为登录 base。

Revision ID: c8d3f1a7b920
Revises: b7f2a4c9d6e1
Create Date: 2026-12-04 12:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# Alembic 修订标识
revision: str = "c8d3f1a7b920"
down_revision: Union[str, Sequence[str], None] = "b7f2a4c9d6e1"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """为 ai_settings 增加 OAuth 登录 base_url 归属列。"""
    op.add_column(
        "ai_settings",
        sa.Column(
            "llm_oauth_base_url",
            sa.String(length=400),
            nullable=False,
            server_default="",
        ),
    )
    # SQLite 不支持直接 ALTER COLUMN，使用 batch 模式重建表以保证兼容。
    with op.batch_alter_table("ai_settings") as batch_op:
        batch_op.alter_column("llm_oauth_base_url", server_default=None)


def downgrade() -> None:
    """回滚：移除 OAuth 登录 base_url 归属列。"""
    with op.batch_alter_table("ai_settings") as batch_op:
        batch_op.drop_column("llm_oauth_base_url")
