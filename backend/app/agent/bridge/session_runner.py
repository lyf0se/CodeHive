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

# W2-P1-1：tool_update 留存上限。命令高频刷屏时，无界的 events 列表与订阅者
# 队列会持续膨胀（运行结束还要保留 120s），重连时更会一次性暴洪回放。
TOOL_UPDATE_EVENT_BLOCK_MAX_BYTES = 8 * 1024  # 单条事件载荷上限
TOOL_UPDATE_EVENT_MAX_COUNT = 200  # 单次运行留存的事件条数上限
TOOL_UPDATE_EVENT_MAX_BYTES = 512 * 1024  # 单次运行留存的累计字节上限
SUBSCRIBER_QUEUE_MAXSIZE = 1024  # 单个订阅者队列上限，慢消费者只丢实时增量
TOOL_UPDATE_EVENT_OMITTED_MARKER = "\n... [更早的实时输出已折叠] ...\n"


def _payload_bytes(payload: dict[str, Any]) -> int:
    text = payload.get("partial_output")
    if not isinstance(text, str):
        return 0
    return len(text.encode("utf-8", "replace"))


def _tail_within_bytes(text: str, max_bytes: int) -> str:
    """按 UTF-8 字节从尾部保留文本，丢弃被切断的多字节续字节。"""
    if max_bytes <= 0:
        return ""
    data = text.encode("utf-8", "replace")
    if len(data) <= max_bytes:
        return text
    tail = data[-max_bytes:]
    start = 0
    while start < len(tail) and (tail[start] & 0xC0) == 0x80:
        start += 1
    marker = TOOL_UPDATE_EVENT_OMITTED_MARKER
    body = tail[start:].decode("utf-8", "replace")
    return f"{marker}{body}"


def _append_event(run: SessionRun, item: tuple[int, str, dict[str, Any]]) -> None:
    """记录事件并折叠过量的 tool_update，保证 events 内存占用有上限。"""
    _seq, event, payload = item
    if event != "tool_update":
        run.events.append(item)
        return
    text = payload.get("partial_output")
    if isinstance(text, str):
        bounded = _tail_within_bytes(text, TOOL_UPDATE_EVENT_BLOCK_MAX_BYTES)
        if bounded != text:
            payload = {**payload, "partial_output": bounded}
            item = (_seq, event, payload)
    run.events.append(item)
    run.tool_update_count += 1
    run.tool_update_bytes += _payload_bytes(payload)
    _fold_tool_updates(run)


def _fold_tool_updates(run: SessionRun) -> None:
    """超出条目/字节上限时丢弃最旧的 tool_update，只保留最近的尾窗。"""
    while (
        run.tool_update_count > TOOL_UPDATE_EVENT_MAX_COUNT
        or run.tool_update_bytes > TOOL_UPDATE_EVENT_MAX_BYTES
    ):
        index = next((i for i, item in enumerate(run.events) if item[1] == "tool_update"), None)
        # 至少保留最新一条，避免把刚刚追加的事件也折叠掉。
        if index is None or index == len(run.events) - 1:
            break
        _, _, payload = run.events.pop(index)
        run.tool_update_count -= 1
        run.tool_update_bytes -= _payload_bytes(payload)


def _deliver(subscribers: set[asyncio.Queue[Any]], item: tuple[int, str, dict[str, Any]]) -> None:
    """向订阅者投递事件；队列满时优先丢弃实时增量，绝不反压运行中的 worker。"""
    for queue in list(subscribers):
        try:
            queue.put_nowait(item)
            continue
        except asyncio.QueueFull:
            pass
        if item[1] == "tool_update":
            # tool_update 只是实时预览，丢弃本帧即可；完整结果仍由最终 step 事件承载。
            continue
        try:
            queue.get_nowait()  # 淘汰最旧帧为关键事件腾位
        except asyncio.QueueEmpty:
            continue
        try:
            queue.put_nowait(item)
        except asyncio.QueueFull:
            pass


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
    tool_update_count: int = 0
    tool_update_bytes: int = 0
    ui_slots: dict[str, dict[str, Any]] = field(default_factory=dict)
    created_at: float = field(default_factory=time.monotonic)


def _apply_ui_slot_event(run: SessionRun, payload: dict[str, Any]) -> None:
    """同步维护 SessionRun 内当前活跃的声明式 UI 槽位快照。"""
    if not isinstance(payload, dict):
        return
    action = str(payload.get("action") or "").strip().lower()
    area = str(payload.get("area") or "").strip().lower()
    slot_id = str(payload.get("slot_id") or "").strip()
    if not area or not slot_id:
        slot = payload.get("slot")
        if isinstance(slot, dict):
            area = area or str(slot.get("area") or "").strip().lower()
            slot_id = slot_id or str(slot.get("id") or "").strip()
    if not area or not slot_id:
        return
    key = f"{area}:{slot_id}"
    if action == "clear":
        run.ui_slots.pop(key, None)
        return
    if action == "upsert":
        slot = payload.get("slot")
        if isinstance(slot, dict):
            slot_copy = dict(slot)
            slot_copy.setdefault("id", slot_id)
            slot_copy.setdefault("area", area)
            run.ui_slots[key] = slot_copy


