"""聊天工具装配辅助（已收敛至极简 Harness 工具注册表）。"""

from __future__ import annotations

from app.agent.tools.base import ToolRegistry
from app.agent.tools.core_tools import create_core_tools, register_core_tools

CORE_TOOL_NAMES = tuple(t.name for t in create_core_tools())


def default_chat_registry() -> ToolRegistry:
    """构造聊天主链路默认工具注册表（核心四工具）。"""
    return register_core_tools(ToolRegistry())
