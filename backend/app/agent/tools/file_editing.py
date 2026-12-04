"""Coding Agent 主力 edit_file 四级容错替换引擎。

按以下顺序执行渐进式容错匹配，并在失败时返回直接面向模型修正的诊断信息：
- Level 1：精确匹配（唯一替换、`replace_all` 全量替换、多命中返回 1-based 行号）；
- Level 2：忽略行尾空白匹配（逐行 ``rstrip()`` 滑动窗口）；
- Level 3：缩进与空白归一化匹配（按非空行公共前导空白 ``dedent`` 后比对，并按目标真实缩进对齐回写）；
- Level 4：基于 ``difflib.SequenceMatcher`` 的诊断式失败提示（附最接近片段、上下文与精确行号范围）。
"""

from __future__ import annotations

import asyncio
import difflib
import os
import re
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager

_SIMILARITY_THRESHOLD = 0.35
_CONTEXT_LINES = 2
_MAX_SNIPPET_CHARS = 800
_TRUNCATION_SUFFIX = "\n... (truncated)"
_EXHAUSTIVE_SCAN_LINE_LIMIT = 400
_MAX_CANDIDATE_WINDOWS = 80

# 智能引号 / 破折号 / 特殊空格到 ASCII 的长度不变映射：
# 长度为 1 对 1，归一后的匹配偏移可以安全回写到原文，避免改写未命中行的字符。
_UNICODE_MATCH_TRANSLATION = str.maketrans(
    {
        0x2018: "'",
        0x2019: "'",
        0x201A: "'",
        0x201B: "'",
        0x201C: '"',
        0x201D: '"',
        0x201E: '"',
        0x201F: '"',
        0x2010: "-",
        0x2011: "-",
        0x2012: "-",
        0x2013: "-",
        0x2014: "-",
        0x2015: "-",
        0x2212: "-",
        0x00A0: " ",
        0x2002: " ",
        0x2003: " ",
        0x2004: " ",
        0x2005: " ",
        0x2006: " ",
        0x2007: " ",
        0x2008: " ",
        0x2009: " ",
        0x200A: " ",
        0x202F: " ",
        0x205F: " ",
        0x3000: " ",
    }
)

# 进程内文件写锁表：键为 (事件循环 id, 规范化绝对路径)，值为 (锁, 引用计数)。
_FILE_WRITE_LOCKS: dict[tuple[int, str], tuple[asyncio.Lock, int]] = {}


def _lock_key(path: str | os.PathLike[str]) -> str:
    """生成写锁键：realpath 解析符号链接别名后再做大小写归一。

    同一文件经 symlink / junction / ``..`` 等不同写法访问时必须命中同一把锁。
    """
    return os.path.normcase(os.path.realpath(os.fspath(path)))


@asynccontextmanager
async def file_write_lock(path: str | os.PathLike[str]) -> AsyncIterator[None]:
    """按解析后路径串行化同一文件的写操作（仅进程内，不跨进程）。

    锁按事件循环隔离，避免 pytest 等场景下跨事件循环复用同一把锁；
    引用计数归零后自动回收，长时间运行不会累积路径键。
    """
    loop = asyncio.get_running_loop()
    key = (id(loop), _lock_key(path))
    entry = _FILE_WRITE_LOCKS.get(key)
    if entry is None:
        entry = (asyncio.Lock(), 0)
    lock, refs = entry
    _FILE_WRITE_LOCKS[key] = (lock, refs + 1)
    try:
        async with lock:
            yield
    finally:
        current = _FILE_WRITE_LOCKS.get(key)
        if current is not None:
            current_lock, current_refs = current
            if current_refs <= 1:
                _FILE_WRITE_LOCKS.pop(key, None)
            else:
                _FILE_WRITE_LOCKS[key] = (current_lock, current_refs - 1)


@asynccontextmanager
async def file_write_locks(
    paths: Iterable[str | os.PathLike[str]],
) -> AsyncIterator[None]:
    """按排序后的规范化路径一次性获取多把写锁，供 apply_patch 等跨文件写入使用。

    统一排序可避免两个并发补丁以相反顺序加锁造成死锁。
    """
    unique_keys = sorted({_lock_key(path) for path in paths})
    async with AsyncExitStack() as stack:
        for key in unique_keys:
            await stack.enter_async_context(file_write_lock(key))
        yield


