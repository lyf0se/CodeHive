"""有状态代理运行时（AgentRuntime）。

将 ``SessionTree`` / ``JsonlSessionStore``、``ModelProvider``、``ToolRegistry``、
``ExtensionRunner`` 与 ``steering`` / ``follow_up`` / ``abort`` 运行态收口在单一对象内。
"""

from __future__ import annotations

import asyncio
import logging
from collections import deque
from collections.abc import AsyncIterator, Sequence
from dataclasses import is_dataclass, replace
from pathlib import Path
from typing import Any

from app.ai.stream import ModelProvider
from app.ai.types import AgentMessage
from app.agent.extensions.api import Extension, ExtensionContext
from app.agent.extensions.runner import ExtensionRunner
from app.agent.extensions.ui_bridge import UIBridge, get_ui_bridge
from app.agent.queue_mode import (
    QueueMode,
    TurnConfig,
    normalize_mode,
)
from app.agent.session.store import JsonlSessionStore
from app.agent.session.tree import EntryKind, SessionTree
from app.agent.tools.base import ToolRegistry
from app.agent.tools.core_tools import register_core_tools
from app.core.security import is_repo_exec_config_trusted

from .events import AgentEvent
from .loop import run_agent_loop
from .pipeline import resolve_provider_capabilities, resolve_provider_route

logger = logging.getLogger(__name__)


def _install_provider_config(provider: ModelProvider, new_config: Any) -> bool:
    """把克隆后的配置安装到 Provider，必要时穿透缓存预热包装层。

    只替换 Provider 持有的配置引用，绝不原地修改配置对象本身；未持有该引用的
    其他会话仍沿用原值，避免跨会话污染。
    """
    target: Any = provider
    for _ in range(4):
        inner = getattr(target, "_inner", None)
        if inner is None or inner is target:
            break
        target = inner
    # HttpModelProvider 的 config 是只读 property，实际存储于 _explicit_config。
    if hasattr(target, "_explicit_config"):
        target._explicit_config = new_config
        return True
    try:
        target.config = new_config
        return True
    except (AttributeError, TypeError):
        return False


def _current_context_window_tokens() -> int:
    try:
        from app.ai.runtime import current

        return max(1000, int(current().llm_context_tokens or 128_000))
    except Exception:
        return 128_000


def _resolve_context_window_tokens(provider: ModelProvider) -> int:
    """优先使用当前会话绑定 Provider 的实际模型上下文窗口，避免按全局默认值误判。"""
    cw_fn = getattr(provider, "context_window", None)
    if callable(cw_fn):
        for call in (lambda: cw_fn("chat"), lambda: cw_fn()):
            try:
                val = int(call() or 0)
                if val > 0:
                    return max(1000, val)
            except TypeError:
                continue
            except Exception:
                break
    caps = resolve_provider_capabilities(provider, role="chat")
    val = int(getattr(caps, "context_window", 0) or 0)
    if val > 0:
        return max(1000, val)
    return _current_context_window_tokens()


