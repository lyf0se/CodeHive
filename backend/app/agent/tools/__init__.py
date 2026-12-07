"""核心工具注册表与基础四工具（read_file / write_file / edit_file / bash）。"""

from .base import (
    DEFAULT_MAX_OUTPUT_CHARS,
    DEFAULT_PROMPT_SNIPPETS,
    ToolDefinition,
    ToolExecutionResult,
    ToolRegistry,
    spill_or_truncate_output,
)
from .core_tools import create_core_tools, register_core_tools

__all__ = [
    "DEFAULT_MAX_OUTPUT_CHARS",
    "DEFAULT_PROMPT_SNIPPETS",
    "ToolDefinition",
    "ToolExecutionResult",
    "ToolRegistry",
    "create_core_tools",
    "register_core_tools",
    "spill_or_truncate_output",
]
