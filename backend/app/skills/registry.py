"""项目与用户级技能的发现与读取。

目录约定：`.codehive/skills/<name>/SKILL.md`（也支持 `.agents/skills`）。
`.codehive` 优先于 `.agents`，项目级优先于用户级。frontmatter 解析
`name` / `description` / `allowed-tools` / `context`，其余内容原样作为技能说明。
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

MAX_SKILL_CHARS = 20_000
_SPLIT_RE = re.compile(r"[,\s]+")


@dataclass(slots=True)
class Skill:
    name: str
    description: str
    body: str
    source: str
    path: str
    allowed_tools: list[str] = field(default_factory=list)
    context: str = ""  # "" | "fork"

    def allows(self, tool: str) -> bool:
        """`allowed-tools` 为空表示不限制；大小写不敏感。"""
        if not self.allowed_tools:
            return True
        return self.declares(tool)

    def declares(self, tool: str) -> bool:
        """显式列出某个工具（用于 `!command` 这类需要主动授权的行为）。"""
        target = tool.strip().lower()
        return any(item.strip().lower() == target for item in self.allowed_tools)


def _skill_roots(workspace_root: Path) -> list[tuple[Path, str]]:
    """项目级优先于用户级；同一级里 `.codehive` 优先于 `.agents`。

    技能统一放在 `skills/<name>/SKILL.md`；AGENT.md 只用于约束模型的规则。
    """
    home = Path.home()
    return [
        (workspace_root / ".codehive" / "skills", "project"),
        (workspace_root / ".agents" / "skills", "project"),
        (home / ".codehive" / "skills", "user"),
        (home / ".agents" / "skills", "user"),
    ]


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    if not text.startswith("---"):
        return {}, text
    lines = text.splitlines()
    meta: dict[str, str] = {}
    end = None
    for index in range(1, len(lines)):
        line = lines[index]
        if line.strip() == "---":
            end = index
            break
        if ":" in line:
            key, value = line.split(":", 1)
            meta[key.strip()] = value.strip().strip('"').strip("'")
    if end is None:
        return {}, text
    return meta, "\n".join(lines[end + 1 :]).strip()


def _split_list(value: str) -> list[str]:
    """`Read, Grep`、`[Read, Grep]`、`Read Grep` 都接受。"""
    cleaned = value.strip().strip("[]")
    return [item for item in _SPLIT_RE.split(cleaned) if item]


def _load_skill(skill_md: Path, source: str) -> Skill | None:
    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    meta, body = _parse_frontmatter(text)
    name = (meta.get("name") or skill_md.parent.name).strip()
    if not name:
        return None
    allowed = meta.get("allowed-tools") or meta.get("allowed_tools") or ""
    context = (meta.get("context") or "").strip().lower()
    return Skill(
        name=name,
        description=(meta.get("description") or "").strip(),
        body=body[:MAX_SKILL_CHARS],
        source=source,
        path=str(skill_md),
        allowed_tools=_split_list(allowed),
        context="fork" if context == "fork" else "",
    )


def discover_skills(workspace_root: Path) -> list[Skill]:
    """按名称去重，项目级覆盖用户级。"""
    found: dict[str, Skill] = {}
    for root, source in _skill_roots(workspace_root):
        if not root.is_dir():
            continue
        try:
            entries = sorted(root.iterdir())
        except OSError:
            continue
        for entry in entries:
            skill_md = entry / "SKILL.md"
            if not skill_md.is_file():
                continue
            skill = _load_skill(skill_md, source)
            if skill is None:
                continue
            if skill.name not in found or found[skill.name].source == "user":
                found[skill.name] = skill
    return sorted(found.values(), key=lambda item: item.name.lower())


def find_skill(workspace_root: Path, name: str) -> Skill | None:
    target = name.strip().lower()
    for skill in discover_skills(workspace_root):
        if skill.name.lower() == target:
            return skill
    return None
