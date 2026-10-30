"""AB-2 基线：不经过知识库检索，直接把仓库源码读进上下文。

只给 E 组这种小仓库用（样本仓库 7~15 个文件），用来回答"检索到底值多少"：
同样的模型与流程，只是把检索替换成"按路径顺序通读文件"。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.services.index_service import iter_source_files


def build_direct_context(
    root: Path,
    max_files: int = 80,
    max_chars: int = 60_000,
) -> tuple[list[dict[str, Any]], str]:
    """按路径顺序读取源码，返回 (citations, context)。"""
    blocks: list[str] = []
    citations: list[dict[str, Any]] = []
    used = 0
    for relative, absolute in iter_source_files(root, max_files):
        try:
            text = absolute.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        block = f"### {relative}\n```\n{text}\n```"
        if used + len(block) > max_chars:
            break
        blocks.append(block)
        used += len(block)
        citations.append(
            {
                "path": relative,
                "start_line": 1,
                "end_line": max(1, text.count("\n") + 1),
                "score": 0.0,
                "symbol_name": None,
            }
        )
    return citations, "\n\n".join(blocks)
