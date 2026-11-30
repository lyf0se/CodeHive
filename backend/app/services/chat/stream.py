"""流式回答入口：委托给极简 Harness 聊天流式适配器。"""

from __future__ import annotations

from collections.abc import AsyncIterator
from typing import Any

from app.agent.bridge.chat_adapter import stream_chat_events

from .types import PreparedChat


async def stream_answer(
    prepared: PreparedChat,
) -> AsyncIterator[tuple[str, dict[str, Any]]]:
    """流式产生兼容前端契约的 SSE 事件序列。"""
    async for event, payload in stream_chat_events(prepared):
        yield event, payload