class AgentRuntime:
    """绑定单个会话与工作区的有状态代理运行时实例。"""

    def __init__(
        self,
        *,
        workspace_root: Path,
        provider: ModelProvider,
        session_store: JsonlSessionStore | None = None,
        session_tree: SessionTree | None = None,
        registry: ToolRegistry | None = None,
        extensions: Sequence[Extension] = (),
        system_prompt: str = "",
        conversation_id: str = "",
        workspace_id: str = "",
        ui_bridge: UIBridge | None = None,
        max_rounds: int = 35,
        steering_mode: QueueMode | str = "all",
        follow_up_mode: QueueMode | str = "all",
        turn_config: TurnConfig | None = None,
    ) -> None:
        self.workspace_root = Path(workspace_root).resolve()
        self.provider = provider
        self.session_store = session_store
        if session_tree is not None:
            self.session = session_tree
        elif session_store is not None:
            self.session = session_store.tree
        else:
            self.session = SessionTree(session_id=conversation_id)

        self.registry = registry if registry is not None else register_core_tools(ToolRegistry())
        self.extensions = ExtensionRunner(self.registry, extensions=extensions)
        self.system_prompt = system_prompt
        self.conversation_id = conversation_id or self.session.session_id
        self.workspace_id = workspace_id
        self.ui = ui_bridge or get_ui_bridge()
        self.max_rounds = max_rounds
        self.steering_mode = normalize_mode(steering_mode)
        self.follow_up_mode = normalize_mode(follow_up_mode)
        self.turn_config = turn_config
        # 轮间热切暂存：由外部（API / 扩展）调用 set_turn_overrides 注入，
        # 在下一个 Turn 开始时由 prepare_next_turn 消费。
        self._pending_turn_overrides: dict[str, Any] | None = None

        self._steering_queue: deque[AgentMessage] = deque()
        self._follow_up_queue: deque[AgentMessage] = deque()
        self._abort_event = asyncio.Event()
        self._is_running = False

    @property
    def is_running(self) -> bool:
        return self._is_running

    def steer(self, text: str, *, metadata: dict[str, Any] | None = None) -> AgentMessage:
        """在活跃工具循环中注入高优先级转向消息。"""
        msg = AgentMessage.user(text, metadata={**(metadata or {}), "delivery": "steer"})
        self._steering_queue.append(msg)
        return msg

    def follow_up(self, text: str, *, metadata: dict[str, Any] | None = None) -> AgentMessage:
        """向后续队尾追加消息，当前轮次结束后自动开启下一轮。"""
        msg = AgentMessage.user(text, metadata={**(metadata or {}), "delivery": "follow_up"})
        self._follow_up_queue.append(msg)
        return msg

    def abort(self) -> None:
        """触发中断信号并唤醒当前会话所有挂起交互卡片。"""
        self._abort_event.set()
        self.ui.cancel_conversation(self.conversation_id)

    def set_turn_overrides(
        self,
        *,
        model: str = "",
        thinking_level: str | None = None,
        context_window_tokens: int | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        """登记下一轮生效的 Provider / 模型 / 思考级别 / 上下文热切参数。

        与 abort 共存：abort 后调用不会改变当前已中断的 Turn，仅在后续运行时生效。
        """
        overrides: dict[str, Any] = {}
        if model.strip():
            overrides["model"] = model.strip()
        if thinking_level is not None:
            overrides["thinking_level"] = thinking_level.strip() if thinking_level else None
        if context_window_tokens is not None:
            overrides["context_window_tokens"] = context_window_tokens
        if metadata:
            overrides["metadata"] = dict(metadata)
        if overrides:
            self._pending_turn_overrides = {
                **(self._pending_turn_overrides or {}),
                **overrides,
            }

    def _apply_pending_turn_overrides(self, config: TurnConfig) -> TurnConfig:
        """消费暂存的轮间热切参数；返回更新后的配置。"""
        pending = self._pending_turn_overrides
        if not pending:
            return config
        self._pending_turn_overrides = None
        from app.agent.queue_mode import prepare_next_turn

        return prepare_next_turn(config, updates=pending)

    def _apply_turn_config(self, config: TurnConfig) -> None:
        """把轮间热切配置克隆安装到当前 Provider（模型 / 思考级别 / 上下文窗口）。

        W2-P1-3：Provider 的 config 是可能被多会话共享的不可变对象，必须用
        ``dataclasses.replace`` 克隆后整体替换，禁止原地 ``setattr`` 污染其他会话。
        """
        provider = self.provider
        cfg = getattr(provider, "config", None)
        if cfg is None or isinstance(cfg, type) or not is_dataclass(cfg):
            return

        changes: dict[str, Any] = {}
        model_changed = False
        if config.model:
            for field_name in ("llm_model", "model"):
                if hasattr(cfg, field_name):
                    if getattr(cfg, field_name) != config.model:
                        changes[field_name] = config.model
                        model_changed = True
                    break
            if model_changed:
                role_models = getattr(cfg, "role_models", None)
                if isinstance(role_models, dict):
                    # 克隆映射，避免替换后的配置与原配置共享同一个可变 dict。
                    changes["role_models"] = {**role_models, "chat": config.model}
                if config.context_window_tokens is None and hasattr(cfg, "llm_context_tokens"):
                    # 换模型后旧模型的窗口不再可信，清空后由能力画像重新解析。
                    changes["llm_context_tokens"] = None
        if config.thinking_level is not None:
            for field_name in ("llm_thinking_level", "thinking_level"):
                if hasattr(cfg, field_name):
                    if getattr(cfg, field_name) != config.thinking_level:
                        changes[field_name] = config.thinking_level
                    break
        if config.context_window_tokens is not None:
            for field_name in ("llm_context_tokens", "context_window_tokens"):
                if hasattr(cfg, field_name):
                    if getattr(cfg, field_name) != config.context_window_tokens:
                        changes[field_name] = config.context_window_tokens
                    break

        if not changes:
            return
        try:
            new_cfg = replace(cfg, **changes)
        except Exception:
            logger.warning("failed to clone provider config for turn switch", exc_info=True)
            return
        if not _install_provider_config(provider, new_cfg):
            logger.warning("provider does not accept runtime config replacement")

    def _append_to_session(self, msg: AgentMessage) -> None:
        if self.session_store is not None:
            self.session_store.append_message(msg)
        else:
            self.session.append_message(msg)

    def _append_entry(self, kind: EntryKind, payload: dict[str, Any]) -> None:
        if self.session_store is not None:
            self.session_store.append(kind, payload)
        else:
            self.session.append(kind, payload)

    def _append_context_edit(self, target_message_id: str, replacement: str | None = None) -> None:
        """把 append-only 上下文编辑写入 JSONL（无 store 时退回内存会话树）。"""
        if self.session_store is not None:
            self.session_store.append_context_edit(
                target_message_id=target_message_id, replacement=replacement
            )
        else:
            self.session.append_context_edit(
                target_message_id=target_message_id, replacement=replacement
            )

    def _append_compaction(
        self,
        *,
        summary: str,
        first_kept_entry_id: str,
        tokens_before: int = 0,
        file_ops: dict[str, Any] | None = None,
    ) -> Any:
        """把压缩锚点（含 file_ops）写入 JSONL（无 store 时退回内存会话树）。"""
        if self.session_store is not None:
            return self.session_store.append_compaction(
                summary=summary,
                first_kept_entry_id=first_kept_entry_id,
                tokens_before=tokens_before,
                file_ops=file_ops,
            )
        return self.session.append_compaction(
            summary=summary,
            first_kept_entry_id=first_kept_entry_id,
            tokens_before=tokens_before,
            file_ops=file_ops,
        )

    async def prompt(
        self,
        text: str | None = None,
        *,
        initial_messages: list[AgentMessage] | None = None,
        approval_mode: str = "ask",
        plan_mode: bool = False,
        require_isolation: bool = False,
        allow_dangerous_commands: bool = False,
        workspace_root_origin: Path | None = None,
        allowed_tools: Sequence[str] | None = None,
        persist_user_to_session: bool = True,
        mcp_tools: dict[str, Any] | None = None,
        emit_event: Any | None = None,
        db: Any | None = None,
        index_job_id: Any | None = None,
        thinking_level: str | None = None,
    ) -> AsyncIterator[AgentEvent]:
        """启动一次完整的多轮运行并流式产生 ``AgentEvent``。"""
        self._abort_event.clear()
        self._is_running = True
        notify_started = getattr(self.provider, "notify_run_started", None)
        if callable(notify_started):
            notify_started()
        try:
            messages = (
                list(initial_messages)
                if initial_messages is not None
                else self.session.build_messages()
            )
            if text is not None and text.strip():
                user_msg = AgentMessage.user(text)
                messages.append(user_msg)
                if persist_user_to_session:
                    self._append_to_session(user_msg)

            ctx = ExtensionContext(
                workspace_root=self.workspace_root,
                conversation_id=self.conversation_id,
                workspace_id=self.workspace_id,
                session=self.session,
                session_store=self.session_store,
                ui=self.ui,
                abort_event=self._abort_event,
                approval_mode=approval_mode,
                plan_mode=plan_mode,
                require_isolation=require_isolation,
                allow_dangerous_commands=allow_dangerous_commands,
                workspace_root_origin=workspace_root_origin or self.workspace_root,
                system_prompt=self.system_prompt,
                is_repo_trusted=is_repo_exec_config_trusted(
                    workspace_root_origin or self.workspace_root
                ),
                context_window_tokens=_resolve_context_window_tokens(self.provider),
                mcp_tools=dict(mcp_tools or {}),
                queue_steer=self._steering_queue.append,
                queue_follow_up=self._follow_up_queue.append,
                emit_event=emit_event,
                append_entry=self._append_entry,
                append_compaction=self._append_compaction,
                db=db,
                index_job_id=index_job_id,
                state={"provider": self.provider},
            )

            target_provider = ""
            target_model = ""
            target_protocol = "openai"
            resolved_thinking = thinking_level
            supports_vision = True
            try:
                from app.ai.runtime import current as current_ai_config

                cfg = getattr(self.provider, "config", None) or current_ai_config()
                target_provider = cfg.llm_provider
                routed_model, route_meta = resolve_provider_route(
                    self.provider,
                    role="chat",
                    reason="user",
                    session_id=self.conversation_id,
                    round_index=1,
                    fallback_model=cfg.llm_model,
                )
                target_model = routed_model or cfg.llm_model
                target_provider = (
                    str(
                        route_meta.get("provider")
                        or route_meta.get("target_provider")
                        or target_provider
                    ).strip()
                    or target_provider
                )
                target_protocol = (
                    str(
                        route_meta.get("protocol")
                        or route_meta.get("target_protocol")
                        or cfg.llm_protocol
                    ).strip()
                    or cfg.llm_protocol
                )
                if resolved_thinking is None:
                    resolved_thinking = cfg.llm_thinking_level
            except Exception:
                pass
            try:
                caps = resolve_provider_capabilities(self.provider, role="chat", model=target_model)
                if caps is not None:
                    supports_vision = bool(getattr(caps, "supports_vision", True))
                    cap_window = int(getattr(caps, "context_window", 0) or 0)
                    if cap_window > 0:
                        ctx.context_window_tokens = max(1000, cap_window)
            except Exception:
                supports_vision = True
            # 工具执行期读取视觉能力：read_file 读图时据此返回明确的“不支持图片”提示。
            ctx.state["supports_vision"] = supports_vision

            # 若本轮模型或思考深度较会话树上一条记录发生变化，写入不可变审计节点（对齐 Pi SessionTree）
            if target_provider and target_model:
                branch = self.session.get_branch()
                last_model_entry = next(
                    (e for e in reversed(branch) if e.kind == "model_change"), None
                )
                if (
                    last_model_entry is None
                    or last_model_entry.payload.get("provider") != target_provider
                    or last_model_entry.payload.get("model") != target_model
                ):
                    self._append_entry(
                        "model_change",
                        {
                            "provider": target_provider,
                            "model": target_model,
                            "protocol": target_protocol,
                        },
                    )
            if resolved_thinking is not None:
                branch = self.session.get_branch()
                last_think_entry = next(
                    (e for e in reversed(branch) if e.kind == "thinking_level_change"), None
                )
                if (
                    last_think_entry is None
                    or last_think_entry.payload.get("thinking_level") != resolved_thinking
                ):
                    self._append_entry(
                        "thinking_level_change",
                        {"thinking_level": resolved_thinking},
                    )

            async for ev in run_agent_loop(
                messages=messages,
                provider=self.provider,
                registry=self.registry,
                system_prompt=self.system_prompt,
                extensions=self.extensions,
                ctx=ctx,
                steering_queue=self._steering_queue,
                follow_up_queue=self._follow_up_queue,
                abort_event=self._abort_event,
                max_rounds=self.max_rounds,
                allowed_tools=allowed_tools,
                on_append_message=self._append_to_session,
                on_context_edit=self._append_context_edit,
                session_id=self.conversation_id,
                thinking_level=thinking_level,
                target_provider=target_provider,
                target_model=target_model,
                target_protocol=target_protocol,
                supports_vision=supports_vision,
                steering_mode=self.steering_mode,
                follow_up_mode=self.follow_up_mode,
                prepare_next_turn=self._apply_pending_turn_overrides,
                on_turn_config=self._apply_turn_config,
            ):
                yield ev
        finally:
            self._is_running = False
            notify_settled = getattr(self.provider, "notify_run_settled", None)
            if callable(notify_settled):
                notify_settled()
