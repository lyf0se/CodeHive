from __future__ import annotations

import uuid
from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.security import validate_git_url


class WorkspaceLocalCreate(BaseModel):
    path: str = Field(min_length=1, max_length=4096)
    name: str | None = Field(default=None, max_length=120)
    trust_root: bool = False
    trust_parent: bool = False


class WorkspaceCloneCreate(BaseModel):
    git_url: str = Field(min_length=8, max_length=2048)
    name: str | None = Field(default=None, max_length=120)
    branch: str | None = Field(default=None, max_length=255)

    @field_validator("git_url")
    @classmethod
    def _check_url(cls, value: str) -> str:
        return validate_git_url(value)


class WorkspaceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    root_path: str
    source_type: str
    git_url: str | None = None
    git_branch: str | None = None
    status: str
    primary_language: str | None = None
    languages: list[str] = Field(default_factory=list)
    active_index_job_id: uuid.UUID | None = None
    error_message: str | None = None
    last_opened_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class WorkspaceUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)


class ExecTrustIn(BaseModel):
    trusted: bool


class ExecTrustOut(BaseModel):
    trusted: bool
    global_allow: bool
