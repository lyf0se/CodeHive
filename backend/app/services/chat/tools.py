"""聊天工具与 M2 工程保障规则向后兼容导出辅助。"""

from __future__ import annotations

from app.agent.extensions.builtin.approval import (
    builtin_approval_required as _builtin_approval_required,
    mcp_approval_required as _approval_required,
    needs_command_approval as _needs_command_approval,
    tool_is_read_only as _tool_is_read_only,
)
from app.agent.extensions.builtin.compaction_ext import (
    mask_stale_tool_observations as _mask_stale_tool_observations,
)
from app.agent.tools.base import ToolRegistry
from app.agent.tools.core_tools import create_core_tools, register_core_tools

CORE_TOOL_NAMES = tuple(t.name for t in create_core_tools())


def default_chat_registry() -> ToolRegistry:
    """构造聊天主链路默认工具注册表（核心四工具）。"""
    return register_core_tools(ToolRegistry())


__all__ = [
    "CORE_TOOL_NAMES",
    "_approval_required",
    "_builtin_approval_required",
    "_mask_stale_tool_observations",
    "_needs_command_approval",
    "_tool_is_read_only",
    "default_chat_registry",
]
