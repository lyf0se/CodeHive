from __future__ import annotations

import asyncio
import logging

from sqlalchemy import select

from app.core.db import SessionLocal, init_db
from app.core.logging import configure_logging
from app.models.enums import IndexStatus
from app.models.index import IndexJob
from app.services.index_service import run_index_job

logger = logging.getLogger(__name__)


async def process_pending() -> int:
    async with SessionLocal() as db:
        jobs = (
            await db.execute(
                select(IndexJob.id)
                .where(IndexJob.status == IndexStatus.PENDING.value)
                .order_by(IndexJob.created_at)
                .limit(5)
            )
        ).scalars().all()
    for job_id in jobs:
        await run_index_job(job_id)
    return len(jobs)


async def main(poll_seconds: int = 5) -> None:
    configure_logging()
    await init_db()
    logger.info("index worker started")
    while True:
        processed = await process_pending()
        await asyncio.sleep(1 if processed else poll_seconds)


if __name__ == "__main__":
    asyncio.run(main())
