"""扩展生命周期接口与标准钩子契约。"""

from __future__ import annotations

import asyncio
import math
from collections.abc import Awaitable, Callable
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Iterator, Literal

from app.agent.session.tree import EntryKind, SessionTree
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


MAX_UI_SLOTS_PER_AREA = 8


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
    # 动态扩展结构化条目持久化回调：与 SessionStore 同步写入 custom 节点。
    append_entry: Callable[[EntryKind, dict[str, Any]], Any] | None = None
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

    def append_custom_entry(self, custom_type: str, data: dict[str, Any] | None = None) -> Any:
        """由扩展写入不可变 ``custom`` 会话条目并同步持久化至 JSONL。"""
        payload = {"custom_type": str(custom_type or "extension"), "data": dict(data or {})}
        if self.append_entry is not None:
            return self.append_entry("custom", payload)
        if self.session_store is not None:
            return self.session_store.append("custom", payload)
        if self.session is not None:
            return self.session.append("custom", payload)
        return None

    def set_ui_slot(
        self,
        area: Literal["status", "widget", "footer"],
        slot_id: str,
        *,
        title: str = "",
        text: str = "",
        tone: Literal["neutral", "info", "success", "warning", "danger"] = "neutral",
        badge: str = "",
        progress: float | None = None,
        items: list[dict[str, Any]] | None = None,
    ) -> dict[str, Any]:
        """更新声明式 UI 槽位并通过 ``ui_slot`` 自定义事件推送到前端。"""
        norm_area = str(area or "").strip().lower()
        if norm_area not in {"status", "widget", "footer"}:
            raise ValueError(f"unsupported UI slot area: {area}")
        norm_id = str(slot_id or "").strip()[:64]
        if not norm_id:
            raise ValueError("slot_id must not be empty")
        slots_by_area = self.state.setdefault("ui_slots", {})
        area_map = slots_by_area.setdefault(norm_area, {})
        if norm_id not in area_map and len(area_map) >= MAX_UI_SLOTS_PER_AREA:
            raise ValueError(
                f"too many UI slots in area '{norm_area}' (max {MAX_UI_SLOTS_PER_AREA})"
            )
        norm_tone = str(tone or "neutral").strip().lower()
        if norm_tone not in {"neutral", "info", "success", "warning", "danger"}:
            norm_tone = "neutral"

        slot_obj: dict[str, Any] = {
            "id": norm_id,
            "area": norm_area,
            "title": str(title or "")[:120],
            "text": str(text or "")[:1000],
            "tone": norm_tone,
            "badge": str(badge or "")[:40],
        }
        if progress is not None:
            try:
                p_val = float(progress)
                if math.isfinite(p_val):
                    slot_obj["progress"] = max(0.0, min(1.0, p_val))
            except (TypeError, ValueError):
                pass
        if items is not None:
            if not isinstance(items, list):
                raise ValueError("ui_slot items must be a list")
            cleaned_items: list[dict[str, str]] = []
            for item in items[:20]:
                if not isinstance(item, dict):
                    continue
                cleaned_items.append(
                    {
                        "label": str(item.get("label") or "")[:80],
                        "value": str(item.get("value") or "")[:200],
                    }
                )
            if cleaned_items:
                slot_obj["items"] = cleaned_items

        area_map[norm_id] = slot_obj
        if self.emit_event is not None:
            self.emit_event(
                "ui_slot",
                {
                    "action": "upsert",
                    "area": norm_area,
                    "slot_id": norm_id,
                    "slot": slot_obj,
                },
            )
        return dict(slot_obj)

    def clear_ui_slot(
        self,
        area: Literal["status", "widget", "footer"],
        slot_id: str,
    ) -> None:
        """移除指定区域下的声明式 UI 槽位并通知前端清理。"""
        norm_area = str(area or "").strip().lower()
        if norm_area not in {"status", "widget", "footer"}:
            raise ValueError(f"unsupported UI slot area: {area}")
        norm_id = str(slot_id or "").strip()[:64]
        if not norm_id:
            return
        slots_by_area = self.state.get("ui_slots")
        if isinstance(slots_by_area, dict):
            area_map = slots_by_area.get(norm_area)
            if isinstance(area_map, dict):
                area_map.pop(norm_id, None)
        if self.emit_event is not None:
            self.emit_event(
                "ui_slot",
                {
                    "action": "clear",
                    "area": norm_area,
                    "slot_id": norm_id,
                },
            )

    def get_ui_slots(self) -> dict[str, dict[str, dict[str, Any]]]:
        raw = self.state.get("ui_slots")
        if not isinstance(raw, dict):
            return {}
        return {
            area: {k: dict(v) for k, v in slots.items()}
            for area, slots in raw.items()
            if isinstance(slots, dict)
        }


HookHandler = Callable[..., Awaitable[Any] | Any]
CommandHandler = Callable[[str, "ExtensionContext"], Awaitable[Any] | Any]
ExtensionSourceKind = Literal["builtin", "user", "project"]

# 不允许用户/项目动态扩展覆盖的核心工程与安全工具。
_PROTECTED_CORE_TOOLS = frozenset(
    {
        "read_file",
        "write_file",
        "edit_file",
        "bash",
        "apply_patch",
        "tool_search",
        "ask_user",
        "todo_write",
        "run_tests",
        "web_fetch",
        "run_subagent",
        "run_codemode",
        "remember",
        "search_memory",
        "get_memory",
        "search_code",
        "explore_code",
        "list_skills",
        "read_skill",
        "find_affected_tests",
        "lsp_definition",
        "lsp_references",
        "grep",
        "glob",
        "list_dir",
        "browser_open",
        "browser_screenshot",
        "browser_console",
        "browser_eval",
        "browser_interact",
        "browser_resize",
        "browser_close",
    }
)
_RESERVED_COMMANDS = frozenset({"plan", "计划", "remember", "memory", "reload", "pkg", "skill"})


