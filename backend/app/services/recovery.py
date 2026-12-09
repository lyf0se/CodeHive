"""启动时的中断恢复（审计后 CR-10）。

上次进程退出时仍处于 RUNNING 的 AgentRun / IndexJob 永远不会有人把它们
标为结束——UI 上出现永远"运行中"的僵尸，approve/resume 又因状态非法被拒。
进程启动后立刻把它们标为 FAILED，写明原因。
"""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.agent import AgentRun
from app.models.enums import IndexStatus, RunStatus
from app.models.index import IndexJob
from app.models.workspace import Workspace


async def recover_interrupted(db: AsyncSession) -> tuple[int, int]:
    """把遗留的 RUNNING run / index job 标记为 FAILED 并复位索引中工作区状态；返回 (runs, jobs) 数量。"""
    now = datetime.now(timezone.utc)
    runs_result = await db.execute(
        update(AgentRun)
        .where(AgentRun.status == RunStatus.RUNNING.value)
        .values(status=RunStatus.FAILED.value, finished_at=now)
    )
    jobs_result = await db.execute(
        update(IndexJob)
        .where(IndexJob.status == IndexStatus.RUNNING.value)
        .values(
            status=IndexStatus.FAILED.value,
            finished_at=now,
            error_message="interrupted by restart",
        )
    )
    await db.execute(update(Workspace).where(Workspace.status == "indexing").values(status="ready"))
    await db.commit()
    return runs_result.rowcount or 0, jobs_result.rowcount or 0