def _split_bom(text: str) -> tuple[str, str]:
    """拆分文件开头的 UTF-8 BOM，返回 ``(bom, 正文)``；正文不含 BOM。"""
    if text.startswith("\ufeff"):
        return "\ufeff", text[1:]
    return "", text


def _normalize_for_match(text: str) -> str:
    """归一 BOM、智能引号/破折号与特殊空格，专用于容错匹配。

    逐字符映射不改变文本长度，因此归一空间的匹配偏移可直接用于原文替换。
    """
    _, body = _split_bom(text)
    return body.translate(_UNICODE_MATCH_TRANSLATION)


def _coerce_bool(value: object) -> bool:
    """把模型常见的字符串布尔值（"true"/"false"）归一为布尔量。"""
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "on"}
    return bool(value)


class EditMatchError(ValueError):
    """edit_file 匹配失败或存在歧义时抛出的诊断异常。

    属性可直接用于程序化消费，``str(exc)`` 则面向 Coding Agent 模型给出可执行的修正建议。
    """

    def __init__(
        self,
        message: str = "",
        *,
        path: str = "",
        reason: str = "",
        candidate_lines: Sequence[int] = (),
        closest_snippet: str = "",
    ) -> None:
        self.path: str = path
        self.reason: str = reason
        self.candidate_lines: tuple[int, ...] = tuple(candidate_lines)
        self.closest_snippet: str = closest_snippet
        resolved_message = message or self._build_fallback_message()
        super().__init__(resolved_message)

    def _build_fallback_message(self) -> str:
        """在未显式传入 message 时，根据结构化字段生成默认错误描述。"""
        target = f"{self.path!r}" if self.path else "target content"
        if self.candidate_lines:
            lines_desc = _format_line_list(self.candidate_lines)
            return (
                f"old_string has multiple matches in {target} (at {lines_desc}). "
                "Provide more surrounding context lines to disambiguate, or pass replace_all=True."
            )
        if self.closest_snippet:
            return (
                f"old_string not found in {target}. Closest snippet:\n"
                f"{self.closest_snippet}\n"
                "Call read_file to inspect the exact lines and fix old_string."
            )
        reason_suffix = f" ({self.reason})" if self.reason else ""
        return f"old_string not found in {target}{reason_suffix}. Call read_file to verify file content."


def _format_line_list(lines: Sequence[int]) -> str:
    """将 1-based 行号序列格式化为可读描述。"""
    if len(lines) == 1:
        return f"line {lines[0]}"
    return f"lines {', '.join(str(line) for line in lines)}"


def _detect_eol(content: str) -> tuple[str, bool]:
    """检测文件主换行符（``\\r\\n`` 或 ``\\n``）及全局换行风格是否一致。"""
    crlf_count = content.count("\r\n")
    lf_only_count = content.count("\n") - crlf_count
    if crlf_count > 0 and lf_only_count == 0:
        return "\r\n", True
    if lf_only_count > 0 and crlf_count == 0:
        return "\n", True
    if crlf_count == 0 and lf_only_count == 0:
        return "\n", True
    # 混合换行风格时取占优换行符，但标记为非一致避免 Level 1 误改写字面换行
    return ("\r\n" if crlf_count >= lf_only_count else "\n"), False


def _normalize_eol(text: str, eol: str) -> str:
    """将文本中的换行符统一规范化为目标换行符 ``eol``。"""
    # 先折叠 \r\n 为 \n，防止原本就是 \r\n 的文本被重复替换为 \r\r\n
    normalized = text.replace("\r\n", "\n")
    if eol == "\n":
        return normalized
    return normalized.replace("\n", eol)


def _split_lines_with_eol(text: str) -> tuple[list[str], bool]:
    """仅按 ``\\r\\n`` 与 ``\\n`` 切分文本行，并返回是否带有末尾换行符。"""
    if not text:
        return [], False
    normalized = text.replace("\r\n", "\n")
    has_trailing_nl = normalized.endswith("\n")
    body = normalized[:-1] if has_trailing_nl else normalized
    return body.split("\n"), has_trailing_nl


