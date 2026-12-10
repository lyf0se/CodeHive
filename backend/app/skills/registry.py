"""项目与用户级技能的发现与读取。

目录约定：`.codehive/skills/<name>/SKILL.md`（也支持 `.agents/skills`）。
`.codehive` 优先于 `.agents`，项目级优先于用户级。frontmatter 解析
`name` / `description` / `allowed-tools` / `context`，其余内容原样作为技能说明。
"""

from __future__ import annotations

import hashlib
import logging
import re
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from app.core.security import PathEscapeError, is_link as _is_link, resolve_within

logger = logging.getLogger(__name__)

MAX_SKILL_CHARS = 20_000
MAX_SKILL_FILE_BYTES = 256 * 1024
_SPLIT_RE = re.compile(r"[,\s]+")
_BLOCK_SCALAR_RE = re.compile(r"^[>|][+-]?\d*$")
_LIST_ITEM_RE = re.compile(r"^\s*-\s+(.+)$")
SLUG_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}$")
RESERVED_BUILTIN_COMMANDS = frozenset(
    {"plan", "计划", "memory", "remember", "pkg", "reload", "skill"}
)
BUILTIN_SKILLS_DIR = Path(__file__).resolve().parent / "builtin"
# SKILL.md 解析结果缓存：键为（路径, 来源, 内容摘要）。用内容摘要而非 mtime，
# 因为 Windows 上同尺寸文件连续写入时 mtime+size 有约 60% 概率与上次相同。
# Skill 实例全程只读（调用方从不改字段），可安全共享。
_PARSED_SKILLS: dict[tuple[str, str, bytes], "Skill"] = {}
_PARSED_SKILLS_MAX = 512
# 技能根目录的条目列表缓存：键为目录路径，值为（目录 mtime_ns, 条目名元组）。
_SKILL_DIR_ENTRIES: dict[str, tuple[int, tuple[str, ...]]] = {}
_SKILL_DIR_ENTRIES_MAX = 256
# 单个技能根目录的扫描结果缓存：键为目录路径，
# 值为（目录 mtime_ns, 来源, [(SKILL.md 路径, (mtime_ns, size))]）。
_SKILL_ROOTS_CACHE: dict[str, tuple[int, str, tuple[tuple[Path, tuple[int, int]], ...]]] = {}
_SKILL_ROOTS_CACHE_MAX = 64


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
    """四层优先级：工作区（project） > 用户（user） > 受信任扩展包 > 全局内置（builtin）。

    技能统一放在 `skills/<name>/SKILL.md`；AGENT.md 只用于约束模型的规则。
    仓库级技能受信任门控制（审计发现 9）：deny 时只加载用户 home 与系统内置技能；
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
    # 已安装且受信任包内的技能、系统全局内置技能作为补充来源放在末尾（同名不覆盖项目/用户技能）。
    for pkg_skill_dir, pkg_src in discover_package_skill_dirs(workspace_root):
        roots.append((pkg_skill_dir, pkg_src))
    roots.append((BUILTIN_SKILLS_DIR, "builtin"))
    return roots


def _yaml_loader():
    """返回可用的 YAML 加载器类；优先 C 扩展（快约一倍），缺失时回退纯 Python。

    两者抛出的异常同为 ``yaml.YAMLError`` 子类，解析结果一致，因此可安全替换。
    """
    import yaml  # type: ignore[import-untyped]

    return getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def _parse_frontmatter_yaml(frontmatter_text: str) -> dict[str, str] | None:
    """优先使用 PyYAML 解析标准 frontmatter，失败时交由兜底解析器处理。"""
    if not frontmatter_text.strip():
        return {}
    try:
        import yaml  # type: ignore[import-untyped]
    except ImportError:
        return None
    try:
        loaded = yaml.load(frontmatter_text, Loader=_yaml_loader())
    except yaml.YAMLError:
        return None
    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        return None
    meta: dict[str, str] = {}
    for key, val in loaded.items():
        norm_key = str(key).strip()
        if not norm_key or val is None or isinstance(val, dict):
            continue
        if isinstance(val, str):
            meta[norm_key] = val.strip()
        elif isinstance(val, list):
            parts = [str(item).strip() for item in val if item is not None and str(item).strip()]
            meta[norm_key] = ", ".join(parts)
        elif isinstance(val, (bool, int, float)):
            meta[norm_key] = str(val)
    return meta


def _fold_block_lines(raw_lines: list[str], *, folded: bool) -> str:
    """去除公共缩进，按 YAML 折叠（`>`）或字面（`|`）模式拼接块标量文本。"""
    non_empty_indents = [len(line) - len(line.lstrip()) for line in raw_lines if line.strip()]
    min_indent = min(non_empty_indents, default=0)
    normalized = [line[min_indent:] if line.strip() else "" for line in raw_lines]
    while normalized and not normalized[0]:
        normalized.pop(0)
    while normalized and not normalized[-1]:
        normalized.pop()
    if not normalized:
        return ""
    if not folded:
        return "\n".join(normalized).strip()

    paragraphs: list[str] = []
    current: list[str] = []
    for line in normalized:
        if not line.strip():
            if current:
                paragraphs.append(" ".join(current))
                current = []
        else:
            current.append(line.strip())
    if current:
        paragraphs.append(" ".join(current))
    return "\n".join(paragraphs).strip()


def _parse_frontmatter_fallback(frontmatter_lines: list[str]) -> dict[str, str]:
    """当 PyYAML 遇到非标准语法报错时的增强兜底解析器（支持块标量与顶层键值）。"""
    meta: dict[str, str] = {}
    list_items: dict[str, list[str]] = {}
    last_key: str | None = None
    index = 0
    total = len(frontmatter_lines)
    while index < total:
        line = frontmatter_lines[index]
        if last_key is not None:
            list_match = _LIST_ITEM_RE.match(line)
            if list_match:
                item_val = list_match.group(1).strip().strip('"').strip("'")
                if item_val:
                    list_items.setdefault(last_key, []).append(item_val)
                index += 1
                continue
        if line and not line[0].isspace() and ":" in line:
            key, raw_value = line.split(":", 1)
            norm_key = key.strip()
            val_trimmed = raw_value.strip()
            if _BLOCK_SCALAR_RE.match(val_trimmed):
                block_lines: list[str] = []
                next_idx = index + 1
                while next_idx < total:
                    sub = frontmatter_lines[next_idx]
                    if not sub.strip() or sub[0].isspace():
                        block_lines.append(sub)
                        next_idx += 1
                    else:
                        break
                meta[norm_key] = _fold_block_lines(block_lines, folded=val_trimmed.startswith(">"))
                last_key = None
                index = next_idx
                continue
            last_key = norm_key
            meta[norm_key] = val_trimmed.strip('"').strip("'")
        elif line.strip() and not line[0].isspace():
            last_key = None
        index += 1
    for key, vals in list_items.items():
        if vals:
            existing = meta.get(key, "").strip()
            joined = ", ".join(vals)
            meta[key] = f"{existing}, {joined}".strip(", ") if existing else joined
    return meta


def _parse_frontmatter(text: str) -> tuple[dict[str, str], str]:
    cleaned_text = text.lstrip("\ufeff")
    lines = cleaned_text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, cleaned_text
    end = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end = index
            break
    if end is None:
        return {}, cleaned_text
    fm_lines = lines[1:end]
    meta = _parse_frontmatter_yaml("\n".join(fm_lines))
    if meta is None:
        meta = _parse_frontmatter_fallback(fm_lines)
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
        raw = skill_md.read_bytes()
    except OSError:
        return None
    return _skill_from_bytes(raw, source, skill_md)


def _skill_from_bytes(raw: bytes, source: str, skill_md: Path) -> Skill | None:
    """由 SKILL.md 原始字节构造技能；解析结果按内容摘要缓存。"""
    digest = hashlib.blake2b(raw, digest_size=16).digest()
    key = (str(skill_md), source, digest)
    cached = _PARSED_SKILLS.get(key)
    if cached is not None:
        return cached
    text = raw.decode("utf-8", errors="replace")
    meta, body = _parse_frontmatter(text)
    name = (meta.get("name") or skill_md.parent.name).strip()
    if not name:
        return None
    allowed = meta.get("allowed-tools") or meta.get("allowed_tools") or ""
    context = (meta.get("context") or "").strip().lower()
    skill = Skill(
        name=name,
        description=(meta.get("description") or "").strip(),
        body=body[:MAX_SKILL_CHARS],
        source=source,
        path=str(skill_md),
        allowed_tools=_split_list(allowed),
        context="fork" if context == "fork" else "",
        shadowed_by_builtin=(name.strip().lower() in RESERVED_BUILTIN_COMMANDS),
    )
    if len(_PARSED_SKILLS) >= _PARSED_SKILLS_MAX:
        _PARSED_SKILLS.clear()
    _PARSED_SKILLS[key] = skill
    return skill


def _has_skill_root_symlink(root: Path) -> bool:
    """在解析前检查技能根目录及其 `.codehive` / `.agents` / `packages` 祖先是否存在软链。"""
    if _is_link(root) or _is_link(root.parent):
        return True
    packages_dir = root.parent.parent
    if packages_dir.name == "packages":
        if _is_link(packages_dir) or _is_link(packages_dir.parent):
            return True
    return False


def _skill_dir_entry_names(resolved_root: Path) -> tuple[str, ...] | None:
    """列出技能根目录下的条目名；目录 mtime 未变时复用上一次的结果。"""
    key = str(resolved_root)
    try:
        mtime_ns = resolved_root.stat().st_mtime_ns
    except OSError:
        return None
    cached = _SKILL_DIR_ENTRIES.get(key)
    if cached is not None and cached[0] == mtime_ns:
        return cached[1]
    try:
        names = tuple(sorted(entry.name for entry in resolved_root.iterdir()))
    except OSError:
        return None
    if len(_SKILL_DIR_ENTRIES) >= _SKILL_DIR_ENTRIES_MAX:
        _SKILL_DIR_ENTRIES.clear()
    _SKILL_DIR_ENTRIES[key] = (mtime_ns, names)
    return names


def _scan_skill_root(resolved_root: Path, source: str) -> list[Skill]:
    """扫描一个技能根目录，返回其中可加载的技能（已按目录名排序）。

    结果按「目录 mtime + 每个 SKILL.md 的 (mtime_ns, size)」缓存；校验只需 stat，
    不重读文件、不重做 realpath。命中后仍会重新读字节并按内容摘要取解析结果，
    因此文件内容变化（即使 mtime 未变）也一定能被看到。
    """
    key = str(resolved_root)
    try:
        dir_mtime_ns = resolved_root.stat().st_mtime_ns
    except OSError:
        return []
    cached = _SKILL_ROOTS_CACHE.get(key)
    if cached is not None and cached[0] == dir_mtime_ns and cached[1] == source:
        skills: list[Skill] = []
        for skill_md, stamp in cached[2]:
            try:
                st = skill_md.stat()
            except OSError:
                return _scan_skill_root_uncached(resolved_root, source, key, dir_mtime_ns)
            if (st.st_mtime_ns, st.st_size) != stamp:
                return _scan_skill_root_uncached(resolved_root, source, key, dir_mtime_ns)
            skill = _skill_from_file(skill_md, source)
            if skill is not None:
                skills.append(skill)
        return skills
    return _scan_skill_root_uncached(resolved_root, source, key, dir_mtime_ns)


def _skill_from_file(skill_md: Path, source: str) -> Skill | None:
    """读取并解析已通过安全检查的 SKILL.md（不做 realpath，由调用方保证路径可信）。"""
    try:
        if skill_md.stat().st_size > MAX_SKILL_FILE_BYTES:
            return None
        raw = skill_md.read_bytes()
    except OSError:
        return None
    return _skill_from_bytes(raw, source, skill_md)


def _scan_skill_root_uncached(
    resolved_root: Path, source: str, key: str, dir_mtime_ns: int
) -> list[Skill]:
    skills: list[Skill] = []
    stamps: list[tuple[Path, tuple[int, int]]] = []
    entry_names = _skill_dir_entry_names(resolved_root)
    if entry_names is None:
        return skills
    # 用户全局技能目录（~/.agents/skills、~/.codehive/skills）常通过软链或 Windows Junction
    # 安装工具技能（如 ego-browser / npx skills）；仅对 user 来源放行一级技能目录链接，
    # 项目级（project）与受信任包仍严格禁用任何软链越界。
    allow_dir_link = source == "user"
    for name in entry_names:
        entry = resolved_root / name
        if _is_link(entry):
            if not allow_dir_link:
                continue
            try:
                resolved_entry = entry.resolve(strict=True)
            except OSError:
                continue
            if not resolved_entry.is_dir():
                continue
            skill_md = resolved_entry / "SKILL.md"
            if _is_link(skill_md) or not skill_md.is_file():
                continue
            try:
                skill_md = resolve_within(resolved_entry, skill_md)
            except (PathEscapeError, OSError, ValueError):
                continue
        else:
            if not entry.is_dir():
                continue
            skill_md = entry / "SKILL.md"
            if _is_link(skill_md) or not skill_md.is_file():
                continue
            try:
                skill_md = resolve_within(resolved_root, skill_md)
            except (PathEscapeError, OSError, ValueError):
                continue
        try:
            st = skill_md.stat()
        except OSError:
            continue
        skill = _skill_from_file(skill_md, source)
        if skill is None:
            continue
        stamps.append((skill_md, (st.st_mtime_ns, st.st_size)))
        skills.append(skill)
    if len(_SKILL_ROOTS_CACHE) >= _SKILL_ROOTS_CACHE_MAX:
        _SKILL_ROOTS_CACHE.clear()
    _SKILL_ROOTS_CACHE[key] = (dir_mtime_ns, source, tuple(stamps))
    return skills


def discover_skills(workspace_root: Path) -> list[Skill]:
    """按名称去重，项目级覆盖用户级；对与内置命令同名的技能记录告警诊断。"""
    found: dict[str, Skill] = {}
    for root, source in _skill_roots(workspace_root):
        if _has_skill_root_symlink(root) or not root.is_dir():
            continue
        try:
            resolved_root = root.resolve()
        except OSError:
            continue
        for skill in _scan_skill_root(resolved_root, source):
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
