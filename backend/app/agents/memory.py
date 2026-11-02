"""长期记忆：工作区与全局的 `.codehive/memory.md`。

格式是每行一条 `- YYYY-MM-DD: 内容`。记忆会随每轮对话注入系统提示，
所以需要定期整理：合并重复、丢掉过期的一次性信息，控制在 4,000 字符内。

触发时机：
- 条目数 ≥ 15 或总长度超过上限 70% 时，回答结束后后台整理一次；
- `/memory` 命令强制整理并返回整理后的内容。

有 LLM 时用 LLM 合并；没有 LLM 时退化为“去重 + 截断”的确定性整理。
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

from app.agents.gateway import LLMGateway

logger = logging.getLogger(__name__)

MEMORY_LIMIT = 4000
MAX_ENTRIES = 25
TRIGGER_ENTRIES = 15
TRIGGER_CHARS = int(MEMORY_LIMIT * 0.7)
ENTRY_RE = re.compile(r"^\s*[-*]\s*(?:(\d{4}-\d{2}-\d{2}):\s*)?(.*)$")

CONSOLIDATE_SYSTEM = """你在整理一个开发助手的长期记忆。输入是若干条记忆，每行一条。
请合并重复或同义条目，删掉一次性的过程信息，只保留长期有效的偏好、约定、
项目事实和用户明确要求记住的内容。
要求：
1. 每条一行，以 "- " 开头，不要写日期；
2. 最多 20 条，每条不超过 120 字；
3. 不要编造输入里没有的信息；不确定的内容直接丢弃；
4. 只输出整理后的条目。"""


@dataclass(slots=True)
class ConsolidateResult:
    before: int
    after: int
    text: str
    changed: bool
    used_llm: bool = False
    notes: list[str] = field(default_factory=list)


def project_memory_path(root: Path) -> Path:
    return root / ".codehive" / "memory.md"


def global_memory_path() -> Path:
    return Path.home() / ".codehive" / "memory.md"


def memory_paths(root: Path) -> list[Path]:
    return [project_memory_path(root), global_memory_path()]


def state_path(root: Path) -> Path:
    return root / ".codehive" / "cache" / "memory.json"


def read_entries(path: Path) -> list[str]:
    if not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    entries: list[str] = []
    for line in text.splitlines():
        match = ENTRY_RE.match(line)
        if match and match.group(2).strip():
            entries.append(match.group(2).strip())
    return entries


def write_entries(path: Path, entries: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = date.today().isoformat()
    body = "\n".join(f"- {stamp}: {entry}" for entry in entries if entry.strip())
    path.write_text(body + ("\n" if body else ""), encoding="utf-8")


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
    _write_state(root, read_entries(path))
    return path


def _dedupe(entries: list[str]) -> list[str]:
    seen: set[str] = set()
    kept: list[str] = []
    for entry in entries:
        key = " ".join(entry.lower().split())
        if not key or key in seen:
            continue
        seen.add(key)
        kept.append(" ".join(entry.split()))
    return kept


def _heuristic(entries: list[str]) -> list[str]:
    kept = _dedupe(entries)
    # 超长时保留最新的条目：旧的更容易过期。
    while len(kept) > MAX_ENTRIES:
        kept.pop(0)
    while kept and sum(len(item) for item in kept) > MEMORY_LIMIT:
        kept.pop(0)
    return kept


def _parse_llm_entries(text: str) -> list[str]:
    entries: list[str] = []
    for line in text.splitlines():
        match = ENTRY_RE.match(line)
        value = (match.group(2) if match else line).strip()
        if value:
            entries.append(value[:200])
    return entries[:MAX_ENTRIES]


def _write_state(root: Path, entries: list[str]) -> None:
    path = state_path(root)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "hash": hashlib.sha256("\n".join(entries).encode()).hexdigest(),
                    "count": len(entries),
                },
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
    except OSError:
        logger.debug("could not write memory state", exc_info=True)


def _needs_consolidation(path: Path) -> bool:
    entries = read_entries(path)
    if not entries:
        return False
    if len(entries) >= TRIGGER_ENTRIES:
        return True
    return sum(len(item) for item in entries) >= TRIGGER_CHARS


def needs_consolidation(root: Path) -> bool:
    return _needs_consolidation(project_memory_path(root))


def needs_global_consolidation() -> bool:
    return _needs_consolidation(global_memory_path())


async def _consolidate_path(
    path: Path,
    state_root: Path,
    gateway: LLMGateway | None = None,
    *,
    force: bool = False,
) -> ConsolidateResult:
    entries = read_entries(path)
    if not entries:
        return ConsolidateResult(before=0, after=0, text="", changed=False)
    if not force and not _needs_consolidation(path):
        return ConsolidateResult(
            before=len(entries),
            after=len(entries),
            text="\n".join(f"- {item}" for item in entries),
            changed=False,
            notes=["未达到整理阈值"],
        )

    used_llm = False
    notes: list[str] = []
    merged = entries
    usable = gateway if gateway is not None and gateway.configured else None
    if usable is not None and len(entries) >= 3:
        try:
            result = await usable.complete(
                [
                    {"role": "system", "content": CONSOLIDATE_SYSTEM},
                    {
                        "role": "user",
                        "content": "\n".join(f"- {item}" for item in entries),
                    },
                ],
                temperature=0,
                max_tokens=600,
            )
            parsed = _parse_llm_entries(result.content or "")
            if parsed:
                merged = parsed
                used_llm = True
        except Exception as exc:
            notes.append(f"LLM 整理失败，改用去重：{str(exc)[:120]}")

    if not used_llm:
        merged = _heuristic(entries)

    merged = _heuristic(_dedupe(merged)) if used_llm else merged
    before = len(entries)
    changed = merged != entries
    if changed:
        write_entries(path, merged)
    _write_state(state_root, read_entries(path))
    return ConsolidateResult(
        before=before,
        after=len(merged),
        text="\n".join(f"- {item}" for item in merged),
        changed=changed,
        used_llm=used_llm,
        notes=notes,
    )


async def consolidate(
    root: Path,
    gateway: LLMGateway | None = None,
    *,
    force: bool = False,
) -> ConsolidateResult:
    """整理项目级记忆（`.codehive/memory.md`）。"""
    return await _consolidate_path(
        project_memory_path(root), root, gateway, force=force
    )


async def consolidate_global(
    gateway: LLMGateway | None = None, *, force: bool = False
) -> ConsolidateResult:
    """整理用户级记忆（`~/.codehive/memory.md`）。"""
    return await _consolidate_path(
        global_memory_path(), Path.home(), gateway, force=force
    )


async def consolidate_all(
    root: Path,
    gateway: LLMGateway | None = None,
    *,
    force: bool = False,
) -> dict[str, ConsolidateResult]:
    return {
        "project": await consolidate(root, gateway, force=force),
        "global": await consolidate_global(gateway, force=force),
    }


def schedule_consolidation(root: Path) -> None:
    """回答结束后调用；不阻塞响应，失败只记日志。"""
    if not (needs_consolidation(root) or needs_global_consolidation()):
        return
    gateway = LLMGateway()
    if not gateway.configured:
        return

    async def run() -> None:
        try:
            await consolidate_all(root, gateway)
        except Exception:
            logger.warning("memory consolidation failed", exc_info=True)

    try:
        asyncio.create_task(run())
    except RuntimeError:
        logger.debug("no running loop for memory consolidation")
