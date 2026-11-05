"""AGENT.md：全局、项目与局部三级 Agent 指令（对齐 Codex 的发现顺序）。

组合顺序（从宽到具体，后面的覆盖前面的）：

1. `~/.codehive/AGENT.md`（全局）
2. `<workspace>/AGENT.md`（存在 `AGENT.override.md` 时用它）
3. `<workspace>/.agents/AGENT.md`
4. `<workspace>/.codehive/AGENT.md`
5. 从工作区根到当前聚焦文件所在目录的每一层：`AGENT.override.md` 优先，其次 `AGENT.md`

不读取 `~/.agents/AGENT.md`。单文件与合计都有上限（合计 32 KiB，与 Codex 的
project_doc_max_bytes 默认值一致）。

信任门（审计遗留·wave-2 instructions 单元）：2–5 读的都是被摄取仓库的内容，
可能携带指令注入——与 hooks/mcp/skills 共用同一信任门：全局
WORKSPACE_EXEC_CONFIG=deny 且工作区未标记信任时，只加载第 1 级。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from app.core.security import (
    PathEscapeError,
    is_repo_exec_config_trusted,
    resolve_within,
)

MAX_TOTAL_CHARS = 32 * 1024
OVERRIDE_NAME = "AGENT.override.md"
DEFAULT_NAME = "AGENT.md"
SCOPE_LABELS = {"global": "全局", "project": "项目", "nested": "局部"}


@dataclass(slots=True)
class InstructionFile:
    text: str
    path: str
    scope: str  # global | project | nested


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


def _read(path: Path, scope: str) -> InstructionFile | None:
    if not path.is_file():
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return None
    return InstructionFile(text=text, path=str(path), scope=scope) if text else None


def _pick(directory: Path, scope: str) -> InstructionFile | None:
    """一个目录只取一个文件：override 优先，其次 AGENT.md。"""
    for name in (OVERRIDE_NAME, DEFAULT_NAME):
        item = _read(directory / name, scope)
        if item is not None:
            return item
    return None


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
    except PathEscapeError:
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
        if not (current.parent == base_root and current.name in {".codehive", ".agents"}):
            directories.append(current)
        current = current.parent
    directories.reverse()
    return directories


def load_instructions(root: Path, focus: str | None = None) -> AgentInstructions:
    root = Path(root)
    home = Path.home()
    candidates: list[InstructionFile | None] = [
        _read(home / ".codehive" / DEFAULT_NAME, "global"),
    ]
    # 仓库级指令受信任门控制：未信任的工作区只注入用户全局文件。
    if is_repo_exec_config_trusted(root):
        candidates.extend(
            [
                _pick(root, "project"),
                _read(root / ".agents" / DEFAULT_NAME, "project"),
                _read(root / ".codehive" / DEFAULT_NAME, "project"),
            ]
        )
        candidates.extend(
            _pick(item, "nested") for item in nested_directories(root, focus)
        )

    files: list[InstructionFile] = []
    remaining = MAX_TOTAL_CHARS
    for item in candidates:
        if item is None or remaining <= 0:
            continue
        item.text = item.text[:remaining]
        remaining -= len(item.text)
        files.append(item)
    return AgentInstructions(files=files)


def render_instructions(root: Path, focus: str | None = None) -> str:
    data = load_instructions(root, focus)
    return "\n\n".join(
        f"{SCOPE_LABELS.get(item.scope, '项目')}约定（{item.path}）：\n{item.text}"
        for item in data.files
    )


def with_instructions(root: Path, prompt: str, focus: str | None = None) -> str:
    block = render_instructions(root, focus)
    return f"{prompt}\n\n{block}" if block else prompt
