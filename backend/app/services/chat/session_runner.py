"""会话执行脱机守护与断线续订管理器 (SessionRunner)。

核心特性：
1. 运行生命周期与前端 HTTP 连接彻底解绑：任务在后台以独立 Task 执行；
2. 事件全量带单调递增 seq 缓冲，支持断线重连（Last-Event-ID 增量补齐）；
3. 多客户端安全广播：支持多标签页或断线重连并发监听同一会话进度；
4. 客户端关闭连接不中断生成，仅显式 abort 才会中止执行。
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from typing import Any, AsyncIterator

from app.services.chat.stream import stream_answer
from app.services.chat.types import PreparedChat

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class SessionRun:
    conversation_id: str
    task: asyncio.Task[None]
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
        async for event, payload in stream_answer(prepared):
            seq += 1
            item = (seq, event, payload)
            run.events.append(item)
            # 广播给当前所有活跃连接的客户端
            for sub in list(run.subscribers):
                try:
                    sub.put_nowait(item)
                except Exception:
                    pass
    except asyncio.CancelledError:
        logger.info(
            "SessionRun for conversation %s was cancelled by user abort", run.conversation_id
        )
        run.error = "cancelled"
    except Exception as exc:
        logger.error(
            "SessionRun for conversation %s failed: %s", run.conversation_id, exc, exc_info=True
        )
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
        # 向所有订阅者发送结束信号
        for sub in list(run.subscribers):
            try:
                sub.put_nowait(None)
            except Exception:
                pass
        # 120 秒后清理完成的历史，给断线重连充足的窗口
        asyncio.create_task(_delayed_cleanup(run.conversation_id, 120.0))


async def _delayed_cleanup(conversation_id: str, delay_s: float) -> None:
    await asyncio.sleep(delay_s)
    async with _RUNS_LOCK:
        run = _RUNS.get(conversation_id)
        if run and run.finished and not run.subscribers:
            _RUNS.pop(conversation_id, None)


async def get_or_start_run(prepared: PreparedChat) -> SessionRun:
    """获取正在运行的 SessionRun，若无则启动新的后台守护任务。"""
    conv_id = str(prepared.conversation_id)
    async with _RUNS_LOCK:
        existing = _RUNS.get(conv_id)
        if existing and not existing.finished:
            return existing

        run = SessionRun(
            conversation_id=conv_id,
            task=None,  # type: ignore[arg-type]
        )
        task = asyncio.create_task(_run_worker(run, prepared))
        run.task = task
        _RUNS[conv_id] = run
        return run


async def subscribe_run(
    run: SessionRun,
    last_event_id: int | None = None,
) -> AsyncIterator[tuple[int, str, dict[str, Any]]]:
    """订阅一个 SessionRun：先增量回放历史未读事件，再实时接收后续流。"""
    queue: asyncio.Queue[tuple[int, str, dict[str, Any]] | None] = asyncio.Queue()
    run.subscribers.add(queue)

    try:
        # 1. 增量回放 seq > last_event_id 的历史事件
        last_seen = last_event_id or 0
        current_history = list(run.events)
        for seq, event, payload in current_history:
            if seq > last_seen:
                yield seq, event, payload
                last_seen = seq

        # 若任务已完成且队列中没有新事件，直接结束
        if run.finished and queue.empty():
            return

        # 2. 实时消费后续广播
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
    """获取指定会话当前缓存的 SessionRun 实例；无记录时返回 None。"""
    return _RUNS.get(str(conversation_id))


def get_run_status(conversation_id: str) -> dict[str, Any]:
    """查询指定会话的后台执行状态与已产生最大事件序号。"""
    run = get_run(conversation_id)
    if run is None:
        return {"running": False, "finished": False, "last_seq": 0}
    last_seq = run.events[-1][0] if run.events else 0
    return {
        "running": not run.finished,
        "finished": run.finished,
        "last_seq": last_seq,
    }


async def abort_run(conversation_id: str) -> bool:
    """显式中止会话后台任务。"""
    async with _RUNS_LOCK:
        run = _RUNS.get(conversation_id)
        if run and not run.finished:
            run.task.cancel()
            return True
        return False
