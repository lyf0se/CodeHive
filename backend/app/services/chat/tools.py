"""聊天工具装配辅助与 M2/M3/M4 规则兼容导出。"""

from __future__ import annotations

import json
from pathlib import Path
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
from app.agent.extensions.builtin.mcp_skills_ext import (
    allowed_tool_names,
    load_mcp_tools_into_registry,
)
from app.agent.extensions.builtin.plan_todo_ext import PLAN_MODE_BLOCKED
from app.agent.extensions.builtin.subagent_ext import SUBAGENT_TOOL_SCHEMA as SUBAGENT_SCHEMA
from app.agent.extensions.runner import ExtensionRunner
from app.agent.tools.base import ToolRegistry
from app.agent.tools.core_tools import create_core_tools, register_core_tools
from app.core.config import settings
from app.core.security import redact_secrets

CORE_TOOL_NAMES = tuple(t.name for t in create_core_tools())
_MEMORY_V2_TOOLS = frozenset({"search_memory", "get_memory"})


def default_chat_registry() -> ToolRegistry:
    """构造完整聊天工具注册表（核心 4 工具 + 全部内置扩展注册的工具）。"""
    registry = register_core_tools(ToolRegistry())
    ExtensionRunner(registry, create_default_extensions())
    return registry


def tool_message_content(_tool_name: str, payload: dict[str, Any]) -> str:
    """把工具结果字典序列化并做密钥正则脱敏。"""
    return redact_secrets(json.dumps(payload, ensure_ascii=False))


def tool_summary(payload: dict[str, Any]) -> str:
    """把结构化工具输出摘要成人类可读的简短一行字符串。"""
    if not isinstance(payload, dict):
        return str(payload)[:160]
    if "locations" in payload and isinstance(payload["locations"], list):
        return f"{len(payload['locations'])} locations"
    if payload.get("error"):
        return str(payload["error"])[:160]
    if payload.get("blocked_reason"):
        return str(payload["blocked_reason"])[:160]
    if payload.get("title"):
        return str(payload["title"])[:160]
    if payload.get("path"):
        return str(payload["path"])[:160]
    if "tests" in payload and isinstance(payload["tests"], list):
        return f"{len(payload['tests'])} affected tests"
    if "files" in payload and isinstance(payload["files"], list):
        return f"{len(payload['files'])} files"
    if "returncode" in payload:
        return f"exit={payload['returncode']}"
    if "content" in payload:
        return f"{len(str(payload['content']))} chars"
    return "ok" if payload.get("ok") else "error"


async def _chat_tool_set(
    root: Path,
    *,
    plan_mode: bool = False,
    skill: Any | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """按运行模式、记忆开关、技能白名单与 MCP 服务构建可见工具 Schema 列表。"""
    registry = default_chat_registry()
    mcp_mapping = await load_mcp_tools_into_registry(root, registry)

    names = registry.names()
    if not settings.memory_v2_enabled:
        names = [n for n in names if n not in _MEMORY_V2_TOOLS]
    if plan_mode:
        names = [n for n in names if n not in PLAN_MODE_BLOCKED]
    elif skill is not None and getattr(skill, "allowed_tools", None):
        names = allowed_tool_names(skill.allowed_tools, names)

    return registry.schemas(names), mcp_mapping


_DEFAULT_REGISTRY = default_chat_registry()
BUILTIN_NAMES = tuple(_DEFAULT_REGISTRY.names())
BUILTIN_SCHEMAS = _DEFAULT_REGISTRY.schemas()

__all__ = [
    "BUILTIN_NAMES",
    "BUILTIN_SCHEMAS",
    "CORE_TOOL_NAMES",
    "PLAN_MODE_BLOCKED",
    "SUBAGENT_SCHEMA",
    "_approval_required",
    "_builtin_approval_required",
    "_chat_tool_set",
    "_mask_stale_tool_observations",
    "_needs_command_approval",
    "_tool_is_read_only",
    "allowed_tool_names",
    "default_chat_registry",
    "tool_message_content",
    "tool_summary",
]
