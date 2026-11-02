from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents import hooks
from app.agents import memory as memory_store
from app.agents.gateway import LLMGateway
from app.core.db import get_db
from app.services import workspace_service

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["memory"])


class MemoryOut(BaseModel):
    project: list[str]
    global_: list[str]
    text: str
    hooks: list[str]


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
    return MemoryOut(
        project=memory_store.read_entries(project),
        global_=memory_store.read_entries(global_),
        text=memory_store.load_memory(root),
        hooks=active_hooks,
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
