"""项目与用户级 Agent 模板的发现与读取。

目录约定：`.codehive/skills/<name>/AGENT.md`（也支持 `.agents/skills`）。
`.codehive` 优先于 `.agents`，项目级优先于用户级。frontmatter 只解析
`name` / `description` 两个字段，其余内容原样作为 Agent 说明。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

MAX_SKILL_CHARS = 20_000


@dataclass(slots=True)
class Skill:
    name: str
    description: str
    body: str
    source: str
    path: str


def _skill_roots(workspace_root: Path) -> list[tuple[Path, str]]:
    """项目级优先于用户级；同一级里 `.codehive` 优先于 `.agents`。

    技能统一放在 `skills/<name>/AGENT.md`；入口优先 AGENT.md，兼容旧的 SKILL.md。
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


def _load_skill(skill_md: Path, source: str) -> Skill | None:
    try:
        text = skill_md.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    meta, body = _parse_frontmatter(text)
    name = (meta.get("name") or skill_md.parent.name).strip()
    if not name:
        return None
    return Skill(
        name=name,
        description=(meta.get("description") or "").strip(),
        body=body[:MAX_SKILL_CHARS],
        source=source,
        path=str(skill_md),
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
            # 新约定用 AGENT.md；旧的 SKILL.md 作为兼容回退读取
            agent_md = entry / "AGENT.md"
            if not agent_md.is_file():
                agent_md = entry / "SKILL.md"
            if not agent_md.is_file():
                continue
            skill = _load_skill(agent_md, source)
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
