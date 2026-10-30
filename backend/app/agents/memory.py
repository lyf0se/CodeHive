"""长期记忆：工作区与全局的 `.codehive/memory.md`。"""

from __future__ import annotations

from datetime import date
from pathlib import Path

MEMORY_LIMIT = 4000


def memory_paths(root: Path) -> list[Path]:
    return [root / ".codehive" / "memory.md", Path.home() / ".codehive" / "memory.md"]


def load_memory(root: Path) -> str:
    parts: list[str] = []
    for path in memory_paths(root):
        if not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        if text:
            parts.append(f"记忆（{path}）：\n{text}")
    return "\n\n".join(parts)[:MEMORY_LIMIT]


def append_memory(root: Path, text: str) -> Path:
    """把一条记忆写到工作区记忆文件，返回文件路径。"""
    entry = " ".join(str(text).split()).strip()[:500]
    if not entry:
        raise ValueError("memory text is empty")
    path = root / ".codehive" / "memory.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"- {date.today().isoformat()}: {entry}\n")
    return path
