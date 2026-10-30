"""答案引用校验。

模型被要求用 ``路径:start-end`` 标注引用，且路径必须是**相对工作区根的完整路径**；
prompt 约束并不可靠，所以这里把回答里的引用抽出来，对照当前索引快照的真实文件与
行数。只写文件名、省略目录、或解析到多个文件的引用一律算未核实——宁可让用户
看到提示，也不要给一个“看起来对”的引用。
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
MAX_WORKSPACE_FILES = 5000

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


def workspace_paths(root: Path, limit: int = MAX_WORKSPACE_FILES) -> list[str]:
    """工作区里相对路径列表（跳过忽略目录），用于补全索引外文件的引用。"""
    paths: list[str] = []
    seen = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [
            item for item in dirnames if not should_ignore_path(item, is_dir=True)
        ]
        for name in filenames:
            seen += 1
            if seen > limit:
                return paths
            try:
                paths.append(Path(dirpath, name).relative_to(root).as_posix())
            except ValueError:
                continue
    return paths


def _suffix_matches(path: str, candidates: list[str]) -> list[str]:
    target = path.replace("\\", "/").strip("/")
    if not target:
        return []
    return [item for item in candidates if item == target or item.endswith("/" + target)]


def rewrite_citations(
    text: str,
    known_paths: list[str],
    workspace: list[str] | None = None,
) -> tuple[str, dict[str, str]]:
    """把回答里的短路径补全成唯一完整相对路径；不唯一就不动。

    只处理带行号的引用（`路径:12` / `路径:12-20`），返回 (新文本, 补全映射)。
    """
    if not text:
        return text, {}
    ref_paths = {ref.path for ref in extract_refs(text)}
    if not ref_paths:
        return text, {}

    exact = set(known_paths) | set(workspace or [])
    candidates = list(dict.fromkeys([*known_paths, *(workspace or [])]))
    mapping: dict[str, str] = {}
    for path in ref_paths:
        if path in exact:
            continue
        matches = _suffix_matches(path, candidates)
        if len(matches) == 1:
            mapping[path] = matches[0]

    if not mapping:
        return text, {}

    # 长的短路径先替换，避免 `a/b.py` 被 `b.py` 的替换提前改写掉。
    for short in sorted(mapping, key=len, reverse=True):
        full = mapping[short]
        pattern = re.compile(
            r"(?<![\w/.\-])(?:\./)?" + re.escape(short) + r"(?=\s*:\s*\d)"
        )
        text = pattern.sub(full, text)
    return text, mapping


async def normalize_citations(
    db: AsyncSession,
    index_job_id: uuid.UUID,
    text: str,
    root: Path | None = None,
) -> tuple[str, dict[str, str]]:
    """保存回答前补全引用路径：唯一匹配才改，歧义路径保持原样。"""
    known = list(
        (
            await db.execute(
                select(RepoFile.path).where(RepoFile.index_job_id == index_job_id)
            )
        ).scalars()
    )
    unresolved = {ref.path for ref in extract_refs(text)} - set(known)
    workspace = workspace_paths(root) if root is not None and unresolved else []
    return rewrite_citations(text, known, workspace)


async def verify_references(
    db: AsyncSession,
    index_job_id: uuid.UUID,
    text: str,
    root: Path | None = None,
) -> CitationCheck:
    """把引用和快照比对。

    只接受两种路径：
    1. 索引快照里的完整相对路径；
    2. 索引外文件（前端、文档）在 `root` 下的完整相对路径。

    只写文件名（`registry.py`）或相对子目录的路径（`app/mcp/registry.py`）都不补全，
    直接记为未核实；行号必须落在文件行数范围内。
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

    line_counts: dict[str, int | None] = {}

    def line_count_for(path: str) -> int | None:
        if path in line_counts:
            return line_counts[path]
        count: int | None = known.get(path)
        if not count and root is not None:
            count = _file_line_count(root, path)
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