_RUNS: dict[str, SessionRun] = {}
_PENDING_STARTS: set[str] = set()
_RUNS_LOCK = asyncio.Lock()


async def _run_worker(run: SessionRun, prepared: PreparedChat) -> None:
    seq = 0
    pending_direct_slots: list[dict[str, Any]] = []
    ctx_stats = getattr(prepared, "context_stats", None)
    if isinstance(ctx_stats, dict):
        raw_direct = ctx_stats.pop("direct_ui_slots", None)
        if isinstance(raw_direct, list):
            pending_direct_slots = [dict(item) for item in raw_direct if isinstance(item, dict)]

    def _emit_direct_slots() -> None:
        nonlocal seq
        if not pending_direct_slots:
            return
        for slot_payload in pending_direct_slots:
            seq += 1
            _apply_ui_slot_event(run, slot_payload)
            slot_item = (seq, "ui_slot", slot_payload)
            _append_event(run, slot_item)
            _deliver(run.subscribers, slot_item)
        pending_direct_slots.clear()

    try:
        async for event, payload in stream_chat_events(prepared, runtime=run.runtime):
            seq += 1
            if event == "ui_slot":
                _apply_ui_slot_event(run, payload)
            elif event == "turn_start":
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
            _append_event(run, item)
            _deliver(run.subscribers, item)
            if event == "meta":
                _emit_direct_slots()
        _emit_direct_slots()
    except asyncio.CancelledError:
        logger.info("SessionRun %s cancelled by abort", run.conversation_id)
        run.error = "cancelled"
    except Exception as exc:
        logger.error("SessionRun %s failed: %s", run.conversation_id, exc, exc_info=True)
        run.error = str(exc)
        seq += 1
        err_item = (seq, "error", {"message": str(exc)})
        _append_event(run, err_item)
        _deliver(run.subscribers, err_item)
    finally:
        run.finished = True
        for sub in list(run.subscribers):
            try:
                sub.put_nowait(None)
            except Exception:
                # 队列满也要保证消费者能收到结束哨兵：淘汰一帧后再投递。
                try:
                    sub.get_nowait()
                    sub.put_nowait(None)
                except (asyncio.QueueEmpty, asyncio.QueueFull):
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
    queue: asyncio.Queue[tuple[int, str, dict[str, Any]] | None] = asyncio.Queue(
        maxsize=SUBSCRIBER_QUEUE_MAXSIZE
    )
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

        events_snapshot = list(run.events)
        if last_event_id is not None and run.ui_slots:
            replayed_slot_keys = {
                f"{str(p.get('area') or '').strip().lower()}:{str(p.get('slot_id') or '').strip()}"
                for s, e, p in events_snapshot
                if s > last_seen and e == "ui_slot" and isinstance(p, dict)
            }
            for slot_key, slot_obj in list(run.ui_slots.items()):
                if slot_key in replayed_slot_keys:
                    continue
                area = str(slot_obj.get("area") or "").strip().lower()
                slot_id = str(slot_obj.get("id") or "").strip()
                if not area or not slot_id:
                    continue
                yield (
                    last_seen,
                    "ui_slot",
                    {
                        "action": "upsert",
                        "area": area,
                        "slot_id": slot_id,
                        "slot": dict(slot_obj),
                    },
                )

        for seq, event, payload in events_snapshot:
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
            "ui_slots": [],
        }
    last_seq = run.events[-1][0] if run.events else 0
    return {
        "running": not run.finished,
        "finished": run.finished,
        "last_seq": last_seq,
        "active_turn_start_seq": run.active_turn_start_seq,
        "active_user_message_id": run.active_user_message_id,
        "ui_slots": [dict(slot) for slot in run.ui_slots.values()],
    }


def has_active_run(conversation_id: str) -> bool:
    """判断指定会话当前是否存在尚未结束的活跃运行（含启动占位窗口）。"""
    return conversation_in_flight(conversation_id)


def conversation_in_flight(conversation_id: str) -> bool:
    """会话是否正被占用：已有未结束的运行，或正处于 ``_PENDING_STARTS`` 占位窗口。

    ``reserve_conversation_run`` 在写 DB 前先登记占位，但此时尚未在 ``_RUNS``
    建立 ``SessionRun``；只查 ``_RUNS`` 会漏掉这一小段窗口，从而让分支切换等
    互斥操作误判为空闲。本函数同时覆盖两种状态。
    """
    conv_id = str(conversation_id)
    run = _RUNS.get(conv_id)
    return (run is not None and not run.finished) or conv_id in _PENDING_STARTS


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
