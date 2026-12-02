"""统一前端交互桥接（UIBridge）。

将审批确认、问题询问（ask_user）、选项确认等需要人类决策的挂起交互统一收口到单一抽象，
并在发生请求时通知流订阅者渲染前端交互卡片，等待 HTTP 决策回传后唤醒。
"""

from __future__ import annotations

import asyncio
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal

InteractionKind = Literal["approval", "question", "confirm"]


@dataclass(slots=True)
class PendingRequest:
    """单个等待人工决策的挂起交互记录。"""

    id: str
    kind: InteractionKind
    payload: dict[str, Any]
    conversation_id: str = ""
    workspace_id: str = ""
    created_at: float = field(default_factory=time.time)
    event: asyncio.Event = field(default_factory=asyncio.Event, repr=False)
    decision: dict[str, Any] | None = None


class UIBridge:
    """进程内统一交互协调器（支持按会话查询挂起卡片与决策唤醒）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._pending: dict[str, PendingRequest] = {}
        self._emit_hook: Callable[[PendingRequest], Awaitable[None]] | None = None
        self._emitters: dict[str, Callable[[PendingRequest], Awaitable[None]]] = {}

    def set_emitter(
        self, emitter: Callable[[PendingRequest], Awaitable[None]] | None
    ) -> None:
        self._emit_hook = emitter

    def register_emitter(
        self,
        conversation_id: str,
        emitter: Callable[[PendingRequest], Awaitable[None]],
    ) -> None:
        cid = str(conversation_id or "").strip()
        if not cid:
            self._emit_hook = emitter
            return
        with self._lock:
            self._emitters[cid] = emitter

    def unregister_emitter(
        self,
        conversation_id: str,
        emitter: Callable[[PendingRequest], Awaitable[None]] | None = None,
    ) -> None:
        cid = str(conversation_id or "").strip()
        if not cid:
            if emitter is None or self._emit_hook is emitter:
                self._emit_hook = None
            return
        with self._lock:
            current = self._emitters.get(cid)
            if emitter is None or current is emitter:
                self._emitters.pop(cid, None)

    def create(
        self,
        kind: InteractionKind,
        payload: dict[str, Any],
        *,
        conversation_id: str = "",
        workspace_id: str = "",
        request_id: str | None = None,
    ) -> PendingRequest:
        req = PendingRequest(
            id=request_id or f"req-{uuid.uuid4().hex[:12]}",
            kind=kind,
            payload=dict(payload),
            conversation_id=str(conversation_id or ""),
            workspace_id=str(workspace_id or ""),
        )
        with self._lock:
            self._pending[req.id] = req
        return req

    async def request(
        self,
        kind: InteractionKind,
        payload: dict[str, Any],
        *,
        conversation_id: str = "",
        workspace_id: str = "",
        timeout_s: float = 300.0,
        emitter: Callable[[PendingRequest], Awaitable[None]] | None = None,
    ) -> dict[str, Any] | None:
        """创建交互请求、通知前端并挂起等待，超时或取消时安全清理并返回 ``None``。"""
        req = self.create(
            kind,
            payload,
            conversation_id=conversation_id,
            workspace_id=workspace_id,
        )
        with self._lock:
            active_emitter = emitter or (
                self._emitters.get(req.conversation_id) if req.conversation_id else None
            ) or self._emit_hook
        if active_emitter is not None:
            await active_emitter(req)
        try:
            await asyncio.wait_for(req.event.wait(), timeout=max(0.1, timeout_s))
            return req.decision
        except TimeoutError:
            return None
        finally:
            with self._lock:
                self._pending.pop(req.id, None)

    async def wait(
        self,
        req: PendingRequest,
        *,
        timeout: float = 300.0,
    ) -> dict[str, Any] | None:
        """等待一个已创建的 ``PendingRequest`` 被决策唤醒，超时后清理并返回 ``None``。"""
        try:
            await asyncio.wait_for(req.event.wait(), timeout=max(0.01, float(timeout)))
            return req.decision
        except TimeoutError:
            return None
        finally:
            with self._lock:
                self._pending.pop(req.id, None)

    async def confirm(
        self,
        title: str,
        message: str,
        *,
        payload: dict[str, Any] | None = None,
        conversation_id: str = "",
        workspace_id: str = "",
        timeout_s: float = 300.0,
    ) -> dict[str, Any] | None:
        """发起布尔确认卡片并等待人工回应。"""
        merged = {"title": title, "message": message, **(payload or {})}
        return await self.request(
            "approval",
            merged,
            conversation_id=conversation_id,
            workspace_id=workspace_id,
            timeout_s=timeout_s,
        )

    def resolve(
        self,
        request_id: str,
        *,
        approved: bool | None = None,
        answer: str | None = None,
        scope: str | None = None,
        workspace_id: str | None = None,
    ) -> bool:
        with self._lock:
            req = self._pending.get(request_id)
            if req is None:
                return False
            if (
                workspace_id
                and req.workspace_id
                and str(req.workspace_id) != str(workspace_id)
            ):
                return False
            decision: dict[str, Any] = {
                "approved": approved,
                "answer": answer,
            }
            if scope is not None:
                decision["scope"] = scope
            req.decision = decision
            req.event.set()
            return True

    def cancel_conversation(self, conversation_id: str) -> int:
        """会话中断时唤醒并取消所有挂起交互，防止协程永久阻塞。"""
        cid = str(conversation_id or "")
        count = 0
        with self._lock:
            targets = [r for r in self._pending.values() if r.conversation_id == cid]
            for req in targets:
                req.decision = {"approved": False, "answer": "", "cancelled": True}
                req.event.set()
                self._pending.pop(req.id, None)
                count += 1
        return count

    def list_pending(self, conversation_id: str = "") -> list[dict[str, Any]]:
        cid = str(conversation_id or "")
        with self._lock:
            items = [
                r
                for r in self._pending.values()
                if not cid or r.conversation_id == cid
            ]
        return [
            {
                "id": item.id,
                "kind": item.kind,
                "payload": dict(item.payload),
                "conversation_id": item.conversation_id,
                "workspace_id": item.workspace_id,
                "created_at": item.created_at,
            }
            for item in items
        ]

    def clear(self) -> None:
        with self._lock:
            for req in self._pending.values():
                req.event.set()
            self._pending.clear()
            self._emitters.clear()
            self._emit_hook = None


_DEFAULT_BRIDGE = UIBridge()


def get_ui_bridge() -> UIBridge:
    return _DEFAULT_BRIDGE
