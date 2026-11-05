from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.core.errors import AppError
from app.core.security import PathEscapeError
from app.schemas.console import ConsoleInfoOut, ConsoleRequest
from app.services import console_service, workspace_service

router = APIRouter(prefix="/workspaces/{workspace_id}", tags=["console"])


def format_sse(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"


@router.get("/console", response_model=ConsoleInfoOut)
async def console_info(
    workspace_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
) -> ConsoleInfoOut:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    return ConsoleInfoOut(
        **await console_service.console_info_async(Path(workspace.root_path))
    )


@router.post("/console/stream")
async def console_stream(
    workspace_id: uuid.UUID,
    payload: ConsoleRequest,
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    workspace = await workspace_service.get_workspace(db, workspace_id)
    root = Path(workspace.root_path)

    async def events() -> AsyncIterator[str]:
        try:
            async for event, data in console_service.stream_command(
                root, payload.command, payload.cwd, payload.timeout_seconds
            ):
                yield format_sse(event, data)
        except (AppError, PathEscapeError) as exc:
            message = exc.message if isinstance(exc, AppError) else str(exc)
            yield format_sse("error", {"message": message})

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )
