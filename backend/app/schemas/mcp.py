from __future__ import annotations

from pydantic import BaseModel, Field


class MCPToolOut(BaseModel):
    name: str
    description: str = ""


class MCPImportOut(BaseModel):
    path: str
    imported: list[str] = Field(default_factory=list)


class MCPServerOut(BaseModel):
    name: str
    command: str = ""
    url: str = ""
    args: list[str] = Field(default_factory=list)
    transport: str = "stdio"
    enabled: bool = False
    require_approval: bool = True
    env_keys: list[str] = Field(default_factory=list)
    tools: list[MCPToolOut] = Field(default_factory=list)
    error: str = ""


class MCPServerIn(BaseModel):
    name: str = Field(min_length=1, max_length=64)
    command: str = ""
    args: list[str] = Field(default_factory=list)
    env: dict[str, str] = Field(default_factory=dict)
    url: str = ""
    enabled: bool = True
    require_approval: bool = True
    overwrite: bool = False


class MCPServerUpdate(BaseModel):
    command: str | None = None
    args: list[str] | None = None
    env: dict[str, str] | None = None
    url: str | None = None
    enabled: bool | None = None
    require_approval: bool | None = None


class MCPWriteOut(BaseModel):
    name: str
    path: str
