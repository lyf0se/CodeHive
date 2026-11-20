"""新增网页抓取 web_fetch 的 API 路径与密钥配置列

Revision ID: b2e5d9c3f104
Revises: a1f4c8e2d903
Create Date: 2026-11-20 13:36:00.000000

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa


# revision identifiers, used by Alembic.
revision: str = "b2e5d9c3f104"
down_revision: Union[str, Sequence[str], None] = "a1f4c8e2d903"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    """升级数据库结构：为 ai_settings 增加 web_fetch_url 与 web_fetch_api_key。"""
    op.add_column(
        "ai_settings",
        sa.Column(
            "web_fetch_url",
            sa.String(length=400),
            nullable=False,
            server_default="https://api.deepseek.com/v1/tools/fetch",
        ),
    )
    op.add_column(
        "ai_settings",
        sa.Column(
            "web_fetch_api_key",
            sa.Text(),
            nullable=False,
            server_default="",
        ),
    )
    op.alter_column("ai_settings", "web_fetch_url", server_default=None)
    op.alter_column("ai_settings", "web_fetch_api_key", server_default=None)


def downgrade() -> None:
    """回滚数据库结构：移除 ai_settings 的 web_fetch_url 与 web_fetch_api_key。"""
    op.drop_column("ai_settings", "web_fetch_api_key")
    op.drop_column("ai_settings", "web_fetch_url")
