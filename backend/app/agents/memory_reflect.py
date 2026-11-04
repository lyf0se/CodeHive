"""归档记忆的反思：合并、冲突、衰减与 core promotion（Phase 3）。

Phase 3 先采用确定性规则，不额外交付一次 LLM 调用：
- 同一 scope/kind 下标题相同：保留最新一条，旧条目写 `superseded_by`；
- embedding 相似度 ≥ 0.92：合并为一条，保留较新的内容，合并 files/tags/use_count；
- 超过 retention 天数、未使用且 importance ≤ 2：标记归档；
- 重新渲染 core memory。

LLM 辅助的冲突判定可以在后续版本加入；当前规则可复现、可测试。
"""

from __future__ import annotations

import logging
import math
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Sequence

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import memory_store
from app.core.config import settings
from app.models.memory import MemoryEntry, MemoryJob

logger = logging.getLogger(__name__)

SIMILARITY_THRESHOLD = 0.92


@dataclass(slots=True)
class ReflectionResult:
    merged: int = 0
    superseded: int = 0
    archived: int = 0
    promoted: int = 0


def cosine_similarity(first: Sequence[float], second: Sequence[float]) -> float:
    if not first or not second or len(first) != len(second):
        return 0.0
    dot = sum(float(a) * float(b) for a, b in zip(first, second, strict=False))
    norm = math.sqrt(sum(float(value) ** 2 for value in first)) * math.sqrt(
        sum(float(value) ** 2 for value in second)
    )
    return dot / norm if norm else 0.0


def _normalized(value: str) -> str:
    return " ".join(str(value or "").lower().split())


def _created_at(entry: MemoryEntry, fallback: datetime) -> datetime:
    value = entry.created_at or fallback
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value


def _merge_into(keeper: MemoryEntry, old: MemoryEntry) -> None:
    keeper.files = list(
        dict.fromkeys([*(keeper.files or []), *(old.files or [])])
    )[:10]
    keeper.tags = list(
        dict.fromkeys([*(keeper.tags or []), *(old.tags or [])])
    )[:8]
    keeper.importance = max(keeper.importance or 1, old.importance or 1)
    keeper.confidence = max(
        keeper.confidence or 0.0, old.confidence or 0.0
    )
    keeper.pinned = bool(keeper.pinned or old.pinned)
    keeper.use_count = (keeper.use_count or 0) + (old.use_count or 0)
    if old.last_used_at and (
        keeper.last_used_at is None or old.last_used_at > keeper.last_used_at
    ):
        keeper.last_used_at = old.last_used_at
    old.superseded_by = keeper.id


async def _load_entries(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    *,
    include_global: bool,
    limit: int,
) -> list[MemoryEntry]:
    if include_global:
        scope_filter = or_(
            and_(
                MemoryEntry.scope == "project",
                MemoryEntry.workspace_id == workspace_id,
            ),
            and_(
                MemoryEntry.scope == "global",
                MemoryEntry.workspace_id.is_(None),
            ),
        )
    else:
        scope_filter = and_(
            MemoryEntry.scope == "project",
            MemoryEntry.workspace_id == workspace_id,
        )
    rows = await db.scalars(
        select(MemoryEntry)
        .where(
            scope_filter,
            MemoryEntry.superseded_by.is_(None),
            MemoryEntry.archived_at.is_(None),
        )
        .order_by(MemoryEntry.created_at.desc())
        .limit(max(1, limit))
    )
    return list(rows.all())


