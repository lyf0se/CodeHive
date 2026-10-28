from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class AgentRunCreate(BaseModel):
    goal: str = Field(min_length=1, max_length=8000)
    task_type: str = Field(default="change", max_length=32)
    conversation_id: uuid.UUID | None = None
    dry_run: bool = False


class AgentRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    conversation_id: uuid.UUID | None = None
    task_type: str
    status: str
    goal: str
    plan: list[dict[str, Any]] = Field(default_factory=list)
    result: dict[str, Any] = Field(default_factory=dict)
    budget: dict[str, Any] = Field(default_factory=dict)
    started_at: datetime | None = None
    finished_at: datetime | None = None
    created_at: datetime


class AgentStepOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    agent: str
    step_index: int
    status: str
    input_summary: str = ""
    output: dict[str, Any] = Field(default_factory=dict)
    tokens_in: int = 0
    tokens_out: int = 0
    cost_usd: float = 0
    started_at: datetime | None = None
    finished_at: datetime | None = None


class ToolCallOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    tool_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] = Field(default_factory=dict)
    status: str
    duration_ms: int = 0


class AgentStepDetail(AgentStepOut):
    tool_calls: list[ToolCallOut] = Field(default_factory=list)


class RunDetail(AgentRunOut):
    steps: list[AgentStepDetail] = Field(default_factory=list)
    blackboard: dict[str, Any] = Field(default_factory=dict)


class ApprovalRequest(BaseModel):
    approve: bool
    comment: str | None = Field(default=None, max_length=2000)


class RunEvent(BaseModel):
    seq: int
    type: str
    run_id: uuid.UUID
    payload: dict[str, Any] = Field(default_factory=dict)
    at: datetime
