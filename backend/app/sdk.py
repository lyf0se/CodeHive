"""CodeHive 嵌入式 Python SDK（#23）。

提供不依赖 FastAPI Web 服务与 PostgreSQL 数据库的轻量无头代理入口：
- ``CodeHiveSDK.run_prompt()``：执行完整多轮工具循环并返回聚合结果；
- ``CodeHiveSDK.stream_prompt()``：异步产出可 JSON 序列化的生命周期事件字典；
- ``CodeHiveSDK.list_tools()`` / ``reload_extensions()`` / ``abort()`` / ``reset_session()`` / ``aclose()``。

安全边界：
1. ``workspace_root`` 校验存在性、目录类型、非文件系统根目录及 ``workspace_roots`` 白名单；
2. 未显式传参时默认继承 ``current_ai_config()``，切供应商时回填官方预设并严格校验证书与 ``http(s)://`` URL；
3. ``GuardExtension`` / ``PlanTodoExtension`` / ``LoopGuardExtension`` 作为安全内核不可被 ``--no-extensions`` 卸载；
4. 无头无 UI 桥接场景下交互请求快速失败（``approved=False``），严禁静默阻塞 300s；
5. 会话重置与退出时清理读盘记录、会话审批与记忆召回缓存，并关闭 LSP 与共享 HTTP 客户端。
"""

from __future__ import annotations

import asyncio
import json
import os
import uuid
from collections.abc import AsyncIterator, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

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
from app.agent.extensions.builtin.approval import get_session_approvals
from app.agent.extensions.builtin.guard_ext import GuardExtension, clear_read_records
from app.agent.extensions.builtin.loop_guard_ext import LoopGuardExtension
from app.agent.extensions.builtin.memory_ext import clear_path_recall_cache
from app.agent.extensions.builtin.plan_todo_ext import PlanTodoExtension
from app.agent.extensions.ui_bridge import InteractionKind, PendingRequest, UIBridge
from app.agent.session.tree import SessionTree
from app.agent.tools.base import ToolRegistry
from app.agent.tools.core_tools import register_core_tools
from app.agent.tools.lsp_client import get_lsp_manager
from app.ai.catalog import get_llm_provider
from app.ai.http import close_http_client
from app.ai.protocols import normalize_protocol
from app.ai.runtime import AIConfig
from app.ai.stream import HttpModelProvider, ModelProvider
from app.ai.types import TextDelta, ThinkingDelta
from app.core.config import resolve_config_value, settings
from app.core.security import redact_secrets, validate_workspace_path

_VALID_APPROVAL_MODES = frozenset({"ask", "auto", "full"})


@dataclass(slots=True)
class SDKConfig:
    """无头 SDK 运行配置（未显式传入的字段以 ``None`` 继承项目 ``.env``/运行时配置）。"""

    workspace_path: str | Path = "."
    provider: str | None = None
    protocol: str | None = None
    model: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    thinking_level: str | None = None
    approval_mode: str = "auto"
    max_turns: int = 16
    enable_extensions: bool = True
    enable_codemode: bool = False
    allow_system_prompt_override: bool = False
    system_prompt: str = ""
    user_extensions_dir: Path | None = None

    def __post_init__(self) -> None:
        if self.approval_mode not in _VALID_APPROVAL_MODES:
            raise ValueError(
                f"非法的 approval_mode：{self.approval_mode!r}（仅支持 ask / auto / full）"
            )
        if int(self.max_turns) < 1:
            raise ValueError(f"max_turns 必须 >= 1，当前为 {self.max_turns!r}")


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


class _HeadlessUIBridge(UIBridge):
    """无头运行时交互桥接：无订阅回调时快速拒绝，有交互通道时正常挂起等待。"""

    async def request(
        self,
        kind: InteractionKind,
        payload: dict[str, Any],
        *,
        conversation_id: str = "",
        workspace_id: str = "",
        timeout_s: float = 300.0,
        emitter: Any | None = None,
    ) -> dict[str, Any] | None:
        cid = str(conversation_id or "").strip()
        with self._lock:
            has_emitter = bool(
                emitter is not None
                or (cid and cid in self._emitters)
                or self._emit_hook is not None
            )
        if not has_emitter:
            # 无交互前端/RPC 客户端挂接时立刻快速失败，且标记 cancelled=True 让 ask_user 同步失败。
            return {
                "cancelled": True,
                "approved": False,
                "answer": None,
                "reason": "headless_no_ui",
            }
        return await super().request(
            kind,
            payload,
            conversation_id=conversation_id,
            workspace_id=workspace_id,
            timeout_s=timeout_s,
            emitter=emitter,
        )


