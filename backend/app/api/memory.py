from __future__ import annotations

import logging
import uuid
from pathlib import Path

from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import hooks
from app.agents import memory as memory_store
from app.agents import memory_reflect
from app.agents import memory_store as archival_memory
from app.agents.gateway import LLMGateway
from app.agents.memory import MEMORY_KINDS, MemoryDraft
from app.core.config import settings
from app.core.db import get_db
from app.core.errors import AppError, NotFoundError
from app.models.memory import MemoryEntry
from app.models.workspace import Workspace
from app.services import workspace_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["memory"])


class MemoryEntryOut(BaseModel):
    id: str
    scope: str
    kind: str
    title: str
    content: str
    files: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    source: str
    importance: int
    confidence: float
    pinned: bool
    use_count: int
    conversation_id: str | None = None
    created_at: str
    last_used_at: str | None = None


class MemoryEntryCreate(BaseModel):
    kind: str = "fact"
    title: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=1500)
    files: list[str] = Field(default_factory=list, max_length=10)
    tags: list[str] = Field(default_factory=list, max_length=8)
    importance: int = Field(default=3, ge=1, le=5)
    pinned: bool = False
    scope: str = "project"
    # 默认去重；测试/基准需要构造冲突样本时可以显式关闭。
    dedupe: bool = True


class MemoryEntryUpdate(BaseModel):
    kind: str | None = None
    title: str | None = Field(default=None, min_length=1, max_length=200)
    content: str | None = Field(default=None, min_length=1, max_length=1500)
    files: list[str] | None = Field(default=None, max_length=10)
    tags: list[str] | None = Field(default=None, max_length=8)
    importance: int | None = Field(default=None, ge=1, le=5)
    pinned: bool | None = None


class MemoryListOut(BaseModel):
    items: list[MemoryEntryOut]
    total: int
    limit: int
    offset: int


