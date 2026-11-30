from __future__ import annotations

from app.agent.compaction.text_utils import sanitize_model_text


def test_plain_text_is_unchanged() -> None:
    text = "回答：`chat_service.py:120` 是工具循环。"

    assert sanitize_model_text(text) == text


def test_strips_invoke_markup() -> None:
    text = '先看代码\n<invoke name="read_file">\n<parameter name="path">a.py</parameter>\n</invoke>'

    assert sanitize_model_text(text) == "先看代码"


def test_strips_unclosed_invoke_and_end_token() -> None:
    assert sanitize_model_text('结论如下</s>\n<invoke name="read_file">') == "结论如下"


def test_keeps_code_blocks_that_are_not_tool_markup() -> None:
    text = "```python\nprint('<invoke>')\n```"

    assert sanitize_model_text(text) == text
