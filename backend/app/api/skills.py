from __future__ import annotations

import uuid
from pathlib import Path

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.schemas.skill import SkillOut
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
