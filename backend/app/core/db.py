from __future__ import annotations

import logging
import os
import sys
from collections.abc import AsyncIterator
from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.pool import NullPool

from app.core.config import settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


def _use_null_pool() -> bool:
    """pytest 环境下混用多种事件循环作用域，启用 NullPool 避免跨 loop 复用旧连接。"""
    return (
        os.environ.get("CODEHIVE_DB_NULLPOOL") == "1"
        or "pytest" in sys.modules
        or bool(os.environ.get("PYTEST_CURRENT_TEST"))
    )


def _create_engine() -> AsyncEngine:
    """按运行环境创建异步数据库引擎（测试用 NullPool，生产用连接池）。"""
    if _use_null_pool():
        return create_async_engine(
            settings.database_url,
            echo=False,
            poolclass=NullPool,
        )
    return create_async_engine(
        settings.database_url,
        echo=False,
        pool_pre_ping=True,
        pool_size=5,
        max_overflow=10,
    )


engine = _create_engine()

SessionLocal = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
    autoflush=False,
)


async def get_db() -> AsyncIterator[AsyncSession]:
    async with SessionLocal() as session:
        yield session


async def init_db() -> None:
    """启动时用 Alembic 创建/升级表结构（空库建全套，老库补迁移）。"""
    from app.core.migrations import upgrade_database

    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
    await upgrade_database()


async def check_db() -> tuple[bool, str]:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
        return True, "ok"
    except Exception as exc:  # pragma: no cover - depends on runtime env
        logger.warning("database health check failed: %s", exc)
        return False, str(exc)


async def dispose_db() -> None:
    await engine.dispose()
