from __future__ import annotations

from pydantic import BaseModel, Field


class GitChange(BaseModel):
    status: str
    path: str


class GitCommit(BaseModel):
    sha: str
    subject: str


class GitStatusOut(BaseModel):
    available: bool = False
    branch: str = ""
    changes: list[GitChange] = Field(default_factory=list)
    commits: list[GitCommit] = Field(default_factory=list)
    error: str = ""
