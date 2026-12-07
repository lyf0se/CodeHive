"""独立 Prompt Templates（`prompts/*.md`）的发现与渲染。

与 Skills 一样遵循「用户级 + 项目级、项目级覆盖用户级」与仓库信任门：
项目级模板只有工作区被标记信任（`.codehive/TRUSTED` 或全局允许）时才加载，
防止克隆仓库自带的模板伪装系统指令。模板正文使用与 Skills 相同的
`$1` / `$@` / `${1:-default}` 参数语法；索引以 mtime 为键做热更新缓存。
"""

from __future__ import annotations

import logging
import os
import stat
from dataclasses import dataclass
from pathlib import Path

from app.agent.pipeline import ToolDeclaration, collect_tool_declarations
from app.agent.tools.base import ToolRegistry
from app.core import security
from app.core.security import (
    IGNORED_SUFFIXES,
    PathEscapeError,
    is_binary_bytes,
    is_sensitive_relative_path,
    resolve_within,
)
from app.skills.commands import substitute_arguments
from app.skills.registry import SLUG_RE, _parse_frontmatter

logger = logging.getLogger(__name__)

MAX_PROMPT_CHARS = 20_000
MAX_PROMPT_FILE_BYTES = 256 * 1024  # 单文件读取上限，防止超大文件全量进内存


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


def _is_link(path: Path) -> bool:
    """识别 symlink 与 Windows junction（后者 is_symlink() 为 False）。"""
    if path.is_symlink():
        return True
    if os.name == "nt":
        try:
            return bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        except (OSError, AttributeError):
            return False
    return False


def _is_sensitive_name(name: str) -> bool:
    """敏感文件名（.env 等）与密钥/二进制后缀一律不作为模板加载。"""
    lowered = name.lower()
    return is_sensitive_relative_path(name) or any(
        lowered.endswith(suffix) for suffix in IGNORED_SUFFIXES
    )


def _load_template(path: Path, source: str) -> PromptTemplate | None:
    # 文件本身不得是 symlink/junction，防止指向工作区外的敏感文件。
    if _is_link(path) or _is_sensitive_name(path.name):
        return None
    try:
        # 读前先查体积，避免超大文件全量进内存。
        if path.stat().st_size > MAX_PROMPT_FILE_BYTES:
            return None
        raw = path.read_bytes()
    except OSError:
        return None
    if is_binary_bytes(raw):
        return None
    text = raw.decode("utf-8", errors="replace")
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
        # 配置目录与模板目录本身都不得是 symlink/junction，防止整目录逃逸。
        if _is_link(root.parent) or _is_link(root):
            continue
        if source == "project":
            # 解析符号链接后仍须落在工作区内，否则视为越界。
            try:
                root = resolve_within(workspace_root, root)
            except (PathEscapeError, OSError, ValueError):
                continue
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


TOOL_PROMPT_HEADER = "## 可用工具"


def _render_tool_line(declaration: ToolDeclaration, *, include_guidelines: bool) -> list[str]:
    snippet = declaration.snippet.strip() or declaration.name
    lines = [f"- `{declaration.name}`：{snippet}"]
    if include_guidelines:
        for guideline in declaration.guidelines:
            text = str(guideline or "").strip()
            if text:
                lines.append(f"  - {text}")
    return lines


def build_tool_prompt_section(
    registry: ToolRegistry,
    allowed_tools: list[str] | tuple[str, ...] | None = None,
    *,
    include_guidelines: bool = True,
) -> str:
    """按当前生效工具集组装工具段落；未启用的工具不会出现在提示中。

    工具按名称升序输出，保证同一工具集生成完全一致的前缀文本，利于 Prompt Cache。
    """
    declarations = collect_tool_declarations(registry, allowed_tools)
    if not declarations:
        return ""
    lines = [
        TOOL_PROMPT_HEADER,
        "以下仅列出当前会话已启用的工具；参数与返回值以实际工具 schema 为准。",
        "",
    ]
    for declaration in declarations:
        lines.extend(_render_tool_line(declaration, include_guidelines=include_guidelines))
    return "\n".join(lines)


def strip_tool_prompt_section(prompt: str, *, header: str = TOOL_PROMPT_HEADER) -> str:
    """移除提示末尾已追加的工具段落，便于工具集变化时原地重建而非重复拼接。"""
    text = str(prompt or "")
    idx = text.find(header)
    if idx < 0:
        return text
    if idx == 0:
        return ""
    return text[:idx].rstrip()


def compose_system_prompt(
    base_prompt: str,
    registry: ToolRegistry,
    allowed_tools: list[str] | tuple[str, ...] | None = None,
    *,
    include_guidelines: bool = True,
) -> str:
    """在基础系统提示末尾追加生效工具段落，不改变前缀内容。"""
    base = strip_tool_prompt_section(base_prompt)
    section = build_tool_prompt_section(
        registry, allowed_tools, include_guidelines=include_guidelines
    )
    if not section:
        return base.rstrip()
    if not base.strip():
        return section
    return f"{base.rstrip()}\n\n{section}"
