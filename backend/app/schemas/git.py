from __future__ import annotations

from pydantic import BaseModel, Field


class GitChange(BaseModel):
    status: str
    path: str
    old_path: str = ""
    additions: int = 0
    deletions: int = 0


class GitCommit(BaseModel):
    sha: str
    subject: str


class GitStatusOut(BaseModel):
    available: bool = False
    branch: str = ""
    changes: list[GitChange] = Field(default_factory=list)
    commits: list[GitCommit] = Field(default_factory=list)
    error: str = ""
    base: str = ""


class GitDiffOut(BaseModel):
    """文件差异：原始内容（base）与工作区内容，前端用 Monaco DiffEditor 渲染。"""

    available: bool = False
    path: str = ""
    old_path: str = ""
    status: str = ""
    original: str = ""
    modified: str = ""
    binary: bool = False
    truncated: bool = False
    error: str = ""
    base: str = ""


class WorktreeOut(BaseModel):
    path: str
    branch: str = ""
    head: str = ""
    name: str = ""
    primary: bool = False
    detached: bool = False
    locked: bool = False
    bare: bool = False
    managed: bool = False


class WorktreeCreate(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    base: str = Field(default="", max_length=200)
