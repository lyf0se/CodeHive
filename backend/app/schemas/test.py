from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class TestRunRequest(BaseModel):
    target: str | None = Field(default=None, max_length=512)
    timeout_seconds: int = Field(default=300, ge=10, le=1800)
    agent_run_id: uuid.UUID | None = None


class TestRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    language: str
    command: str
    status: str
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = 0
    summary: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
