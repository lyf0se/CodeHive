"""AGENT.md：项目级与全局级的 Agent 指令（对齐 Codex 的发现顺序，只读 AGENT.md）。

组合顺序（从宽到具体，后面的覆盖前面的）：

1. `~/.agents/AGENT.md`
2. `~/.codehive/AGENT.md`
3. `<workspace>/AGENT.md`
4. `<workspace>/.agents/AGENT.md`
5. `<workspace>/.codehive/AGENT.md`

单文件与合计都有上限（合计 32 KiB，与 Codex 的 project_doc_max_bytes 默认值一致）。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

MAX_TOTAL_CHARS = 32 * 1024


@dataclass(slots=True)
class InstructionFile:
    text: str
    path: str
    scope: str  # global | project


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


def load_instructions(root: Path) -> AgentInstructions:
    home = Path.home()
    files: list[InstructionFile] = []
    remaining = MAX_TOTAL_CHARS
    for path, scope in (
        (home / ".agents" / "AGENT.md", "global"),
        (home / ".codehive" / "AGENT.md", "global"),
        (root / "AGENT.md", "project"),
        (root / ".agents" / "AGENT.md", "project"),
        (root / ".codehive" / "AGENT.md", "project"),
    ):
        item = _read(path, scope)
        if item is None or remaining <= 0:
            continue
        item.text = item.text[:remaining]
        remaining -= len(item.text)
        files.append(item)
    return AgentInstructions(files=files)


def render_instructions(root: Path) -> str:
    data = load_instructions(root)
    return "\n\n".join(
        f"{'全局' if item.scope == 'global' else '项目'}约定（{item.path}）：\n{item.text}"
        for item in data.files
    )


def with_instructions(root: Path, prompt: str) -> str:
    block = render_instructions(root)
    return f"{prompt}\n\n{block}" if block else prompt
