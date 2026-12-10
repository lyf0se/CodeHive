"""核心运行时生命周期事件定义（强类型联合体）。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal, Union

from app.ai.types import (
    AgentMessage,
    StreamEvent,
    ToolCallBlock,
    ToolResultBlock,
    Usage,
)


@dataclass(frozen=True, slots=True)
class AgentStartEvent:
    session_id: str = ""
    kind: Literal["agent_start"] = "agent_start"


@dataclass(frozen=True, slots=True)
class TurnStartEvent:
    turn_index: int
    trigger_messages: tuple[AgentMessage, ...] = ()
    kind: Literal["turn_start"] = "turn_start"


@dataclass(frozen=True, slots=True)
class MessageStartEvent:
    message: AgentMessage
    kind: Literal["message_start"] = "message_start"


@dataclass(frozen=True, slots=True)
class MessageUpdateEvent:
    stream_event: StreamEvent
    kind: Literal["message_update"] = "message_update"


@dataclass(frozen=True, slots=True)
class MessageEndEvent:
    message: AgentMessage
    usage: Usage = field(default_factory=Usage)
    stop_reason: str = "stop"
    kind: Literal["message_end"] = "message_end"


@dataclass(frozen=True, slots=True)
class ToolExecutionStartEvent:
    tool_call: ToolCallBlock
    kind: Literal["tool_execution_start"] = "tool_execution_start"


@dataclass(frozen=True, slots=True)
class ToolExecutionUpdateEvent:
    """工具执行期实时输出（约 100ms 节流），由 SSE 映射为 ``tool_update`` 事件。

    ``sequence`` 为每次工具调用内单调递增的块序号；``stream`` 为来源流
    （``stdout`` / ``stderr``）。
    """

    tool_call_id: str
    tool_name: str
    partial_output: str
    sequence: int = 0
    stream: str = "stdout"
    kind: Literal["tool_execution_update"] = "tool_execution_update"


@dataclass(frozen=True, slots=True)
class ToolExecutionEndEvent:
    tool_call: ToolCallBlock
    result: ToolResultBlock
    duration_s: float = 0.0
    kind: Literal["tool_execution_end"] = "tool_execution_end"


@dataclass(frozen=True, slots=True)
class ToolsAddedEvent:
    """本轮新增生效工具（按名称升序）；``tools`` 仅含 name/snippet，不重复完整 Schema。"""

    tools: tuple[dict[str, str], ...] = ()
    reason: str = ""
    version: int = 0
    kind: Literal["tools_added"] = "tools_added"


@dataclass(frozen=True, slots=True)
class ToolsRemovedEvent:
    """本轮移出生效工具（按名称升序）；字段契约与 ``ToolsAddedEvent`` 一致。"""

    tools: tuple[dict[str, str], ...] = ()
    reason: str = ""
    version: int = 0
    kind: Literal["tools_removed"] = "tools_removed"


@dataclass(frozen=True, slots=True)
class TurnEndEvent:
    turn_index: int
    usage: Usage = field(default_factory=Usage)
    messages: list[AgentMessage] = field(default_factory=list)
    kind: Literal["turn_end"] = "turn_end"


@dataclass(frozen=True, slots=True)
class AgentEndEvent:
    total_usage: Usage = field(default_factory=Usage)
    aborted: bool = False
    kind: Literal["agent_end"] = "agent_end"


@dataclass(frozen=True, slots=True)
class ErrorEvent:
    error: str
    details: dict[str, Any] = field(default_factory=dict)
    kind: Literal["error"] = "error"


@dataclass(frozen=True, slots=True)
class CompactionEvent:
    """溢出 / length 恢复触发的强制压缩生命周期事件。"""

    status: Literal["start", "end"]
    reason: str = "overflow"
    applied: bool = False
    tokens_before: int = 0
    tokens_after: int = 0
    detail: str = ""
    kind: Literal["compaction"] = "compaction"


@dataclass(frozen=True, slots=True)
class RetryEvent:
    """上下文恢复完成后的单次重试事件。"""

    reason: str = "overflow"
    attempt: int = 1
    kind: Literal["retry"] = "retry"


@dataclass(frozen=True, slots=True)
class AutoRetryStartEvent:
    """限流/断流自动重试开始（进入可中断退避）。"""

    attempt: int
    max_attempts: int
    delay_s: float = 0.0
    reason: str = ""
    kind: Literal["auto_retry_start"] = "auto_retry_start"


@dataclass(frozen=True, slots=True)
class AutoRetryEndEvent:
    """自动重试生命周期结束：succeeded / failed / aborted。"""

    attempt: int
    status: Literal["succeeded", "failed", "aborted"] = "succeeded"
    error: str = ""
    kind: Literal["auto_retry_end"] = "auto_retry_end"


@dataclass(frozen=True, slots=True)
class SteerAppliedEvent:
    """用户中途插话（steering）已被运行中循环正式吸收并进入下一轮上下文。"""

    message_ids: tuple[str, ...] = ()
    texts: tuple[str, ...] = ()
    kind: Literal["steer_applied"] = "steer_applied"


AgentEvent = Union[
    AgentStartEvent,
    TurnStartEvent,
    MessageStartEvent,
    MessageUpdateEvent,
    MessageEndEvent,
    ToolExecutionStartEvent,
    ToolExecutionUpdateEvent,
    ToolExecutionEndEvent,
    ToolsAddedEvent,
    ToolsRemovedEvent,
    TurnEndEvent,
    AgentEndEvent,
    ErrorEvent,
    CompactionEvent,
    RetryEvent,
    AutoRetryStartEvent,
    AutoRetryEndEvent,
    SteerAppliedEvent,
]
