from __future__ import annotations

from pydantic import BaseModel, Field


class MCPToolOut(BaseModel):
    name: str
    description: str = ""


class MCPServerOut(BaseModel):
    name: str
    command: str
    enabled: bool = False
    tools: list[MCPToolOut] = Field(default_factory=list)
    error: str = ""
