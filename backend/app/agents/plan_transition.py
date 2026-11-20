"""Plan 模式转执行模式（Execute Plan）提示词与结构化 Todo 提炼引擎（Phase 3）。

当用户在只读规划阶段审阅并批准计划后，本模块负责：
1. 从 Markdown 计划文本提取去重、清洗且受长度约束的 Todo 列表，供前端展示与
   `todo_write` 同步；
2. 构造直接驱动下一轮执行对话的用户确认提示词，融合已批准计划摘要、
   结构化步骤清单与可选补充修改意见（`feedback`）。
"""

from __future__ import annotations

import re
from collections.abc import Sequence

_MAX_TODO_CONTENT_LEN = 200
_MAX_PLAN_SUMMARY_LEN = 4000

_FENCE_RE = re.compile(r"^\s*(?:```|~~~)")
_HEADING_PREFIX_RE = re.compile(r"^\s*#{1,6}\s+(.+?)\s*$")
_STEP_HEADING_BODY_RE = re.compile(
    r"^(?:"
    r"(?:step|phase)\s*\d+"
    r"|阶段\s*\d+"
    r"|第\s*[一二三四五六七八九十百千万\d]+\s*[步阶段]"
    r"|\d+\s*[.)]"
    r")\s*(?:[:：\-—.]\s*|\s+)?(.*)$",
    re.IGNORECASE,
)
_NUMBERED_LINE_RE = re.compile(r"^(\s*)\d+[.)]\s+(.+)$")
_CHECKBOX_LINE_RE = re.compile(r"^(\s*)(?:[-*+]|\d+[.)])\s+\[[ xX]\]\s+(.+)$")
_BULLET_LINE_RE = re.compile(r"^(\s*)[-*+]\s+(.+)$")
_CHECKBOX_PREFIX_RE = re.compile(r"^\[[ xX]\]\s*")

_MD_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]+\)")
_INLINE_CODE_RE = re.compile(r"`([^`]+)`")
_BOLD_STAR_RE = re.compile(r"\*\*(.+?)\*\*")
_BOLD_UNDER_RE = re.compile(r"__(.+?)__")
_ITALIC_STAR_RE = re.compile(r"(?<!\S)\*([^*\n]+?)\*(?!\S)")


def _clean_markdown_text(raw: str) -> str:
    """清理 Markdown 链接、加粗/斜体与反引号装饰并折叠多余空白。"""
    text = raw.strip()
    text = _CHECKBOX_PREFIX_RE.sub("", text).strip()
    text = _MD_LINK_RE.sub(r"\1", text)
    text = _INLINE_CODE_RE.sub(r"\1", text)
    text = _BOLD_STAR_RE.sub(r"\1", text)
    text = _BOLD_UNDER_RE.sub(r"\1", text)
    text = _ITALIC_STAR_RE.sub(r"\1", text)
    # 剥除残留的孤立成对引号或星号装饰。
    text = text.replace("**", "").replace("`", "")
    return " ".join(text.split()).strip()


def _truncate_content(text: str, limit: int = _MAX_TODO_CONTENT_LEN) -> str:
    """将单条 Todo 文案限制在安全长度以内。"""
    if len(text) <= limit:
        return text
    if limit <= 3:
        return text[:limit]
    return f"{text[: limit - 3].rstrip()}..."


def _extract_step_heading(line: str) -> str | None:
    """识别 `### Step 1 ...` / `### 第一步 ...` / `### 1. ...` 等步骤标题。"""
    heading_match = _HEADING_PREFIX_RE.match(line)
    if not heading_match:
        return None
    body = heading_match.group(1).strip()
    step_match = _STEP_HEADING_BODY_RE.match(body)
    if not step_match:
        return None
    remainder = step_match.group(1).strip()
    # 若标题仅写了 `### Step 1` 而无副标题，保留原标题避免丢失步骤名。
    return remainder if remainder else body


def _fallback_paragraph_item(lines: Sequence[str]) -> str | None:
    """当计划为纯段落而非列表时，提炼首段有效文本作为兜底执行项。"""
    paragraph_lines: list[str] = []
    heading_fallback: str | None = None
    in_fence = False

    for line in lines:
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        stripped = line.strip()
        if not stripped:
            if paragraph_lines:
                break
            continue
        if stripped.startswith("#"):
            if heading_fallback is None:
                cleaned_heading = _clean_markdown_text(stripped.lstrip("#").strip())
                if cleaned_heading:
                    heading_fallback = cleaned_heading
            continue
        paragraph_lines.append(stripped)

    raw_summary = " ".join(paragraph_lines) if paragraph_lines else (heading_fallback or "")
    cleaned = _clean_markdown_text(raw_summary)
    if not cleaned:
        return None
    return _truncate_content(cleaned)


