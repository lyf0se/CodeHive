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
    kind: str = "run"
    command: str
    status: str
    exit_code: int | None = None
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = 0
    summary: dict[str, Any] = Field(default_factory=dict)
    artifact: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime


class TestGenerationRequest(BaseModel):
    target: str = Field(min_length=1, max_length=300, description="符号的 qualified name")
    timeout_seconds: int = Field(default=300, ge=10, le=1800)


class AffectedTestsRequest(BaseModel):
    paths: list[str] = Field(min_length=1, max_length=200)
    depth: int = Field(default=3, ge=1, le=5)


class AffectedTestOut(BaseModel):
    path: str
    distance: int
    via: str


class AffectedTestsOut(BaseModel):
    index_job_id: uuid.UUID
    changed: list[str] = Field(default_factory=list)
    unmatched: list[str] = Field(default_factory=list)
    tests: list[AffectedTestOut] = Field(default_factory=list)
    truncated: bool = False
    depth: int = 3