def _validate_sdk_workspace(path: str | Path) -> Path:
    raw = Path(path).expanduser()
    if not raw.exists() or not raw.is_dir():
        raise ValueError(f"工作区目录不存在或不是有效目录：{path}")
    resolved = raw.resolve()
    if resolved == resolved.parent:
        raise ValueError(f"禁止将文件系统根目录用作工作区：{resolved}")

    raw_roots = str(getattr(settings, "workspace_roots", "") or "").strip()
    if raw_roots:
        allowed_roots = [Path(r.strip()).expanduser() for r in raw_roots.split(";") if r.strip()]
        if allowed_roots:
            validate_workspace_path(resolved, allowed_roots)
    return resolved


def _resolve_field(value: str | None, *, field: str) -> str:
    text = str(value or "").strip()
    if not text:
        return ""
    return resolve_config_value(text, field=field).value.strip()


def _origin_tuple(url: str) -> tuple[str, str, int] | None:
    """提取 http(s) URL 的规范化同源三元组 (scheme, hostname, port)。"""
    text = str(url or "").strip()
    if not text:
        return None
    parts = urlsplit(text)
    scheme = (parts.scheme or "").strip().lower()
    host = (parts.hostname or "").strip().lower().rstrip(".")
    if scheme not in {"http", "https"} or not host:
        return None
    try:
        port = parts.port
    except ValueError:
        return None
    if port is None:
        port = 443 if scheme == "https" else 80
    return (scheme, host, port)


def _is_official_preset_host(base_url: str, preset_base_url: str) -> bool:
    """仅当目标为 HTTPS 且 hostname 与官方预设严格一致时返回 True；空 URL 一律返回 False。"""
    if not base_url.strip() or not preset_base_url.strip():
        return False
    parts = urlsplit(base_url.strip())
    official_parts = urlsplit(preset_base_url.strip())
    if parts.scheme.lower() != "https":
        return False
    host = (parts.hostname or "").strip().lower().rstrip(".")
    official = (official_parts.hostname or "").strip().lower().rstrip(".")
    return bool(host and official and host == official)


