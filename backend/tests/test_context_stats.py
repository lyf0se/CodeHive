from __future__ import annotations

from app.agent.compaction.context_stats import approx_tokens, summarize


def test_approx_tokens_counts_ascii_and_wide_chars() -> None:
    assert approx_tokens("") == 0
    assert approx_tokens("abcd") == 1
    assert approx_tokens("中文") == 2
    assert approx_tokens("abcd中文") == 3


def test_summarize_adds_total() -> None:
    stats = summarize(
        {
            "system_prompt": "abcd" * 10,
            "instructions": "中文" * 5,
            "mcp_tools": 0,
        }
    )

    assert stats["system_prompt"] == 10
    assert stats["instructions"] == 10
    assert stats["total"] == 20
