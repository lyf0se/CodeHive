from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class ParsedImport:
    module: str
    name: str | None = None
    alias: str | None = None
    line: int = 0

    @property
    def imported_name(self) -> str:
        if self.name:
            return f"{self.module}.{self.name}" if self.module else self.name
        return self.module


@dataclass(slots=True)
class ParsedRelation:
    source_qualified_name: str
    target_name: str
    type: str
    line: int = 0
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ParsedSymbol:
    name: str
    qualified_name: str
    kind: str
    start_line: int
    end_line: int
    start_byte: int = 0
    end_byte: int = 0
    signature: str | None = None
    docstring: str | None = None
    parent_qualified_name: str | None = None
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class ParsedFile:
    path: str
    language: str
    module_name: str
    symbols: list[ParsedSymbol] = field(default_factory=list)
    relations: list[ParsedRelation] = field(default_factory=list)
    imports: list[ParsedImport] = field(default_factory=list)
    line_count: int = 0
    error: str | None = None


@dataclass(slots=True)
class CodeChunk:
    path: str
    language: str
    content: str
    start_line: int
    end_line: int
    token_count: int
    content_hash: str
    symbol_qualified_name: str | None = None
    kind: str = "block"