class MemorySearchIn(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    kind: str | None = None
    scope: str | None = None
    pinned: bool | None = None
    limit: int = Field(default=8, ge=1, le=20)


class MemorySearchOut(BaseModel):
    items: list[MemoryEntryOut]
    index: str


class MemoryDeleteOut(BaseModel):
    archived: bool
    deleted: bool


class MemoryReflectOut(BaseModel):
    merged: int = 0
    superseded: int = 0
    archived: int = 0
    promoted: int = 0
    skipped: bool = False


class MemoryOut(BaseModel):
    project: list[str]
    global_: list[str]
    text: str
    hooks: list[str]
    entries: list[MemoryEntryOut] = Field(default_factory=list)


class ConsolidateOut(BaseModel):
    before: int
    after: int
    changed: bool
    used_llm: bool
    text: str
    notes: list[str]


class MemoryConsolidateOut(BaseModel):
    project: ConsolidateOut
    global_: ConsolidateOut


def _validate_kind(kind: str | None) -> None:
    if kind and kind not in MEMORY_KINDS:
        raise AppError(400, "memory_kind_invalid", f"unknown memory kind: {kind}")


def _validate_scope(scope: str | None) -> None:
    if scope and scope not in {"project", "global"}:
        raise AppError(400, "memory_scope_invalid", f"unknown memory scope: {scope}")


def _entry_out(row: MemoryEntry) -> MemoryEntryOut:
    return MemoryEntryOut(
        id=str(row.id),
        scope=row.scope,
        kind=row.kind,
        title=row.title,
        content=row.content,
        files=list(row.files or []),
        tags=list(row.tags or []),
        source=row.source,
        importance=row.importance,
        confidence=row.confidence,
        pinned=row.pinned,
        use_count=row.use_count,
        conversation_id=(
            str(row.conversation_id) if row.conversation_id else None
        ),
        created_at=row.created_at.isoformat(),
        last_used_at=(
            row.last_used_at.isoformat() if row.last_used_at else None
        ),
    )


async def _get_entry(
    db: AsyncSession, workspace_id: uuid.UUID, entry_id: uuid.UUID
) -> MemoryEntry:
    entry = await db.get(MemoryEntry, entry_id)
    if entry is None:
        raise NotFoundError(
            "memory_entry_not_found", f"memory entry {entry_id} not found"
        )
    if entry.scope == "project" and entry.workspace_id != workspace_id:
        raise NotFoundError(
            "memory_entry_not_found", f"memory entry {entry_id} not found"
        )
    if entry.scope == "global" and entry.workspace_id is not None:
        raise NotFoundError(
            "memory_entry_not_found", f"memory entry {entry_id} not found"
        )
    return entry


async def _refresh_core(
    db: AsyncSession, workspace: Workspace, *, include_global: bool = False
) -> None:
    try:
        await archival_memory.refresh_core_memory(
            db, workspace.id, workspace.root_path
        )
        if include_global:
            await archival_memory.refresh_global_core_memory(db)
        await db.commit()
    except Exception:
        logger.warning("could not refresh core memory", exc_info=True)
        try:
            await db.rollback()
        except Exception:
            pass


@router.get("/memory", response_model=MemoryOut)
async def get_memory(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> MemoryOut:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    root = Path(workspace.root_path)
    project, global_ = memory_store.memory_paths(root)
    active_hooks = [
        f"{spec.event}: {spec.matcher} → {spec.command}"
        for event in hooks.EVENTS
        for spec in hooks.load_hooks(root, event)
    ]
    rows = await archival_memory.list_entries(db, workspace.id, limit=100)
    return MemoryOut(
        project=memory_store.read_entries(project, include_auto=True),
        global_=memory_store.read_entries(global_, include_auto=True),
        text=memory_store.load_memory(root),
        hooks=active_hooks,
        entries=[_entry_out(row) for row in rows],
    )


@router.get("/memory/entries", response_model=MemoryListOut)
async def list_memory_entries(
    workspace_id: uuid.UUID,
    query: str = "",
    kind: str | None = None,
    scope: str | None = None,
    pinned: bool | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: AsyncSession = Depends(get_db),
) -> MemoryListOut:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    _validate_kind(kind)
    _validate_scope(scope)
    if query.strip():
        hits = await archival_memory.retrieve_memories(
            db,
            workspace.id,
            query,
            limit=limit + offset,
            kinds=[kind] if kind else None,
            scopes=[scope] if scope else None,
            pinned=pinned,
        )
        rows = [hit.entry for hit in hits[offset : offset + limit]]
        total = len(hits)
    else:
        rows = await archival_memory.list_entries(
            db,
            workspace.id,
            limit=limit,
            offset=offset,
            kind=kind,
            scope=scope,
            pinned=pinned,
        )
        total = await archival_memory.count_entries(
            db, workspace.id, kind=kind, scope=scope, pinned=pinned
        )
    return MemoryListOut(
        items=[_entry_out(row) for row in rows],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.post("/memory/entries", response_model=MemoryEntryOut, status_code=201)
async def create_memory_entry(
    workspace_id: uuid.UUID,
    payload: MemoryEntryCreate,
    db: AsyncSession = Depends(get_db),
) -> MemoryEntryOut:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    _validate_kind(payload.kind)
    _validate_scope(payload.scope)
    entry = await archival_memory.create_memory(
        db,
        workspace.id,
        MemoryDraft(
            kind=payload.kind,
            title=payload.title,
            content=payload.content,
            files=payload.files,
            tags=payload.tags,
            importance=payload.importance,
        ),
        scope=payload.scope,
        source="user",
        pinned=payload.pinned,
        dedupe=payload.dedupe,
    )
    await db.commit()
    if payload.pinned:
        await _refresh_core(
            db, workspace, include_global=payload.scope == "global"
        )
    await db.refresh(entry)
    return _entry_out(entry)


@router.patch("/memory/entries/{entry_id}", response_model=MemoryEntryOut)
async def update_memory_entry(
    workspace_id: uuid.UUID,
    entry_id: uuid.UUID,
    payload: MemoryEntryUpdate,
    db: AsyncSession = Depends(get_db),
) -> MemoryEntryOut:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    _validate_kind(payload.kind)
    entry = await _get_entry(db, workspace.id, entry_id)
    await archival_memory.update_entry(
        db,
        entry,
        title=payload.title,
        content=payload.content,
        kind=payload.kind,
        files=payload.files,
        tags=payload.tags,
        importance=payload.importance,
        pinned=payload.pinned,
    )
    await db.commit()
    if payload.pinned is not None or payload.importance is not None:
        await _refresh_core(
            db, workspace, include_global=entry.scope == "global"
        )
    await db.refresh(entry)
    return _entry_out(entry)


@router.delete("/memory/entries/{entry_id}", response_model=MemoryDeleteOut)
async def delete_memory_entry(
    workspace_id: uuid.UUID,
    entry_id: uuid.UUID,
    hard: bool = False,
    db: AsyncSession = Depends(get_db),
) -> MemoryDeleteOut:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    entry = await _get_entry(db, workspace.id, entry_id)
    scope = entry.scope
    if hard:
        await archival_memory.delete_entry(db, entry)
    else:
        await archival_memory.archive_entry(db, entry)
    await db.commit()
    await _refresh_core(db, workspace, include_global=scope == "global")
    return MemoryDeleteOut(archived=not hard, deleted=hard)


async def archive_memory_entry(
    workspace_id: uuid.UUID,
    entry_id: uuid.UUID,
    *,
    hard: bool = False,
    db: AsyncSession,
) -> MemoryDeleteOut:
    return await delete_memory_entry(
        workspace_id, entry_id, hard=hard, db=db
    )


@router.post("/memory/search", response_model=MemorySearchOut)
async def search_memory_entries(
    workspace_id: uuid.UUID,
    payload: MemorySearchIn,
    db: AsyncSession = Depends(get_db),
) -> MemorySearchOut:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    _validate_kind(payload.kind)
    _validate_scope(payload.scope)
    hits = await archival_memory.search_entries(
        db,
        workspace.id,
        payload.query,
        limit=payload.limit,
        kind=payload.kind,
        scope=payload.scope,
        pinned=payload.pinned,
    )
    rows = [hit.entry for hit in hits]
    return MemorySearchOut(
        items=[_entry_out(row) for row in rows],
        index=archival_memory.render_memory_index(
            rows, max_chars=settings.memory_inject_max_chars
        ),
    )


@router.post("/memory/reflect", response_model=MemoryReflectOut)
async def reflect_memory(
    workspace_id: uuid.UUID,
    force: bool = True,
    db: AsyncSession = Depends(get_db),
) -> MemoryReflectOut:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    result = await memory_reflect.run_reflection(
        db, workspace.id, workspace.root_path, force=force
    )
    if result is None:
        return MemoryReflectOut(skipped=True)
    return MemoryReflectOut(
        merged=result.merged,
        superseded=result.superseded,
        archived=result.archived,
        promoted=result.promoted,
    )


@router.post("/memory/consolidate", response_model=MemoryConsolidateOut)
async def consolidate_memory(
    workspace_id: uuid.UUID,
    force: bool = True,
    db: AsyncSession = Depends(get_db),
) -> MemoryConsolidateOut:
    """整理项目级与用户级记忆；`force=false` 时只处理超过阈值的。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    results = await memory_store.consolidate_all(
        Path(workspace.root_path), LLMGateway(), force=force
    )

    def out(result: memory_store.ConsolidateResult) -> ConsolidateOut:
        return ConsolidateOut(
            before=result.before,
            after=result.after,
            changed=result.changed,
            used_llm=result.used_llm,
            text=result.text,
            notes=result.notes,
        )

    return MemoryConsolidateOut(
        project=out(results["project"]),
        global_=out(results["global"]),
    )
