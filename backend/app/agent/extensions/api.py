"""扩展生命周期接口与标准钩子契约。"""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from app.agent.session.tree import SessionTree
from app.agent.tools.base import ToolDefinition, ToolRegistry

from .ui_bridge import UIBridge, get_ui_bridge

HookName = Literal[
    "before_agent_start",
    "context",
    "tool_call",
    "tool_result",
    "turn_end",
]


@dataclass(slots=True)
class ToolCallDecision:
    """``tool_call`` 钩子返回值：可阻止工具执行、提供替代消息或改写参数。"""

    block: bool = False
    reason: str = ""
    modified_args: dict[str, Any] | None = None


@dataclass(slots=True)
class ToolResultPatch:
    """``tool_result`` 钩子返回值：可改写或追加工具输出文本/错误状态/详情。"""

    content: str | None = None
    is_error: bool | None = None
    details: dict[str, Any] | None = None


@dataclass(slots=True)
class ExtensionContext:
    """透传给扩展回调与工具执行函数的运行时上下文。"""

    workspace_root: Path
    conversation_id: str = ""
    workspace_id: str = ""
    session: SessionTree | None = None
    session_store: Any | None = None
    ui: UIBridge = field(default_factory=get_ui_bridge)
    abort_event: asyncio.Event | None = None
    approval_mode: str = "ask"
    plan_mode: bool = False
    require_isolation: bool = False
    allow_dangerous_commands: bool = False
    workspace_root_origin: Path | None = None
    system_prompt: str = ""
    is_repo_trusted: bool = False
    context_window_tokens: int = 128_000
    mcp_tools: dict[str, Any] = field(default_factory=dict)
    queue_steer: Callable[[Any], None] | None = None
    queue_follow_up: Callable[[Any], None] | None = None
    emit_event: Callable[[str, dict[str, Any]], None] | None = None
    # 压缩锚点落盘回调：运行时注入后，扩展路径会经 JsonlSessionStore 持久化，
    # 而不是只写内存 SessionTree；未注入时退回 ctx.session.append_compaction。
    append_compaction: Callable[..., Any] | None = None
    db: Any | None = None
    index_job_id: Any | None = None
    state: dict[str, Any] = field(default_factory=dict)

    @property
    def trust_root(self) -> Path:
        """返回用于信任判定（TRUSTED）与配置加载的主工作区根目录。"""
        return self.workspace_root_origin or self.workspace_root


HookHandler = Callable[..., Awaitable[Any] | Any]


class ExtensionAPI:
    """提供给单个扩展的注册面板（注册事件钩子与额外工具）。"""

    def __init__(self, registry: ToolRegistry) -> None:
        self._registry = registry
        self._handlers: dict[HookName, list[tuple[str, HookHandler]]] = {
            "before_agent_start": [],
            "context": [],
            "tool_call": [],
            "tool_result": [],
            "turn_end": [],
        }

    def on(self, hook: HookName, handler: HookHandler, *, name: str = "") -> None:
        self._handlers[hook].append((name or getattr(handler, "__name__", "hook"), handler))

    def register_tool(self, tool: ToolDefinition) -> None:
        self._registry.register(tool)

    def handlers_for(self, hook: HookName) -> list[tuple[str, HookHandler]]:
        return list(self._handlers.get(hook, ()))


class Extension:
    """扩展基类：子类只需覆盖 ``setup(api)`` 注册钩子或工具即可。"""

    name: str = "extension"

    def setup(self, api: ExtensionAPI) -> None:
        raise NotImplementedError
