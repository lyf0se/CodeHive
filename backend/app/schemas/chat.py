from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, Field, model_validator

from app.ai.capabilities import ThinkingLevel


class Citation(BaseModel):
    path: str
    start_line: int
    end_line: int
    score: float = 0.0
    symbol_name: str | None = None


class ChatAttachmentUploadIn(BaseModel):
    """前端上传单张多模态图片时的请求体。"""

    name: str = Field(default="image.png", max_length=160)
    mime_type: str = Field(default="", max_length=64)
    data_url: str = Field(min_length=1, max_length=15_000_000)


class ChatAttachmentIn(BaseModel):
    """发送对话消息时附带的图片附件引用或内联数据。"""

    id: str = Field(default="", max_length=64)
    name: str = Field(default="", max_length=160)
    mime_type: str = Field(default="", max_length=64)
    size_bytes: int = Field(default=0, ge=0)
    url: str = Field(default="", max_length=300)
    data_url: str = Field(default="", max_length=15_000_000)


class ChatAttachmentOut(BaseModel):
    """对外返回与持久化消息展示的规范图片附件元数据。"""

    id: str
    name: str
    mime_type: str
    size_bytes: int
    url: str


class ChatRequest(BaseModel):
    message: str = Field(default="", max_length=8000)
    attachments: list[ChatAttachmentIn] = Field(default_factory=list, max_length=6)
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
    # 可选会话级模型路由覆写（优先级高于全局单例 ai_settings）。
    profile_id: str | None = Field(default=None, max_length=64)
    provider: str | None = Field(default=None, max_length=48)
    model: str | None = Field(default=None, max_length=160)

    @model_validator(mode="after")
    def _ensure_message_or_attachments(self) -> ChatRequest:
        if not self.message.strip() and not self.attachments:
            raise ValueError("消息内容与图片附件不能同时为空")
        return self


class ChangedFileOut(BaseModel):
    path: str
    status: str = "M"
    old_path: str = ""
    additions: int = 0
    deletions: int = 0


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
    model_profile_id: str = ""
    model_provider: str = ""
    model_id: str = ""
    thinking_level: str = ""


class ConversationModelUpdate(BaseModel):
    """独立保存单个对话的绑定模型与思考强度，不影响其他对话或全局默认。"""

    profile_id: str = Field(default="", max_length=64)
    provider: str = Field(default="", max_length=48)
    model: str = Field(default="", max_length=160)
    thinking_level: ThinkingLevel | None = None


class ConversationUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=200)


class ContextStatsOut(BaseModel):
    conversation_id: uuid.UUID
    model: str = ""
    limit: int = 1_000_000
    used: int = 0
    tokens_in: int = 0
    tokens_out: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0
    breakdown: dict[str, int] = Field(default_factory=dict)
    updated_at: str | None = None


class MessageOut(BaseModel):
    id: uuid.UUID
    role: str
    content: str
    attachments: list[ChatAttachmentOut] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    steps: list[dict[str, Any]] = Field(default_factory=list)
    todos: list[dict[str, Any]] = Field(default_factory=list)
    changed_files: list[ChangedFileOut] = Field(default_factory=list)
    agent_run_id: uuid.UUID | None = None
    run_status: str | None = None
    created_at: str
    # 审计 #11：消息级缓存与费用明细（新增可选字段，旧客户端可忽略）。
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cost_usd: float = 0.0


class ArchivedPurgeOut(BaseModel):
    deleted: int = 0


class ApprovePlanRequest(BaseModel):
    """批准 Plan 计划并转入执行阶段的请求载荷。"""

    plan_text: str = Field(default="", max_length=20000)
    feedback: str = Field(default="", max_length=4000)
    approval_mode: Literal["ask", "auto", "full"] = "ask"
    require_isolation: bool = False
    terminal_shell: Literal["powershell", "pwsh", "bash", "git_bash", "cmd", "sh", "zsh"] = (
        "powershell"
    )


class WorktreeEnableRequest(BaseModel):
    """为会话开启 Git Worktree 隔离的请求载荷。"""

    name: str = Field(default="", max_length=80)
    base: str = Field(default="", max_length=120)


class WorktreeMergeRequest(BaseModel):
    """将 Worktree 会话改动合入主工作区的请求载荷。"""

    cleanup: bool = True


class TreeEntryOut(BaseModel):
    """会话树中的单个节点（预览已截断，仅用于导航展示）。"""

    id: str
    parent_id: str | None = None
    kind: str
    role: str | None = None
    preview: str = ""
    created_at: float


class ConversationTreeOut(BaseModel):
    """整棵会话树的扁平节点列表与当前活跃节点。"""

    active_entry_id: str | None = None
    nodes: list[TreeEntryOut] = Field(default_factory=list)


class BranchRequest(BaseModel):
    """切换到会话树中指定分支节点的请求载荷。"""

    entry_id: str = Field(min_length=1, max_length=64)
    summary: bool = False


class BranchOut(BaseModel):
    """分支切换结果：目标节点与是否写入了 branch_summary。"""

    conversation_id: uuid.UUID
    entry_id: str
    summary_added: bool = False


class TraceAttachmentOut(BaseModel):
    """轨迹记录附带的图片或文件摘要。"""

    id: str = ""
    name: str = ""
    mime_type: str = ""
    size_bytes: int | None = None


class TraceUsageOut(BaseModel):
    """轨迹中单步模型请求的 Token 用量。"""

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float = 0.0


class TraceToolSchemaOut(BaseModel):
    """工具声明摘要，用于轨迹检查器 Schema 标签页展示。"""

    name: str
    description: str = ""
    parameters: dict[str, Any] = Field(default_factory=dict)


class TraceEntryOut(BaseModel):
    """按轮次/步骤组织的单条运行轨迹记录。"""

    id: str
    index: int
    turn: int | None = None
    step: int = 0
    kind: Literal["system", "user", "context", "compacted", "message", "tool", "subtool"]
    status: Literal["completed", "running", "error"] = "completed"
    label: str = ""
    args_preview: str = ""
    output_preview: str = ""
    input_detail: Any = None
    output_detail: str | None = None
    thinking: str | None = None
    tool_name: str | None = None
    tool_call_id: str | None = None
    parent_id: str | None = None
    is_error: bool = False
    started_at_ms: int | None = None
    duration_ms: int | None = None
    ttft_ms: int | None = None
    decoding_ms: int | None = None
    usage: TraceUsageOut | None = None
    model: str | None = None
    provider: str | None = None
    attachments: list[TraceAttachmentOut] = Field(default_factory=list)
    request_index: int | None = None


class ConversationTraceOut(BaseModel):
    """会话完整运行轨迹与工具 Schema 字典。"""

    conversation_id: uuid.UUID
    model: str | None = None
    provider: str | None = None
    entries: list[TraceEntryOut] = Field(default_factory=list)
    tool_schemas: dict[str, TraceToolSchemaOut] = Field(default_factory=dict)
