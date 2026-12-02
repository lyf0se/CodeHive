"""后台会话运行守护管理器（SessionRunner）。

把代理运行生命周期与客户端 HTTP/SSE 连接解绑，支持：
1. 断线重连按单调递增 ``seq`` 增量续传；
2. 并发多客户端监听同一活跃生成流；
3. 向运行中的 ``AgentRuntime`` 发送 ``steer``（插话）、``follow_up``（排队）与 ``abort``（中断）。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from app.agent.agent import AgentRuntime
from app.core.errors import ConflictError

if TYPE_CHECKING:
    from app.services.chat.types import PreparedChat

from .chat_adapter import build_chat_runtime, stream_chat_events

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class SessionRun:
    conversation_id: str
    task: asyncio.Task[None]
    runtime: AgentRuntime | None = None
    events: list[tuple[int, str, dict[str, Any]]] = field(default_factory=list)
    subscribers: set[asyncio.Queue[tuple[int, str, dict[str, Any]] | None]] = field(
        default_factory=set
    )
    finished: bool = False
    error: str | None = None
    active_turn_start_seq: int = 0
    active_user_message_id: str = ""
    created_at: float = field(default_factory=time.monotonic)


_RUNS: dict[str, SessionRun] = {}
_PENDING_STARTS: set[str] = set()
_RUNS_LOCK = asyncio.Lock()


async def _run_worker(run: SessionRun, prepared: PreparedChat) -> None:
    seq = 0
    try:
        async for event, payload in stream_chat_events(prepared, runtime=run.runtime):
            seq += 1
            if event == "turn_start":
                run.active_turn_start_seq = seq
                user_msg_id = ""
                raw_ids = payload.get("user_message_ids")
                if isinstance(raw_ids, (list, tuple)):
                    for raw_id in reversed(raw_ids):
                        candidate = str(raw_id or "").strip()
                        if candidate:
                            user_msg_id = candidate
                            break
                if not user_msg_id:
                    user_msg_id = str(payload.get("user_message_id") or "").strip()
                if user_msg_id:
                    run.active_user_message_id = user_msg_id
            item = (seq, event, payload)
            run.events.append(item)
            for sub in list(run.subscribers):
                try:
                    sub.put_nowait(item)
                except Exception:
                    pass
    except asyncio.CancelledError:
        logger.info("SessionRun %s cancelled by abort", run.conversation_id)
        run.error = "cancelled"
    except Exception as exc:
        logger.error("SessionRun %s failed: %s", run.conversation_id, exc, exc_info=True)
        run.error = str(exc)
        seq += 1
        err_item = (seq, "error", {"message": str(exc)})
        run.events.append(err_item)
        for sub in list(run.subscribers):
            try:
                sub.put_nowait(err_item)
            except Exception:
                pass
    finally:
        run.finished = True
        for sub in list(run.subscribers):
            try:
                sub.put_nowait(None)
            except Exception:
                pass
        asyncio.create_task(_delayed_cleanup(run, 120.0))


async def _delayed_cleanup(run: SessionRun, delay_s: float) -> None:
    await asyncio.sleep(delay_s)
    async with _RUNS_LOCK:
        if _RUNS.get(run.conversation_id) is run and run.finished and not run.subscribers:
            _RUNS.pop(run.conversation_id, None)


@asynccontextmanager
async def reserve_conversation_run(conversation_id: str) -> AsyncIterator[None]:
    """按 conversation_id 原子占位：在写 DB 前阻止同一会话并发启动或与活跃流竞争。"""
    conv_id = str(conversation_id)
    async with _RUNS_LOCK:
        existing = _RUNS.get(conv_id)
        if (existing is not None and not existing.finished) or conv_id in _PENDING_STARTS:
            raise ConflictError(
                "stream_already_running",
                "当前会话正在生成回答，请使用追问或插话接口",
            )
        _PENDING_STARTS.add(conv_id)
    try:
        yield
    finally:
        async with _RUNS_LOCK:
            _PENDING_STARTS.discard(conv_id)


async def get_or_start_run(
    prepared: PreparedChat,
    *,
    runtime: AgentRuntime | None = None,
) -> SessionRun:
    """获取正在运行的 SessionRun，若无则绑定新 ``AgentRuntime`` 启动后台守护任务。"""
    conv_id = str(prepared.conversation_id)
    async with _RUNS_LOCK:
        existing = _RUNS.get(conv_id)
        if existing and not existing.finished:
            return existing

        active_runtime = runtime or build_chat_runtime(prepared)
        run = SessionRun(
            conversation_id=conv_id,
            task=None,  # type: ignore[arg-type]
            runtime=active_runtime,
            active_user_message_id=str(getattr(prepared, "user_message_id", "") or ""),
        )
        run.task = asyncio.create_task(_run_worker(run, prepared))
        _RUNS[conv_id] = run
        return run


async def subscribe_run(
    run: SessionRun,
    last_event_id: int | None = None,
) -> AsyncIterator[tuple[int, str, dict[str, Any]]]:
    """订阅后台运行事件流：先补发 ``seq > last_event_id`` 的历史帧，再实时广播。"""
    queue: asyncio.Queue[tuple[int, str, dict[str, Any]] | None] = asyncio.Queue()
    run.subscribers.add(queue)
    try:
        last_seen = last_event_id or 0
        pending_ids: set[str] | None = None
        try:
            from app.agent.extensions.ui_bridge import get_ui_bridge

            pending_ids = {
                str(p.get("id") or "")
                for p in get_ui_bridge().list_pending(run.conversation_id)
                if p.get("id")
            }
        except Exception:
            pending_ids = None

        for seq, event, payload in list(run.events):
            if seq > last_seen:
                if (
                    event in {"approval", "question"}
                    and pending_ids is not None
                    and str(payload.get("id") or "") not in pending_ids
                ):
                    last_seen = seq
                    continue
                yield seq, event, payload
                last_seen = seq
        if run.finished and queue.empty():
            return
        while True:
            item = await queue.get()
            if item is None:
                break
            seq, event, payload = item
            if seq > last_seen:
                yield seq, event, payload
                last_seen = seq
    finally:
        run.subscribers.discard(queue)


def get_run(conversation_id: str) -> SessionRun | None:
    return _RUNS.get(str(conversation_id))


def get_run_status(conversation_id: str) -> dict[str, Any]:
    run = get_run(conversation_id)
    if run is None:
        return {
            "running": False,
            "finished": False,
            "last_seq": 0,
            "active_turn_start_seq": 0,
            "active_user_message_id": "",
        }
    last_seq = run.events[-1][0] if run.events else 0
    return {
        "running": not run.finished,
        "finished": run.finished,
        "last_seq": last_seq,
        "active_turn_start_seq": run.active_turn_start_seq,
        "active_user_message_id": run.active_user_message_id,
    }


def has_active_run(conversation_id: str) -> bool:
    """判断指定会话当前是否存在尚未结束的活跃运行。"""
    run = get_run(conversation_id)
    return run is not None and not run.finished and run.runtime is not None


def steer_run(conversation_id: str, text: str, *, message_id: str = "") -> bool:
    """向正在运行的会话注入高优先级转向插话（steering）；无活跃运行返回 False。"""
    run = get_run(conversation_id)
    if run is None or run.finished or run.runtime is None:
        return False
    meta = {"message_id": message_id} if message_id else None
    run.runtime.steer(text, metadata=meta)
    return True


def follow_up_run(conversation_id: str, text: str, *, message_id: str = "") -> bool:
    """向正在运行的会话队尾追加后续指令（follow_up）；无活跃运行返回 False。"""
    run = get_run(conversation_id)
    if run is None or run.finished or run.runtime is None:
        return False
    meta = {"message_id": message_id} if message_id else None
    run.runtime.follow_up(text, metadata=meta)
    return True


async def abort_run(conversation_id: str) -> bool:
    async with _RUNS_LOCK:
        run = _RUNS.get(str(conversation_id))
        if run and not run.finished:
            if run.runtime is not None:
                run.runtime.abort()
            run.task.cancel()
            return True
        return False


def clear_runs() -> None:
    """清理内存态会话运行表（供测试隔离使用）。"""
    for run in list(_RUNS.values()):
        if run.task and not run.task.done():
            run.task.cancel()
    _RUNS.clear()
    _PENDING_STARTS.clear()
