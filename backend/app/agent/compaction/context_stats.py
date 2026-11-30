"""粗略的 token 估算，用于 AI 面板的上下文用量条。

精确计数需要各家的 tokenizer；这里按 ASCII 4 字符 / token、非 ASCII 1 字符 / token
估算，足够展示“哪一类占了多少”，不作为计费依据。
"""

from __future__ import annotations

from typing import Any


def approx_tokens(text: str | None) -> int:
    if not text:
        return 0
    ascii_chars = sum(1 for char in text if ord(char) < 128)
    wide_chars = len(text) - ascii_chars
    return int(ascii_chars / 4) + wide_chars


def count(value: str | int | None) -> int:
    if isinstance(value, str):
        return approx_tokens(value)
    return int(value or 0)


def summarize(parts: dict[str, Any]) -> dict[str, int]:
    """把各类文本换成长度估算，并补上 total。"""
    stats = {key: count(value) for key, value in parts.items()}
    stats["total"] = sum(stats.values())
    return stats
