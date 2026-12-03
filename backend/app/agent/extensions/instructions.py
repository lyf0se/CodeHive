"""分层 Agent 指令与系统提示覆写（审计 #15）。

指令文件发现（从宽到具体，后者追加在后者之后）：

1. ``~/.codehive/``（全局，始终加载）；
2. 工作区根、``.agents/``、``.codehive/``；
3. 工作区根之上的祖先目录（仅在仓库受信任时，最多向上 8 层；与 Pi 一致，
   更外层先注入；Worktree 会话按主仓 ``trust_root`` 计算祖先，避免注入
   工作区所在临时目录/用户目录的无关指令文件）；
4. 从工作区根到当前聚焦文件所在目录的每一层（仅限工作区内）。

每个目录按以下优先级只取一个文件，且大小写不敏感（兼容 ``AGENTS.MD`` /
``CLAUDE.MD`` 等变体）::

    AGENTS.override.md > AGENT.override.md > AGENTS.md > CLAUDE.md > AGENT.md

其中 ``AGENT.override.md`` / ``AGENT.md`` 是 CodeHive 既有命名，保持向后兼容；
现代覆盖文件 ``AGENTS.override.md`` 与旧覆盖文件处于同一目录时，前者优先。

4. 受信任工作区的 ``.codehive/settings.json``（与全局 settings 深合并）可通过
   ``instructions.files`` 追加额外指令文件（相对工作区根，越界/敏感路径忽略）。

系统提示：

- ``~/.codehive/SYSTEM.md`` 或（受信任时）``<workspace>/.codehive/SYSTEM.md``
  替换基础系统提示；
- 同目录 ``APPEND_SYSTEM.md`` 追加到系统提示末尾。

信任门（与 hooks/mcp/skills 一致）：工作区内的指令、系统提示与 settings 只有在
``is_repo_exec_config_trusted`` 通过时才读取；未信任工作区只加载全局层。项目文件
统一经 ``resolve_within`` 限制在工作区内，避免符号链接逃逸。单文件与合计上限
32 KiB（与 Codex ``project_doc_max_bytes`` 默认值一致）。
"""

from __future__ import annotations

import os
import stat
from dataclasses import dataclass
from pathlib import Path

from app.core.project_settings import load_layered_settings
from app.core.security import (
    IGNORED_SUFFIXES,
    PathEscapeError,
    is_binary_bytes,
    is_repo_exec_config_trusted,
    is_sensitive_relative_path,
    redact_secrets,
    resolve_within,
)

MAX_TOTAL_CHARS = 32 * 1024
MAX_INSTRUCTION_FILE_BYTES = 256 * 1024  # 单文件读取上限（S2-P1-8）
MAX_SETTINGS_INSTRUCTION_FILES = 32
MAX_ANCESTOR_DEPTH = 8
CONFIG_DIR_NAME = ".codehive"
SYSTEM_NAME = "SYSTEM.md"
APPEND_SYSTEM_NAME = "APPEND_SYSTEM.md"
SCOPE_LABELS = {
    "global": "全局",
    "ancestor": "祖先",
    "project": "项目",
    "nested": "局部",
    "settings": "设置",
}

# 每个目录的候选文件名（小写），按优先级从高到低；匹配时大小写不敏感。
CANDIDATE_NAMES: tuple[str, ...] = (
    "agents.override.md",
    "agent.override.md",
    "agents.md",
    "claude.md",
    "agent.md",
)
# 兼容旧代码的别名。
OVERRIDE_NAME = "AGENT.override.md"
DEFAULT_NAME = "AGENT.md"


@dataclass(slots=True)
class InstructionFile:
    text: str
    path: str
    scope: str  # global | project | nested | settings


@dataclass(slots=True)
class AgentInstructions:
    files: list[InstructionFile]

    @property
    def project(self) -> InstructionFile | None:
        for item in reversed(self.files):
            if item.scope == "project":
                return item
        return None

    @property
    def global_(self) -> InstructionFile | None:
        for item in self.files:
            if item.scope == "global":
                return item
        return None


@dataclass(slots=True)
class SystemPromptLayers:
    """SYSTEM.md 替换层与 APPEND_SYSTEM.md 追加层（各取一个文件）。"""

    system: InstructionFile | None = None
    append: InstructionFile | None = None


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


def _read(path: Path, scope: str, *, root: Path | None = None) -> InstructionFile | None:
    if root is not None:
        try:
            path = resolve_within(root, path)
        except (PathEscapeError, OSError, ValueError):
            return None
    # 祖先/全局层无 root 约束：必须显式拒绝符号链接（含 Windows junction），
    # 防止 AGENTS.md -> ~/.ssh/id_rsa 被读进 Prompt 或 API 明文返回（S2-P1-7）。
    if _is_link(path):
        return None
    if not path.is_file():
        return None
    try:
        # 读前先查体积，避免超大文件全量进内存（S2-P1-8）。
        if path.stat().st_size > MAX_INSTRUCTION_FILE_BYTES:
            return None
        raw = path.read_bytes()
        if is_binary_bytes(raw):
            return None
        text = raw.decode("utf-8", errors="replace").strip()
    except OSError:
        return None
    return InstructionFile(text=text, path=str(path), scope=scope) if text else None


