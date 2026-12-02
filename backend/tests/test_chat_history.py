from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.agent.compaction import compaction
from app.services.chat_service import (
    HISTORY_ITEM_CHARS,
    HISTORY_MESSAGES,
    HISTORY_TOTAL_CHARS,
    trim_history,
)


def _row(role: str, content: str) -> Any:
    return SimpleNamespace(role=role, content=content)


def test_keeps_only_the_latest_messages() -> None:
    total = HISTORY_MESSAGES + 4
    rows = [_row("user" if index % 2 == 0 else "assistant", f"m{index}") for index in range(total)]

    kept = trim_history(rows)

    assert [message["content"] for message in kept] == [
        f"m{index}" for index in range(total - HISTORY_MESSAGES, total)
    ]


def test_truncates_long_messages() -> None:
    kept = trim_history([_row("user", "x" * (HISTORY_ITEM_CHARS + 500))])

    assert len(kept[0]["content"]) == HISTORY_ITEM_CHARS


def test_respects_the_total_budget_and_keeps_the_newest() -> None:
    # 每条超过 HISTORY_ITEM_CHARS，确保单条截断后总字数仍超出 HISTORY_TOTAL_CHARS（7 * 3000 = 21000 > 16000）。
    chunk_len = HISTORY_ITEM_CHARS + 500
    rows = [
        _row("user", "a" * chunk_len),
        _row("assistant", "b" * chunk_len),
        _row("user", "c" * chunk_len),
        _row("assistant", "d" * chunk_len),
        _row("user", "e" * chunk_len),
        _row("assistant", "f" * chunk_len),
        _row("user", "g" * chunk_len),
    ]

    kept = trim_history(rows)

    assert len(kept) < len(rows)
    assert sum(len(message["content"]) for message in kept) <= HISTORY_TOTAL_CHARS
    assert kept[-1]["content"].startswith("g")


def test_history_starts_with_a_user_message() -> None:
    rows = [
        _row("assistant", "old answer"),
        _row("user", "question"),
        _row("assistant", "answer"),
    ]

    kept = trim_history(rows)

    assert [message["role"] for message in kept] == ["user", "assistant"]


def test_empty_messages_are_skipped() -> None:
    kept = trim_history(
        [_row("user", "   "), _row("assistant", "answer"), _row("user", "next question")]
    )

    assert [message["role"] for message in kept] == ["user"]
    assert kept[0]["content"] == "next question"


@pytest.mark.asyncio
async def test_compaction_summarizes_older_messages() -> None:
    captured: dict[str, Any] = {}

    class FakeGateway:
        async def complete(self, messages, **kwargs):
            captured["messages"] = messages
            return SimpleNamespace(content="用户在设计索引优化。")

    rows = [_row("user", "先做增量索引"), _row("assistant", "好的，已加 mtime 判断")]

    result = await compaction.summarize(FakeGateway(), "之前的摘要", rows)

    assert result.text == "用户在设计索引优化。"
    assert result.covered == 2
    prompt = captured["messages"][-1]["content"]
    assert "之前的摘要" in prompt
    assert "先做增量索引" in prompt


def test_summary_message_is_marked_as_user_to_preserve_system_cache() -> None:
    message = compaction.summary_message("已确认使用 pgvector")

    assert message["role"] == "user"
    assert "已确认使用 pgvector" in message["content"]


def test_render_transcript_truncates_to_the_tail() -> None:
    rows = [_row("user", f"m{index}-" + "x" * 400) for index in range(20)]

    text = compaction.render_transcript(rows)

    assert len(text) <= compaction.TRANSCRIPT_CHARS
    assert text.endswith("x" * 20)
