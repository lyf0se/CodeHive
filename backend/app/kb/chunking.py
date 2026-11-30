from __future__ import annotations

import hashlib

from app.kb.models import CodeChunk, ParsedFile, ParsedSymbol
from app.kb.registry import get_plugin
from app.models.enums import SymbolKind

CHUNKABLE_KINDS = {
    SymbolKind.CLASS.value,
    SymbolKind.INTERFACE.value,
    SymbolKind.ENUM.value,
    SymbolKind.FUNCTION.value,
    SymbolKind.METHOD.value,
    SymbolKind.CONSTRUCTOR.value,
}


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


def _hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _header(path: str, symbol: ParsedSymbol | None, language: str) -> str:
    plugin = get_plugin(language)
    prefix = plugin.comment_prefix if plugin else "#"
    parts = [f"{prefix} file: {path}"]
    if symbol is not None:
        parts.append(f"{prefix} symbol: {symbol.qualified_name} ({symbol.kind})")
        if symbol.signature:
            parts.append(f"{prefix} signature: {symbol.signature}")
    return "\n".join(parts) + "\n"


def _split(text: str, max_chars: int) -> list[str]:
    if len(text) <= max_chars:
        return [text]
    windows: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + max_chars)
        windows.append(text[start:end])
        if end == len(text):
            break
        start = max(end - 200, start + 1)
    return windows


def _split_lines_with_span(
    body_lines: list[str],
    base_start_line: int,
    max_chars: int,
    overlap_lines: int = 5,
) -> list[tuple[str, int, int]]:
    """按完整行边界切分超长符号，保留少量重叠上下文并精确计算子块起止行号。"""
    if not body_lines:
        return []
    full_text = "\n".join(body_lines)
    if len(full_text) <= max_chars:
        return [(full_text, base_start_line, base_start_line + len(body_lines) - 1)]

    windows: list[tuple[str, int, int]] = []
    total = len(body_lines)
    idx = 0
    while idx < total:
        line = body_lines[idx]
        # 单行本身超出预算时按字符切分，保证游标持续推进且行号仍落在该行
        if len(line) > max_chars:
            for part in _split(line, max_chars):
                windows.append((part, base_start_line + idx, base_start_line + idx))
            idx += 1
            continue

        end_idx = idx
        acc_len = 0
        while end_idx < total:
            next_line = body_lines[end_idx]
            added = len(next_line) + (1 if end_idx > idx else 0)
            if end_idx > idx and acc_len + added > max_chars:
                break
            acc_len += added
            end_idx += 1
            if acc_len >= max_chars:
                break

        chunk_text = "\n".join(body_lines[idx:end_idx])
        part_start = base_start_line + idx
        part_end = base_start_line + end_idx - 1
        windows.append((chunk_text, part_start, part_end))
        if end_idx >= total:
            break
        # 向前保留少量重叠行以维持上下文连贯，同时强制窗口至少推进 1 行
        idx = max(idx + 1, end_idx - max(0, overlap_lines))
    return windows


def build_window_chunks(
    path: str,
    language: str,
    source: str,
    window_lines: int = 60,
    overlap_lines: int = 10,
) -> list[CodeChunk]:
    """固定行窗口切块：AB-4 消融里用来对照 AST 切块。"""
    lines = source.splitlines()
    if not lines:
        return []
    step = max(1, window_lines - overlap_lines)
    header = _header(path, None, language)
    chunks: list[CodeChunk] = []
    start = 0
    while start < len(lines):
        end = min(len(lines), start + window_lines)
        body = "\n".join(lines[start:end])
        if body.strip():
            content = header + body
            chunks.append(
                CodeChunk(
                    path=path,
                    language=language,
                    content=content,
                    start_line=start + 1,
                    end_line=end,
                    token_count=estimate_tokens(content),
                    content_hash=_hash(content),
                    kind="window",
                )
            )
        if end == len(lines):
            break
        start += step
    return chunks


def build_chunks(
    parsed: ParsedFile,
    source: str,
    max_tokens: int = 800,
    min_chars: int = 80,
) -> list[CodeChunk]:
    lines = source.splitlines()
    if not lines:
        return []
    max_chars = max_tokens * 4
    chunks: list[CodeChunk] = []
    covered: list[tuple[int, int]] = []

    container_names = {
        symbol.parent_qualified_name
        for symbol in parsed.symbols
        if symbol.parent_qualified_name and symbol.parent_qualified_name != parsed.module_name
    }

    for symbol in parsed.symbols:
        if symbol.kind not in CHUNKABLE_KINDS:
            continue
        if (
            symbol.kind
            in (SymbolKind.CLASS.value, SymbolKind.INTERFACE.value, SymbolKind.ENUM.value)
            and symbol.qualified_name in container_names
        ):
            # Container types are represented by their members; skip the duplicate.
            continue
        start = max(1, symbol.start_line)
        end = min(len(lines), symbol.end_line)
        if end < start:
            continue
        symbol_lines = lines[start - 1 : end]
        body = "\n".join(symbol_lines)
        if not body.strip():
            continue
        header = _header(parsed.path, symbol, parsed.language)
        for index, (window, part_start, part_end) in enumerate(
            _split_lines_with_span(symbol_lines, start, max_chars)
        ):
            content = header + window
            chunks.append(
                CodeChunk(
                    path=parsed.path,
                    language=parsed.language,
                    content=content,
                    start_line=part_start,
                    end_line=part_end,
                    token_count=estimate_tokens(content),
                    content_hash=_hash(content),
                    symbol_qualified_name=symbol.qualified_name,
                    kind=symbol.kind if index == 0 else f"{symbol.kind}_part",
                )
            )
        covered.append((start, end))

    if not chunks:
        head = "\n".join(lines[: min(len(lines), 120)])
        if len(head.strip()) >= min_chars:
            content = _header(parsed.path, None, parsed.language) + head
            chunks.append(
                CodeChunk(
                    path=parsed.path,
                    language=parsed.language,
                    content=content,
                    start_line=1,
                    end_line=min(len(lines), 120),
                    token_count=estimate_tokens(content),
                    content_hash=_hash(content),
                    kind="module",
                )
            )
            covered.append((1, min(len(lines), 120)))

    first_symbol_line = min((start for start, _ in covered), default=len(lines) + 1)
    if first_symbol_line > 3:
        head = "\n".join(lines[: first_symbol_line - 1])
        if len(head.strip()) >= min_chars:
            content = _header(parsed.path, None, parsed.language) + head
            chunks.append(
                CodeChunk(
                    path=parsed.path,
                    language=parsed.language,
                    content=content,
                    start_line=1,
                    end_line=first_symbol_line - 1,
                    token_count=estimate_tokens(content),
                    content_hash=_hash(content),
                    kind="module",
                )
            )

    return chunks
