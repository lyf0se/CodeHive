from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.ai.capabilities import ThinkingLevel


class Citation(BaseModel):
    path: str
    start_line: int
    end_line: int
    score: float = 0.0
    symbol_name: str | None = None


class ChatRequest(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    conversation_id: uuid.UUID | None = None
    top_k: int = Field(default=8, ge=1, le=30)
    # 当前打开的文件，用于嵌套 AGENT.md 发现
    path: str | None = Field(default=None, max_length=500)
    # 重新生成最后一条回答：复用最后一条用户消息，不新增消息。
    regenerate: bool = False
    # 编辑某条用户消息并重发：更新该消息，删除其后的所有消息。
    edit_message_id: uuid.UUID | None = None
    # 访问权限：ask 全部询问，auto 只问风险操作，full 不再询问。
    approval_mode: Literal["ask", "auto", "full"] = "ask"
    # 计划模式：只做只读研究并输出计划，不修改任何文件、不执行命令。
    plan_mode: bool = False
    # 是否强制开启/关闭前置代码混合检索；为 None 时回落 settings.chat_auto_rag_enabled（默认 False）。
    auto_retrieve: bool | None = None
    # Phase 4：显式强制要求在 Docker 容器隔离环境中执行命令。
    require_isolation: bool = False
    # 终端命令工具（pwsh）默认使用的终端 Shell（默认 powershell，支持 powershell/pwsh/bash/git_bash/cmd/sh/zsh）。
    terminal_shell: Literal["powershell", "pwsh", "bash", "git_bash", "cmd", "sh", "zsh"] = (
        "powershell"
    )
    # 思考强度覆盖：off | minimal | low | medium | high | xhigh | max（未传时沿用当前激活模型的默认设置）。
    thinking_level: ThinkingLevel | None = None


class ChangedFileOut(BaseModel):
    path: str
    status: str = "M"
    old_path: str = ""


class InterjectRequest(BaseModel):
    conversation_id: uuid.UUID
    message: str = Field(min_length=1, max_length=4000)


class ChatResponse(BaseModel):
    conversation_id: uuid.UUID
    message_id: uuid.UUID
    content: str
    citations: list[Citation] = Field(default_factory=list)
    unverified_refs: list[str] = Field(default_factory=list)
    injection_warnings: list[str] = Field(default_factory=list)
    skill: str | None = None
    agent_run_id: uuid.UUID | None = None
    changed_files: list[ChangedFileOut] = Field(default_factory=list)


class ConversationOut(BaseModel):
    id: uuid.UUID
    title: str
    goal: str = ""
    created_at: str
    updated_at: str
    archived_at: str | None = None


class ConversationUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class ContextStatsOut(BaseModel):
    conversation_id: uuid.UUID
    model: str = ""
    limit: int = 1_000_000
    used: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    breakdown: dict[str, int] = Field(default_factory=dict)
    updated_at: str | None = None


class MessageOut(BaseModel):
    id: uuid.UUID
    role: str
    content: str
    citations: list[Citation] = Field(default_factory=list)
    steps: list[dict[str, Any]] = Field(default_factory=list)
    todos: list[dict[str, Any]] = Field(default_factory=list)
    changed_files: list[ChangedFileOut] = Field(default_factory=list)
    agent_run_id: uuid.UUID | None = None
    run_status: str | None = None
    created_at: str


class ArchivedPurgeOut(BaseModel):
    deleted: int = 0


class ApprovePlanRequest(BaseModel):
    """批准 Plan 计划并转入执行阶段的请求载荷。"""

    plan_text: str = Field(default="", max_length=20000)
    feedback: str = Field(default="", max_length=4000)
    approval_mode: Literal["ask", "auto", "full"] = "ask"


class WorktreeEnableRequest(BaseModel):
    """为会话开启 Git Worktree 隔离的请求载荷。"""

    name: str = Field(default="", max_length=80)
    base: str = Field(default="", max_length=120)


class WorktreeMergeRequest(BaseModel):
    """将 Worktree 会话改动合入主工作区的请求载荷。"""

    cleanup: bool = True
