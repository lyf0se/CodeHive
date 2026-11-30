"""扩展机制、生命周期钩子与前端交互桥接。"""

from .api import (
    Extension,
    ExtensionAPI,
    ExtensionContext,
    ToolCallDecision,
    ToolResultPatch,
)
from .runner import ExtensionRunner
from .ui_bridge import PendingRequest, UIBridge, get_ui_bridge

__all__ = [
    "Extension",
    "ExtensionAPI",
    "ExtensionContext",
    "ExtensionRunner",
    "PendingRequest",
    "ToolCallDecision",
    "ToolResultPatch",
    "UIBridge",
    "get_ui_bridge",
]
