"""项目与用户级技能的发现与读取。

目录约定：`.codehive/skills/<name>/SKILL.md`（也支持 `.agents/skills`）。
`.codehive` 优先于 `.agents`，项目级优先于用户级。frontmatter 解析
`name` / `description` / `allowed-tools` / `context`，其余内容原样作为技能说明。
"""

from __future__ import annotations

import logging
import os
import re
import shutil
import stat
from dataclasses import dataclass, field
from pathlib import Path

from app.core.security import PathEscapeError, resolve_within

logger = logging.getLogger(__name__)

MAX_SKILL_CHARS = 20_000
MAX_SKILL_FILE_BYTES = 256 * 1024
_SPLIT_RE = re.compile(r"[,\s]+")
SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
RESERVED_BUILTIN_COMMANDS = frozenset(
    {"plan", "计划", "memory", "remember", "pkg", "reload", "skill"}
)


def _is_link(path: Path) -> bool:
    """识别 symlink 与 Windows junction（reparse point）。"""
    if path.is_symlink():
        return True
    if os.name == "nt":
        try:
            return bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        except (OSError, AttributeError):
            return False
    return False


@dataclass(slots=True)
class Skill:
    name: str
    description: str
    body: str
    source: str
    path: str
    allowed_tools: list[str] = field(default_factory=list)
    context: str = ""  # "" | "fork"
    shadowed_by_builtin: bool = False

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
    仓库级技能受信任门控制（审计发现 9）：deny 时只加载用户 home 下的技能；
    工作区被用户标记信任（.codehive/TRUSTED）后恢复加载。
    """
    from app.agent.extensions.packages import discover_package_skill_dirs
    from app.core.security import is_repo_exec_config_trusted

    home = Path.home()
    roots: list[tuple[Path, str]] = []
    if is_repo_exec_config_trusted(workspace_root):
        roots.append((workspace_root / ".codehive" / "skills", "project"))
        roots.append((workspace_root / ".agents" / "skills", "project"))
    roots.append((home / ".codehive" / "skills", "user"))
    roots.append((home / ".agents" / "skills", "user"))
    # 已安装且受信任包内的技能作为补充来源放在末尾（同名不覆盖显式项目/用户技能）。
    for pkg_skill_dir, pkg_src in discover_package_skill_dirs(workspace_root):
        roots.append((pkg_skill_dir, pkg_src))
    return roots


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    cleaned_text = text.lstrip("\ufeff")
    if not cleaned_text.startswith("---"):
        return {}, cleaned_text
    lines = cleaned_text.splitlines()
    meta: dict[str, str] = {}
    list_items: dict[str, list[str]] = {}
    last_key: str | None = None
    end = None
    for index in range(1, len(lines)):
        line = lines[index]
        if line.strip() == "---":
            end = index
            break
        if last_key is not None and re.match(r"^\s*-\s+(.+)$", line):
            item_val = re.match(r"^\s*-\s+(.+)$", line).group(1).strip().strip('"').strip("'")  # type: ignore[union-attr]
            if item_val:
                list_items.setdefault(last_key, []).append(item_val)
            continue
        if ":" in line:
            key, value = line.split(":", 1)
            norm_key = key.strip()
            last_key = norm_key
            norm_val = value.strip().strip('"').strip("'")
            meta[norm_key] = norm_val
        elif line.strip():
            last_key = None
    for k, vals in list_items.items():
        if vals:
            existing = meta.get(k, "").strip()
            joined = ", ".join(vals)
            meta[k] = f"{existing}, {joined}".strip(", ") if existing else joined
    if end is None:
        return {}, cleaned_text
    return meta, "\n".join(lines[end + 1 :]).strip()


def _split_list(value: str) -> list[str]:
    """`Read, Grep`、`[Read, Grep]`、`Read Grep` 都接受。"""
    cleaned = value.strip().strip("[]")
    return [item for item in _SPLIT_RE.split(cleaned) if item]


def _load_skill(skill_md: Path, source: str, *, root: Path | None = None) -> Skill | None:
    if _is_link(skill_md.parent) or _is_link(skill_md):
        return None
    if root is not None:
        try:
            skill_md = resolve_within(root, skill_md)
        except (PathEscapeError, OSError, ValueError):
            return None
    try:
        if skill_md.stat().st_size > MAX_SKILL_FILE_BYTES:
            return None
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
        shadowed_by_builtin=(name.strip().lower() in RESERVED_BUILTIN_COMMANDS),
    )


def _has_skill_root_symlink(root: Path) -> bool:
    """在解析前检查技能根目录及其 `.codehive` / `.agents` / `packages` 祖先是否存在软链。"""
    if _is_link(root) or _is_link(root.parent):
        return True
    packages_dir = root.parent.parent
    if packages_dir.name == "packages":
        if _is_link(packages_dir) or _is_link(packages_dir.parent):
            return True
    return False


def discover_skills(workspace_root: Path) -> list[Skill]:
    """按名称去重，项目级覆盖用户级；对与内置命令同名的技能记录告警诊断。"""
    found: dict[str, Skill] = {}
    for root, source in _skill_roots(workspace_root):
        if _has_skill_root_symlink(root) or not root.is_dir():
            continue
        try:
            resolved_root = root.resolve()
            entries = sorted(resolved_root.iterdir())
        except OSError:
            continue
        for entry in entries:
            if _is_link(entry) or not entry.is_dir():
                continue
            skill_md = entry / "SKILL.md"
            if _is_link(skill_md) or not skill_md.is_file():
                continue
            skill = _load_skill(skill_md, source, root=resolved_root)
            if skill is None:
                continue
            if skill.shadowed_by_builtin:
                logger.warning(
                    "skill '%s' conflicts with built-in command; invoke via '/skill:%s' (%s)",
                    skill.name,
                    skill.name,
                    skill.path,
                )
            key = skill.name.lower()
            if key not in found:
                found[key] = skill
    return sorted(found.values(), key=lambda item: item.name.lower())


def find_skill(workspace_root: Path, name: str) -> Skill | None:
    target = name.strip().lower()
    for skill in discover_skills(workspace_root):
        if skill.name.lower() == target:
            return skill
    return None


def skill_dir(workspace_root: Path, name: str) -> Path:
    """项目级技能目录（`.codehive/skills/<name>`）；名字不合法时报错。"""
    if not SLUG_RE.match(name.strip()):
        raise ValueError("技能名只能包含字母、数字、点、下划线和短横线")
    return workspace_root / ".codehive" / "skills" / name.strip()


def write_project_skill(
    workspace_root: Path,
    *,
    name: str,
    description: str = "",
    body: str = "",
    allowed_tools: list[str] | None = None,
    context: str = "",
    content: str = "",
    overwrite: bool = False,
) -> Path:
    """写入（或覆盖）项目技能；返回 SKILL.md 路径。

    `content` 非空时按完整 SKILL.md 原样保存，否则用字段拼 frontmatter。
    """
    folder = skill_dir(workspace_root, name)
    path = folder / "SKILL.md"
    if path.exists() and not overwrite:
        raise FileExistsError(f"技能已存在：{name}")
    if content.strip():
        text = content if content.endswith("\n") else content + "\n"
    else:
        lines = ["---", f"name: {name.strip()}"]
        if description.strip():
            lines.append(f"description: {description.strip()}")
        if allowed_tools:
            lines.append(f"allowed-tools: [{', '.join(allowed_tools)}]")
        if context.strip() in {"fork"}:
            lines.append("context: fork")
        lines.extend(["---", "", body.strip(), ""])
        text = "\n".join(lines)
    folder.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def delete_project_skill(workspace_root: Path, name: str) -> Path:
    """删除项目级技能目录；只允许 `.codehive/skills/<name>`。"""
    folder = skill_dir(workspace_root, name)
    base = (workspace_root / ".codehive" / "skills").resolve()
    if folder.resolve().parent != base:
        raise ValueError("技能目录越界")
    if not (folder / "SKILL.md").is_file():
        raise FileNotFoundError(f"技能不存在：{name}")
    shutil.rmtree(folder)
    return folder
