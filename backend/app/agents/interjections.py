"""运行中会话的插话队列。

一次聊天请求是单向 SSE；用户在工具循环执行期间发来的消息通过
``POST /chat/interject`` 进入这个进程内队列，工具循环在下一轮模型调用前
取出并作为新的 user 消息注入。没有活跃工具循环时拒绝插话，前端回退到排队。
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass, field
from typing import Any


@dataclass(slots=True)
class InterjectionStream:
    conversation_id: str
    accepting: bool = False
    queue: asyncio.Queue[dict[str, Any]] = field(default_factory=asyncio.Queue)


_STREAMS: dict[str, InterjectionStream] = {}


def register(conversation_id: str) -> InterjectionStream:
    stream = InterjectionStream(conversation_id=conversation_id)
    _STREAMS[conversation_id] = stream
    return stream


def unregister(conversation_id: str, stream: InterjectionStream) -> None:
    if _STREAMS.get(conversation_id) is stream:
        _STREAMS.pop(conversation_id, None)


def set_accepting(stream: InterjectionStream, accepting: bool) -> None:
    if _STREAMS.get(stream.conversation_id) is stream:
        stream.accepting = accepting


def has_active(conversation_id: str) -> bool:
    return conversation_id in _STREAMS


def push(conversation_id: str, text: str) -> bool:
    stream = _STREAMS.get(conversation_id)
    if stream is None or not stream.accepting:
        return False
    stream.queue.put_nowait({"id": uuid.uuid4().hex, "text": text})
    return True


def drain(stream: InterjectionStream) -> list[dict[str, Any]]:
    if _STREAMS.get(stream.conversation_id) is not stream:
        return []
    items: list[dict[str, Any]] = []
    while True:
        try:
            items.append(stream.queue.get_nowait())
        except asyncio.QueueEmpty:
            break
    return items
