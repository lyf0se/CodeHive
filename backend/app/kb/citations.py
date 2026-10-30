"""答案引用校验。

模型被要求用 ``path:start-end`` 标注引用，但 prompt 约束并不可靠：可能写出
不存在的文件，或超出文件长度的行号。这里把回答里的引用抽出来，对照当前
索引快照的真实文件与行数，未核实的引用返回给前端提示，避免"看起来有依据"。
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.index import RepoFile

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


async def verify_references(
    db: AsyncSession, index_job_id: uuid.UUID, text: str
) -> CitationCheck:
    """把引用和当前快照的真实文件比对。"""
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

    for ref in refs:
        line_count = known.get(ref.path)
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
