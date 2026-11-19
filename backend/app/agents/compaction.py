"""对话上下文压缩：把较早的消息折叠成一段结构化工程摘要。

阈值按“窗口外的消息条数”计算，摘要会落库到 `conversations.summary`，下一轮
直接复用，不必每次重新总结。保留事实、工程坐标、关键文件与下一步，不保留工具输出原文。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.agents.gateway import LLMGateway

MAX_SUMMARY_CHARS = 3200
TRANSCRIPT_CHARS = 12000
SUMMARY_SYSTEM = """你在对一段软件工程对话进行结构化工作集交接压缩。用中文输出结构化工程交接单，必须包含以下四段，严禁遗漏具体文件路径与函数名：

1. 【核心目标与约束】：用户原始目标、业务逻辑约束与技术选型约定。
2. 【关键文件与符号坐标】：涉及的核心文件完整相对路径、关键类名与函数签名（严禁省略具体路径）。
3. 【已完成变更与验证结论】：已经修改或测试过的文件，单元测试通过/失败情况或关键报错。
4. 【待办事项与下一步】：尚未完成的计划与当前正在攻坚的问题。

不要编造未出现的内容，不要输出废话，直接输出四段正文。"""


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
        lines.append(f"{label}：{content[:1200]}")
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
        max_tokens=1000,
        role="compaction",
    )
    text = (result.content or "").strip()
    return SummaryResult(
        text=text[:MAX_SUMMARY_CHARS], covered=len(rows) if text else 0
    )


def summary_message(summary: str) -> dict[str, str]:
    return {
        "role": "system",
        "content": f"早期对话工程交接摘要（更早的消息已压缩，按需向用户确认细节）：\n{summary}",
    }
