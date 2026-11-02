"""对话上下文压缩：把较早的消息折叠成一段摘要。

阈值按“窗口外的消息条数”计算，摘要会落库到 `conversations.summary`，下一轮
直接复用，不必每次重新总结。摘要只保留事实与约定，不保留工具输出原文。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.agents.gateway import LLMGateway

MAX_SUMMARY_CHARS = 1200
TRANSCRIPT_CHARS = 6000
SUMMARY_SYSTEM = """你在压缩一段开发对话。用中文写一段不超过 300 字的摘要，
保留：用户在做什么、已经确认的约束与偏好、改过或讨论过的文件、未完成的事项。
不要复述代码，不要编造对话里没有的信息。只输出摘要正文。"""


@dataclass(slots=True)
class SummaryResult:
    text: str
    covered: int


def render_transcript(rows: list[Any]) -> str:
    lines: list[str] = []
    for row in rows:
        role = str(getattr(row, "role", "user") or "user")
        content = str(getattr(row, "content", "") or "").strip()
        if not content:
            continue
        label = "用户" if role == "user" else "助手"
        lines.append(f"{label}：{content[:800]}")
    text = "\n".join(lines)
    if len(text) > TRANSCRIPT_CHARS:
        text = text[-TRANSCRIPT_CHARS:]
    return text


async def summarize(
    gateway: LLMGateway, previous: str, rows: list[Any]
) -> SummaryResult:
    """把 `previous` 摘要与更早的消息合并成新摘要；失败时抛异常由调用方兜底。"""
    transcript = render_transcript(rows)
    if not transcript:
        return SummaryResult(text=previous[:MAX_SUMMARY_CHARS], covered=0)
    parts = []
    if previous:
        parts.append(f"已有摘要：\n{previous[:MAX_SUMMARY_CHARS]}")
    parts.append(f"新的对话片段：\n{transcript}")
    result = await gateway.complete(
        [
            {"role": "system", "content": SUMMARY_SYSTEM},
            {"role": "user", "content": "\n\n".join(parts)},
        ],
        temperature=0,
        max_tokens=400,
        role="compaction",
    )
    text = (result.content or "").strip()
    return SummaryResult(
        text=text[:MAX_SUMMARY_CHARS], covered=len(rows) if text else 0
    )


def summary_message(summary: str) -> dict[str, str]:
    return {
        "role": "system",
        "content": f"早期对话摘要（更早的消息已压缩，按需向用户确认细节）：\n{summary}",
    }