def _find_case_insensitive(directory: Path, name: str) -> Path | None:
    """按小写名查找文件：优先精确名，其次任意大小写变体（确定性排序）。"""
    exact = directory / name
    if exact.is_file():
        return exact
    try:
        entries = sorted(directory.iterdir(), key=lambda item: item.name)
    except OSError:
        return None
    for entry in entries:
        if entry.name.lower() == name and entry.is_file():
            return entry
    return None


def _pick(directory: Path, scope: str, *, root: Path | None = None) -> InstructionFile | None:
    """一个目录只取一个文件，按 CANDIDATE_NAMES 优先级返回首个可读文件。"""
    for name in CANDIDATE_NAMES:
        path = _find_case_insensitive(directory, name)
        if path is not None:
            item = _read(path, scope, root=root)
            if item is not None:
                return item
    return None


def ancestor_directories(root: Path, *, max_depth: int = MAX_ANCESTOR_DEPTH) -> list[Path]:
    """工作区根之上的祖先目录，从最外层到最近层（不含文件系统根）。

    仅在仓库执行配置受信任时由调用方使用；限制深度以避免异常挂载路径导致
    向上遍历过深。
    """
    try:
        current = Path(root).expanduser().resolve().parent
    except OSError:
        return []
    directories: list[Path] = []
    for _ in range(max(0, max_depth)):
        if current == current.parent:
            break
        directories.append(current)
        current = current.parent
    directories.reverse()
    return directories


def nested_directories(root: Path, focus: str | None) -> list[Path]:
    """从工作区根到 focus 所在目录的中间目录（不含根本身）。

    focus 是相对工作区根的文件或目录路径；越界或不存在时返回空列表，
    按目录是否带后缀判断它是文件还是目录。
    """
    if not focus:
        return []
    try:
        base_root = resolve_within(root, ".")
        target = resolve_within(root, focus)
    except (PathEscapeError, OSError, ValueError):
        # 非法 focus（越界/嵌入 NUL/超长路径等）只应返回空列表，
        # 不能把 500 抛给调用方。
        return []
    if target == base_root:
        return []
    if not target.is_dir() and not target.exists() and Path(focus).suffix:
        target = target.parent
    elif target.is_file():
        target = target.parent

    directories: list[Path] = []
    current = target
    while current != base_root and base_root in current.parents:
        # 根下的 .codehive / .agents 已经按项目级读过一次，避免重复注入。
        if not (current.parent == base_root and current.name in {CONFIG_DIR_NAME, ".agents"}):
            directories.append(current)
        current = current.parent
    directories.reverse()
    return directories


def _settings_instruction_files(
    root: Path,
    *,
    trust_root: Path,
    trusted: bool,
    seen: set[str],
) -> list[InstructionFile]:
    """读取 settings ``instructions.files`` 追加的额外指令文件（仅受信任工作区）。

    ``trust_root`` 只用于信任判定（Worktree 会话传主仓根）；settings 读取路径与
    指令文件相对路径仍基于 ``root``（Worktree 路径本身）。
    """
    if not trusted:
        return []
    settings = load_layered_settings(root, trust_root=trust_root)
    node = settings.data.get("instructions")
    raw_files = node.get("files") if isinstance(node, dict) else None
    if not isinstance(raw_files, list):
        return []
    items: list[InstructionFile] = []
    for raw in raw_files[:MAX_SETTINGS_INSTRUCTION_FILES]:
        if not isinstance(raw, str) or not raw.strip():
            continue
        try:
            path = resolve_within(root, raw.strip())
            rel = path.relative_to(root.resolve()).as_posix()
        except (PathEscapeError, OSError, ValueError):
            continue
        # 敏感路径、密钥后缀（.pem/.key/.p12/.jks 等）与硬编码忽略目录
        # （.env/.git 等）绝不作为指令注入（S2-P1-7）。
        if is_sensitive_relative_path(rel) or any(
            rel.lower().endswith(suffix) for suffix in IGNORED_SUFFIXES
        ):
            continue
        key = str(path)
        if key in seen:
            continue
        item = _read(path, "settings", root=root)
        if item is None:
            continue
        item.text = redact_secrets(item.text)
        if not item.text:
            continue
        seen.add(key)
        items.append(item)
    return items


