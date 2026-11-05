from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class ImpactSymbol(BaseModel):
    symbol_id: str
    name: str
    qualified_name: str
    kind: str
    path: str
    start_line: int
    end_line: int


class ImpactNode(ImpactSymbol):
    depth: int
    direction: Literal["in", "out"]
    relation_type: str
    resolution_status: str


class ImpactEdge(BaseModel):
    source: str
    target: str
    type: str
    resolution_status: str
    depth: int
    line: int | None = None
    sites: list[dict[str, int]] = Field(default_factory=list)
    origin: str | None = None
    confidence: float | None = None


class ImpactUnresolved(BaseModel):
    source: str
    target_name: str
    type: str
    resolution_status: str
    depth: int
    line: int | None = None
    origin: str | None = None
    confidence: float | None = None


class ImpactOut(BaseModel):
    root: ImpactSymbol
    depth: int
    direction: Literal["in", "out", "both"]
    nodes: list[ImpactNode] = Field(default_factory=list)
    edges: list[ImpactEdge] = Field(default_factory=list)
    unresolved: list[ImpactUnresolved] = Field(default_factory=list)
    truncated: bool = False
