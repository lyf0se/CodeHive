"""CodeHive 内置工程保障与工具扩展集合。"""

from __future__ import annotations

from app.agent.extensions.api import Extension

from .compaction_ext import CompactionExtension
from .diagnostics_ext import DiagnosticsExtension
from .guard_ext import GuardExtension
from .kb_tools_ext import KBToolsExtension
from .loop_guard_ext import LoopGuardExtension
from .test_web_tools_ext import TestWebToolsExtension


def create_default_extensions() -> list[Extension]:
    """按生命周期顺序构建默认启用的内置扩展列表（M2 + M3）。"""
    return [
        GuardExtension(),
        KBToolsExtension(),
        TestWebToolsExtension(),
        DiagnosticsExtension(),
        LoopGuardExtension(),
        CompactionExtension(),
    ]


__all__ = [
    "CompactionExtension",
    "DiagnosticsExtension",
    "GuardExtension",
    "KBToolsExtension",
    "LoopGuardExtension",
    "TestWebToolsExtension",
    "create_default_extensions",
]
