"""drop rerank columns from ai_settings

移除不再需要的重排序模型配置字段（rerank_provider / rerank_base_url /
rerank_model / rerank_api_key / rerank_enabled）。

Revision ID: a8e3d9c1f206
Revises: f6d2c8a4b1e9
Create Date: 2026-12-01 11:00:00.000000

"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


# Alembic 修订标识
revision: str = "a8e3d9c1f206"
down_revision: Union[str, Sequence[str], None] = "f6d2c8a4b1e9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """删除 ai_settings 表中的重排序相关列。"""
    op.drop_column("ai_settings", "rerank_enabled")
    op.drop_column("ai_settings", "rerank_api_key")
    op.drop_column("ai_settings", "rerank_model")
    op.drop_column("ai_settings", "rerank_base_url")
    op.drop_column("ai_settings", "rerank_provider")


def downgrade() -> None:
    """回滚时对称恢复 ai_settings 表中的重排序相关列。"""
    op.add_column(
        "ai_settings",
        sa.Column(
            "rerank_provider",
            sa.String(length=48),
            server_default="",
            nullable=False,
        ),
    )
    op.add_column(
        "ai_settings",
        sa.Column(
            "rerank_base_url",
            sa.String(length=400),
            server_default="",
            nullable=False,
        ),
    )
    op.add_column(
        "ai_settings",
        sa.Column(
            "rerank_model",
            sa.String(length=160),
            server_default="",
            nullable=False,
        ),
    )
    op.add_column(
        "ai_settings",
        sa.Column(
            "rerank_api_key",
            sa.Text(),
            server_default="",
            nullable=False,
        ),
    )
    op.add_column(
        "ai_settings",
        sa.Column(
            "rerank_enabled",
            sa.Boolean(),
            server_default=sa.text("false"),
            nullable=False,
        ),
    )