def _leading_indent(line: str) -> str:
    """提取单行前导空格与制表符。"""
    return line[: len(line) - len(line.lstrip(" \t"))]


def _common_indent(lines: Sequence[str]) -> str:
    """计算序列中所有非空行的公共前导空白前缀。"""
    indents = [_leading_indent(line) for line in lines if line.strip()]
    if not indents:
        return ""
    return os.path.commonprefix(indents)


def _dedent_lines(lines: Sequence[str]) -> tuple[str, list[str]]:
    """计算非空行公共缩进并做相对 dedent，同时规范空行并忽略行尾空白。"""
    prefix = _common_indent(lines)
    prefix_len = len(prefix)
    dedented: list[str] = []
    for line in lines:
        if not line.strip():
            # 空行或纯空白行统一归为空串，防止空白行干扰窗口比对
            dedented.append("")
        else:
            dedented.append(line[prefix_len:].rstrip())
    return prefix, dedented


def _strip_edge_blank_lines(lines: list[str]) -> tuple[list[str], int, int]:
    """去掉行列表首尾的空白行，返回 ``(核心行, 头部去除数, 尾部去除数)``。"""
    start = 0
    end = len(lines)
    while start < end and not lines[start].strip():
        start += 1
    while end > start and not lines[end - 1].strip():
        end -= 1
    return lines[start:end], start, len(lines) - end


def _trim_blank_edges(lines: list[str], max_lead: int, max_tail: int) -> list[str]:
    """按给定上限裁掉首尾多余的空白行，用于与 trimmed old_lines 保持对称。"""
    start = 0
    end = len(lines)
    while start < end and start < max_lead and not lines[start].strip():
        start += 1
    tail_removed = 0
    while end > start and tail_removed < max_tail and not lines[end - 1].strip():
        end -= 1
        tail_removed += 1
    return lines[start:end]


def _reindent_lines(
    new_lines: Sequence[str],
    old_common: str,
    target_common: str,
) -> list[str]:
    """将 ``new_lines`` 的非空行按目标真实缩进前缀重新对齐，空行保持空行。"""
    if not new_lines:
        return []

    # 若 new_lines 所有非空行均包含 old_common，则以 old_common 为基准偏移；
    # 否则回退到 new_lines 自身的公共前导空白，避免误裁实际代码字符。
    if all((not line.strip()) or line.startswith(old_common) for line in new_lines):
        base_common = old_common
    else:
        base_common = _common_indent(new_lines)

    base_len = len(base_common)
    aligned: list[str] = []
    for line in new_lines:
        if not line.strip():
            aligned.append("")
        else:
            aligned.append(f"{target_common}{line[base_len:]}")
    return aligned


def _apply_line_replacements(
    content_lines: list[str],
    replacements: list[tuple[int, int, list[str]]],
    *,
    eol: str,
    has_trailing_nl: bool,
) -> str:
    """按非重叠的 ``(start_idx, end_idx, new_lines)`` 列表重建替换后的完整文本。"""
    out: list[str] = []
    cursor = 0
    for start, end, new_lines in replacements:
        out.extend(content_lines[cursor:start])
        out.extend(new_lines)
        cursor = end
    out.extend(content_lines[cursor:])
    if not out:
        return ""
    return eol.join(out) + (eol if has_trailing_nl else "")


def _format_multi_match_error(
    *,
    path: str,
    count: int,
    candidate_lines: tuple[int, ...],
    reason: str,
    qualifier: str = "",
) -> EditMatchError:
    """统一构建多处命中歧义错误，携带 1-based 行号提示模型补充上下文或开启 replace_all。"""
    target = f"{path!r}" if path else "target content"
    qual_part = f" ({qualifier})" if qualifier else ""
    lines_desc = _format_line_list(candidate_lines)
    message = (
        f"old_string{qual_part} matches {count} times in {target} (at {lines_desc}). "
        "Provide more surrounding context lines to disambiguate, or pass replace_all=True to replace all occurrences."
    )
    return EditMatchError(
        message,
        path=path,
        reason=reason,
        candidate_lines=candidate_lines,
    )


