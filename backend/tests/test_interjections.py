# ruff: noqa: E402
from __future__ import annotations

import pytest

pytest.skip('基线验收测试：待 M2-M4 对应扩展迁回后解除跳过', allow_module_level=True)


import pytest

from app.agents import interjections
from app.services import chat_service


@pytest.mark.asyncio
async def test_interjection_queue_requires_accepting_stream() -> None:
    stream = interjections.register("conv-interject-1")
    try:
        assert interjections.has_active("conv-interject-1")
        assert not interjections.push("conv-interject-1", "早期消息")

        interjections.set_accepting(stream, True)
        assert interjections.push("conv-interject-1", "看一下 app.py")
        assert interjections.push("conv-interject-1", "再补测试")

        items = interjections.drain(stream)
        assert [item["text"] for item in items] == ["看一下 app.py", "再补测试"]
        assert interjections.drain(stream) == []

        interjections.set_accepting(stream, False)
        assert not interjections.push("conv-interject-1", "结束后")
    finally:
        interjections.unregister("conv-interject-1", stream)

    assert not interjections.has_active("conv-interject-1")


def test_apply_interjections_builds_user_message() -> None:
    stream = interjections.register("conv-interject-apply")
    try:
        interjections.set_accepting(stream, True)
        interjections.push("conv-interject-apply", "先看 app.py")
        messages: list[dict[str, str]] = []

        items = chat_service._apply_interjections(messages, stream)

        assert len(items) == 1
        assert messages[-1]["role"] == "user"
        assert "先看 app.py" in messages[-1]["content"]
    finally:
        interjections.unregister("conv-interject-apply", stream)
