from __future__ import annotations

from pydantic import BaseModel, Field


class GitChange(BaseModel):
    status: str
    path: str
    old_path: str = ""


class GitCommit(BaseModel):
    sha: str
    subject: str


class GitStatusOut(BaseModel):
    available: bool = False
    branch: str = ""
    changes: list[GitChange] = Field(default_factory=list)
    commits: list[GitCommit] = Field(default_factory=list)
    error: str = ""


class GitDiffOut(BaseModel):
    """文件差异：原始内容（HEAD）与工作区内容，前端用 Monaco DiffEditor 渲染。"""

    available: bool = False
    path: str = ""
    old_path: str = ""
    status: str = ""
    original: str = ""
    modified: str = ""
    binary: bool = False
    truncated: bool = False
    error: str = ""
