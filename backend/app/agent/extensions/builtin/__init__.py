"""CodeHive 内置工程保障扩展集合。"""

from __future__ import annotations

from app.agent.extensions.api import Extension

from .compaction_ext import CompactionExtension
from .diagnostics_ext import DiagnosticsExtension
from .guard_ext import GuardExtension
from .loop_guard_ext import LoopGuardExtension


def create_default_extensions() -> list[Extension]:
    """按生命周期顺序构建默认启用的 M2 工程保障扩展列表。"""
    return [
        GuardExtension(),
        DiagnosticsExtension(),
        LoopGuardExtension(),
        CompactionExtension(),
    ]


__all__ = [
    "CompactionExtension",
    "DiagnosticsExtension",
    "GuardExtension",
    "LoopGuardExtension",
    "create_default_extensions",
]