def load_instructions(
    root: Path, focus: str | None = None, *, trust_root: Path | None = None
) -> AgentInstructions:
    root = Path(root)
    home = Path.home()
    # Worktree 会话按主仓 trust_root 判定信任，否则 worktree 路径无法命中信任标记。
    trust_path = Path(trust_root) if trust_root is not None else root
    trusted = is_repo_exec_config_trusted(trust_path)
    global_dir = home / CONFIG_DIR_NAME
    # 全局配置目录本身若是 symlink/junction，可能整体指向敏感目录，直接跳过（R3-4）。
    candidates: list[InstructionFile | None] = [
        None if _is_link(global_dir) else _pick(global_dir, "global"),
    ]
    # 仓库级指令受信任门控制：未信任的工作区只注入用户全局文件。
    if trusted:
        # Worktree 可能位于 %TEMP% 或用户目录之下，按 worktree 路径向上扫描会把
        # 与项目无关的父目录 AGENTS.md/CLAUDE.md 注入进来；祖先层从主仓信任根
        # 计算（非 Worktree 时 trust_path 即 root），与直接打开主仓时保持一致。
        candidates.extend(_pick(item, "ancestor") for item in ancestor_directories(trust_path))
        candidates.extend(
            [
                _pick(root, "project", root=root),
                _pick(root / ".agents", "project", root=root),
                _pick(root / CONFIG_DIR_NAME, "project", root=root),
            ]
        )
        candidates.extend(
            _pick(item, "nested", root=root) for item in nested_directories(root, focus)
        )
        candidates.extend(
            _settings_instruction_files(root, trust_root=trust_path, trusted=trusted, seen=set())
        )

    files: list[InstructionFile] = []
    remaining = MAX_TOTAL_CHARS
    seen_paths: set[str] = set()
    for item in candidates:
        if item is None or remaining <= 0:
            continue
        if item.path in seen_paths:
            continue
        item.text = item.text[:remaining]
        remaining -= len(item.text)
        seen_paths.add(item.path)
        files.append(item)
    return AgentInstructions(files=files)


def _pick_system_file(directory: Path, name: str, *, root: Path) -> InstructionFile | None:
    return _read(directory / name, "project", root=root)


def load_system_prompt_layers(root: Path, *, trust_root: Path | None = None) -> SystemPromptLayers:
    """加载 SYSTEM.md / APPEND_SYSTEM.md：受信任项目优先，否则回退全局。

    Worktree 会话的 ``root`` 是 worktree 路径，而信任标记登记在主工作区；
    ``trust_root`` 显式指定信任判定用的主仓根目录。
    两层合计遵守 ``MAX_TOTAL_CHARS``（32 KiB）总上限，防止大文件耗尽上下文（S2-P1-8）。
    """
    root = Path(root)
    home = Path.home()
    trusted = is_repo_exec_config_trusted(Path(trust_root) if trust_root is not None else root)
    project_dir = root / CONFIG_DIR_NAME
    global_dir = home / CONFIG_DIR_NAME
    # 全局目录本身被替换为 symlink/junction 时跳过全局层（R3-4）。
    global_dir_safe = not _is_link(global_dir)

    system: InstructionFile | None = None
    append: InstructionFile | None = None
    if trusted:
        system = _pick_system_file(project_dir, SYSTEM_NAME, root=root)
        append = _pick_system_file(project_dir, APPEND_SYSTEM_NAME, root=root)
    if system is None and global_dir_safe:
        system = _read(global_dir / SYSTEM_NAME, "global")
    if append is None and global_dir_safe:
        append = _read(global_dir / APPEND_SYSTEM_NAME, "global")

    remaining = MAX_TOTAL_CHARS
    if system is not None:
        system.text = system.text[:remaining]
        remaining -= len(system.text)
    if append is not None:
        append.text = append.text[:remaining]
        # 系统层已占满上限时追加层被裁为空，应视为不存在（R3-3）。
        if not append.text:
            append = None
    return SystemPromptLayers(system=system, append=append)


def apply_system_prompt_layers(
    root: Path, base_prompt: str, *, trust_root: Path | None = None
) -> str:
    """应用 SYSTEM.md 替换与 APPEND_SYSTEM.md 追加；无文件时原样返回。

    Worktree 会话通过 ``trust_root`` 指定信任判定用的主仓根目录；
    总长度受 ``MAX_TOTAL_CHARS`` 约束，超限部分不再注入模型上下文。
    """
    layers = load_system_prompt_layers(root, trust_root=trust_root)
    # 没有任何 SYSTEM.md / APPEND_SYSTEM.md 时原样返回基础提示，
    # 不得对调用方传入的系统提示做静默截断（R3-3）。
    if layers.system is None and layers.append is None:
        return base_prompt
    prompt = layers.system.text if layers.system is not None else base_prompt
    if layers.append is not None:
        combined = f"{prompt}\n\n{layers.append.text}" if prompt else layers.append.text
    else:
        combined = prompt
    return combined[:MAX_TOTAL_CHARS]


def render_instructions(
    root: Path, focus: str | None = None, *, trust_root: Path | None = None
) -> str:
    data = load_instructions(root, focus, trust_root=trust_root)
    return "\n\n".join(
        f"{SCOPE_LABELS.get(item.scope, '项目')}约定（{item.path}）：\n{item.text}"
        for item in data.files
    )


def with_instructions(root: Path, prompt: str, focus: str | None = None) -> str:
    block = render_instructions(root, focus)
    return f"{prompt}\n\n{block}" if block else prompt
