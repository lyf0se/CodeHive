"""对话上下文压缩：把较早的消息折叠成一段结构化工程摘要。

阈值按“窗口外的消息条数”计算，摘要会落库到 `conversations.summary`，下一轮
直接复用，不必每次重新总结。保留事实、工程坐标、关键文件与下一步，不保留工具输出原文。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.ai.gateway import LLMGateway

MAX_SUMMARY_CHARS = 4800
TRANSCRIPT_CHARS = 16000
SUMMARY_SYSTEM = """你在为 CodeHive Coding Agent 编写可直接续跑的「工程工作现场交接单」。用中文输出结构化摘要，必须严格包含以下四段，严禁遗漏文件路径、符号坐标与失败记录：

1. 【核心目标与约束】：用户原始需求、业务/架构约束与已确认的决策边界。
2. 【Todo 进度与已完成变更】：当前 Todo 状态、已完成修改的文件列表以及对应的 Checkpoint ID（如有）。
3. 【关键文件与符号坐标】：Working Set 中涉及的核心文件相对路径、关键类名、函数签名与行号范围（严禁省略具体路径）。
4. 【排障台账与下一步】：当前未解决报错、**已尝试但失败的方案（明确写清原因，避免后续重复踩坑）**，以及紧接着要执行的下一步行动。

不要编造未出现过的内容或测试结论，不要输出废话，直接输出四段正文。"""


@dataclass(slots=True)
class SummaryResult:
    text: str
    covered: int


def render_transcript(rows: list[Any]) -> str:
    lines: list[str] = []
    for row in rows:
        role = str(getattr(row, "role", "user") or "user")
        text_fn = getattr(row, "text_content", None)
        if callable(text_fn):
            parts: list[str] = []
            text_val = str(text_fn() or "").strip()
            if text_val:
                parts.append(text_val)
            if hasattr(row, "tool_calls") and callable(row.tool_calls):
                calls = row.tool_calls()
                if calls:
                    call_briefs = [
                        f"{tc.name}({tc.arguments.get('path') or tc.arguments.get('command') or ''})"
                        for tc in calls
                    ]
                    parts.append(f"[调用工具: {', '.join(call_briefs)}]")
            if hasattr(row, "tool_results") and callable(row.tool_results):
                for tr in row.tool_results():
                    status_tag = "错误" if tr.is_error else "成功"
                    snippet = str(tr.content or "").strip()[:1200]
                    parts.append(f"[工具结果 {tr.tool_name}({status_tag})]: {snippet}")
            content = "\n".join(parts).strip()
        else:
            content = str(getattr(row, "content", "") or "").strip()
        if not content:
            continue
        label = "用户" if role == "user" else "工具" if role in {"tool", "tool_result"} else "助手"
        lines.append(f"{label}：{content[:2000]}")
    text = "\n".join(lines)
    if len(text) > TRANSCRIPT_CHARS:
        text = text[-TRANSCRIPT_CHARS:]
    return text


async def summarize(gateway: LLMGateway, previous: str, rows: list[Any]) -> SummaryResult:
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
        max_tokens=1600,
        role="compaction",
    )
    text = (result.content or "").strip()
    return SummaryResult(text=text[:MAX_SUMMARY_CHARS], covered=len(rows) if text else 0)


def summary_message(summary: str) -> dict[str, str]:
    """将压缩摘要包装为普通 user 消息置于对话流中，避免破坏顶层系统提示前缀缓存。"""
    return {
        "role": "user",
        "content": f"早期对话工程交接摘要（更早的消息已压缩，按需向用户确认细节）：\n{summary}",
    }
