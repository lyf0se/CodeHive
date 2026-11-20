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
from uuid import UUID

from app.agents.gateway import LLMGateway
from app.agents.prompt_guard import wrap_untrusted
from app.core.security import is_repo_exec_config_trusted

logger = logging.getLogger(__name__)

MEMORY_LIMIT = 4000
GLOBAL_MEMORY_MIN = 800
MAX_ENTRIES = 25
TRIGGER_ENTRIES = 15
TRIGGER_CHARS = int(MEMORY_LIMIT * 0.7)
ENTRY_RE = re.compile(r"^\s*[-*]\s*(?:(\d{4}-\d{2}-\d{2}):\s*)?(.*)$")

# 自动提升到 core memory 的条目放在这两个标记之间；标记外是用户手工内容。
CORE_AUTO_START = "<!-- codehive:auto:start -->"
CORE_AUTO_END = "<!-- codehive:auto:end -->"

MEMORY_KINDS = (
    "preference",
    "constraint",
    "decision",
    "fact",
    "bugfix",
    "todo",
    "episode",
)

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


@dataclass(slots=True)
class MemoryDraft:
    """一条待写入归档记忆的结构化观察。"""

    kind: str
    title: str
    content: str
    files: list[str] = field(default_factory=list)
    tags: list[str] = field(default_factory=list)
    confidence: float = 1.0
    importance: int = 3
    evidence: str = ""


@dataclass(slots=True)
class CoreMemoryEntry:
    """自动块里的一行 core memory。"""

    id: UUID | str
    title: str
    created_at: date


def project_memory_path(root: Path) -> Path:
    return root / ".codehive" / "memory.md"


def global_memory_path() -> Path:
    return Path.home() / ".codehive" / "memory.md"


def memory_paths(root: Path) -> list[Path]:
    return [project_memory_path(root), global_memory_path()]


def state_path(root: Path) -> Path:
    return root / ".codehive" / "cache" / "memory.json"


def _split_auto_block(text: str) -> tuple[str, str]:
    """把手工内容与自动块分开；自动块由 render_core_memory 管理。"""
    start = text.find(CORE_AUTO_START)
    if start == -1:
        return text, ""
    end = text.find(CORE_AUTO_END, start)
    if end == -1:
        return text[:start], ""
    end += len(CORE_AUTO_END)
    return text[:start] + text[end:], text[start:end]


def read_entries(path: Path, *, include_auto: bool = False) -> list[str]:
    if not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    if not include_auto:
        text, _auto = _split_auto_block(text)
    entries: list[str] = []
    for line in text.splitlines():
        match = ENTRY_RE.match(line)
        if match and match.group(2).strip():
            entries.append(match.group(2).strip())
    return entries


def _read_text(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace").strip()
    except OSError:
        return ""


def _date_by_entry(path: Path) -> dict[str, str]:
    """现有条目的日期映射，整理时用来保留原始日期。"""
    mapping: dict[str, str] = {}
    text, _auto = _split_auto_block(_read_text(path))
    for line in text.splitlines():
        match = ENTRY_RE.match(line)
        if not match or not match.group(2).strip():
            continue
        if match.group(1):
            mapping[" ".join(match.group(2).split())] = match.group(1)
    return mapping


def write_entries(path: Path, entries: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = date.today().isoformat()
    existing = _date_by_entry(path)
    _, auto_block = _split_auto_block(_read_text(path))
    body = "\n".join(
        f"- {existing.get(' '.join(entry.split()), stamp)}: {entry}"
        for entry in entries
        if entry.strip()
    )
    if auto_block:
        body = f"{body}\n\n{auto_block}" if body else auto_block
    path.write_text(body + ("\n" if body else ""), encoding="utf-8")


def _memory_part(label: str, text: str, text_budget: int) -> str:
    if not text or text_budget <= 0:
        return ""
    return f"记忆（{label}）：\n" + text[:text_budget]


def load_memory(
    root: Path, *, limit: int = MEMORY_LIMIT, trusted: bool | None = None
) -> str:
    """注入项目与全局记忆；两边独立限额，避免项目记忆挤掉全局记忆。

    项目记忆来自工作区内的 `.codehive/memory.md`。未被操作员信任的工作区里，
    这份文件可能源自克隆来的仓库内容或模型写入，因此以"不可信数据"定界符
    包裹后再进系统提示，避免仓库文本被当成系统指令（审计发现：项目记忆
    未经信任门直接以 role=system 注入）。
    """
    project_path = project_memory_path(root)
    global_path = global_memory_path()
    project_text = _read_text(project_path)
    if project_text:
        is_trusted = (
            is_repo_exec_config_trusted(root) if trusted is None else bool(trusted)
        )
        if not is_trusted:
            project_text = wrap_untrusted(project_text, label="project-memory")
    global_text = _read_text(global_path)
    if not project_text and not global_text:
        return ""

    project_header = f"记忆（{project_path}）：\n"
    global_header = f"记忆（{global_path}）：\n"
    if project_text and global_text:
        # 头和 join 分隔符先占预算，剩余额度再分给正文。
        text_budget = max(
            0, limit - len(project_header) - len(global_header) - 2
        )
        global_reserve = min(GLOBAL_MEMORY_MIN, max(0, limit // 2))
        global_budget = min(
            len(global_text),
            max(global_reserve, text_budget - len(project_text)),
        )
        project_budget = max(0, text_budget - global_budget)
    elif project_text:
        project_budget = max(0, limit - len(project_header))
        global_budget = 0
    else:
        project_budget = 0
        global_budget = max(0, limit - len(global_header))

    parts = [
        _memory_part(str(project_path), project_text, project_budget),
        _memory_part(str(global_path), global_text, global_budget),
    ]
    return "\n\n".join(part for part in parts if part)[:limit]


def append_memory(root: Path, text: str, *, scope: str = "project") -> Path:
    """把一条记忆写到项目或全局记忆文件，返回文件路径。"""
    entry = " ".join(str(text).split()).strip()[:500]
    if not entry:
        raise ValueError("memory text is empty")
    if scope == "global":
        path = global_memory_path()
        state_root = Path.home()
    elif scope == "project":
        path = project_memory_path(root)
        state_root = root
    else:
        raise ValueError(f"unknown memory scope: {scope}")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(f"- {date.today().isoformat()}: {entry}\n")
    _write_state(state_root, read_entries(path))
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
