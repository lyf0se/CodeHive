from __future__ import annotations

from pydantic import BaseModel, Field


class ConsoleRequest(BaseModel):
    command: str = Field(min_length=1, max_length=4000)
    cwd: str | None = Field(default=None, max_length=2048)
    timeout_seconds: int = Field(default=120, ge=1, le=600)


class ConsoleInfoOut(BaseModel):
    shell: str
    version: str = ""
    cwd: str
