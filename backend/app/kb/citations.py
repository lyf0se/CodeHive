"""答案引用校验。

模型被要求用 ``path:start-end`` 标注引用，但 prompt 约束并不可靠：可能写出
不存在的文件，或超出文件长度的行号。这里把回答里的引用抽出来，对照当前
索引快照的真实文件与行数，未核实的引用返回给前端提示，避免"看起来有依据"。
"""

from __future__ import annotations

import os
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import PathEscapeError, resolve_within, should_ignore_path
from app.models.index import RepoFile

MAX_VERIFY_BYTES = 2_000_000
MAX_VERIFY_SCAN = 5000

# 只匹配带扩展名的路径，且前面不能是 URL / 其他路径字符，避免把
# "https://x/a.py:12" 里的片段当成文件引用。
_REF_PATTERN = re.compile(
    r"(?<![\w/.\-])"
    r"(?:\./)?"
    r"([A-Za-z0-9_][A-Za-z0-9_./\-]*"
    r"\.(?:py|java|kt|kts|scala|ts|tsx|js|jsx|go|rs|rb|php|cs|cpp|cc|c|h|hpp|"
    r"sql|sh|bash|yml|yaml|json|toml|ini|md|html|css|vue|svelte|xml))"
    r"\s*:\s*(\d+)(?:\s*[-–—]\s*(\d+))?"
)


@dataclass(slots=True)
class CodeRef:
    raw: str
    path: str
    start_line: int
    end_line: int


@dataclass(slots=True)
class CitationCheck:
    total: int = 0
    valid: list[CodeRef] = field(default_factory=list)
    unverified: list[str] = field(default_factory=list)

    @property
    def unverified_count(self) -> int:
        return len(self.unverified)


def extract_refs(text: str) -> list[CodeRef]:
    """抽出回答里的 ``path:line`` / ``path:start-end`` 引用（去重）。"""
    refs: list[CodeRef] = []
    seen: set[tuple[str, int, int]] = set()
    for match in _REF_PATTERN.finditer(text or ""):
        raw_path = match.group(1).strip()
        # 去掉 ./ 前缀与开头的斜杠，便于和索引里的相对路径对齐
        path = raw_path.lstrip("./")
        start = int(match.group(2))
        end = int(match.group(3) or start)
        if end < start:
            start, end = end, start
        key = (path, start, end)
        if key in seen:
            continue
        seen.add(key)
        refs.append(
            CodeRef(
                raw=match.group(0).strip(),
                path=path,
                start_line=start,
                end_line=end,
            )
        )
    return refs


def _suffix_match(path: str, known_paths: list[str]) -> str | None:
    """模型常写相对 `backend/` 的路径或只写文件名：索引里唯一匹配时补全。"""
    target = path.replace("\\", "/").strip("/")
    if not target:
        return None
    matches = [
        item
        for item in known_paths
        if item == target or item.endswith("/" + target)
    ]
    return matches[0] if len(matches) == 1 else None


def _file_line_count(root: Path, path: str) -> int | None:
    try:
        target = resolve_within(root, path)
    except PathEscapeError:
        return None
    if not target.is_file():
        return None
    try:
        if target.stat().st_size > MAX_VERIFY_BYTES:
            return None
        with target.open("r", encoding="utf-8", errors="replace") as handle:
            return sum(1 for _ in handle)
    except OSError:
        return None


def _find_file_by_name(root: Path, name: str) -> str | None:
    """索引里没有的文件（前端、文档）按文件名在工作区里唯一匹配。"""
    matches: list[str] = []
    seen = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            item for item in dirnames if not should_ignore_path(item, is_dir=True)
        ]
        for filename in filenames:
            seen += 1
            if seen > MAX_VERIFY_SCAN:
                return None
            if filename == name:
                matches.append(
                    Path(dirpath, filename).relative_to(root).as_posix()
                )
                if len(matches) > 1:
                    return None
    return matches[0] if matches else None


async def verify_references(
    db: AsyncSession,
    index_job_id: uuid.UUID,
    text: str,
    root: Path | None = None,
) -> CitationCheck:
    """把引用和当前快照的真实文件比对。

    - 先在索引快照里找精确路径；
    - 只有文件名时，若索引里唯一匹配则补全，否则再到工作区里找；
    - 索引不含的文件（如前端 .tsx、文档）在 `root` 可读时按实际行数核对。
    """
    refs = extract_refs(text)
    check = CitationCheck(total=len(refs))
    if not refs:
        return check

    paths = {ref.path for ref in refs}
    rows = (
        await db.execute(
            select(RepoFile.path, RepoFile.line_count).where(
                RepoFile.index_job_id == index_job_id,
                RepoFile.path.in_(paths),
            )
        )
    ).all()
    known = {path: int(line_count or 0) for path, line_count in rows}

    all_counts: dict[str, int] = {}
    if any(path not in known for path in paths):
        rows = (
            await db.execute(
                select(RepoFile.path, RepoFile.line_count).where(
                    RepoFile.index_job_id == index_job_id
                )
            )
        ).all()
        all_counts = {path: int(count or 0) for path, count in rows}

    line_counts: dict[str, int | None] = {}
    name_matches: dict[str, str | None] = {}

    def line_count_for(path: str) -> int | None:
        if path in line_counts:
            return line_counts[path]
        count: int | None = known.get(path)
        if not count and all_counts:
            resolved = _suffix_match(path, list(all_counts))
            if resolved is not None:
                count = all_counts.get(resolved)
        if not count and root is not None:
            if "/" in path or "\\" in path:
                count = _file_line_count(root, path)
            else:
                if path not in name_matches:
                    name_matches[path] = _find_file_by_name(root, path)
                found = name_matches[path]
                if found is not None:
                    count = _file_line_count(root, found)
        line_counts[path] = count
        return count

    for ref in refs:
        line_count = line_count_for(ref.path)
        if (
            line_count is None
            or line_count <= 0
            or ref.start_line < 1
            or ref.end_line > line_count
        ):
            check.unverified.append(ref.raw)
        else:
            check.valid.append(ref)
    return check
