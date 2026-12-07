"""CodeHive 嵌入式 Python SDK（#23）。

提供不依赖 FastAPI Web 服务与 PostgreSQL 数据库的轻量无头代理入口：
- ``CodeHiveSDK.run_prompt()``：执行完整多轮工具循环并返回聚合结果；
- ``CodeHiveSDK.stream_prompt()``：异步产出可 JSON 序列化的生命周期事件字典；
- ``CodeHiveSDK.list_tools()`` / ``reload_extensions()`` / ``abort()`` / ``reset_session()``。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from app.agent.agent import AgentRuntime
from app.agent.events import (
    AgentEndEvent,
    AgentEvent,
    AgentStartEvent,
    ErrorEvent,
    MessageEndEvent,
    MessageUpdateEvent,
    ToolExecutionEndEvent,
    ToolExecutionStartEvent,
    ToolExecutionUpdateEvent,
    TurnEndEvent,
    TurnStartEvent,
)
from app.agent.extensions.api import Extension
from app.agent.extensions.builtin import create_default_extensions
from app.agent.extensions.ui_bridge import UIBridge
from app.agent.session.tree import SessionTree
from app.agent.tools.base import ToolRegistry
from app.agent.tools.core_tools import register_core_tools
from app.ai.protocols import normalize_protocol
from app.ai.runtime import AIConfig
from app.ai.stream import HttpModelProvider, ModelProvider
from app.ai.types import TextDelta, ThinkingDelta


@dataclass(slots=True)
class SDKConfig:
    """无头 SDK 运行配置。"""

    workspace_path: str | Path = "."
    provider: str = "openai"
    protocol: str = "openai"
    model: str = "gpt-4o-mini"
    base_url: str = ""
    api_key: str = ""
    thinking_level: str = "off"
    approval_mode: str = "auto"
    max_turns: int = 16
    enable_extensions: bool = True
    enable_codemode: bool = True
    system_prompt: str = ""
    user_extensions_dir: Path | None = None


@dataclass(slots=True)
class SDKRunResult:
    """一次无头 ``run_prompt`` 调用的聚合结果。"""

    ok: bool
    text: str
    reasoning: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)
    error: str = ""
    aborted: bool = False
    events: list[dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "text": self.text,
            "reasoning": self.reasoning,
            "tool_calls": list(self.tool_calls),
            "usage": dict(self.usage),
            "error": self.error,
            "aborted": self.aborted,
        }


def _build_ai_config(cfg: SDKConfig) -> AIConfig:
    from app.ai.runtime import current as current_ai_config

    return replace(
        current_ai_config(),
        llm_provider=cfg.provider or "openai",
        llm_base_url=cfg.base_url or "",
        llm_model=cfg.model or "gpt-4o-mini",
        llm_api_key=cfg.api_key or "",
        llm_protocol=normalize_protocol(cfg.protocol),
        llm_thinking_level=cfg.thinking_level or "off",
        llm_auth_type="api_key" if (cfg.api_key or "").strip() else "none",
        llm_profile_id="",
        llm_profiles=(),
        llm_custom_headers={},
        llm_provider_headers={},
        role_models={},
        model_route_rules={},
        model_route_fallback={},
    )


def _serialize_agent_event(ev: AgentEvent) -> list[dict[str, Any]]:
    if isinstance(ev, AgentStartEvent):
        return [{"type": "agent_start", "session_id": ev.session_id}]
    if isinstance(ev, TurnStartEvent):
        return [{"type": "turn_start", "turn_index": ev.turn_index}]
    if isinstance(ev, MessageUpdateEvent):
        se = ev.stream_event
        if isinstance(se, TextDelta) and se.delta:
            return [{"type": "text_delta", "delta": se.delta}]
        if isinstance(se, ThinkingDelta) and se.delta:
            return [{"type": "thinking_delta", "delta": se.delta}]
        return []
    if isinstance(ev, MessageEndEvent):
        return [
            {
                "type": "message_end",
                "text": ev.message.text_content(),
                "stop_reason": ev.stop_reason,
                "usage": {
                    "input_tokens": ev.usage.input_tokens,
                    "output_tokens": ev.usage.output_tokens,
                },
            }
        ]
    if isinstance(ev, ToolExecutionStartEvent):
        return [
            {
                "type": "tool_start",
                "id": ev.tool_call.id,
                "name": ev.tool_call.name,
                "arguments": dict(ev.tool_call.arguments),
            }
        ]
    if isinstance(ev, ToolExecutionUpdateEvent):
        return [
            {
                "type": "tool_update",
                "id": ev.tool_call_id,
                "name": ev.tool_name,
                "partial_output": ev.partial_output,
                "stream": ev.stream,
            }
        ]
    if isinstance(ev, ToolExecutionEndEvent):
        return [
            {
                "type": "tool_end",
                "id": ev.tool_call.id,
                "name": ev.tool_call.name,
                "is_error": bool(ev.result.is_error),
                "content": ev.result.content,
                "duration_s": round(float(ev.duration_s), 4),
            }
        ]
    if isinstance(ev, TurnEndEvent):
        return [
            {
                "type": "turn_end",
                "turn_index": ev.turn_index,
                "usage": {
                    "input_tokens": ev.usage.input_tokens,
                    "output_tokens": ev.usage.output_tokens,
                },
            }
        ]
    if isinstance(ev, ErrorEvent):
        return [{"type": "error", "error": ev.error}]
    if isinstance(ev, AgentEndEvent):
        return [
            {
                "type": "done",
                "aborted": bool(ev.aborted),
                "usage": {
                    "input_tokens": ev.total_usage.input_tokens,
                    "output_tokens": ev.total_usage.output_tokens,
                },
            }
        ]
    return []


class CodeHiveSDK:
    """嵌入式 CodeHive Python SDK。"""

    def __init__(
        self,
        config: SDKConfig | None = None,
        *,
        model_provider: ModelProvider | None = None,
        registry: ToolRegistry | None = None,
        extra_extensions: Sequence[Extension] = (),
    ) -> None:
        self.config = config or SDKConfig()
        self.workspace_root = Path(self.config.workspace_path).expanduser().resolve()
        self.provider: ModelProvider = (
            model_provider
            if model_provider is not None
            else HttpModelProvider(config=_build_ai_config(self.config))
        )
        self.registry: ToolRegistry = (
            registry if registry is not None else register_core_tools(ToolRegistry())
        )
        builtin_exts: list[Extension] = []
        if self.config.enable_extensions:
            for ext in create_default_extensions():
                if not self.config.enable_codemode and getattr(ext, "name", "") == "codemode":
                    continue
                builtin_exts.append(ext)
        elif self.config.enable_codemode:
            from app.agent.extensions.builtin.codemode_ext import CodemodeExtension

            builtin_exts.append(CodemodeExtension())

        all_exts = [*builtin_exts, *list(extra_extensions)]
        self.session = SessionTree(session_id=f"sdk_{uuid.uuid4().hex[:10]}")
        self.runtime = AgentRuntime(
            workspace_root=self.workspace_root,
            provider=self.provider,
            session_tree=self.session,
            registry=self.registry,
            extensions=all_exts,
            system_prompt=self.config.system_prompt,
            conversation_id=self.session.session_id,
            workspace_id="sdk",
            ui_bridge=UIBridge(),
            max_rounds=max(1, int(self.config.max_turns)),
        )
        self._initialized = False
        self._dynamic_records: list[Any] = []

    async def initialize(self) -> dict[str, Any]:
        """初始化运行时（含按配置加载用户及受信任项目动态扩展）。"""
        if not self._initialized and self.config.enable_extensions:
            from app.agent.extensions.loader import mount_dynamic_extensions

            self._dynamic_records = mount_dynamic_extensions(
                self.runtime.extensions,
                self.workspace_root,
                user_dir=self.config.user_extensions_dir,
            )
        self._initialized = True
        return {
            "workspace": str(self.workspace_root),
            "tools_count": len(self.registry.all_definitions()),
            "extensions_loaded": list(self.runtime.extensions.loaded_names),
        }

    def list_tools(self) -> list[dict[str, Any]]:
        """列出当前已注册工具摘要。"""
        return [
            {
                "name": t.name,
                "label": t.label,
                "description": t.description,
                "read_only": bool(t.read_only),
                "deferred": bool(getattr(t, "deferred", False)),
            }
            for t in self.registry.all_definitions()
        ]

    async def reload_extensions(self) -> dict[str, Any]:
        """卸载并热重载动态扩展，返回最新加载状态。"""
        self._dynamic_records = self.runtime.extensions.reload_dynamic(
            self.workspace_root,
            user_dir=self.config.user_extensions_dir,
        )
        return {
            "extensions_loaded": list(self.runtime.extensions.loaded_names),
            "dynamic_count": len(self._dynamic_records),
            "tools_count": len(self.registry.all_definitions()),
        }

    def reset_session(self) -> None:
        """清空会话消息树，开启全新上下文。"""
        self.session = SessionTree(session_id=f"sdk_{uuid.uuid4().hex[:10]}")
        self.runtime.session = self.session
        self.runtime.conversation_id = self.session.session_id

    def abort(self) -> None:
        """中止当前运行中的生成与工具循环。"""
        self.runtime.abort()

    async def stream_prompt(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """异步流式执行单次提示并实时产出事件字典。"""
        if not self._initialized:
            await self.initialize()

        prev_sys = self.runtime.system_prompt
        if system_prompt is not None:
            self.runtime.system_prompt = system_prompt

        custom_queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

        def _emit_custom(event_name: str, payload: dict[str, Any]) -> None:
            custom_queue.put_nowait({"type": str(event_name), "payload": dict(payload or {})})

        try:
            async for ev in self.runtime.prompt(
                prompt,
                approval_mode=self.config.approval_mode,
                emit_event=_emit_custom,
            ):
                while not custom_queue.empty():
                    yield custom_queue.get_nowait()
                for serialized in _serialize_agent_event(ev):
                    yield serialized
            while not custom_queue.empty():
                yield custom_queue.get_nowait()
        finally:
            self.runtime.system_prompt = prev_sys

    async def run_prompt(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
    ) -> SDKRunResult:
        """执行完整提示并返回最终聚合结构 ``SDKRunResult``。"""
        text_chunks: list[str] = []
        reasoning_chunks: list[str] = []
        final_message_text = ""
        tool_calls: list[dict[str, Any]] = []
        usage: dict[str, int] = {"input_tokens": 0, "output_tokens": 0}
        errors: list[str] = []
        aborted = False
        events: list[dict[str, Any]] = []

        async for ev in self.stream_prompt(prompt, system_prompt=system_prompt):
            events.append(ev)
            etype = ev.get("type")
            if etype == "text_delta":
                text_chunks.append(str(ev.get("delta") or ""))
            elif etype == "thinking_delta":
                reasoning_chunks.append(str(ev.get("delta") or ""))
            elif etype == "tool_end":
                tool_calls.append(
                    {
                        "id": ev.get("id"),
                        "name": ev.get("name"),
                        "is_error": ev.get("is_error"),
                        "content": ev.get("content"),
                    }
                )
            elif etype == "message_end":
                if ev.get("text"):
                    final_message_text = str(ev["text"])
            elif etype == "error":
                errors.append(str(ev.get("error") or "unknown error"))
            elif etype == "done":
                aborted = bool(ev.get("aborted"))
                if isinstance(ev.get("usage"), dict):
                    usage = {
                        "input_tokens": int(ev["usage"].get("input_tokens") or 0),
                        "output_tokens": int(ev["usage"].get("output_tokens") or 0),
                    }

        final_text = final_message_text or "".join(text_chunks)
        return SDKRunResult(
            ok=not errors and not aborted,
            text=final_text,
            reasoning="".join(reasoning_chunks),
            tool_calls=tool_calls,
            usage=usage,
            error="; ".join(errors),
            aborted=aborted,
            events=events,
        )


def serialize_ndjson_event(event: dict[str, Any]) -> str:
    """将单条事件字典编码为单行 JSON 字符串。"""
    return json.dumps(event, ensure_ascii=False)