def _try_exact_replace(
    content: str,
    old_string: str,
    new_string: str,
    *,
    replace_all: bool,
    path: str,
    eol: str,
    is_uniform_eol: bool,
) -> str | None:
    """Level 1：精确子串匹配；当文件换行统一时兼容模型传入的换行符差异。"""
    target_old = old_string
    if target_old not in content and is_uniform_eol and "\n" in content:
        adapted_old = _normalize_eol(old_string, eol)
        if adapted_old in content:
            target_old = adapted_old

    offsets: list[int] = []
    pos = 0
    step = len(target_old)
    while True:
        idx = content.find(target_old, pos)
        if idx == -1:
            break
        offsets.append(idx)
        pos = idx + step

    if not offsets:
        return None

    # 若原文件自身带有换行符，则统一新片段的换行风格，避免 CRLF 文件混入孤立 \n
    target_new = _normalize_eol(new_string, eol) if "\n" in content else new_string
    if len(offsets) == 1:
        return content.replace(target_old, target_new, 1)
    if replace_all:
        return content.replace(target_old, target_new)

    candidate_lines = tuple(dict.fromkeys(content.count("\n", 0, idx) + 1 for idx in offsets))
    raise _format_multi_match_error(
        path=path,
        count=len(offsets),
        candidate_lines=candidate_lines,
        reason="multiple_exact_matches",
    )


def _try_normalized_exact_replace(
    content: str,
    old_string: str,
    new_string: str,
    *,
    replace_all: bool,
    path: str,
    eol: str,
    is_uniform_eol: bool,
) -> str | None:
    """Level 1.5：BOM / 智能标点归一后的精确子串匹配。

    匹配在归一视图中进行，但替换只改写命中区间，未命中行保持原有字符
    （例如保留文件里的中文引号，而不是把全文改写成 ASCII）。
    """
    target_old = old_string
    if target_old not in content and is_uniform_eol and "\n" in content:
        target_old = _normalize_eol(old_string, eol)

    normalized_content = _normalize_for_match(content)
    # 归一映射必须长度不变，否则无法把偏移安全映射回原文
    if len(normalized_content) != len(content):
        return None
    normalized_old = _normalize_for_match(target_old)
    if not normalized_old:
        return None

    offsets: list[int] = []
    pos = 0
    step = len(normalized_old)
    while True:
        idx = normalized_content.find(normalized_old, pos)
        if idx == -1:
            break
        offsets.append(idx)
        pos = idx + step

    if not offsets:
        return None

    target_new = _normalize_eol(new_string, eol) if "\n" in content else new_string
    if len(offsets) == 1:
        idx = offsets[0]
        return content[:idx] + target_new + content[idx + len(normalized_old) :]
    if replace_all:
        updated = content
        for idx in reversed(offsets):
            updated = updated[:idx] + target_new + updated[idx + len(normalized_old) :]
        return updated

    candidate_lines = tuple(dict.fromkeys(content.count("\n", 0, idx) + 1 for idx in offsets))
    raise _format_multi_match_error(
        path=path,
        count=len(offsets),
        candidate_lines=candidate_lines,
        reason="multiple_normalized_matches",
        qualifier="after unicode normalization",
    )