def extract_plan_todos(
    plan_markdown: str, *, max_items: int = 12
) -> list[dict[str, str]]:
    """从 Markdown 计划文本提取结构化 Todo 步骤列表（去重、清理装饰、限制条数）。"""
    if not isinstance(plan_markdown, str) or not plan_markdown.strip():
        return []
    if max_items <= 0:
        return []

    lines = plan_markdown.splitlines()
    primary_candidates: list[str] = []
    bullet_candidates: list[str] = []
    in_fence = False

    for line in lines:
        if _FENCE_RE.match(line):
            in_fence = not in_fence
            continue
        if in_fence:
            continue

        step_heading = _extract_step_heading(line)
        if step_heading is not None:
            primary_candidates.append(step_heading)
            continue

        checkbox_match = _CHECKBOX_LINE_RE.match(line)
        if checkbox_match:
            primary_candidates.append(checkbox_match.group(2))
            continue

        numbered_match = _NUMBERED_LINE_RE.match(line)
        if numbered_match:
            # 仅提取顶层或浅缩进编号项，避免深层子说明抢占主步骤配额。
            if len(numbered_match.group(1)) <= 2:
                primary_candidates.append(numbered_match.group(2))
            continue

        bullet_match = _BULLET_LINE_RE.match(line)
        if bullet_match and len(bullet_match.group(1)) <= 1:
            bullet_candidates.append(bullet_match.group(2))

    # 优先使用明确的步骤/编号/任务勾选列表；若全篇仅使用无序要点列表则回退到要点列表。
    raw_items = primary_candidates if primary_candidates else bullet_candidates

    todos: list[dict[str, str]] = []
    seen: set[str] = set()
    for raw in raw_items:
        cleaned = _clean_markdown_text(raw)
        if not cleaned:
            continue
        bounded = _truncate_content(cleaned)
        dedupe_key = bounded.casefold()
        if dedupe_key in seen:
            continue
        seen.add(dedupe_key)
        todos.append({"content": bounded, "status": "pending"})
        if len(todos) >= max_items:
            break

    if not todos:
        fallback = _fallback_paragraph_item(lines)
        if fallback:
            todos.append({"content": fallback, "status": "pending"})

    return todos


def build_execute_plan_prompt(
    plan_markdown: str,
    todos: Sequence[dict[str, str]],
    *,
    feedback: str = "",
) -> str:
    """构造将 Plan 模式转为执行模式的用户确认提示词。"""
    clean_plan = (plan_markdown or "").strip()
    if len(clean_plan) > _MAX_PLAN_SUMMARY_LEN:
        plan_summary = f"{clean_plan[:_MAX_PLAN_SUMMARY_LEN].rstrip()}\n...（计划正文已截断）"
    else:
        plan_summary = clean_plan

    sections: list[str] = [
        "已批准以下实现计划，请退出只读规划阶段并直接开始执行。"
    ]

    if plan_summary:
        sections.append(f"## 已批准的计划摘要\n{plan_summary}")

    todo_lines: list[str] = []
    for index, item in enumerate(todos, start=1):
        content = str(item.get("content") or "").strip()
        if not content:
            continue
        status = str(item.get("status") or "pending").strip() or "pending"
        todo_lines.append(f"{index}. [{status}] {content}")
    if todo_lines:
        sections.append("## Todo 步骤清单\n" + "\n".join(todo_lines))

    clean_feedback = (feedback or "").strip()
    if clean_feedback:
        sections.append(
            f"## 补充修改意见\n{clean_feedback}\n请优先吸收以上补充意见调整实现细节。"
        )

    sections.append(
        "## 执行要求\n"
        "- 请直接开始按步骤调研、修改代码并推进任务，无需再次请求计划确认；\n"
        "- 每完成或推进关键步骤时同步更新 `todo_write` 进度；\n"
        "- 改动完成后务必运行相关测试或静态检查验证结果，再汇总最终结论。"
    )
    return "\n\n".join(sections)