def _build_ai_config(cfg: SDKConfig) -> AIConfig:
    from app.ai.runtime import current as current_ai_config

    base_cfg = current_ai_config()
    eff_provider = (
        str(cfg.provider).strip()
        if cfg.provider is not None and str(cfg.provider).strip()
        else base_cfg.llm_provider
    )
    switched = bool(
        cfg.provider is not None
        and str(cfg.provider).strip()
        and str(cfg.provider).strip() != base_cfg.llm_provider
    )
    preset = get_llm_provider(eff_provider)

    if cfg.protocol is not None and str(cfg.protocol).strip():
        eff_protocol = normalize_protocol(cfg.protocol)
    elif switched and preset is not None and preset.protocol:
        eff_protocol = normalize_protocol(preset.protocol)
    else:
        eff_protocol = base_cfg.llm_protocol

    if cfg.model is not None and str(cfg.model).strip():
        eff_model = str(cfg.model).strip()
    elif switched and preset is not None and preset.default_model:
        eff_model = preset.default_model
    else:
        eff_model = base_cfg.llm_model

    if cfg.base_url is not None:
        eff_base_url = _resolve_field(cfg.base_url, field="base_url")
    elif switched and preset is not None and preset.base_url:
        eff_base_url = _resolve_field(preset.base_url, field="base_url")
    else:
        eff_base_url = _resolve_field(base_cfg.llm_base_url, field="base_url")

    if not eff_base_url and preset is not None and preset.base_url:
        eff_base_url = _resolve_field(preset.base_url, field="base_url")
    if not eff_base_url:
        raise ValueError(f"未配置有效的上游 base_url（provider={eff_provider!r}）")

    parts = urlsplit(eff_base_url)
    if parts.scheme.lower() not in {"http", "https"} or not parts.netloc:
        raise ValueError(f"非法的上游 base_url：{eff_base_url!r}（仅支持 http:// 或 https://）")

    eff_origin = _origin_tuple(eff_base_url)
    base_origin = _origin_tuple(_resolve_field(base_cfg.llm_base_url, field="base_url"))
    preset_origin = (
        _origin_tuple(preset.base_url) if preset is not None and preset.base_url else None
    )
    same_as_base = eff_origin is not None and base_origin is not None and eff_origin == base_origin
    same_as_official_preset = bool(
        preset is not None
        and _is_official_preset_host(eff_base_url, preset.base_url)
        and eff_origin is not None
        and preset_origin is not None
        and eff_origin == preset_origin
    )
    base_url_overridden = cfg.base_url is not None and bool(str(cfg.base_url).strip())
    # 覆写 base_url 至非同源主机（scheme/hostname/port 与原配置不同且非官方 HTTPS 预设）时禁止继承旧凭据
    cross_origin_override = base_url_overridden and not same_as_base and not same_as_official_preset

    if cfg.api_key is not None:
        eff_api_key = _resolve_field(cfg.api_key, field="api_key")
    else:
        eff_api_key = (
            ""
            if (switched or cross_origin_override)
            else _resolve_field(base_cfg.llm_api_key, field="api_key")
        )
        if (
            not eff_api_key
            and preset is not None
            and preset.env_keys
            and _is_official_preset_host(eff_base_url, preset.base_url)
        ):
            for env_name in preset.env_keys:
                candidate = str(os.environ.get(env_name) or "").strip()
                if candidate:
                    eff_api_key = candidate
                    break

    if eff_api_key:
        eff_auth_type = "api_key"
    elif preset is not None and not preset.requires_key:
        eff_auth_type = "none"
    elif not switched and not cross_origin_override and base_cfg.llm_auth_type in {"none", "oauth"}:
        eff_auth_type = base_cfg.llm_auth_type
    else:
        eff_auth_type = "api_key"

    eff_thinking = (
        str(cfg.thinking_level).strip()
        if cfg.thinking_level is not None and str(cfg.thinking_level).strip()
        else base_cfg.llm_thinking_level
    )

    strip_inherited_creds = switched or (cfg.api_key is not None) or cross_origin_override

    return replace(
        base_cfg,
        llm_provider=eff_provider,
        llm_base_url=eff_base_url,
        llm_model=eff_model,
        llm_api_key=eff_api_key,
        llm_protocol=eff_protocol,
        llm_thinking_level=eff_thinking,
        llm_auth_type=eff_auth_type,
        llm_profile_id="" if strip_inherited_creds else base_cfg.llm_profile_id,
        llm_profiles=() if strip_inherited_creds else base_cfg.llm_profiles,
        llm_oauth_provider="" if strip_inherited_creds else base_cfg.llm_oauth_provider,
        llm_oauth_base_url="" if strip_inherited_creds else base_cfg.llm_oauth_base_url,
        llm_oauth_token="" if strip_inherited_creds else base_cfg.llm_oauth_token,
        llm_oauth_expires_at=None if strip_inherited_creds else base_cfg.llm_oauth_expires_at,
        llm_oauth_refresher=None if strip_inherited_creds else base_cfg.llm_oauth_refresher,
        persisted_oauth=None if strip_inherited_creds else base_cfg.persisted_oauth,
    )


