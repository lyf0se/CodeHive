from __future__ import annotations

from pydantic import BaseModel, Field


class FsRoot(BaseModel):
    path: str
    label: str
    source: str = "env"
    removable: bool = False


class FsRootCreate(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


class FsEntry(BaseModel):
    name: str
    path: str
    is_dir: bool
    size_bytes: int = 0
    language: str | None = None
    has_children: bool = False


class FsListResponse(BaseModel):
    path: str
    parent: str | None
    entries: list[FsEntry]
    truncated: bool = False
    trusted: bool = True
    can_browse_all: bool = False
    is_fs_root: bool = False
