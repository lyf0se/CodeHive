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
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from app.agent.agent import AgentRuntime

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
    created_at: float = field(default_factory=time.monotonic)


_RUNS: dict[str, SessionRun] = {}
_RUNS_LOCK = asyncio.Lock()


async def _run_worker(run: SessionRun, prepared: PreparedChat) -> None:
    seq = 0
    try:
        async for event, payload in stream_chat_events(prepared, runtime=run.runtime):
            seq += 1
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
        asyncio.create_task(_delayed_cleanup(run.conversation_id, 120.0))


async def _delayed_cleanup(conversation_id: str, delay_s: float) -> None:
    await asyncio.sleep(delay_s)
    async with _RUNS_LOCK:
        run = _RUNS.get(conversation_id)
        if run and run.finished and not run.subscribers:
            _RUNS.pop(conversation_id, None)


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
        for seq, event, payload in list(run.events):
            if seq > last_seen:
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
        return {"running": False, "finished": False, "last_seq": 0}
    last_seq = run.events[-1][0] if run.events else 0
    return {
        "running": not run.finished,
        "finished": run.finished,
        "last_seq": last_seq,
    }


def steer_run(conversation_id: str, text: str) -> bool:
    """向正在运行的会话注入高优先级转向插话（steering）；无活跃运行返回 False。"""
    run = get_run(conversation_id)
    if run is None or run.finished or run.runtime is None:
        return False
    run.runtime.steer(text)
    return True


def follow_up_run(conversation_id: str, text: str) -> bool:
    """向正在运行的会话队尾追加后续指令（follow_up）；无活跃运行返回 False。"""
    run = get_run(conversation_id)
    if run is None or run.finished or run.runtime is None:
        return False
    run.runtime.follow_up(text)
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
