from __future__ import annotations

from pydantic import BaseModel


class FsRoot(BaseModel):
    path: str
    label: str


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
