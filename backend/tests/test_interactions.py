from __future__ import annotations

import asyncio

import pytest

from app.agent.extensions.ui_bridge import UIBridge


@pytest.mark.asyncio
async def test_create_resolve_and_wait() -> None:
    bridge = UIBridge()
    item = bridge.create("approval", {"tool": "mcp__echo"})

    async def decide() -> None:
        await asyncio.sleep(0.01)
        assert bridge.resolve(item.id, approved=True) is True

    task = asyncio.create_task(decide())
    decision = await bridge.wait(item, timeout=1)
    await task

    assert decision == {"approved": True, "answer": None}
    assert item.id not in bridge._pending


@pytest.mark.asyncio
async def test_timeout_cleans_up() -> None:
    bridge = UIBridge()
    item = bridge.create("question", {"question": "?"})

    assert await bridge.wait(item, timeout=0.01) is None
    assert bridge.resolve(item.id, answer="late") is False


@pytest.mark.asyncio
async def test_question_answer_roundtrip() -> None:
    bridge = UIBridge()
    item = bridge.create("question", {"question": "选哪个？"})

    async def decide() -> None:
        await asyncio.sleep(0.01)
        assert bridge.resolve(item.id, answer="React") is True

    task = asyncio.create_task(decide())
    decision = await bridge.wait(item, timeout=1)
    await task

    assert decision == {"approved": None, "answer": "React"}
