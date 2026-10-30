"""流式会话中的人工交互：工具审批与向用户提问。

HTTP 流不能反向推消息，所以这里用一个进程内注册表：生成器创建 pending、
通过 SSE 把 id 发给前端；前端 `POST /chat/interactions/{id}` 回传决定，
生成器 await 到结果后继续。客户端断开时 wait 被取消，注册表自动清理。
"""

from __future__ import annotations

import asyncio
import uuid
from dataclasses import dataclass
from typing import Any

DEFAULT_TIMEOUT = 300.0


@dataclass(slots=True)
class PendingInteraction:
    id: str
    kind: str  # approval | question
    payload: dict[str, Any]
    future: asyncio.Future


_PENDING: dict[str, PendingInteraction] = {}


def create(kind: str, payload: dict[str, Any]) -> PendingInteraction:
    interaction_id = uuid.uuid4().hex
    future = asyncio.get_running_loop().create_future()
    item = PendingInteraction(
        id=interaction_id, kind=kind, payload=payload, future=future
    )
    _PENDING[interaction_id] = item
    return item


async def wait(
    item: PendingInteraction, timeout: float = DEFAULT_TIMEOUT
) -> dict[str, Any] | None:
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
) -> bool:
    item = _PENDING.get(interaction_id)
    if item is None or item.future.done():
        return False
    item.future.set_result({"approved": approved, "answer": answer})
    return True
