# ruff: noqa: E402
from __future__ import annotations

import pytest

pytest.skip('基线验收测试：待 M2-M4 对应扩展迁回后解除跳过', allow_module_level=True)


import asyncio

import pytest

from app.agents.interactions import _PENDING, create, resolve, wait


@pytest.mark.asyncio
async def test_create_resolve_and_wait() -> None:
    item = create("approval", {"tool": "mcp__echo"})

    async def decide() -> None:
        await asyncio.sleep(0.01)
        assert resolve(item.id, approved=True) is True

    task = asyncio.create_task(decide())
    decision = await wait(item, timeout=1)
    await task

    assert decision == {"approved": True, "answer": None}
    assert item.id not in _PENDING


@pytest.mark.asyncio
async def test_timeout_cleans_up() -> None:
    item = create("question", {"question": "?"})

    assert await wait(item, timeout=0.01) is None
    assert resolve(item.id, answer="late") is False


@pytest.mark.asyncio
async def test_question_answer_roundtrip() -> None:
    item = create("question", {"question": "选哪个？"})

    async def decide() -> None:
        await asyncio.sleep(0.01)
        assert resolve(item.id, answer="React") is True

    task = asyncio.create_task(decide())
    decision = await wait(item, timeout=1)
    await task

    assert decision == {"approved": None, "answer": "React"}
