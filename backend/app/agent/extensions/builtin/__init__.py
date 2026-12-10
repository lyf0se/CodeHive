"""CodeHive 内置工程保障与工具扩展集合（完整 M2 + M3 + M4）。"""

from __future__ import annotations

from app.agent.extensions.api import Extension

from .browser_ext import BrowserExtension
from .compaction_ext import CompactionExtension
from .codemode_ext import CodemodeExtension
from .diagnostics_ext import DiagnosticsExtension
from .guard_ext import GuardExtension
from .kb_tools_ext import KBToolsExtension
from .loop_guard_ext import LoopGuardExtension
from .mcp_skills_ext import MCPSkillsExtension
from .memory_ext import MemoryExtension
from .plan_todo_ext import PlanTodoExtension
from .subagent_ext import SubagentExtension
from .test_web_tools_ext import TestWebToolsExtension


def create_default_extensions() -> list[Extension]:
    """按生命周期顺序构建默认启用的完整内置扩展列表（M2 + M3 + M4）。"""
    return [
        PlanTodoExtension(),
        MCPSkillsExtension(),
        GuardExtension(),
        KBToolsExtension(),
        TestWebToolsExtension(),
        MemoryExtension(),
        SubagentExtension(),
        DiagnosticsExtension(),
        BrowserExtension(),
        LoopGuardExtension(),
        CodemodeExtension(),
        CompactionExtension(),
    ]


__all__ = [
    "BrowserExtension",
    "CodemodeExtension",
    "CompactionExtension",
    "DiagnosticsExtension",
    "GuardExtension",
    "KBToolsExtension",
    "LoopGuardExtension",
    "MCPSkillsExtension",
    "MemoryExtension",
    "PlanTodoExtension",
    "SubagentExtension",
    "TestWebToolsExtension",
    "create_default_extensions",
]