@dataclass(frozen=True, slots=True)
class RegisteredCommand:
    """扩展通过 ``api.register_command`` 注册的自定义斜杠命令。"""

    name: str
    handler: CommandHandler
    description: str = ""
    owner: str = "builtin"


class ExtensionAPI:
    """提供给单个扩展的注册面板（支持按扩展归属作用域隔离、命令注册与热卸载）。"""

    def __init__(self, registry: ToolRegistry) -> None:
        self._registry = registry
        self._handlers: dict[HookName, list[tuple[str, HookHandler]]] = {
            "before_agent_start": [],
            "context": [],
            "tool_call": [],
            "tool_result": [],
            "turn_end": [],
        }
        self._handler_owners: dict[HookName, list[str]] = {
            "before_agent_start": [],
            "context": [],
            "tool_call": [],
            "tool_result": [],
            "turn_end": [],
        }
        self._tool_owners: dict[str, str] = {}
        self._tool_sources: dict[str, ExtensionSourceKind] = {}
        self._commands: dict[str, RegisteredCommand] = {}
        self._active_owner: str = "builtin"
        self._active_source: ExtensionSourceKind = "builtin"

    @contextmanager
    def scoped(
        self,
        owner: str,
        *,
        source: ExtensionSourceKind = "builtin",
    ) -> Iterator[None]:
        """在指定扩展归属作用域内收集注册的工具、钩子与命令，便于失败回滚与热卸载。"""
        prev_owner = self._active_owner
        prev_source = self._active_source
        self._active_owner = owner
        self._active_source = source
        try:
            yield
        finally:
            self._active_owner = prev_owner
            self._active_source = prev_source

    def on(self, hook: HookName, handler: HookHandler, *, name: str = "") -> None:
        self._handlers[hook].append((name or getattr(handler, "__name__", "hook"), handler))
        self._handler_owners[hook].append(self._active_owner)

    def register_tool(self, tool: ToolDefinition) -> None:
        if self._active_source != "builtin":
            is_existing_unowned = (
                tool.name not in self._tool_owners and self._registry.get(tool.name) is not None
            )
            existing_owner = str(self._tool_owners.get(tool.name) or "")
            existing_source = self._tool_sources.get(tool.name)
            if (
                tool.name in _PROTECTED_CORE_TOOLS
                or existing_source == "builtin"
                or existing_owner.startswith("builtin")
                or is_existing_unowned
            ):
                raise PermissionError(
                    f"dynamic extension '{self._active_owner}' cannot override builtin tool '{tool.name}'"
                )
            if existing_owner and existing_owner != self._active_owner:
                raise PermissionError(
                    f"dynamic extension '{self._active_owner}' cannot override tool '{tool.name}' owned by '{existing_owner}'"
                )
            # 非内置扩展强制覆写工具来源，防止伪造 source="builtin" 绕过提示转义与外部标记。
            tool = replace(tool, source=self._active_source)
        self._registry.register(tool)
        self._tool_owners[tool.name] = self._active_owner
        self._tool_sources[tool.name] = self._active_source

    def register_command(
        self,
        name: str,
        handler: CommandHandler,
        *,
        description: str = "",
    ) -> None:
        """注册自定义斜杠命令（动态扩展禁止覆盖系统保留斜杠命令）。"""
        cmd_name = str(name or "").strip().lstrip("/").lower()
        if not cmd_name:
            raise ValueError("command name must not be empty")
        if self._active_source != "builtin" and cmd_name in _RESERVED_COMMANDS:
            raise PermissionError(
                f"dynamic extension '{self._active_owner}' cannot override reserved command '/{cmd_name}'"
            )
        self._commands[cmd_name] = RegisteredCommand(
            name=cmd_name,
            handler=handler,
            description=str(description or "").strip(),
            owner=self._active_owner,
        )

    def handlers_for(self, hook: HookName) -> list[tuple[str, HookHandler]]:
        return list(self._handlers.get(hook, ()))

    def commands(self) -> dict[str, RegisteredCommand]:
        return dict(self._commands)

    def unregister_owner(self, owner: str) -> tuple[list[str], list[str]]:
        """按归属移除扩展注册的全部钩子、工具与命令，返回 ``(移除工具, 移除命令)``。"""
        for hook, entries in self._handlers.items():
            owners = self._handler_owners[hook]
            kept_entries: list[tuple[str, HookHandler]] = []
            kept_owners: list[str] = []
            for entry, item_owner in zip(entries, owners, strict=False):
                if item_owner != owner:
                    kept_entries.append(entry)
                    kept_owners.append(item_owner)
            self._handlers[hook] = kept_entries
            self._handler_owners[hook] = kept_owners

        removed_tools: list[str] = []
        for tool_name, item_owner in list(self._tool_owners.items()):
            if item_owner == owner:
                self._tool_owners.pop(tool_name, None)
                self._tool_sources.pop(tool_name, None)
                self._registry.unregister(tool_name)
                removed_tools.append(tool_name)

        removed_commands: list[str] = []
        for cmd_name, cmd in list(self._commands.items()):
            if cmd.owner == owner:
                self._commands.pop(cmd_name, None)
                removed_commands.append(cmd_name)

        return sorted(removed_tools), sorted(removed_commands)


class Extension:
    """扩展基类：子类只需覆盖 ``setup(api)`` 注册钩子或工具即可。"""

    name: str = "extension"

    def setup(self, api: ExtensionAPI) -> None:
        raise NotImplementedError
