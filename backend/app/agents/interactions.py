"""流式会话中的人工交互：工具审批与向用户提问。

HTTP 流不能反向推消息，所以这里用一个进程内注册表：生成器创建 pending、
通过 SSE 把 id 发给前端；前端 `POST /chat/interactions/{id}` 回传决定，
生成器 await 到结果后继续。客户端断开时 wait 被取消，注册表自动清理。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.core.db import SessionLocal
from app.harness.approval_store import ApprovalStore
from app.harness.contracts import (
    Actor,
    ApprovalDecision,
    ApprovalOutcome,
    ApprovalRequest,
    ApprovalStatus,
)

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 300.0
_REQUEST_ARG_PREVIEW_LIMIT = 300
_REQUEST_DESC_LIMIT = 500


@dataclass(slots=True)
class PendingInteraction:
    """进程内挂起等待用户决策的审批或提问交互项。"""

    id: str
    kind: str  # approval | question
    payload: dict[str, Any]
    future: asyncio.Future
    conversation_id: str = ""
    workspace_id: str = ""
    created_at: float = 0.0


_PENDING: dict[str, PendingInteraction] = {}


def create(
    kind: str,
    payload: dict[str, Any],
    *,
    conversation_id: str = "",
    workspace_id: str = "",
    interaction_id: str | None = None,
) -> PendingInteraction:
    """创建并登记一条挂起交互；支持绑定会话与显式指定 `interaction_id`。"""
    resolved_id = (interaction_id or "").strip() or uuid.uuid4().hex
    future = asyncio.get_running_loop().create_future()
    item = PendingInteraction(
        id=resolved_id,
        kind=kind,
        payload=payload,
        future=future,
        conversation_id=conversation_id,
        workspace_id=workspace_id,
        created_at=time.time(),
    )
    _PENDING[resolved_id] = item
    return item


async def wait(
    item: PendingInteraction, timeout: float = DEFAULT_TIMEOUT
) -> dict[str, Any] | None:
    """异步等待交互完成或超时，结束时必定从进程内挂起表清理。"""
    try:
        return await asyncio.wait_for(item.future, timeout=timeout)
    except asyncio.TimeoutError:
        return None
    finally:
        _PENDING.pop(item.id, None)


def resolve(
    interaction_id: str,
    approved: bool | None = None,
    answer: str | None = None,
    *,
    scope: str | None = None,
) -> bool:
    """回填交互结果并唤醒等待方；`scope` 非 None 时透传授权作用域。"""
    item = _PENDING.get(interaction_id)
    if item is None or item.future.done():
        return False
    result: dict[str, Any] = {"approved": approved, "answer": answer}
    if scope is not None:
        result["scope"] = scope
    item.future.set_result(result)
    return True


def list_pending(conversation_id: str) -> list[dict[str, Any]]:
    """返回指定会话尚未完成的挂起交互摘要列表（按创建时间升序），供断线刷新恢复。"""
    if not conversation_id:
        return []
    pending_items = [
        item
        for item in _PENDING.values()
        if item.conversation_id == conversation_id and not item.future.done()
    ]
    pending_items.sort(key=lambda entry: entry.created_at)
    return [
        {
            "id": item.id,
            "kind": item.kind,
            "payload": dict(item.payload),
            "created_at": item.created_at,
        }
        for item in pending_items
    ]


def _build_request_description(
    *,
    tool_name: str,
    workspace_id: str,
    arguments: str,
    risk_level: str,
) -> str:
    """构造有界审批描述 JSON（只含上下文摘要，避免把完整源码/补丁写入审批行）。"""
    preview = (arguments or "").strip()
    if len(preview) > _REQUEST_ARG_PREVIEW_LIMIT:
        preview = f"{preview[:_REQUEST_ARG_PREVIEW_LIMIT]}..."
    summary = {
        "tool": tool_name,
        "workspace_id": workspace_id,
        "risk_level": risk_level,
        "arguments": preview,
    }
    return json.dumps(summary, ensure_ascii=False)[:_REQUEST_DESC_LIMIT]


async def _rollback_quietly(session: Any, request_id: str) -> None:
    """提交失败后尽力回滚，防止会话遗留脏事务状态。"""
    try:
        await session.rollback()
    except Exception:
        logger.debug(
            "failed to rollback approval persistence session: request_id=%s",
            request_id,
            exc_info=True,
        )


async def persist_approval_request_safely(
    request_id: str,
    *,
    conversation_id: str,
    workspace_id: str,
    tool_name: str,
    arguments: str,
    risk_level: str = "standard",
) -> bool:
    """安全双写挂起审批请求到 `approval_requests`（SAVEPOINT + 失败静默降级）。"""
    clean_request_id = (request_id or "").strip()
    if not clean_request_id:
        return False

    stream_id = (
        (conversation_id or "").strip()
        or (workspace_id or "").strip()
        or "chat-session"
    )
    clean_risk = (risk_level or "standard").strip() or "standard"
    policy_id = f"chat-approval-{clean_risk}"
    description = _build_request_description(
        tool_name=tool_name,
        workspace_id=workspace_id,
        arguments=arguments,
        risk_level=clean_risk,
    )

    try:
        request = ApprovalRequest(
            request_id=clean_request_id,
            stream_id=stream_id,
            kind="tool",
            status=ApprovalStatus.PENDING,
            asked_seq=1,
            policy_id=policy_id,
            description=description,
        )
        async with SessionLocal() as session:
            try:
                # 使用 SAVEPOINT 隔离写入异常，避免污染潜在外层事务状态。
                async with session.begin_nested():
                    store = ApprovalStore(session)
                    await store.ask(request, stream_id=stream_id, asked_seq=1)
                await session.commit()
            except Exception:
                await _rollback_quietly(session, clean_request_id)
                raise
        return True
    except Exception:
        logger.warning(
            "persist_approval_request_safely failed: request_id=%s",
            clean_request_id,
            exc_info=True,
        )
        return False


async def persist_approval_decision_safely(
    request_id: str,
    *,
    approved: bool,
    reason: str = "",
    scope: str = "once",
) -> bool:
    """安全双写审批决定到 `approval_requests`（SAVEPOINT + 失败静默降级）。"""
    clean_request_id = (request_id or "").strip()
    if not clean_request_id:
        return False

    clean_reason = (reason or "").strip()
    effective_scope = (scope or "once").strip() or "once"
    formatted_reason = (
        f"[scope={effective_scope}] {clean_reason}"
        if clean_reason
        else f"scope={effective_scope}"
    )
    outcome = ApprovalOutcome.ALLOWED_ONCE if approved else ApprovalOutcome.REJECTED

    try:
        decision = ApprovalDecision(
            request_id=clean_request_id,
            outcome=outcome,
            decided_seq=2,
            actor=Actor.HUMAN,
            reason=formatted_reason,
            decided_at=datetime.now(UTC),
        )
        async with SessionLocal() as session:
            try:
                async with session.begin_nested():
                    store = ApprovalStore(session)
                    await store.decide(clean_request_id, decision, decided_seq=2)
                await session.commit()
            except Exception:
                await _rollback_quietly(session, clean_request_id)
                raise
        return True
    except (KeyError, ValueError):
        # 例如 ask 阶段因无库未落表或该请求已被其它并发请求决定：静默降级。
        logger.debug(
            "persist_approval_decision_safely skipped: request_id=%s",
            clean_request_id,
            exc_info=True,
        )
        return False
    except Exception:
        logger.warning(
            "persist_approval_decision_safely failed: request_id=%s",
            clean_request_id,
            exc_info=True,
        )
        return False
