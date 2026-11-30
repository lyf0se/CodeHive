"""聊天工具装配辅助与 M2/M3 规则兼容导出。"""

from __future__ import annotations

import json
from typing import Any

from app.agent.extensions.builtin import create_default_extensions
from app.agent.extensions.builtin.approval import (
    builtin_approval_required as _builtin_approval_required,
    mcp_approval_required as _approval_required,
    needs_command_approval as _needs_command_approval,
    tool_is_read_only as _tool_is_read_only,
)
from app.agent.extensions.builtin.compaction_ext import (
    mask_stale_tool_observations as _mask_stale_tool_observations,
)
from app.agent.extensions.runner import ExtensionRunner
from app.agent.tools.base import ToolRegistry
from app.agent.tools.core_tools import create_core_tools, register_core_tools
from app.core.security import redact_secrets

CORE_TOOL_NAMES = tuple(t.name for t in create_core_tools())


def default_chat_registry() -> ToolRegistry:
    """构造完整聊天工具注册表（核心 4 工具 + 全部内置扩展注册的工具）。"""
    registry = register_core_tools(ToolRegistry())
    ExtensionRunner(registry, create_default_extensions())
    return registry


def tool_message_content(_tool_name: str, payload: dict[str, Any]) -> str:
    """把工具结果字典序列化并做密钥正则脱敏。"""
    return redact_secrets(json.dumps(payload, ensure_ascii=False))


_DEFAULT_REGISTRY = default_chat_registry()
BUILTIN_NAMES = tuple(_DEFAULT_REGISTRY.names())
BUILTIN_SCHEMAS = _DEFAULT_REGISTRY.schemas()

__all__ = [
    "BUILTIN_NAMES",
    "BUILTIN_SCHEMAS",
    "CORE_TOOL_NAMES",
    "_approval_required",
    "_builtin_approval_required",
    "_mask_stale_tool_observations",
    "_needs_command_approval",
    "_tool_is_read_only",
    "default_chat_registry",
    "tool_message_content",
]
