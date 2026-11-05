from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class AgentRunCreate(BaseModel):
    goal: str = Field(min_length=1, max_length=8000)
    task_type: str = Field(default="change", max_length=32)
    conversation_id: uuid.UUID | None = None
    # 从会话发起时把运行挂到会话；没有 conversation_id 就新建一个会话。
    attach_conversation: bool = False
    dry_run: bool = False
    agent_mode: Literal["multi", "single", "supervisor", "direct"] = "multi"
    # AB-3：multi 模式下是否运行 Reviewer；single 模式始终没有 Reviewer。
    reviewer: bool = True
    # G 组：是否生成 Spec 工件；关闭时退回旧的 steps-only 计划。
    spec: bool = True


class AgentRunOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    workspace_id: uuid.UUID
    conversation_id: uuid.UUID | None = None
    task_type: str
    agent_mode: str = "multi"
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
    gate: Literal["plan", "diff"] = "plan"


class AgentDiffOut(BaseModel):
    run_id: uuid.UUID
    status: Literal["none", "proposed", "applied", "rejected"] = "none"
    diff: str = ""
    files: list[str] = Field(default_factory=list)
    iterations: int = 0
    applied: bool = False
    note: str = ""


class AgentTestReportOut(BaseModel):
    run_id: uuid.UUID
    status: str = "none"
    passed: bool = False
    language: str = ""
    exit_code: int | None = None
    summary: dict[str, Any] = Field(default_factory=dict)
    stdout: str = ""
    stderr: str = ""
    duration_ms: int = 0
    affected_tests: list[dict[str, Any]] = Field(default_factory=list)
    test_target: str | None = None


class RunEvent(BaseModel):
    seq: int
    type: str
    run_id: uuid.UUID
    payload: dict[str, Any] = Field(default_factory=dict)
    at: datetime

class ApplyDiffOut(BaseModel):
    run_id: uuid.UUID
    applied: bool = False
    files: list[str] = Field(default_factory=list)


class PrDraftOut(BaseModel):
    title: str
    body: str
    branch: str = ""
    base: str = "main"
    remote: str = ""
    files: list[str] = Field(default_factory=list)
    can_create: bool = False
    note: str = ""
    pr_url: str = ""
    pr_number: int | None = None


class PrCheckOut(BaseModel):
    name: str
    status: str = ""
    conclusion: str = ""
    url: str = ""
    started_at: str = ""
    completed_at: str = ""


class PrChecksOut(BaseModel):
    available: bool = False
    url: str = ""
    checks: list[PrCheckOut] = Field(default_factory=list)
    note: str = ""


class PrCreateRequest(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    body: str = Field(default="", max_length=20_000)
    base: str = Field(default="main", max_length=200)
    draft: bool = False


class PrCreateOut(BaseModel):
    url: str
    number: int | None = None
    branch: str = ""

