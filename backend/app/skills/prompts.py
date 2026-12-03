"""独立 Prompt Templates（`prompts/*.md`）的发现与渲染。

与 Skills 一样遵循「用户级 + 项目级、项目级覆盖用户级」与仓库信任门：
项目级模板只有工作区被标记信任（`.codehive/TRUSTED` 或全局允许）时才加载，
防止克隆仓库自带的模板伪装系统指令。模板正文使用与 Skills 相同的
`$1` / `$@` / `${1:-default}` 参数语法；索引以 mtime 为键做热更新缓存。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from app.core import security
from app.skills.commands import substitute_arguments
from app.skills.registry import SLUG_RE, _parse_frontmatter

logger = logging.getLogger(__name__)

MAX_PROMPT_CHARS = 20_000


@dataclass(slots=True)
class PromptTemplate:
    name: str
    body: str
    source: str
    path: str
    description: str = ""


def _prompt_roots(workspace_root: Path) -> list[tuple[Path, str]]:
    """项目级优先于用户级；仓库级目录受信任门控制。"""
    roots: list[tuple[Path, str]] = []
    if security.is_repo_exec_config_trusted(workspace_root):
        roots.append((workspace_root / ".codehive" / "prompts", "project"))
    roots.append((Path.home() / ".codehive" / "prompts", "user"))
    return roots


def _load_template(path: Path, source: str) -> PromptTemplate | None:
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    meta, body = _parse_frontmatter(text)
    name = (meta.get("name") or path.stem).strip()
    if not SLUG_RE.match(name):
        return None
    return PromptTemplate(
        name=name,
        body=body[:MAX_PROMPT_CHARS],
        source=source,
        path=str(path),
        description=(meta.get("description") or "").strip(),
    )


def discover_prompts(workspace_root: Path) -> list[PromptTemplate]:
    """按名称去重，项目级覆盖用户级；结果按名称排序。"""
    found: dict[str, PromptTemplate] = {}
    for root, source in _prompt_roots(workspace_root):
        if not root.is_dir():
            continue
        try:
            entries = sorted(root.glob("*.md"))
        except OSError:
            continue
        for path in entries:
            template = _load_template(path, source)
            if template is None:
                continue
            found.setdefault(template.name.lower(), template)
    return sorted(found.values(), key=lambda item: item.name.lower())


def find_prompt(workspace_root: Path, name: str) -> PromptTemplate | None:
    """按名称查找模板，未找到返回 None。"""
    target = name.strip().lower()
    for template in discover_prompts(workspace_root):
        if template.name.lower() == target:
            return template
    return None


def render_prompt(workspace_root: Path, name: str, arguments: str = "") -> str | None:
    """加载并渲染模板；模板不存在时返回 None。"""
    template = find_prompt(workspace_root, name)
    if template is None:
        return None
    return substitute_arguments(template.body, arguments)
