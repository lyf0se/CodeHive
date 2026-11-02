from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase

from app.core.config import settings

logger = logging.getLogger(__name__)


class Base(DeclarativeBase):
    pass


engine = create_async_engine(
    settings.database_url,
    echo=False,
    pool_pre_ping=True,
    pool_size=5,
    max_overflow=10,
)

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
    """Create the pgvector extension and tables in dev.

    Production should use Alembic. We keep create_all for Phase 0 so a fresh
    checkout can start without generating a migration first.
    """
    from app import models  # noqa: F401  (register metadata)

    async with engine.begin() as conn:
        await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
        await conn.run_sync(Base.metadata.create_all)
        await _apply_light_migrations(conn)


# 已存在的表不会由 create_all 补列；这里用幂等 ALTER 兜住新增字段。
_LIGHT_MIGRATIONS: tuple[str, ...] = (
    "ALTER TABLE ai_settings ADD COLUMN IF NOT EXISTS rerank_provider VARCHAR(48) NOT NULL DEFAULT ''",
    "ALTER TABLE ai_settings ADD COLUMN IF NOT EXISTS rerank_base_url VARCHAR(400) NOT NULL DEFAULT ''",
    "ALTER TABLE ai_settings ADD COLUMN IF NOT EXISTS rerank_model VARCHAR(160) NOT NULL DEFAULT ''",
    "ALTER TABLE ai_settings ADD COLUMN IF NOT EXISTS rerank_api_key TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE ai_settings ADD COLUMN IF NOT EXISTS rerank_enabled BOOLEAN NOT NULL DEFAULT FALSE",
    "ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS agent_mode VARCHAR(16) NOT NULL DEFAULT 'multi'",
    "ALTER TABLE test_runs ADD COLUMN IF NOT EXISTS kind VARCHAR(16) NOT NULL DEFAULT 'run'",
    "ALTER TABLE test_runs ADD COLUMN IF NOT EXISTS artifact JSON NOT NULL DEFAULT '{}'::json",
    "ALTER TABLE conversations ADD COLUMN IF NOT EXISTS summary TEXT NOT NULL DEFAULT ''",
    "ALTER TABLE conversations ADD COLUMN IF NOT EXISTS summary_count INTEGER NOT NULL DEFAULT 0",
    "ALTER TABLE conversations ADD COLUMN IF NOT EXISTS archived_at TIMESTAMPTZ",
    "ALTER TABLE conversations ADD COLUMN IF NOT EXISTS context_stats JSON NOT NULL DEFAULT '{}'::json",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS steps JSON NOT NULL DEFAULT '[]'::json",
    "ALTER TABLE messages ADD COLUMN IF NOT EXISTS todos JSON NOT NULL DEFAULT '[]'::json",
    # 向量检索走 HNSW 近似索引；老版本 pgvector 不支持时由下面的 try/except 跳过。
    "CREATE INDEX IF NOT EXISTS ix_chunks_embedding_hnsw ON chunks USING hnsw "
    "(embedding vector_cosine_ops) WITH (m = 16, ef_construction = 64)",
)


async def _apply_light_migrations(conn: Any) -> None:
    for statement in _LIGHT_MIGRATIONS:
        try:
            await conn.execute(text(statement))
        except Exception as exc:  # pragma: no cover - depends on runtime schema
            logger.warning("light migration skipped (%s): %s", statement[:60], exc)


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
