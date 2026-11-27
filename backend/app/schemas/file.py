from __future__ import annotations

import uuid

from pydantic import BaseModel, Field


class TreeNode(BaseModel):
    name: str
    path: str
    type: str = "file"
    language: str | None = None
    size_bytes: int = 0
    children: list["TreeNode"] | None = None


class FileEntry(BaseModel):
    path: str
    language: str | None = None


class FileContent(BaseModel):
    path: str
    language: str | None = None
    content: str
    size_bytes: int
    line_count: int
    truncated: bool = False
    is_binary: bool = False


class SymbolOut(BaseModel):
    id: uuid.UUID
    name: str
    qualified_name: str
    kind: str
    language: str
    path: str
    start_line: int
    end_line: int
    signature: str | None = None
    docstring: str | None = None


class ReferenceSite(BaseModel):
    line: int
    col: int = 0


class ReferenceOut(BaseModel):
    relation_type: str
    resolution_status: str
    path: str
    symbol_name: str
    qualified_name: str
    start_line: int
    end_line: int
    line: int | None = None
    sites: list[ReferenceSite] = Field(default_factory=list)
    origin: str | None = None
    confidence: float | None = None


class SearchHit(BaseModel):
    chunk_id: uuid.UUID
    path: str
    start_line: int
    end_line: int
    score: float
    sources: list[str] = Field(default_factory=list)
    symbol_name: str | None = None
    preview: str


class FileWrite(BaseModel):
    content: str = ""