def _try_trailing_ws_replace(
    content_lines: list[str],
    old_lines: list[str],
    new_lines: list[str],
    *,
    replace_all: bool,
    path: str,
    eol: str,
    has_trailing_nl: bool,
    match_content_lines: Sequence[str] | None = None,
    match_old_lines: Sequence[str] | None = None,
) -> str | None:
    """Level 2：忽略每行行尾空白进行非重叠滑动窗口匹配。

    ``match_*`` 允许在归一视图上比较，而替换始终落到原始 ``content_lines``。
    """
    window_len = len(old_lines)
    if window_len == 0 or window_len > len(content_lines):
        return None
    compare_content = match_content_lines if match_content_lines is not None else content_lines
    compare_old = match_old_lines if match_old_lines is not None else old_lines
    if len(compare_content) != len(content_lines) or len(compare_old) != window_len:
        return None

    content_rstripped = [line.rstrip() for line in compare_content]
    old_rstripped = [line.rstrip() for line in compare_old]

    matches: list[int] = []
    idx = 0
    limit = len(content_lines) - window_len
    while idx <= limit:
        if content_rstripped[idx : idx + window_len] == old_rstripped:
            matches.append(idx)
            # 非重叠步进，与 Level 1 及 replace_all 语义保持一致
            idx += window_len
        else:
            idx += 1

    if not matches:
        return None

    if len(matches) == 1 or replace_all:
        replacements = [(start, start + window_len, new_lines) for start in matches]
        return _apply_line_replacements(
            content_lines,
            replacements,
            eol=eol,
            has_trailing_nl=has_trailing_nl,
        )

    candidate_lines = tuple(start + 1 for start in matches)
    raise _format_multi_match_error(
        path=path,
        count=len(matches),
        candidate_lines=candidate_lines,
        reason="multiple_trailing_whitespace_matches",
        qualifier="ignoring trailing whitespace",
    )


def _find_indent_matches(
    content_lines: list[str],
    old_lines: list[str],
) -> tuple[str, list[tuple[int, str]]]:
    """在原文行中查找与 ``old_lines`` 相对缩进结构一致的非重叠窗口。"""
    window_len = len(old_lines)
    if window_len == 0 or window_len > len(content_lines):
        return "", []

    old_common, old_dedented = _dedent_lines(old_lines)
    # 至少需要 1 个非空行才进行缩进归一化匹配，防止纯空白块产生无意义偏移匹配
    first_nonempty_offset = next((i for i, line in enumerate(old_dedented) if line), None)
    if first_nonempty_offset is None:
        return old_common, []

    anchor_text = old_lines[first_nonempty_offset].strip()
    content_stripped = [line.strip() for line in content_lines]

    matches: list[tuple[int, str]] = []
    idx = 0
    limit = len(content_lines) - window_len
    while idx <= limit:
        # 先以首个非空行的 strip() 内容做 O(1) 过滤，再计算完整窗口的 dedent
        if content_stripped[idx + first_nonempty_offset] == anchor_text:
            window = content_lines[idx : idx + window_len]
            win_common, win_dedented = _dedent_lines(window)
            if win_dedented == old_dedented:
                matches.append((idx, win_common))
                idx += window_len
                continue
        idx += 1

    return old_common, matches


def _try_indent_replace(
    content_lines: list[str],
    old_lines: list[str],
    new_lines: list[str],
    *,
    replace_all: bool,
    path: str,
    eol: str,
    has_trailing_nl: bool,
    match_content_lines: Sequence[str] | None = None,
    match_old_lines: Sequence[str] | None = None,
) -> str | None:
    """Level 3：缩进归一化匹配，并按目标真实缩进重新对齐回写 ``new_lines``。

    ``match_*`` 允许在归一视图上比较，替换仍基于原始 ``content_lines``。
    """
    compare_content = match_content_lines if match_content_lines is not None else content_lines
    compare_old = match_old_lines if match_old_lines is not None else old_lines
    if len(compare_content) != len(content_lines) or len(compare_old) != len(old_lines):
        return None

    old_common, matches = _find_indent_matches(compare_content, compare_old)
    effective_old_len = len(old_lines)
    effective_new_lines = list(new_lines)

    if not matches:
        # 兜底：若模型在 old_string 首尾多写了空行，去掉首尾空行后再尝试一次缩进匹配
        trimmed_old, lead_removed, tail_removed = _strip_edge_blank_lines(list(compare_old))
        if trimmed_old and len(trimmed_old) < len(compare_old):
            old_common, matches = _find_indent_matches(compare_content, trimmed_old)
            if matches:
                effective_old_len = len(trimmed_old)
                effective_new_lines = _trim_blank_edges(
                    effective_new_lines, lead_removed, tail_removed
                )

    if not matches:
        return None

    if len(matches) == 1 or replace_all:
        replacements = [
            (
                start,
                start + effective_old_len,
                _reindent_lines(effective_new_lines, old_common, win_common),
            )
            for start, win_common in matches
        ]
        return _apply_line_replacements(
            content_lines,
            replacements,
            eol=eol,
            has_trailing_nl=has_trailing_nl,
        )

    candidate_lines = tuple(start + 1 for start, _ in matches)
    raise _format_multi_match_error(
        path=path,
        count=len(matches),
        candidate_lines=candidate_lines,
        reason="multiple_indent_matches",
        qualifier="ignoring indentation offset",
    )


