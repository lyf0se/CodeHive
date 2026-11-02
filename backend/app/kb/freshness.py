"""索引新鲜度检查。

查询返回的文件可能在上次索引之后被改动；行号与内容会失真。这里用一个
有界的 stat/hash 检查给出 stale / unchecked 列表，调用方把提示放在工具输出
顶部，避免 Agent 拿旧行号当最新源码。

设计取舍与 CodeGraph 一致：宁可说“未检查”，也不要假装新鲜；时间/文件数
都有上限，不能因为一次检索把整个仓库重新读一遍。
"""

from __future__ import annotations

import asyncio
import hashlib
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol, Sequence

from app.core.config import settings
from app.core.security import PathEscapeError, resolve_within


class IndexedFile(Protocol):
    path: str
    size_bytes: int
    content_hash: str | None
    meta: dict[str, Any]


@dataclass(slots=True)
class FreshnessReport:
    checked: int = 0
    stale: list[str] = field(default_factory=list)
    unchecked: list[str] = field(default_factory=list)

    @property
    def has_issues(self) -> bool:
        return bool(self.stale or self.unchecked)

    def notice(self) -> str:
        parts: list[str] = []
        if self.stale:
            shown = "、".join(self.stale[:6])
            more = f" 等 {len(self.stale)} 个" if len(self.stale) > 6 else ""
            parts.append(f"以下文件在索引后有改动，结果可能过期：{shown}{more}")
        if self.unchecked:
            parts.append(f"另有 {len(self.unchecked)} 个文件未完成新鲜度检查")
        if not parts:
            return ""
        return "⚠ " + "；".join(parts) + "。行号可能偏移，请重新索引或直接 read_file 最新内容。"


def _check_sync(
    root: Path,
    files: Sequence[IndexedFile],
    budget_ms: int,
    max_files: int,
) -> FreshnessReport:
    report = FreshnessReport()
    deadline = time.monotonic() + max(0, budget_ms) / 1000
    pending = list(files)
    for index, file in enumerate(pending):
        if index >= max_files or (index > 0 and time.monotonic() >= deadline):
            report.unchecked.extend(item.path for item in pending[index:])
            break
        try:
            target = resolve_within(root, file.path)
        except (PathEscapeError, OSError, ValueError):
            report.stale.append(file.path)
            continue
        try:
            stat = target.stat()
        except OSError:
            report.stale.append(file.path)
            continue
        if stat.st_size != int(file.size_bytes or 0):
            report.stale.append(file.path)
            report.checked += 1
            continue
        expected_mtime = (file.meta or {}).get("mtime_ns")
        try:
            expected_mtime = int(expected_mtime) if expected_mtime is not None else None
        except (TypeError, ValueError):
            expected_mtime = None
        if expected_mtime is not None and stat.st_mtime_ns == expected_mtime:
            report.checked += 1
            continue
        if not file.content_hash:
            report.unchecked.append(file.path)
            continue
        try:
            data = target.read_bytes()[: settings.max_file_bytes]
        except OSError:
            report.stale.append(file.path)
            report.checked += 1
            continue
        digest = hashlib.sha256(data).hexdigest()
        if digest != file.content_hash:
            report.stale.append(file.path)
        report.checked += 1
    return report


async def check_files(
    root: Path,
    files: Sequence[IndexedFile],
    *,
    budget_ms: int = 80,
    max_files: int = 40,
) -> FreshnessReport:
    """检查一组已索引文件是否仍然与快照一致。"""
    if not files:
        return FreshnessReport()
    return await asyncio.to_thread(_check_sync, root, files, budget_ms, max_files)
