from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from app.services.chat_service import (
    HISTORY_ITEM_CHARS,
    HISTORY_MESSAGES,
    HISTORY_TOTAL_CHARS,
    trim_history,
)


def _row(role: str, content: str) -> Any:
    return SimpleNamespace(role=role, content=content)


def test_keeps_only_the_latest_messages() -> None:
    rows = [
        _row("user" if index % 2 == 0 else "assistant", f"m{index}") for index in range(10)
    ]

    kept = trim_history(rows)

    assert [message["content"] for message in kept] == [
        f"m{index}" for index in range(10 - HISTORY_MESSAGES, 10)
    ]


def test_truncates_long_messages() -> None:
    kept = trim_history([_row("user", "x" * 5000)])

    assert len(kept[0]["content"]) == HISTORY_ITEM_CHARS


def test_respects_the_total_budget_and_keeps_the_newest() -> None:
    rows = [
        _row("user", "a" * 1500),
        _row("assistant", "b" * 1500),
        _row("user", "c" * 1500),
        _row("assistant", "d" * 1500),
        _row("user", "e" * 1500),
    ]

    kept = trim_history(rows)

    assert sum(len(message["content"]) for message in kept) <= HISTORY_TOTAL_CHARS
    assert kept[-1]["content"].startswith("e")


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