def _select_candidate_starts(
    content_lines: list[str],
    old_core: list[str],
    window_sizes: list[int],
) -> list[int]:
    """大文件下通过行特征粗筛候选起始位置，避免全文件 SequenceMatcher 扫描耗时。"""
    total = len(content_lines)
    min_win = min(window_sizes)
    if total <= _EXHAUSTIVE_SCAN_LINE_LIMIT:
        return list(range(0, max(0, total - min_win + 1)))

    old_tokens = {tok for line in old_core for tok in re.findall(r"\w+", line.lower())}
    old_stripped = {line.strip() for line in old_core if line.strip()}

    line_scores = [0] * total
    for idx, line in enumerate(content_lines):
        stripped = line.strip()
        if not stripped:
            continue
        score = 3 if stripped in old_stripped else 0
        if old_tokens:
            score += len(old_tokens & set(re.findall(r"\w+", stripped.lower())))
        line_scores[idx] = score

    prefix = [0] * (total + 1)
    for idx, score in enumerate(line_scores):
        prefix[idx + 1] = prefix[idx] + score

    span = max(1, len(old_core))
    scored_starts: list[tuple[int, int]] = []
    max_start = max(0, total - min_win)
    for start in range(max_start + 1):
        end = min(total, start + span)
        win_score = prefix[end] - prefix[start]
        if win_score > 0:
            scored_starts.append((win_score, start))

    if not scored_starts:
        step = max(1, (max_start + 1) // _MAX_CANDIDATE_WINDOWS)
        return list(range(0, max_start + 1, step))[:_MAX_CANDIDATE_WINDOWS]

    scored_starts.sort(key=lambda item: (-item[0], item[1]))
    selected: list[int] = []
    seen_buckets: set[int] = set()
    bucket_size = max(1, span // 2)
    for _, start in scored_starts:
        bucket = start // bucket_size
        if bucket in seen_buckets and len(selected) >= _MAX_CANDIDATE_WINDOWS // 2:
            continue
        seen_buckets.add(bucket)
        selected.append(start)
        if start > 0:
            selected.append(start - 1)
        if len(selected) >= _MAX_CANDIDATE_WINDOWS:
            break

    return list(dict.fromkeys(s for s in selected if 0 <= s <= max_start))


def _format_numbered_snippet(content_lines: list[str], ctx_start: int, ctx_end: int) -> str:
    """格式化带 1-based 行号的上下文片段并严格限制总字符数。"""
    width = len(str(ctx_end))
    formatted = "\n".join(
        f"{idx + 1:>{width}} | {content_lines[idx]}" for idx in range(ctx_start, ctx_end)
    )
    if len(formatted) > _MAX_SNIPPET_CHARS:
        cutoff = _MAX_SNIPPET_CHARS - len(_TRUNCATION_SUFFIX)
        return formatted[:cutoff] + _TRUNCATION_SUFFIX
    return formatted


def _build_diagnostic_error(
    content_lines: list[str],
    old_lines: list[str],
    *,
    path: str,
) -> EditMatchError:
    """Level 4：利用 SequenceMatcher 定位最接近片段并生成指导模型修正的错误提示。"""
    target = f"{path!r}" if path else "target content"
    total = len(content_lines)
    if total == 0:
        return EditMatchError(
            f"old_string not found in {target} (file is empty). "
            "Verify the file path or use write_file to populate content.",
            path=path,
            reason="not_found",
            closest_snippet="",
        )

    old_core, _, _ = _strip_edge_blank_lines(old_lines)
    compare_lines = old_core if old_core else old_lines
    target_len = len(compare_lines)
    old_norm = "\n".join(line.strip() for line in compare_lines)
    content_stripped = [line.strip() for line in content_lines]

    raw_sizes = [target_len, max(1, target_len - 1), target_len + 1] if target_len > 1 else [1, 2]
    window_sizes = sorted({min(total, size) for size in raw_sizes if size >= 1})
    candidate_starts = _select_candidate_starts(content_lines, compare_lines, window_sizes)

    best_ratio = 0.0
    best_start = 0
    best_end = min(total, window_sizes[0])
    # 关闭 autojunk，避免高频符号（括号、缩进等）被当成噪音影响代码相似度判定
    matcher = difflib.SequenceMatcher(None, a="", b=old_norm, autojunk=False)

    for start in candidate_starts:
        for win_size in window_sizes:
            end = start + win_size
            if end > total:
                continue
            win_norm = "\n".join(content_stripped[start:end])
            matcher.set_seq1(win_norm)
            if matcher.quick_ratio() < best_ratio:
                continue
            ratio = matcher.ratio()
            # 相似度相同时优先选择窗口行数与 old_string 最接近的片段
            if ratio > best_ratio or (
                ratio == best_ratio
                and abs(win_size - target_len) < abs((best_end - best_start) - target_len)
            ):
                best_ratio = ratio
                best_start = start
                best_end = end

    if best_ratio < _SIMILARITY_THRESHOLD:
        return EditMatchError(
            f"old_string not found in {target}; no similar snippet found "
            f"(best similarity {best_ratio:.0%} < {_SIMILARITY_THRESHOLD:.0%}). "
            "Call read_file to inspect the current file content before retrying.",
            path=path,
            reason="not_found",
            closest_snippet="",
        )

    match_start_line = best_start + 1
    match_end_line = best_end
    ctx_start = max(0, best_start - _CONTEXT_LINES)
    ctx_end = min(total, best_end + _CONTEXT_LINES)
    snippet = _format_numbered_snippet(content_lines, ctx_start, ctx_end)

    ctx_note = (
        f", shown with context lines {ctx_start + 1}-{ctx_end}"
        if (ctx_start + 1 != match_start_line or ctx_end != match_end_line)
        else ""
    )
    message = (
        f"old_string not found in {target}. "
        f"Closest match (similarity {best_ratio:.0%}, lines {match_start_line}-{match_end_line}{ctx_note}):\n"
        f"{snippet}\n"
        "Call read_file if you need more context, then update old_string to match the file exactly."
    )
    return EditMatchError(
        message,
        path=path,
        reason="not_found",
        closest_snippet=snippet,
    )


def _fuzzy_replace_body(
    content: str,
    old_string: str,
    new_string: str,
    *,
    replace_all: bool,
    path: str,
    use_normalized: bool,
) -> str:
    """在原始或 Unicode 归一视图上执行四级匹配流水线。"""
    eol, is_uniform_eol = _detect_eol(content)

    # Level 1 / 1.5：精确匹配（归一视图下先尝试智能标点容错）
    if use_normalized:
        exact_result = _try_normalized_exact_replace(
            content,
            old_string,
            new_string,
            replace_all=replace_all,
            path=path,
            eol=eol,
            is_uniform_eol=is_uniform_eol,
        )
    else:
        exact_result = _try_exact_replace(
            content,
            old_string,
            new_string,
            replace_all=replace_all,
            path=path,
            eol=eol,
            is_uniform_eol=is_uniform_eol,
        )
    if exact_result is not None:
        return exact_result

    content_lines, has_trailing_nl = _split_lines_with_eol(content)
    old_lines, _ = _split_lines_with_eol(old_string)
    new_lines, _ = _split_lines_with_eol(new_string)

    if use_normalized:
        match_content_lines, _ = _split_lines_with_eol(_normalize_for_match(content))
        match_old_lines, _ = _split_lines_with_eol(_normalize_for_match(old_string))
    else:
        match_content_lines = content_lines
        match_old_lines = old_lines

    # Level 2：忽略行尾空白匹配
    trailing_ws_result = _try_trailing_ws_replace(
        content_lines,
        old_lines,
        new_lines,
        replace_all=replace_all,
        path=path,
        eol=eol,
        has_trailing_nl=has_trailing_nl,
        match_content_lines=match_content_lines,
        match_old_lines=match_old_lines,
    )
    if trailing_ws_result is not None:
        return trailing_ws_result

    # Level 3：缩进与空白归一化匹配
    indent_result = _try_indent_replace(
        content_lines,
        old_lines,
        new_lines,
        replace_all=replace_all,
        path=path,
        eol=eol,
        has_trailing_nl=has_trailing_nl,
        match_content_lines=match_content_lines,
        match_old_lines=match_old_lines,
    )
    if indent_result is not None:
        return indent_result

    # Level 4：前 3 级均未命中，生成带最近片段与行号范围的诊断错误
    raise _build_diagnostic_error(content_lines, old_lines, path=path)


def fuzzy_replace(
    content: str,
    old_string: str,
    new_string: str,
    *,
    replace_all: bool = False,
    path: str = "",
) -> str:
    """四级容错代码块替换引擎。

    按顺序依次尝试：精确匹配 → Unicode 归一匹配 → 忽略行尾空白匹配
    → 缩进与空白归一化匹配 → 诊断式失败提示。
    所有替换路径均严格保持原文件换行符风格（``\\r\\n`` vs ``\\n``）、末尾换行习惯
    以及文件开头的 UTF-8 BOM。
    """
    if not old_string:
        raise ValueError("old_string cannot be empty")

    bom, body = _split_bom(content)

    try:
        updated = _fuzzy_replace_body(
            body,
            old_string,
            new_string,
            replace_all=replace_all,
            path=path,
            use_normalized=False,
        )
    except EditMatchError as original_error:
        # 多处命中等歧义不应通过归一化“绕过”，直接回传原始诊断
        if original_error.reason != "not_found":
            raise
        # 归一化不改变任何字符时无需重复扫描
        if _normalize_for_match(body) == body and _normalize_for_match(old_string) == old_string:
            raise
        try:
            updated = _fuzzy_replace_body(
                body,
                old_string,
                new_string,
                replace_all=replace_all,
                path=path,
                use_normalized=True,
            )
        except EditMatchError as normalized_error:
            # 归一视图仍未命中时保留原始诊断，便于模型按真实内容修正
            if normalized_error.reason == "not_found":
                raise original_error from None
            raise

    return bom + updated


def apply_edits(
    content: str,
    edits: Sequence[Mapping[str, object]],
    *,
    path: str = "",
) -> str:
    """在内存中顺序应用多个编辑块，实现“全有或全无”的原子编辑。

    任一块校验失败或匹配失败都会抛出带块序号的 :class:`EditMatchError`，
    调用方此时不应把任何中间结果写回磁盘。全部成功才返回最终内容。
    """
    if isinstance(edits, (str, bytes, bytearray)) or not isinstance(edits, Sequence):
        raise ValueError("edits must be an array of {old_string, new_string} objects")
    if not edits:
        raise ValueError("edits must contain at least one replacement")

    total = len(edits)
    current = content
    for index, edit in enumerate(edits):
        if not isinstance(edit, Mapping):
            raise ValueError(f"edits[{index}] must be an object")
        old_string = edit.get("old_string")
        new_string = edit.get("new_string")
        if not isinstance(old_string, str) or not old_string:
            raise ValueError(f"edits[{index}].old_string is required and cannot be empty")
        if not isinstance(new_string, str):
            raise ValueError(f"edits[{index}].new_string is required")
        replace_all = _coerce_bool(edit.get("replace_all", False))
        try:
            current = fuzzy_replace(
                current,
                old_string,
                new_string,
                replace_all=replace_all,
                path=path,
            )
        except EditMatchError as exc:
            location = f" in {path!r}" if path else ""
            raise EditMatchError(
                f"edits[{index}] of {total} failed{location}; no changes were written:\n{exc}",
                path=exc.path,
                reason=exc.reason,
                candidate_lines=exc.candidate_lines,
                closest_snippet=exc.closest_snippet,
            ) from exc
    return current
