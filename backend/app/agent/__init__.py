"""CodeHive Coding Agent 运行时内核。

按三层职责清晰组织：
- ``app.ai``：多模型配置、凭据、内容块与流式协议传输
- ``app.agent``：极简双层循环、树状会话、工具、扩展、压缩与执行沙箱
- ``app.memory``：独立分层记忆存储、提取与反思子系统
"""

from .agent import AgentRuntime
from .events import AgentEvent
from .extensions import Extension, ExtensionAPI, ExtensionContext, ExtensionRunner, UIBridge
from .loop import run_agent_loop
from .pipeline import convert_to_llm, transform_context
from .sandbox import ApprovalDecision, ApprovalOutcome, Enforcement
from .session import JsonlSessionStore, SessionEntry, SessionTree
from .tools import ToolDefinition, ToolExecutionResult, ToolRegistry, register_core_tools

__all__ = [
    "AgentEvent",
    "AgentRuntime",
    "ApprovalDecision",
    "ApprovalOutcome",
    "Enforcement",
    "Extension",
    "ExtensionAPI",
    "ExtensionContext",
    "ExtensionRunner",
    "JsonlSessionStore",
    "SessionEntry",
    "SessionTree",
    "ToolDefinition",
    "ToolExecutionResult",
    "ToolRegistry",
    "UIBridge",
    "convert_to_llm",
    "register_core_tools",
    "run_agent_loop",
    "transform_context",
]
