from __future__ import annotations

import asyncio
import logging
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import async_engine_from_config

from app import models  # noqa: F401  (register metadata)
from app.core.config import settings
from app.core.db import Base

config = context.config
if config.config_file_name is not None and config.attributes.get(
    "configure_logging", True
):
    fileConfig(config.config_file_name)
else:
    # 应用启动时由自己的 logging 配置接管，安静掉 Alembic 的插件日志。
    logging.getLogger("alembic.runtime.plugins").setLevel(logging.WARNING)

# 连接串来自应用配置（.env / 环境变量），不写死在 alembic.ini 里。
database_url = (
    os.environ.get("ALEMBIC_DATABASE_URL")
    or config.attributes.get("database_url")
    or settings.database_url
)
config.set_main_option("sqlalchemy.url", database_url.replace("%", "%%"))
target_metadata = Base.metadata


def include_object(object, name, type_, reflected, compare_to):
    """HNSW / partial 索引由迁移里的原生 SQL 创建，不在模型 metadata 中，跳过比较。"""
    if type_ == "index" and name in {
        "ix_chunks_embedding_hnsw",
        "ix_memory_embedding_hnsw",
        "ix_memory_active",
    }:
        return False
    return True


def run_migrations_offline() -> None:
    context.configure(
        url=database_url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        include_object=include_object,
    )
    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )
    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)
    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
