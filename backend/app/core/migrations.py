"""启动时的数据库迁移：Alembic 接管建表与升级。

- 空库：直接 `upgrade head`；
- 已有库且没有 `alembic_version`：
  - 如果已经有 `messages.steps`，说明结构是当前版本，直接 `stamp head`；
  - 否则先 `stamp` 到基线，再 `upgrade head`，补上后续迁移（例如 steps/todos 列）。
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

from app.core.config import settings

logger = logging.getLogger(__name__)

BACKEND_ROOT = Path(__file__).resolve().parents[2]

# CR-15：alembic 自身不做并发保护，多 worker 同时启动会并发跑 upgrade
# 造成重复迁移冲突。用会话级 advisory lock 串行化（锁由本连接持有，
# alembic 在自己的连接里执行迁移；持有锁的连接先等迁移完成再释放）。
_ADVISORY_LOCK_KEY = 0x436F646548697665  # b"CodeHive" 的整数值


def alembic_config() -> Config:
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    config.set_main_option("sqlalchemy.url", settings.database_url.replace("%", "%%"))
    config.attributes["database_url"] = settings.database_url
    config.attributes["configure_logging"] = False
    logging.getLogger("alembic.runtime.plugins").setLevel(logging.WARNING)
    return config


async def upgrade_database() -> None:
    from app.core.db import engine

    config = alembic_config()
    async with engine.connect() as connection:
        await connection.execute(
            text("SELECT pg_advisory_lock(:key)"), {"key": _ADVISORY_LOCK_KEY}
        )
        try:
            has_version = await connection.run_sync(
                lambda sync: inspect(sync).has_table("alembic_version")
            )
            has_schema = await connection.run_sync(
                lambda sync: inspect(sync).has_table("workspaces")
            )
            has_steps = (
                await connection.run_sync(
                    lambda sync: any(
                        column["name"] == "steps"
                        for column in inspect(sync).get_columns("messages")
                    )
                )
                if has_schema
                else False
            )

            if not has_version and has_schema:
                base = ScriptDirectory.from_config(config).get_base()
                target = "head" if has_steps else base
                logger.info("existing database without alembic_version; stamping %s", target)
                await asyncio.to_thread(command.stamp, config, target)

            await asyncio.to_thread(command.upgrade, config, "head")
        finally:
            await connection.execute(
                text("SELECT pg_advisory_unlock(:key)"), {"key": _ADVISORY_LOCK_KEY}
            )
