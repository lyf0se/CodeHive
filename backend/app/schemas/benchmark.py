from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class BenchmarkRunCreate(BaseModel):
    suite: str = Field(min_length=1, max_length=16)
    version: str = Field(default="v0.1", max_length=32)
    run_label: str = Field(default="", max_length=120)
    model: str = Field(default="", max_length=120)
    prompt_version: str = Field(default="", max_length=32)
    index_job_id: uuid.UUID | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)


class BenchmarkRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    suite: str
    version: str
    run_label: str
    model: str
    prompt_version: str
    index_job_id: uuid.UUID | None = None
    metrics: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime
