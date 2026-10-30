"""聊天里的 `/skill` 与 `@file` 语法解析。"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from app.core.security import PathEscapeError, resolve_within
from app.skills.registry import Skill, find_skill

MAX_MENTION_FILES = 3
MAX_MENTION_CHARS = 20_000
MENTION_RE = re.compile(r"(?<![\w@])@([A-Za-z0-9_][A-Za-z0-9_./\-]*\.[A-Za-z0-9]+)")


@dataclass(slots=True)
class MentionFile:
    path: str
    content: str
    line_count: int


def extract_mentions(text: str | None) -> list[str]:
    paths: list[str] = []
    for match in MENTION_RE.finditer(text or ""):
        path = match.group(1).lstrip("./")
        if path and path not in paths:
            paths.append(path)
    return paths


def parse_skill_command(text: str, root: Path) -> tuple[str, Skill | None]:
    """`/name 参数` → (问题, 技能)；不是已知技能时原样返回。"""
    stripped = (text or "").strip()
    if not stripped.startswith("/"):
        return stripped, None
    head, _, rest = stripped[1:].partition(" ")
    skill = find_skill(root, head)
    if skill is None:
        return stripped, None
    question = rest.strip() or f"请按照技能 {skill.name} 的说明处理当前请求。"
    return question, skill


def load_mentions(root: Path, paths: list[str]) -> list[MentionFile]:
    files: list[MentionFile] = []
    for relative in paths[:MAX_MENTION_FILES]:
        try:
            target = resolve_within(root, relative)
        except PathEscapeError:
            continue
        if not target.is_file():
            continue
        try:
            text = target.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        files.append(
            MentionFile(
                path=relative,
                content=text[:MAX_MENTION_CHARS],
                line_count=max(1, text.count("\n") + 1),
            )
        )
    return files


def render_mentions(files: list[MentionFile]) -> str:
    if not files:
        return ""
    return "\n\n".join(
        f'<file path="{item.path}">\n{item.content}\n</file>' for item in files
    )
