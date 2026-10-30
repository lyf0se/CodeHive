from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.instructions import load_instructions
from app.core.db import get_db
from app.core.errors import AppError, NotFoundError
from app.schemas.skill import (
    InstructionOut,
    SkillCreate,
    SkillDetailOut,
    SkillOut,
    SkillWriteOut,
)
from app.services import workspace_service
from app.skills.registry import discover_skills, find_skill, write_project_skill

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["skills"])


@router.get("/skills", response_model=list[SkillOut])
async def list_skills(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> list[SkillOut]:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    skills = discover_skills(Path(workspace.root_path))
    return [
        SkillOut(name=skill.name, description=skill.description, source=skill.source)
        for skill in skills
    ]


@router.get("/skills/{name}", response_model=SkillDetailOut)
async def skill_detail(
    workspace_id: uuid.UUID,
    name: str,
    db: AsyncSession = Depends(get_db),
) -> SkillDetailOut:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    skill = find_skill(Path(workspace.root_path), name)
    if skill is None:
        raise NotFoundError("skill_not_found", f"skill {name} not found")
    return SkillDetailOut(
        name=skill.name,
        description=skill.description,
        source=skill.source,
        body=skill.body,
        allowed_tools=skill.allowed_tools,
        context=skill.context,
        path=skill.path,
    )


@router.post("/skills", response_model=SkillWriteOut, status_code=201)
async def create_skill(
    workspace_id: uuid.UUID,
    payload: SkillCreate,
    db: AsyncSession = Depends(get_db),
) -> SkillWriteOut:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    try:
        path = write_project_skill(
            Path(workspace.root_path),
            name=payload.name,
            description=payload.description,
            body=payload.body,
            allowed_tools=payload.allowed_tools,
            context=payload.context,
            content=payload.content,
            overwrite=payload.overwrite,
        )
    except FileExistsError as exc:
        raise AppError(409, "skill_exists", str(exc)) from exc
    except ValueError as exc:
        raise AppError(400, "invalid_skill", str(exc)) from exc
    return SkillWriteOut(name=payload.name.strip(), path=str(path))


@router.get("/instructions", response_model=list[InstructionOut])
async def list_instructions(
    workspace_id: uuid.UUID,
    path: str | None = None,
    db: AsyncSession = Depends(get_db),
) -> list[InstructionOut]:
    """返回生效的 AGENT.md，便于前端展示来源。

    `path` 是当前打开的文件（相对工作区根），用于追加该目录的 AGENT.md。
    """
    workspace = await workspace_service.get_workspace(db, workspace_id)
    data = load_instructions(Path(workspace.root_path), path)
    return [
        InstructionOut(scope=item.scope, path=item.path, text=item.text)
        for item in data.files
    ]
