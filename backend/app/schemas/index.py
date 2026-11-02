from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class IndexStartRequest(BaseModel):
    force: bool = False
    chunk_strategy: Literal["ast", "window"] | None = None


class IndexJobOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    status: str
    commit_sha: str | None = None
    file_count: int = 0
    indexed_file_count: int = 0
    symbol_count: int = 0
    chunk_count: int = 0
    relation_count: int = 0
    resolved_count: int = 0
    ambiguous_count: int = 0
    unresolved_count: int = 0
    error_message: str | None = None
    stats: dict[str, Any] = Field(default_factory=dict)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime


class IndexStats(BaseModel):
    index_job_id: uuid.UUID | None = None
    status: str = "none"
    files: int = 0
    symbols: int = 0
    chunks: int = 0
    relations: int = 0
    resolved: int = 0
    ambiguous: int = 0
    unresolved: int = 0
    languages: dict[str, int] = Field(default_factory=dict)
    finished_at: datetime | None = None


class RepoMapOut(BaseModel):
    index_job_id: uuid.UUID | None = None
    available: bool = False
    communities: list[dict[str, Any]] = Field(default_factory=list)
    god_nodes: list[dict[str, Any]] = Field(default_factory=list)
    entry_points: list[dict[str, Any]] = Field(default_factory=list)
    cycles: list[dict[str, Any]] = Field(default_factory=list)
    stats: dict[str, Any] = Field(default_factory=dict)
