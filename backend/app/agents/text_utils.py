"""模型输出清理：去掉误写进正文的工具调用标记。"""

from __future__ import annotations

import re

FINAL_ANSWER_NUDGE = (
    "工具调用阶段已经结束。请只基于已经拿到的结果，用自然语言给出最终回答；"
    "引用代码时写相对工作区根的完整路径，格式为「路径:起始行-结束行」，不要只写文件名；"
    "写行号之前确认你读过该文件，没读过就不要写行号；"
    "如果信息不足就直接说明缺什么，不要只回复“先检索再回答”这类过程性句子；"
    "不要再输出 <invoke>、<tool_call>、</s> 或任何工具参数。"
)
TOOL_MARKUP_RE = re.compile(r"</?(?:s|invoke|tool_call|parameter)\b[^>]*>", re.IGNORECASE)
TOOL_MARKUP_BLOCK_RE = re.compile(r"<(invoke|tool_call)\b[\s\S]*?</\1>", re.IGNORECASE)
# 只有形如 `<invoke name=...>` / `<tool_call>` 才当作工具调用；代码示例里的
# `<invoke>` 字面量不会被误伤。
TOOL_MARKUP_START_RE = re.compile(r"<(?:invoke\s+name=|tool_call\b)", re.IGNORECASE)


def sanitize_model_text(text: str) -> str:
    """部分网关会把工具调用写成正文（<invoke> / </s>），这里兜底清理。"""
    if not text:
        return text
    if not (
        TOOL_MARKUP_START_RE.search(text)
        or TOOL_MARKUP_BLOCK_RE.search(text)
        or "</s>" in text
    ):
        return text
    cleaned = TOOL_MARKUP_BLOCK_RE.sub("", text)
    cut = TOOL_MARKUP_START_RE.search(cleaned)
    if cut is not None:
        cleaned = cleaned[: cut.start()]
    cleaned = TOOL_MARKUP_RE.sub("", cleaned)
    return cleaned.strip()
