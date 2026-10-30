from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.agents.instructions import load_instructions
from app.core.db import get_db
from app.schemas.skill import InstructionOut, SkillOut
from app.services import workspace_service
from app.skills.registry import discover_skills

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


@router.get("/instructions", response_model=list[InstructionOut])
async def list_instructions(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> list[InstructionOut]:
    """返回生效的 AGENT.md（全局 + 项目），便于前端展示来源。"""
    workspace = await workspace_service.get_workspace(db, workspace_id)
    data = load_instructions(Path(workspace.root_path))
    result: list[InstructionOut] = []
    if data.global_ is not None:
        result.append(
            InstructionOut(scope="global", path=data.global_.path, text=data.global_.text)
        )
    if data.project is not None:
        result.append(
            InstructionOut(scope="project", path=data.project.path, text=data.project.text)
        )
    return result
