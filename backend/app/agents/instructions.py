"""AGENT.md / AGENTS.md：项目级与全局级的 Agent 指令文件（对齐 Codex 约定）。

- 项目级：`<workspace>/AGENT.md`、`<workspace>/AGENTS.md`、`<workspace>/.codehive/AGENTS.md`
- 全局级：`~/.agents/AGENTS.md`、`~/.agents/AGENT.md`、`~/.codex/AGENTS.md`

只取第一个存在的文件；内容上限 8,000 字符，按“全局在前、项目在后”拼进系统提示。
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

MAX_INSTRUCTION_CHARS = 8000


@dataclass(slots=True)
class InstructionFile:
    text: str
    path: str


@dataclass(slots=True)
class AgentInstructions:
    project: InstructionFile | None = None
    global_: InstructionFile | None = None


def _read_first(candidates: list[Path]) -> InstructionFile | None:
    for path in candidates:
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if text:
            return InstructionFile(text=text[:MAX_INSTRUCTION_CHARS], path=str(path))
    return None


def load_instructions(root: Path) -> AgentInstructions:
    home = Path.home()
    project = _read_first(
        [
            root / "AGENT.md",
            root / "AGENTS.md",
            root / ".codehive" / "AGENTS.md",
            root / ".codehive" / "AGENT.md",
            root / ".agents" / "AGENTS.md",
        ]
    )
    global_ = _read_first(
        [
            home / ".agents" / "AGENTS.md",
            home / ".agents" / "AGENT.md",
            home / ".codex" / "AGENTS.md",
            home / ".codehive" / "AGENTS.md",
        ]
    )
    return AgentInstructions(project=project, global_=global_)


def render_instructions(root: Path) -> str:
    data = load_instructions(root)
    parts: list[str] = []
    if data.global_ is not None:
        parts.append(f"全局约定（{data.global_.path}）：\n{data.global_.text}")
    if data.project is not None:
        parts.append(f"项目约定（{data.project.path}）：\n{data.project.text}")
    return "\n\n".join(parts)


def with_instructions(root: Path, prompt: str) -> str:
    block = render_instructions(root)
    return f"{prompt}\n\n{block}" if block else prompt
