from __future__ import annotations

import uuid

from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.models.workspace import Workspace
from app.services import workspace_service


async def workspace_dep(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> Workspace:
    return await workspace_service.get_workspace(db, workspace_id)
