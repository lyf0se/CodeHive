"""扩展生命周期调度器（ExtensionRunner）。

按注册顺序执行各个扩展钩子；除非 ``tool_call`` 显式返回 ``block=True``，
单个扩展内部异常会被安全捕获并记录告警，绝不拖垮核心代理循环。
"""

from __future__ import annotations

import inspect
import logging
import sys
import threading
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from app.ai.types import AgentMessage, ToolCallBlock, ToolResultBlock
from app.agent.tools.base import ToolRegistry

from .api import (
    Extension,
    ExtensionAPI,
    ExtensionContext,
    ExtensionSourceKind,
    RegisteredCommand,
    ToolCallDecision,
    ToolResultPatch,
)

logger = logging.getLogger(__name__)


async def _invoke(fn: Any, *args: Any, **kwargs: Any) -> Any:
    res = fn(*args, **kwargs)
    if inspect.isawaitable(res):
        return await res
    return res


class ExtensionRunner:
    """统一管理和调度所有挂载到当前运行的扩展。"""

    def __init__(
        self,
        registry: ToolRegistry,
        extensions: Sequence[Extension] = (),
    ) -> None:
        self.registry = registry
        self.api = ExtensionAPI(registry)
        self.loaded_names: list[str] = []
        self._mounted: list[tuple[str, str, ExtensionSourceKind]] = []
        self._dynamic_modules: set[str] = set()
        self._lock = threading.RLock()
        for ext in extensions:
            self.mount(ext)

    def mount(
        self,
        ext: Extension,
        *,
        owner: str | None = None,
        source: ExtensionSourceKind = "builtin",
        module_name: str = "",
    ) -> None:
        ext_name = str(getattr(ext, "name", type(ext).__name__))
        eff_owner = owner or f"{source}:{ext_name}"
        with self._lock:
            try:
                with self.api.scoped(eff_owner, source=source):
                    ext.setup(self.api)
            except Exception:
                self.api.unregister_owner(eff_owner)
                raise
            self.loaded_names.append(ext_name)
            self._mounted.append((ext_name, eff_owner, source))
            if module_name and source != "builtin":
                self._dynamic_modules.add(module_name)

    def commands(self) -> dict[str, RegisteredCommand]:
        return self.api.commands()

    def unload_dynamic(self) -> dict[str, list[str]]:
        """卸载全部用户/项目动态扩展注册的工具、钩子与命令，保留内置扩展不变。"""
        with self._lock:
            removed_tools: list[str] = []
            removed_commands: list[str] = []
            kept_mounted: list[tuple[str, str, ExtensionSourceKind]] = []
            for ext_name, owner, source in self._mounted:
                if source == "builtin":
                    kept_mounted.append((ext_name, owner, source))
                    continue
                tools, cmds = self.api.unregister_owner(owner)
                removed_tools.extend(tools)
                removed_commands.extend(cmds)
            self._mounted = kept_mounted
            self.loaded_names = [item[0] for item in kept_mounted]
            for mod_name in list(self._dynamic_modules):
                sys.modules.pop(mod_name, None)
            self._dynamic_modules.clear()
            return {
                "removed_tools": sorted(set(removed_tools)),
                "removed_commands": sorted(set(removed_commands)),
            }

    def reload_dynamic(
        self,
        trust_root: Path,
        *,
        user_dir: Path | None = None,
    ) -> list[Any]:
        """原子卸载既有动态扩展、清理目标工作区缓存并在同一实例单次挂载最新扩展。"""
        with self._lock:
            from app.agent.extensions.loader import (
                mount_dynamic_extensions,
                reset_workspace_before_reload,
            )

            self.unload_dynamic()
            reset_workspace_before_reload(trust_root)
            return mount_dynamic_extensions(self, trust_root, user_dir=user_dir)

    async def emit_before_agent_start(
        self, messages: list[AgentMessage], ctx: ExtensionContext
    ) -> list[AgentMessage]:
        current = list(messages)
        for name, handler in self.api.handlers_for("before_agent_start"):
            try:
                res = await _invoke(handler, current, ctx)
                if isinstance(res, list):
                    current = res
            except Exception:
                logger.warning("extension %s before_agent_start failed", name, exc_info=True)
        return current

    async def emit_context(
        self, messages: list[AgentMessage], ctx: ExtensionContext
    ) -> list[AgentMessage]:
        current = list(messages)
        for name, handler in self.api.handlers_for("context"):
            try:
                res = await _invoke(handler, current, ctx)
                if isinstance(res, list):
                    current = res
            except Exception:
                logger.warning("extension %s context hook failed", name, exc_info=True)
        return current

    async def emit_tool_call(self, call: ToolCallBlock, ctx: ExtensionContext) -> ToolCallDecision:
        current_call = call
        for name, handler in self.api.handlers_for("tool_call"):
            try:
                res = await _invoke(handler, current_call, ctx)
            except Exception as exc:
                logger.warning("extension %s tool_call hook failed", name, exc_info=True)
                return ToolCallDecision(
                    block=True,
                    reason=f"tool_call guard error in {name}: {exc}",
                )
            if isinstance(res, ToolCallDecision):
                if res.block:
                    return res
                if res.modified_args is not None:
                    current_call = ToolCallBlock(
                        id=current_call.id,
                        name=current_call.name,
                        arguments=dict(res.modified_args),
                        raw_arguments=current_call.raw_arguments,
                    )
        return ToolCallDecision(
            block=False,
            modified_args=(
                current_call.arguments if current_call.arguments != call.arguments else None
            ),
        )

    async def emit_tool_result(
        self,
        call: ToolCallBlock,
        result: ToolResultBlock,
        ctx: ExtensionContext,
    ) -> ToolResultBlock:
        current = result
        for name, handler in self.api.handlers_for("tool_result"):
            try:
                res = await _invoke(handler, call, current, ctx)
            except Exception:
                logger.warning("extension %s tool_result hook failed", name, exc_info=True)
                continue
            if isinstance(res, ToolResultPatch):
                merged_details = dict(current.details)
                if res.details:
                    merged_details.update(res.details)
                current = ToolResultBlock(
                    tool_call_id=current.tool_call_id,
                    tool_name=current.tool_name,
                    content=res.content if res.content is not None else current.content,
                    is_error=res.is_error if res.is_error is not None else current.is_error,
                    details=merged_details,
                    images=current.images,
                )
        return current

    async def emit_turn_end(self, turn_messages: list[AgentMessage], ctx: ExtensionContext) -> None:
        for name, handler in self.api.handlers_for("turn_end"):
            try:
                await _invoke(handler, turn_messages, ctx)
            except Exception:
                logger.warning("extension %s turn_end hook failed", name, exc_info=True)