def _usage_dict(usage: Any) -> dict[str, int]:
    return {
        "input_tokens": int(getattr(usage, "input_tokens", 0) or 0),
        "output_tokens": int(getattr(usage, "output_tokens", 0) or 0),
        "cache_read_tokens": int(getattr(usage, "cache_read_tokens", 0) or 0),
        "cache_write_tokens": int(getattr(usage, "cache_write_tokens", 0) or 0),
    }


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
                "usage": _usage_dict(ev.usage),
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
                "partial_output": redact_secrets(str(ev.partial_output)),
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
                "content": redact_secrets(str(ev.result.content)),
                "duration_s": round(float(ev.duration_s), 4),
            }
        ]
    if isinstance(ev, TurnEndEvent):
        return [
            {
                "type": "turn_end",
                "turn_index": ev.turn_index,
                "usage": _usage_dict(ev.usage),
            }
        ]
    if isinstance(ev, ErrorEvent):
        return [{"type": "error", "error": redact_secrets(str(ev.error))}]
    if isinstance(ev, AgentEndEvent):
        return [
            {
                "type": "done",
                "aborted": bool(ev.aborted),
                "usage": _usage_dict(ev.total_usage),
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
        ui_bridge: UIBridge | None = None,
    ) -> None:
        self.config = config or SDKConfig()
        self.workspace_root = _validate_sdk_workspace(self.config.workspace_path)
        self.provider: ModelProvider = (
            model_provider
            if model_provider is not None
            else HttpModelProvider(config=_build_ai_config(self.config))
        )
        self.registry: ToolRegistry = (
            registry if registry is not None else register_core_tools(ToolRegistry())
        )
        builtin_exts: list[Extension] = []
        allow_codemode = bool(
            self.config.enable_codemode and getattr(settings, "codemode_enabled", False)
        )
        if self.config.enable_extensions:
            for ext in create_default_extensions():
                if not allow_codemode and getattr(ext, "name", "") == "codemode":
                    continue
                builtin_exts.append(ext)
        else:
            # 即使传入 --no-extensions，Plan 只读门禁、Guard 读前锁/审批与 LoopGuard 熔断仍为必选安全内核。
            builtin_exts.extend([PlanTodoExtension(), GuardExtension(), LoopGuardExtension()])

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
            ui_bridge=ui_bridge or _HeadlessUIBridge(),
            max_rounds=max(1, int(self.config.max_turns)),
        )
        self._initialized = False
        self._dynamic_records: list[Any] = []
        # 拆分初始化/扩展重载锁与提示运行锁，防止主循环运行期间初始化或重载阻塞死锁
        self._init_lock = asyncio.Lock()
        self._run_lock = asyncio.Lock()

    async def initialize(self) -> dict[str, Any]:
        """初始化运行时（含按配置加载用户及受信任项目动态扩展）。"""
        async with self._init_lock:
            if not self._initialized and self.config.enable_extensions:
                from app.agent.extensions.loader import mount_dynamic_extensions

                self._dynamic_records = await asyncio.to_thread(
                    mount_dynamic_extensions,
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
        """卸载并热重载动态扩展，返回最新加载状态（禁用扩展时拒绝）。"""
        if not self.config.enable_extensions:
            raise PermissionError("当前会话已禁用扩展（enable_extensions=False），禁止重载动态扩展")
        async with self._init_lock:
            self._dynamic_records = await asyncio.to_thread(
                self.runtime.extensions.reload_dynamic,
                self.workspace_root,
                user_dir=self.config.user_extensions_dir,
            )
            return {
                "extensions_loaded": list(self.runtime.extensions.loaded_names),
                "dynamic_count": len(self._dynamic_records),
                "tools_count": len(self.registry.all_definitions()),
            }

    def _clear_session_caches(self, session_id: str) -> None:
        clear_read_records(session_id)
        get_session_approvals().clear(session_id)
        clear_path_recall_cache(session_id)

    def _reset_session_state(self) -> None:
        old_id = self.session.session_id
        self._clear_session_caches(old_id)
        self.session = SessionTree(session_id=f"sdk_{uuid.uuid4().hex[:10]}")
        self.runtime.session = self.session
        self.runtime.conversation_id = self.session.session_id

    def reset_session(self) -> None:
        """中止活跃任务、清理全局会话状态并开启全新上下文。"""
        self.abort()
        self._reset_session_state()

    async def reset_session_async(self) -> None:
        """异步安全重置会话：先中止活跃任务，获取运行锁后再重设会话状态。"""
        self.abort()
        async with self._run_lock:
            self._reset_session_state()

    def abort(self) -> None:
        """中止当前运行中的生成与工具循环。"""
        self.runtime.abort()

    async def aclose(self) -> None:
        """释放无头运行时全部资源（中止流、清空会话缓存、关闭工作区 LSP 与 HTTP 客户端）。"""
        self.abort()
        self._clear_session_caches(self.session.session_id)
        try:
            await get_lsp_manager().shutdown_workspace(self.workspace_root)
        except Exception:
            pass
        try:
            await close_http_client()
        except Exception:
            pass

    async def stream_prompt(
        self,
        prompt: str,
        *,
        system_prompt: str | None = None,
    ) -> AsyncIterator[dict[str, Any]]:
        """异步流式执行单次提示并实时产出事件字典。"""
        if not self._initialized:
            await self.initialize()

        if system_prompt is not None and not self.config.allow_system_prompt_override:
            raise PermissionError("服务端配置禁止外部覆写 system_prompt")

        async with self._run_lock:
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
        usage: dict[str, int] = {
            "input_tokens": 0,
            "output_tokens": 0,
            "cache_read_tokens": 0,
            "cache_write_tokens": 0,
        }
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
                errors.append(redact_secrets(str(ev.get("error") or "unknown error")))
            elif etype == "done":
                aborted = bool(ev.get("aborted"))
                if isinstance(ev.get("usage"), dict):
                    usage = {
                        "input_tokens": int(ev["usage"].get("input_tokens") or 0),
                        "output_tokens": int(ev["usage"].get("output_tokens") or 0),
                        "cache_read_tokens": int(ev["usage"].get("cache_read_tokens") or 0),
                        "cache_write_tokens": int(ev["usage"].get("cache_write_tokens") or 0),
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
    return json.dumps(event, ensure_ascii=False, default=str)


__all__ = [
    "CodeHiveSDK",
    "PendingRequest",
    "SDKConfig",
    "SDKRunResult",
    "serialize_ndjson_event",
]