async def reflect_entries(
    db: AsyncSession,
    entries: Sequence[MemoryEntry],
    *,
    retention_days: int | None = None,
    now: datetime | None = None,
) -> ReflectionResult:
    now = now or datetime.now(timezone.utc)
    retention = (
        settings.memory_retention_days
        if retention_days is None
        else retention_days
    )
    ordered = sorted(entries, key=lambda item: _created_at(item, now), reverse=True)
    result = ReflectionResult()

    groups: dict[tuple, list[MemoryEntry]] = {}
    for entry in ordered:
        key = (
            entry.scope,
            entry.workspace_id,
            entry.kind,
            _normalized(entry.title),
        )
        groups.setdefault(key, []).append(entry)
    for group in groups.values():
        if len(group) < 2:
            continue
        keeper = group[0]
        for old in group[1:]:
            if old.superseded_by is not None:
                continue
            _merge_into(keeper, old)
            result.superseded += 1

    active = [entry for entry in ordered if entry.superseded_by is None]
    for index, first in enumerate(active):
        if first.superseded_by is not None or not first.embedding:
            continue
        for second in active[index + 1 :]:
            if second.superseded_by is not None or not second.embedding:
                continue
            if (
                first.scope,
                first.workspace_id,
                first.kind,
            ) != (
                second.scope,
                second.workspace_id,
                second.kind,
            ):
                continue
            if (
                cosine_similarity(first.embedding, second.embedding)
                < SIMILARITY_THRESHOLD
            ):
                continue
            _merge_into(first, second)
            result.superseded += 1
            result.merged += 1

    cutoff = now - timedelta(days=max(0, retention))
    for entry in ordered:
        if entry.superseded_by is not None or entry.pinned:
            continue
        if entry.archived_at is not None:
            continue
        if (entry.importance or 0) > 2:
            continue
        last_seen = entry.last_used_at or entry.created_at
        if last_seen is not None:
            if last_seen.tzinfo is None:
                last_seen = last_seen.replace(tzinfo=timezone.utc)
            if last_seen >= cutoff:
                continue
        entry.archived_at = now
        result.archived += 1

    result.promoted = sum(
        1
        for entry in ordered
        if entry.superseded_by is None
        and entry.archived_at is None
        # 晋升 = 进入 core memory（role=system）；只统计操作员来源，
        # 与 memory_store.refresh_core_memory 的过滤保持一致。
        and entry.source == "user"
        and (
            entry.pinned
            or (
                (entry.importance or 0) >= 4
                and (entry.use_count or 0) >= 3
            )
        )
    )
    await db.flush()
    return result


async def reflect_workspace(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    root: str,
    *,
    include_global: bool = True,
    retention_days: int | None = None,
    now: datetime | None = None,
    limit: int = 300,
    refresh_global: bool = False,
) -> ReflectionResult:
    entries = await _load_entries(
        db, workspace_id, include_global=include_global, limit=limit
    )
    result = await reflect_entries(
        db, entries, retention_days=retention_days, now=now
    )
    await db.commit()
    try:
        await memory_store.refresh_core_memory(db, workspace_id, root)
        await db.commit()
    except Exception:
        logger.warning("could not refresh core memory", exc_info=True)
    if refresh_global:
        try:
            await memory_store.refresh_global_core_memory(db)
            await db.commit()
        except Exception:
            logger.warning("could not refresh global core memory", exc_info=True)
    return result


async def _last_reflection(
    db: AsyncSession, workspace_id: uuid.UUID
) -> datetime | None:
    job = (
        await db.scalars(
            select(MemoryJob)
            .where(
                MemoryJob.workspace_id == workspace_id,
                MemoryJob.kind == "reflect",
                MemoryJob.status == "done",
            )
            .order_by(MemoryJob.finished_at.desc())
            .limit(1)
        )
    ).first()
    if job is None or job.finished_at is None:
        return None
    value = job.finished_at
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


async def run_reflection(
    db: AsyncSession,
    workspace_id: uuid.UUID,
    root: str,
    *,
    force: bool = False,
    now: datetime | None = None,
) -> ReflectionResult | None:
    """`force=False` 时按 `memory_reflect_interval_hours` 限流。"""
    now = now or datetime.now(timezone.utc)
    if not force:
        last = await _last_reflection(db, workspace_id)
        if last is not None and now - last < timedelta(
            hours=max(1, settings.memory_reflect_interval_hours)
        ):
            return None
    result = await reflect_workspace(
        db, workspace_id, root, now=now, refresh_global=True
    )
    db.add(
        MemoryJob(
            workspace_id=workspace_id,
            kind="reflect",
            status="done",
            payload={
                "merged": result.merged,
                "superseded": result.superseded,
                "archived": result.archived,
                "promoted": result.promoted,
            },
            started_at=now,
            finished_at=now,
        )
    )
    await db.commit()
    return result
