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
import errno
import heapq
import os
import re
import stat
import tempfile
import time
import weakref
from collections.abc import AsyncIterator, Iterable, Mapping, Sequence
from contextlib import AsyncExitStack, asynccontextmanager
from contextvars import ContextVar
from typing import Any

_SIMILARITY_THRESHOLD = 0.35
_CONTEXT_LINES = 2
_MAX_SNIPPET_CHARS = 800
_TRUNCATION_SUFFIX = "\n... (truncated)"
_EXHAUSTIVE_SCAN_LINE_LIMIT = 400
_MAX_CANDIDATE_WINDOWS = 80

# 多块编辑安全阈值：块数上限防止一次请求展开过多匹配扫描；
# 内容体积上限防止 replace_all 在多块之间指数放大导致 OOM；
# 命中数上限防止超大命中集合在重叠检测前被完整枚举并两两比较。
MAX_EDIT_BLOCKS = 100
MAX_EDIT_CONTENT_BYTES = 5 * 1024 * 1024
MAX_EDIT_MATCH_HITS = 10_000
MAX_TOTAL_EDIT_SPANS = 50_000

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

# 进程内文件写锁表：弱引用事件循环 -> {规范化绝对路径: (锁, 引用计数)}。
# 以事件循环对象为弱键，循环被回收时整张子表随之释放；子表内引用计数归零后
# 立即弹出路径键，长时间运行不会累积已关闭循环或已释放文件的锁对象。
_FILE_WRITE_LOCKS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[str, tuple[asyncio.Lock, int]]
] = weakref.WeakKeyDictionary()

# 当前任务已持有的写锁集合，元素为 (规范化路径, 任务 id)。
# 绑定任务 id 是为了支持同一任务内的嵌套重入，同时避免父任务持锁时创建的子任务
# 继承上下文后被误判为“已持锁”而绕过互斥。
_HELD_WRITE_LOCKS: ContextVar[frozenset[tuple[str, int]]] = ContextVar(
    "codehive_held_write_locks", default=frozenset()
)


def _lock_key(path: str | os.PathLike[str]) -> str:
    """生成写锁键：realpath 解析符号链接别名后再做大小写归一。

    同一文件经 symlink / junction / ``..`` 等不同写法访问时必须命中同一把锁。
    """
    return os.path.normcase(os.path.realpath(os.fspath(path)))


@asynccontextmanager
async def file_write_lock(path: str | os.PathLike[str]) -> AsyncIterator[None]:
    """按解析后路径串行化同一文件的写操作（仅进程内，不跨进程）。

    锁按事件循环隔离（弱引用键，事件循环回收后整张子表自动释放），避免 pytest
    等场景下跨事件循环复用同一把锁；引用计数归零后立即回收路径键，长时间运行
    不会累积路径键。

    同一 asyncio 任务内对同一路径的嵌套获取是可重入的（直接放行，不会自锁死）；
    父任务持锁期间创建的子任务不视为重入，仍需排队等待。
    """
    loop = asyncio.get_running_loop()
    key = _lock_key(path)
    current_task = asyncio.current_task()
    holder = (key, id(current_task) if current_task is not None else id(loop))
    held = _HELD_WRITE_LOCKS.get()
    if holder in held:
        # 当前任务已持有同一把锁，直接放行，由最外层负责释放
        yield
        return

    loop_locks = _FILE_WRITE_LOCKS.get(loop)
    if loop_locks is None:
        loop_locks = {}
        _FILE_WRITE_LOCKS[loop] = loop_locks
    entry = loop_locks.get(key)
    if entry is None:
        entry = (asyncio.Lock(), 0)
    lock, refs = entry
    loop_locks[key] = (lock, refs + 1)
    try:
        async with lock:
            token = _HELD_WRITE_LOCKS.set(held | {holder})
            try:
                yield
            finally:
                _HELD_WRITE_LOCKS.reset(token)
    finally:
        current = loop_locks.get(key)
        if current is not None:
            current_lock, current_refs = current
            if current_refs <= 1:
                loop_locks.pop(key, None)
                # 子表清空后连同弱键条目一并移除，便于观察回收结果
                if not loop_locks:
                    _FILE_WRITE_LOCKS.pop(loop, None)
            else:
                loop_locks[key] = (current_lock, current_refs - 1)


# 临时文件前缀预留字节数：常见 NAME_MAX 为 255，扣除 mkstemp 随机串与 ".tmp" 后缀后仍安全
_TEMP_PREFIX_BYTE_BUDGET = 200
# Windows 上 os.replace 常见瞬时失败（杀毒/索引器占用）的退避重试间隔（秒）
_REPLACE_RETRY_DELAYS = (0.01, 0.02, 0.05, 0.1, 0.2)


def _temp_prefix(target_basename: str) -> str:
    """构造不会超过文件名长度上限的临时文件前缀（长文件名按字节安全截断）。"""
    basename = target_basename
    prefix = f".{basename}."
    while basename and len(os.fsencode(prefix)) > _TEMP_PREFIX_BYTE_BUDGET:
        basename = basename[:-1]
        prefix = f".{basename}."
    return prefix


def _default_new_file_mode() -> int:
    """读取当前 umask，返回新文件应使用的默认权限位（与直接 open 创建一致）。"""
    try:
        current_umask = os.umask(0)
        os.umask(current_umask)
    except OSError:
        return 0o644
    return 0o666 & ~current_umask


def _is_transient_replace_error(exc: OSError) -> bool:
    """判断 ``os.replace`` 失败是否属于可短暂退避重试的 Windows 占用类错误。"""
    winerror = getattr(exc, "winerror", None)
    if winerror in {5, 32}:  # ERROR_ACCESS_DENIED / ERROR_SHARING_VIOLATION
        return True
    return exc.errno in {errno.EACCES, errno.EPERM, errno.EBUSY}


def _replace_with_retry(source: str, target: str) -> None:
    """``os.replace`` 遇到瞬时占用错误时短暂退避重试，其余错误立即抛出。"""
    for delay in _REPLACE_RETRY_DELAYS:
        try:
            os.replace(source, target)
            return
        except OSError as exc:
            if not _is_transient_replace_error(exc):
                raise
            time.sleep(delay)
    os.replace(source, target)


def _restore_writable_and_unlink(path: str) -> None:
    """清理临时文件；只读文件（含 Windows 只读位）先恢复写权限再删除。"""
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
        if not mode & stat.S_IWRITE:
            os.chmod(path, mode | stat.S_IWRITE)
    except OSError:
        pass
    try:
        os.unlink(path)
    except OSError:
        pass


def atomic_write_bytes(path: str | os.PathLike[str], data: bytes) -> None:
    """同目录临时文件 + ``os.replace`` 原子落盘。

    写入过程先落到目标同目录的临时文件并 ``fsync``，完成后一次性替换目标；
    进程中断或写入失败只会留下临时文件（本函数负责清理），不会产生半截文件。
    已存在文件沿用原权限位，新文件按当前 ``umask`` 计算默认权限。Windows 上
    ``os.replace`` 遇到杀毒/索引器短暂占用会退避重试；只读目标导致的残留临时
    文件在清理前会先恢复写权限；超长文件名会截断临时前缀以避开 NAME_MAX。
    """
    target = os.fspath(path)
    directory = os.path.dirname(os.path.abspath(target)) or os.curdir
    fd, temp_path = tempfile.mkstemp(
        prefix=_temp_prefix(os.path.basename(target)),
        suffix=".tmp",
        dir=directory,
    )
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        try:
            mode = stat.S_IMODE(os.stat(target).st_mode)
        except OSError:
            # 新建文件：0o666 扣除当前 umask，避免固定 0o644 覆盖用户 umask 策略
            mode = _default_new_file_mode()
        try:
            os.chmod(temp_path, mode)
        except OSError:
            # Windows 上 chmod 能力有限，权限保持失败不应阻断写入
            pass
        _replace_with_retry(temp_path, target)
    except BaseException:
        _restore_writable_and_unlink(temp_path)
        raise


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


def _encoded_len(text: str) -> int:
    """返回文本的 UTF-8 字节长度（与落盘体积口径一致）。"""
    return len(text.encode("utf-8"))


def _format_bytes_limit(limit: int) -> str:
    """把字节上限格式化为便于模型理解的 5 MiB / 800 KiB / 512 bytes 描述。"""
    if limit and limit % (1024 * 1024) == 0:
        return f"{limit // (1024 * 1024)} MiB"
    if limit and limit % 1024 == 0:
        return f"{limit // 1024} KiB"
    return f"{limit} bytes"


def _raise_if_content_too_large(
    projected_bytes: int,
    *,
    path: str,
    context: str,
    max_bytes: int | None = None,
) -> None:
    """替换真正构建结果前预检体积，超限立即失败，避免先分配巨大字符串再检查。

    ``max_bytes`` 为空时退回全局 ``MAX_EDIT_CONTENT_BYTES``；调用方传入自定义
    上限时必须实际采用该上限，否则局部收紧的安全阈值会静默失效。
    """
    limit = MAX_EDIT_CONTENT_BYTES if max_bytes is None else max_bytes
    if projected_bytes <= limit:
        return
    target = f"{path!r}" if path else "content"
    raise EditMatchError(
        f"edited content exceeds {_format_bytes_limit(limit)} safety limit: {context} "
        f"would grow {target} to {projected_bytes} bytes. "
        "Reduce replace_all scope or new_string size.",
        path=path,
        reason="content_too_large",
    )


def _raise_too_many_matches(*, path: str, limit: int, detail: str = "") -> None:
    """命中数超过安全上限时立即失败，避免枚举与比较超大区间集合耗尽内存。"""
    target = f"{path!r}" if path else "the target content"
    suffix = f" ({detail})" if detail else ""
    raise EditMatchError(
        f"edit matches exceed the safety limit of {limit} hits in {target}{suffix}; "
        "this edit could exhaust memory. Provide a longer old_string with more surrounding "
        "context, split the change into smaller edits, or avoid replace_all for this pattern.",
        path=path,
        reason="too_many_matches",
    )


def _enforce_exact_growth(
    content: str,
    target_old: str,
    target_new: str,
    hits: int,
    *,
    path: str,
    max_bytes: int | None,
) -> None:
    """精确子串替换前按命中次数预估输出体积。"""
    if max_bytes is None or hits <= 0:
        return
    projected = _encoded_len(content) + hits * (_encoded_len(target_new) - _encoded_len(target_old))
    if projected > max_bytes:
        _raise_if_content_too_large(projected, path=path, context="edit", max_bytes=max_bytes)


def _project_line_replacement_bytes(
    content_lines: Sequence[str],
    replacements: Sequence[tuple[int, int, list[str]]],
    *,
    eol: str,
    has_trailing_nl: bool,
) -> int:
    """按行窗口替换列表精确预估结果字节数（含换行符）。"""
    eol_bytes = _encoded_len(eol)
    total = sum(_encoded_len(line) for line in content_lines)
    total += (max(0, len(content_lines) - 1) + (1 if has_trailing_nl else 0)) * eol_bytes
    for start, end, new_lines in replacements:
        removed = sum(_encoded_len(line) for line in content_lines[start:end])
        added = sum(_encoded_len(line) for line in new_lines)
        total += added - removed + (len(new_lines) - (end - start)) * eol_bytes
    return max(total, 0)


def _enforce_line_replacements(
    content_lines: Sequence[str],
    replacements: Sequence[tuple[int, int, list[str]]],
    *,
    eol: str,
    has_trailing_nl: bool,
    path: str,
    max_bytes: int | None,
) -> None:
    """按行窗口替换前预检输出体积上限。"""
    if max_bytes is None:
        return
    projected = _project_line_replacement_bytes(
        content_lines, replacements, eol=eol, has_trailing_nl=has_trailing_nl
    )
    if projected > max_bytes:
        _raise_if_content_too_large(projected, path=path, context="edit", max_bytes=max_bytes)


def _reindent_byte_profile(new_lines: Sequence[str], old_common: str) -> tuple[int, int, int]:
    """在不构造结果的前提下计算 Level 3 重缩进后的字节特征。

    返回 ``(base_len, nonblank_count, suffix_bytes)``：``base_len`` 为
    ``_reindent_lines`` 实际采用的基准缩进长度，``nonblank_count`` 为非空行数，
    ``suffix_bytes`` 为所有非空行去除基准缩进后的 UTF-8 字节总和。由于这些量
    与命中窗口的 ``win_common`` 无关，可在全部命中上复用，从而把体积预检降为
    O(命中数) 的纯数学计算，避免 10,000 × 5 MiB 的重缩进结果被提前物化。
    """
    # 与 _reindent_lines 的基准选择逻辑保持完全一致
    if all((not line.strip()) or line.startswith(old_common) for line in new_lines):
        base_common = old_common
    else:
        base_common = _common_indent(new_lines)
    base_len = len(base_common)
    nonblank_count = 0
    suffix_bytes = 0
    for line in new_lines:
        if not line.strip():
            continue
        nonblank_count += 1
        suffix_bytes += _encoded_len(line[base_len:])
    return base_len, nonblank_count, suffix_bytes


def _enforce_indent_replacements(
    content_lines: Sequence[str],
    matches: Sequence[tuple[int, str]],
    old_common: str,
    new_lines: Sequence[str],
    effective_old_len: int,
    *,
    eol: str,
    has_trailing_nl: bool,
    path: str,
    max_bytes: int | None,
) -> None:
    """Level 3 重缩进前的数学体积预检：先算字节数，超限则不物化任何新行。

    ``matches`` 为非重叠窗口，因此所有命中窗口的 ``removed`` 字节之和不超过
    整个文件，整体复杂度为 O(文件行数 + 命中数)，不会随单个大 ``new_string``
    与命中数相乘而放大内存。
    """
    if not matches:
        return
    # fuzzy_replace 未显式传上限（如 PatchOverlay）时也必须使用全局 5 MiB 防线，
    # 否则 Level 3 仍会先物化全部重缩进结果再检查，重新暴露 OOM 路径。
    limit = MAX_EDIT_CONTENT_BYTES if max_bytes is None else max_bytes
    _, nonblank_count, suffix_bytes = _reindent_byte_profile(new_lines, old_common)
    eol_bytes = _encoded_len(eol)
    projected = _project_line_replacement_bytes(
        content_lines, [], eol=eol, has_trailing_nl=has_trailing_nl
    )
    line_delta = len(new_lines) - effective_old_len
    for start, win_common in matches:
        removed = sum(
            _encoded_len(line) for line in content_lines[start : start + effective_old_len]
        )
        added = suffix_bytes + nonblank_count * _encoded_len(win_common)
        projected += added - removed + line_delta * eol_bytes
    if projected > limit:
        _raise_if_content_too_large(projected, path=path, context="edit", max_bytes=limit)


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


def _scan_offsets(
    content: str,
    needle: str,
    *,
    max_hits: int | None = None,
    path: str = "",
) -> list[int]:
    """扫描 ``needle`` 在 ``content`` 中的非重叠命中起点。

    ``max_hits`` 非空时，命中数超过上限立即抛出 ``too_many_matches``，
    避免为病态输入（如 5 MiB 文件里 ``old_string="a"``）构造巨型偏移列表。
    """
    offsets: list[int] = []
    pos = 0
    step = len(needle)
    while True:
        idx = content.find(needle, pos)
        if idx == -1:
            break
        offsets.append(idx)
        if max_hits is not None and len(offsets) > max_hits:
            _raise_too_many_matches(path=path, limit=max_hits)
        pos = idx + step
    return offsets


def _replace_at_offsets(
    content: str,
    offsets: Sequence[int],
    span_len: int,
    replacement: str,
) -> str:
    """按升序非重叠偏移一次性拼装替换结果，避免逐次切片造成 O(hits × size) 复制。"""
    parts: list[str] = []
    cursor = 0
    for idx in offsets:
        parts.append(content[cursor:idx])
        parts.append(replacement)
        cursor = idx + span_len
    parts.append(content[cursor:])
    return "".join(parts)


def _resolve_exact_target_old(
    content: str,
    old_string: str,
    *,
    eol: str,
    is_uniform_eol: bool,
) -> str:
    """当文件换行统一时，兼容模型传入的 LF/CRLF 差异。"""
    target_old = old_string
    if target_old not in content and is_uniform_eol and "\n" in content:
        adapted_old = _normalize_eol(old_string, eol)
        if adapted_old in content:
            target_old = adapted_old
    return target_old


def _try_exact_replace(
    content: str,
    old_string: str,
    new_string: str,
    *,
    replace_all: bool,
    path: str,
    eol: str,
    is_uniform_eol: bool,
    max_bytes: int | None = None,
) -> str | None:
    """Level 1：精确子串匹配；当文件换行统一时兼容模型传入的换行符差异。"""
    target_old = _resolve_exact_target_old(
        content, old_string, eol=eol, is_uniform_eol=is_uniform_eol
    )
    # 先用 C 级 count 获得非重叠命中数：replace_all 无需枚举偏移，
    # 可在构建结果前按命中数完成体积预检，命中量再大也不会产生偏移列表。
    hits = content.count(target_old)
    if hits == 0:
        return None

    # 若原文件自身带有换行符，则统一新片段的换行风格，避免 CRLF 文件混入孤立 \n
    target_new = _normalize_eol(new_string, eol) if "\n" in content else new_string
    if hits == 1:
        _enforce_exact_growth(content, target_old, target_new, 1, path=path, max_bytes=max_bytes)
        return content.replace(target_old, target_new, 1)
    if replace_all:
        _enforce_exact_growth(content, target_old, target_new, hits, path=path, max_bytes=max_bytes)
        return content.replace(target_old, target_new)

    # 多处命中且未开启 replace_all：最多枚举上限内的起点用于歧义诊断
    offsets = _scan_offsets(content, target_old, max_hits=MAX_EDIT_MATCH_HITS, path=path)
    candidate_lines = tuple(dict.fromkeys(content.count("\n", 0, idx) + 1 for idx in offsets))
    raise _format_multi_match_error(
        path=path,
        count=hits,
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
    max_bytes: int | None = None,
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

    # 与精确匹配一致：先做无分配的计数，replace_all 超限可在枚举偏移前失败
    hits = normalized_content.count(normalized_old)
    if hits == 0:
        return None

    target_new = _normalize_eol(new_string, eol) if "\n" in content else new_string
    if hits == 1:
        idx = normalized_content.find(normalized_old)
        if max_bytes is not None:
            removed = _encoded_len(content[idx : idx + len(normalized_old)])
            _raise_if_content_too_large(
                _encoded_len(content) - removed + _encoded_len(target_new),
                path=path,
                context="edit",
                max_bytes=max_bytes,
            )
        return content[:idx] + target_new + content[idx + len(normalized_old) :]
    if replace_all:
        if hits > MAX_EDIT_MATCH_HITS:
            _raise_too_many_matches(
                path=path,
                limit=MAX_EDIT_MATCH_HITS,
                detail="replace_all on a unicode-normalized match",
            )
        offsets = _scan_offsets(
            normalized_content,
            normalized_old,
            max_hits=MAX_EDIT_MATCH_HITS,
            path=path,
        )
        if max_bytes is not None:
            removed = sum(_encoded_len(content[idx : idx + len(normalized_old)]) for idx in offsets)
            _raise_if_content_too_large(
                _encoded_len(content) - removed + len(offsets) * _encoded_len(target_new),
                path=path,
                context="edit",
                max_bytes=max_bytes,
            )
        return _replace_at_offsets(content, offsets, len(normalized_old), target_new)

    offsets = _scan_offsets(
        normalized_content,
        normalized_old,
        max_hits=MAX_EDIT_MATCH_HITS,
        path=path,
    )
    candidate_lines = tuple(dict.fromkeys(content.count("\n", 0, idx) + 1 for idx in offsets))
    raise _format_multi_match_error(
        path=path,
        count=hits,
        candidate_lines=candidate_lines,
        reason="multiple_normalized_matches",
        qualifier="after unicode normalization",
    )


def _find_trailing_ws_matches(
    content_lines: Sequence[str],
    old_lines: Sequence[str],
    match_content_lines: Sequence[str] | None = None,
    match_old_lines: Sequence[str] | None = None,
    *,
    max_hits: int | None = None,
    path: str = "",
) -> list[int]:
    """忽略行尾空白进行非重叠滑动窗口匹配，返回命中的起始行下标。

    ``max_hits`` 非空时命中数超限立即报错，避免构造超大窗口列表。
    """
    window_len = len(old_lines)
    if window_len == 0 or window_len > len(content_lines):
        return []
    compare_content = match_content_lines if match_content_lines is not None else content_lines
    compare_old = match_old_lines if match_old_lines is not None else old_lines
    if len(compare_content) != len(content_lines) or len(compare_old) != window_len:
        return []

    content_rstripped = [line.rstrip() for line in compare_content]
    old_rstripped = [line.rstrip() for line in compare_old]

    matches: list[int] = []
    idx = 0
    limit = len(content_lines) - window_len
    while idx <= limit:
        if content_rstripped[idx : idx + window_len] == old_rstripped:
            matches.append(idx)
            if max_hits is not None and len(matches) > max_hits:
                _raise_too_many_matches(path=path, limit=max_hits)
            # 非重叠步进，与 Level 1 及 replace_all 语义保持一致
            idx += window_len
        else:
            idx += 1
    return matches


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
    max_bytes: int | None = None,
) -> str | None:
    """Level 2：忽略每行行尾空白进行非重叠滑动窗口匹配。

    ``match_*`` 允许在归一视图上比较，而替换始终落到原始 ``content_lines``。
    """
    window_len = len(old_lines)
    matches = _find_trailing_ws_matches(
        content_lines,
        old_lines,
        match_content_lines,
        match_old_lines,
        max_hits=MAX_EDIT_MATCH_HITS,
        path=path,
    )
    if not matches:
        return None

    if len(matches) == 1 or replace_all:
        replacements = [(start, start + window_len, new_lines) for start in matches]
        _enforce_line_replacements(
            content_lines,
            replacements,
            eol=eol,
            has_trailing_nl=has_trailing_nl,
            path=path,
            max_bytes=max_bytes,
        )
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
    *,
    max_hits: int | None = None,
    path: str = "",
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
                if max_hits is not None and len(matches) > max_hits:
                    _raise_too_many_matches(path=path, limit=max_hits)
                idx += window_len
                continue
        idx += 1

    return old_common, matches


def _resolve_indent_matches(
    compare_content: Sequence[str],
    compare_old: Sequence[str],
    *,
    max_hits: int | None = None,
    path: str = "",
) -> tuple[str, list[tuple[int, str]], int, int, int]:
    """查找缩进归一化匹配，并在无命中时应用首尾空行兜底。

    返回 ``(old_common, matches, effective_old_len, lead_removed, tail_removed)``。
    """
    old_common, matches = _find_indent_matches(
        compare_content, compare_old, max_hits=max_hits, path=path
    )
    effective_old_len = len(compare_old)
    lead_removed = 0
    tail_removed = 0

    if not matches:
        # 兜底：若模型在 old_string 首尾多写了空行，去掉首尾空行后再尝试一次缩进匹配
        trimmed_old, lead_removed, tail_removed = _strip_edge_blank_lines(list(compare_old))
        if trimmed_old and len(trimmed_old) < len(compare_old):
            old_common, matches = _find_indent_matches(
                compare_content, trimmed_old, max_hits=max_hits, path=path
            )
            if matches:
                effective_old_len = len(trimmed_old)
            else:
                lead_removed = 0
                tail_removed = 0
    return old_common, matches, effective_old_len, lead_removed, tail_removed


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
    max_bytes: int | None = None,
) -> str | None:
    """Level 3：缩进归一化匹配，并按目标真实缩进重新对齐回写 ``new_lines``。

    ``match_*`` 允许在归一视图上比较，替换仍基于原始 ``content_lines``。
    """
    compare_content = match_content_lines if match_content_lines is not None else content_lines
    compare_old = match_old_lines if match_old_lines is not None else old_lines
    if len(compare_content) != len(content_lines) or len(compare_old) != len(old_lines):
        return None

    old_common, matches, effective_old_len, lead_removed, tail_removed = _resolve_indent_matches(
        compare_content,
        compare_old,
        max_hits=MAX_EDIT_MATCH_HITS,
        path=path,
    )
    effective_new_lines = list(new_lines)
    if matches and effective_old_len != len(old_lines):
        effective_new_lines = _trim_blank_edges(effective_new_lines, lead_removed, tail_removed)

    if not matches:
        return None

    if len(matches) == 1 or replace_all:
        # 先做纯数学字节预检：命中数 × 单块 new_string 的重缩进结果不能被提前物化，
        # 否则 10,000 命中 × 5 MiB 会瞬间分配数十 GB 内存。
        _enforce_indent_replacements(
            content_lines,
            matches,
            old_common,
            effective_new_lines,
            effective_old_len,
            eol=eol,
            has_trailing_nl=has_trailing_nl,
            path=path,
            max_bytes=max_bytes,
        )
        replacements = [
            (
                start,
                start + effective_old_len,
                _reindent_lines(effective_new_lines, old_common, win_common),
            )
            for start, win_common in matches
        ]
        # 预检通过后再以真实结果复核一次，兼容混合换行等近似口径差异
        _enforce_line_replacements(
            content_lines,
            replacements,
            eol=eol,
            has_trailing_nl=has_trailing_nl,
            path=path,
            max_bytes=max_bytes,
        )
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
    max_bytes: int | None = None,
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
            max_bytes=max_bytes,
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
            max_bytes=max_bytes,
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
        max_bytes=max_bytes,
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
        max_bytes=max_bytes,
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
    max_bytes: int | None = None,
) -> str:
    """四级容错代码块替换引擎。

    按顺序依次尝试：精确匹配 → Unicode 归一匹配 → 忽略行尾空白匹配
    → 缩进与空白归一化匹配 → 诊断式失败提示。
    所有替换路径均严格保持原文件换行符风格（``\\r\\n`` vs ``\\n``）、末尾换行习惯
    以及文件开头的 UTF-8 BOM。``max_bytes`` 非空时，会在真正构建替换结果前按
    命中次数预估输出体积，超限立即抛错，防止 ``replace_all`` 造成内存膨胀。
    """
    if not old_string:
        raise ValueError("old_string cannot be empty")

    bom, body = _split_bom(content)
    # 文件已有 BOM 时，模型误带的 new_string 前导 BOM 不应再拼出一个双 BOM
    if bom and new_string.startswith("﻿"):
        new_string = new_string[1:]

    try:
        updated = _fuzzy_replace_body(
            body,
            old_string,
            new_string,
            replace_all=replace_all,
            path=path,
            use_normalized=False,
            max_bytes=max_bytes,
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
                max_bytes=max_bytes,
            )
        except EditMatchError as normalized_error:
            # 归一视图仍未命中时保留原始诊断，便于模型按真实内容修正
            if normalized_error.reason == "not_found":
                raise original_error from None
            raise

    return bom + updated


def _line_start_offsets(text: str) -> list[int]:
    """返回每行起始字符偏移，兼容 ``\\r\\n`` 与 ``\\n`` 混合换行。"""
    starts = [0]
    for match in re.finditer(r"\r\n|\n", text):
        starts.append(match.end())
    return starts


def _line_window_span(
    starts: Sequence[int],
    text_length: int,
    start: int,
    end: int,
) -> tuple[int, int]:
    """把行窗口 ``[start, end)`` 映射为字符区间（包含窗口末尾换行符）。"""
    span_start = starts[start] if start < len(starts) else text_length
    span_end = starts[end] if end < len(starts) else text_length
    return span_start, span_end


def _find_edit_spans(
    content: str,
    old_string: str,
    *,
    path: str = "",
) -> list[tuple[int, int]]:
    """按 :func:`fuzzy_replace` 的匹配优先级返回 ``old_string`` 的命中字符区间。

    区间坐标基于去掉文件头 BOM 后的原文；长度不变的 Unicode 归一映射可直接
    映射回原文。未命中时抛出与 ``fuzzy_replace`` 一致的诊断异常。
    """
    _, body = _split_bom(content)
    eol, is_uniform_eol = _detect_eol(body)

    # Level 1：精确匹配（含 LF/CRLF 适配）
    target_old = _resolve_exact_target_old(body, old_string, eol=eol, is_uniform_eol=is_uniform_eol)
    offsets = _scan_offsets(body, target_old, max_hits=MAX_EDIT_MATCH_HITS, path=path)
    if offsets:
        return [(offset, offset + len(target_old)) for offset in offsets]

    content_lines, _ = _split_lines_with_eol(body)
    old_lines, _ = _split_lines_with_eol(old_string)
    line_starts = _line_start_offsets(body)
    body_len = len(body)

    # Level 2：忽略行尾空白
    starts = _find_trailing_ws_matches(
        content_lines,
        old_lines,
        max_hits=MAX_EDIT_MATCH_HITS,
        path=path,
    )
    if starts:
        return [
            _line_window_span(line_starts, body_len, start, start + len(old_lines))
            for start in starts
        ]

    # Level 3：缩进归一化（含首尾空行兜底）
    _, matches, effective_old_len, _, _ = _resolve_indent_matches(
        content_lines,
        old_lines,
        max_hits=MAX_EDIT_MATCH_HITS,
        path=path,
    )
    if matches:
        return [
            _line_window_span(line_starts, body_len, start, start + effective_old_len)
            for start, _ in matches
        ]

    # 归一化第二遍：仅在归一确实改变文本时尝试，与 fuzzy_replace 保持一致
    if _normalize_for_match(body) != body or _normalize_for_match(old_string) != old_string:
        normalized_content = _normalize_for_match(body)
        normalized_target_old = old_string
        if normalized_target_old not in body and is_uniform_eol and "\n" in body:
            normalized_target_old = _normalize_eol(old_string, eol)
        normalized_old = _normalize_for_match(normalized_target_old)
        if len(normalized_content) == len(body) and normalized_old:
            offsets = _scan_offsets(
                normalized_content,
                normalized_old,
                max_hits=MAX_EDIT_MATCH_HITS,
                path=path,
            )
            if offsets:
                return [(offset, offset + len(normalized_old)) for offset in offsets]

        normalized_lines, _ = _split_lines_with_eol(normalized_content)
        normalized_old_lines, _ = _split_lines_with_eol(normalized_old)
        starts = _find_trailing_ws_matches(
            content_lines,
            old_lines,
            normalized_lines,
            normalized_old_lines,
            max_hits=MAX_EDIT_MATCH_HITS,
            path=path,
        )
        if starts:
            return [
                _line_window_span(line_starts, body_len, start, start + len(old_lines))
                for start in starts
            ]

        # Level 3 归一：除偏移映射前提（长度不变）外，还要求归一前后行数完全相等，
        # 否则行窗口下标可能错位，把替换写到错误行。
        if len(normalized_lines) == len(content_lines) and len(normalized_old_lines) == len(
            old_lines
        ):
            _, matches, effective_old_len, _, _ = _resolve_indent_matches(
                normalized_lines,
                normalized_old_lines,
                max_hits=MAX_EDIT_MATCH_HITS,
                path=path,
            )
            if matches:
                return [
                    _line_window_span(line_starts, body_len, start, start + effective_old_len)
                    for start, _ in matches
                ]

    raise _build_diagnostic_error(content_lines, old_lines, path=path)


def _span_lines(body: str, spans: Sequence[tuple[int, int]]) -> tuple[int, ...]:
    """把字符区间折算为去重后的 1-based 起始行号。"""
    return tuple(sorted({body.count("\n", 0, start) + 1 for start, _ in spans}))


def _raise_multi_match_for_offsets(
    content: str,
    offsets: Sequence[int],
    *,
    path: str,
    reason: str,
    qualifier: str = "",
) -> None:
    """按字符偏移集合抛出与 ``fuzzy_replace`` 一致的多处命中歧义错误。"""
    candidate_lines = tuple(dict.fromkeys(content.count("\n", 0, offset) + 1 for offset in offsets))
    raise _format_multi_match_error(
        path=path,
        count=len(offsets),
        candidate_lines=candidate_lines,
        reason=reason,
        qualifier=qualifier,
    )


def _raise_multi_match_for_lines(
    starts: Sequence[int],
    *,
    path: str,
    reason: str,
    qualifier: str = "",
) -> None:
    """按行窗口起点抛出与 ``fuzzy_replace`` 一致的多处命中歧义错误。"""
    raise _format_multi_match_error(
        path=path,
        count=len(starts),
        candidate_lines=tuple(start + 1 for start in starts),
        reason=reason,
        qualifier=qualifier,
    )


def _preceding_eol_length(body: str, position: int) -> int:
    """返回 ``position`` 之前紧邻换行符的长度，兼容 CRLF 与 LF 混合文件。"""
    if position >= 2 and body[position - 2 : position] == "\r\n":
        return 2
    if position >= 1 and body[position - 1 : position] == "\n":
        return 1
    return 0


def _line_window_operation(
    start: int,
    end: int,
    replacement_lines: Sequence[str],
    *,
    content_line_count: int,
    line_starts: Sequence[int],
    body_len: int,
    has_trailing_nl: bool,
    eol: str,
    body: str,
) -> tuple[int, int, str]:
    """把行窗口替换折算为字符区间替换，结果与 ``_apply_line_replacements`` 一致。"""
    char_start, char_end = _line_window_span(line_starts, body_len, start, end)
    text = eol.join(replacement_lines)
    # 窗口末行在原文中带有换行符时才补回换行；文件末尾无换行时保持无换行
    if replacement_lines and (end < content_line_count or has_trailing_nl):
        text += eol
    elif not replacement_lines and (
        end == content_line_count and not has_trailing_nl and start > 0
    ):
        # 删除“无末尾换行的最后一行”时窗口自身不含尾部换行，必须连带删除前一行
        # 的分隔换行，否则结果会多留一个空行（与按行数组重建的旧实现不一致）。
        char_start -= _preceding_eol_length(body, char_start)
    return char_start, char_end, text


def _resolve_edit_operations(
    content: str,
    old_string: str,
    new_string: str,
    *,
    replace_all: bool,
    path: str = "",
    max_bytes: int | None = None,
) -> list[tuple[int, int, str]]:
    """在原文上统一定位单块编辑的全部命中，返回 ``(start, end, replacement)``。

    匹配优先级与 :func:`fuzzy_replace` 完全一致，但只做一次定位、不在块间传递
    修改结果；所有坐标均相对去掉 BOM 后的原文，由 :func:`apply_edits` 一次性
    按偏移倒序拼接，从根本上消除跨块级联、BOM 不对称与混合 EOL 漂移。
    体积预检在构造任何重缩进结果之前完成，超限立即抛出 ``content_too_large``。
    """
    bom, body = _split_bom(content)
    # 与 fuzzy_replace 一致：文件已有 BOM 时，模型误带的 new_string 前导 BOM 需去掉
    if bom and new_string.startswith("﻿"):
        new_string = new_string[1:]
    eol, is_uniform_eol = _detect_eol(body)

    # Level 1：精确匹配（含 LF/CRLF 适配）
    target_old = _resolve_exact_target_old(body, old_string, eol=eol, is_uniform_eol=is_uniform_eol)
    # 先用 C 级 count 完成体积预检，replace_all 命中量再大也能在枚举偏移前失败
    hits = body.count(target_old)
    if hits:
        target_new = _normalize_eol(new_string, eol) if "\n" in body else new_string
        _enforce_exact_growth(body, target_old, target_new, hits, path=path, max_bytes=max_bytes)
        if hits > 1 and not replace_all:
            ambiguous_offsets = _scan_offsets(
                body, target_old, max_hits=MAX_EDIT_MATCH_HITS, path=path
            )
            _raise_multi_match_for_offsets(
                body, ambiguous_offsets, path=path, reason="multiple_exact_matches"
            )
        offsets = _scan_offsets(body, target_old, max_hits=MAX_EDIT_MATCH_HITS, path=path)
        return [(offset, offset + len(target_old), target_new) for offset in offsets]

    content_lines, has_trailing_nl = _split_lines_with_eol(body)
    old_lines, _ = _split_lines_with_eol(old_string)
    new_lines, _ = _split_lines_with_eol(new_string)
    line_starts = _line_start_offsets(body)
    body_len = len(body)
    line_count = len(content_lines)

    # Level 2：忽略行尾空白
    starts = _find_trailing_ws_matches(
        content_lines,
        old_lines,
        max_hits=MAX_EDIT_MATCH_HITS,
        path=path,
    )
    if starts:
        if len(starts) > 1 and not replace_all:
            _raise_multi_match_for_lines(
                starts,
                path=path,
                reason="multiple_trailing_whitespace_matches",
                qualifier="ignoring trailing whitespace",
            )
        replacements = [(start, start + len(old_lines), new_lines) for start in starts]
        _enforce_line_replacements(
            content_lines,
            replacements,
            eol=eol,
            has_trailing_nl=has_trailing_nl,
            path=path,
            max_bytes=max_bytes,
        )
        return [
            _line_window_operation(
                start,
                start + len(old_lines),
                new_lines,
                content_line_count=line_count,
                line_starts=line_starts,
                body_len=body_len,
                has_trailing_nl=has_trailing_nl,
                eol=eol,
                body=body,
            )
            for start in starts
        ]

    # Level 3：缩进归一化（含首尾空行兜底）
    old_common, matches, effective_old_len, lead_removed, tail_removed = _resolve_indent_matches(
        content_lines,
        old_lines,
        max_hits=MAX_EDIT_MATCH_HITS,
        path=path,
    )
    if matches:
        if len(matches) > 1 and not replace_all:
            _raise_multi_match_for_lines(
                [start for start, _ in matches],
                path=path,
                reason="multiple_indent_matches",
                qualifier="ignoring indentation offset",
            )
        effective_new_lines = list(new_lines)
        if effective_old_len != len(old_lines):
            effective_new_lines = _trim_blank_edges(effective_new_lines, lead_removed, tail_removed)
        _enforce_indent_replacements(
            content_lines,
            matches,
            old_common,
            effective_new_lines,
            effective_old_len,
            eol=eol,
            has_trailing_nl=has_trailing_nl,
            path=path,
            max_bytes=max_bytes,
        )
        return [
            _line_window_operation(
                start,
                start + effective_old_len,
                _reindent_lines(effective_new_lines, old_common, win_common),
                content_line_count=line_count,
                line_starts=line_starts,
                body_len=body_len,
                has_trailing_nl=has_trailing_nl,
                eol=eol,
                body=body,
            )
            for start, win_common in matches
        ]

    # 归一化第二遍：仅在归一确实改变文本时尝试，与 fuzzy_replace 保持一致
    if _normalize_for_match(body) != body or _normalize_for_match(old_string) != old_string:
        normalized_content = _normalize_for_match(body)
        normalized_target_old = old_string
        if normalized_target_old not in body and is_uniform_eol and "\n" in body:
            normalized_target_old = _normalize_eol(old_string, eol)
        normalized_old = _normalize_for_match(normalized_target_old)
        if len(normalized_content) == len(body) and normalized_old:
            offsets = _scan_offsets(
                normalized_content,
                normalized_old,
                max_hits=MAX_EDIT_MATCH_HITS,
                path=path,
            )
            if offsets:
                if len(offsets) > 1 and not replace_all:
                    _raise_multi_match_for_offsets(
                        body,
                        offsets,
                        path=path,
                        reason="multiple_normalized_matches",
                        qualifier="after unicode normalization",
                    )
                target_new = _normalize_eol(new_string, eol) if "\n" in body else new_string
                if max_bytes is not None:
                    removed = sum(
                        _encoded_len(body[idx : idx + len(normalized_old)]) for idx in offsets
                    )
                    _raise_if_content_too_large(
                        _encoded_len(body) - removed + len(offsets) * _encoded_len(target_new),
                        path=path,
                        context="edit",
                        max_bytes=max_bytes,
                    )
                return [(offset, offset + len(normalized_old), target_new) for offset in offsets]

        normalized_lines, _ = _split_lines_with_eol(normalized_content)
        normalized_old_lines, _ = _split_lines_with_eol(normalized_old)
        starts = _find_trailing_ws_matches(
            content_lines,
            old_lines,
            normalized_lines,
            normalized_old_lines,
            max_hits=MAX_EDIT_MATCH_HITS,
            path=path,
        )
        if starts:
            if len(starts) > 1 and not replace_all:
                _raise_multi_match_for_lines(
                    starts,
                    path=path,
                    reason="multiple_trailing_whitespace_matches",
                    qualifier="ignoring trailing whitespace",
                )
            replacements = [(start, start + len(old_lines), new_lines) for start in starts]
            _enforce_line_replacements(
                content_lines,
                replacements,
                eol=eol,
                has_trailing_nl=has_trailing_nl,
                path=path,
                max_bytes=max_bytes,
            )
            return [
                _line_window_operation(
                    start,
                    start + len(old_lines),
                    new_lines,
                    content_line_count=line_count,
                    line_starts=line_starts,
                    body_len=body_len,
                    has_trailing_nl=has_trailing_nl,
                    eol=eol,
                    body=body,
                )
                for start in starts
            ]

        # Level 3 归一同样要求行数完全相等，防止行窗口下标错位
        if len(normalized_lines) == len(content_lines) and len(normalized_old_lines) == len(
            old_lines
        ):
            (
                normalized_common,
                matches,
                effective_old_len,
                lead_removed,
                tail_removed,
            ) = _resolve_indent_matches(
                normalized_lines,
                normalized_old_lines,
                max_hits=MAX_EDIT_MATCH_HITS,
                path=path,
            )
            if matches:
                if len(matches) > 1 and not replace_all:
                    _raise_multi_match_for_lines(
                        [start for start, _ in matches],
                        path=path,
                        reason="multiple_indent_matches",
                        qualifier="ignoring indentation offset",
                    )
                effective_new_lines = list(new_lines)
                if effective_old_len != len(old_lines):
                    effective_new_lines = _trim_blank_edges(
                        effective_new_lines, lead_removed, tail_removed
                    )
                _enforce_indent_replacements(
                    content_lines,
                    matches,
                    normalized_common,
                    effective_new_lines,
                    effective_old_len,
                    eol=eol,
                    has_trailing_nl=has_trailing_nl,
                    path=path,
                    max_bytes=max_bytes,
                )
                return [
                    _line_window_operation(
                        start,
                        start + effective_old_len,
                        _reindent_lines(effective_new_lines, normalized_common, win_common),
                        content_line_count=line_count,
                        line_starts=line_starts,
                        body_len=body_len,
                        has_trailing_nl=has_trailing_nl,
                        eol=eol,
                        body=body,
                    )
                    for start, win_common in matches
                ]

    raise _build_diagnostic_error(content_lines, old_lines, path=path)


def _normalize_for_containment(text: str, *, strip_bom: bool) -> str:
    """把文本换行统一为 ``\\n``，用于检测 new_string 是否包含后续块的 old_string。"""
    if strip_bom and text.startswith("﻿"):
        text = text[1:]
    return _normalize_eol(text, "\n")


def _validate_independent_edits(
    content: str,
    blocks: Sequence[Mapping[str, object]],
    *,
    path: str,
) -> None:
    """校验多块编辑互不重叠、互不级联，避免顺序应用时悄悄改错。

    1. 每块的 ``old_string`` 必须能独立命中原始文件（不允许依赖前一块插入的文本）；
    2. 任意两块在原文中的命中区间不得重叠（交换/覆盖同一区域直接报错）；
    3. 后续块的 ``old_string`` 不得出现在前一块的 ``new_string`` 中（级联/交换
       可能让 ``replace_all`` 误改新插入的文本）。
    """
    bom, body = _split_bom(content)
    total = len(blocks)
    spans_per_block: list[list[tuple[int, int]]] = []
    total_spans = 0

    for index, block in enumerate(blocks):
        old_string = str(block["old_string"])
        try:
            spans = _find_edit_spans(content, old_string, path=path)
        except EditMatchError as exc:
            if exc.reason != "not_found":
                raise EditMatchError(
                    f"edits[{index}] of {total} failed; no changes were written:\n{exc}",
                    path=exc.path,
                    reason=exc.reason,
                    candidate_lines=exc.candidate_lines,
                    closest_snippet=exc.closest_snippet,
                ) from exc
            raise EditMatchError(
                f"edits[{index}] of {total} does not match the original file content; "
                "no changes were written. Multi-block edits must be independent and cannot "
                f"target text inserted or changed by an earlier block:\n{exc}",
                path=exc.path,
                reason=exc.reason,
                candidate_lines=exc.candidate_lines,
                closest_snippet=exc.closest_snippet,
            ) from exc
        spans_per_block.append(spans)
        total_spans += len(spans)
        if total_spans > MAX_TOTAL_EDIT_SPANS:
            _raise_too_many_matches(
                path=path,
                limit=MAX_TOTAL_EDIT_SPANS,
                detail="across all edit blocks",
            )

    def _raise_overlap(left: int, right: int) -> None:
        left_lines = _format_line_list(_span_lines(body, spans_per_block[left]))
        right_lines = _format_line_list(_span_lines(body, spans_per_block[right]))
        target = f"{path!r}" if path else "the target content"
        raise EditMatchError(
            f"edits[{left}] and edits[{right}] of {total} target overlapping "
            f"regions in {target} ({left_lines} vs {right_lines}). "
            "Split them into separate edit_file calls or provide non-overlapping "
            "old_string values.",
            path=path,
            reason="overlapping_edits",
            candidate_lines=_span_lines(body, spans_per_block[left] + spans_per_block[right]),
        )

    # 全部区间按起点排序后单次扫描（O(H log H)），避免两两比较的 O(H^2)。
    # 同一块的多个区间互不重叠，因此活动堆中同一块至多有一个区间。
    events = [
        (start, end, block_index)
        for block_index, spans in enumerate(spans_per_block)
        for start, end in spans
    ]
    events.sort(key=lambda item: (item[0], item[1]))
    active: list[tuple[int, int]] = []  # (-end, block_index)
    for start, end, block_index in events:
        while active and -active[0][0] <= start:
            heapq.heappop(active)
        if active:
            if active[0][1] != block_index:
                _raise_overlap(active[0][1], block_index)
            else:
                # 防御块内区间重叠的异常输入：暂存同块区间，清理过期项后再判断
                current_item = heapq.heappop(active)
                while active and -active[0][0] <= start:
                    heapq.heappop(active)
                if active:
                    _raise_overlap(active[0][1], block_index)
                heapq.heappush(active, current_item)
        heapq.heappush(active, (-end, block_index))

    normalized_new = [
        _normalize_for_containment(str(block["new_string"]), strip_bom=bool(bom))
        for block in blocks
    ]
    normalized_old = [
        _normalize_for_containment(str(block["old_string"]), strip_bom=False) for block in blocks
    ]
    for left in range(total):
        for right in range(left + 1, total):
            needle = normalized_old[right]
            if not needle or needle not in normalized_new[left]:
                continue
            target = f"{path!r}" if path else "the target content"
            raise EditMatchError(
                f"edits[{right}].old_string also appears in edits[{left}].new_string in "
                f"{target}; sequential application could rewrite text inserted by the "
                "earlier block (cascade/swap). Split them into separate edit_file calls "
                "and verify the final content.",
                path=path,
                reason="cascading_edits",
                candidate_lines=_span_lines(body, spans_per_block[right]),
            )


def _parse_validated_edit_blocks(edits: Sequence[Mapping[str, object]]) -> list[dict[str, object]]:
    """校验并规范化多块编辑输入。"""
    if isinstance(edits, (str, bytes, bytearray)) or not isinstance(edits, Sequence):
        raise ValueError("edits must be an array of {old_string, new_string} objects")
    if not edits:
        raise ValueError("edits must contain at least one replacement")
    if len(edits) > MAX_EDIT_BLOCKS:
        raise ValueError(f"edits supports at most {MAX_EDIT_BLOCKS} blocks, got {len(edits)}")

    blocks: list[dict[str, object]] = []
    for index, edit in enumerate(edits):
        if not isinstance(edit, Mapping):
            raise ValueError(f"edits[{index}] must be an object")
        old_string = edit.get("old_string")
        new_string = edit.get("new_string")
        if not isinstance(old_string, str) or not old_string:
            raise ValueError(f"edits[{index}].old_string is required and cannot be empty")
        if not isinstance(new_string, str):
            raise ValueError(f"edits[{index}].new_string is required")
        blocks.append(
            {
                "old_string": old_string,
                "new_string": new_string,
                "replace_all": _coerce_bool(edit.get("replace_all", False)),
            }
        )
    return blocks


def _splice_operations(bom: str, body: str, operations: list[tuple[int, int, str]], path: str) -> str:
    """按原文偏移升序拼接已校验互不重叠的替换片段。"""
    sorted_ops = sorted(operations, key=lambda operation: (operation[0], operation[1]))
    parts: list[str] = []
    cursor = 0
    for start, end, replacement in sorted_ops:
        if start < cursor:
            raise EditMatchError(
                f"edits contain overlapping replacement ranges in {path!r}; "
                "no changes were written.",
                path=path,
                reason="overlapping_edits",
            )
        parts.append(body[cursor:start])
        parts.append(replacement)
        cursor = end
    parts.append(body[cursor:])
    return bom + "".join(parts)


def apply_edits(
    content: str,
    edits: Sequence[Mapping[str, object]],
    *,
    path: str = "",
    max_bytes: int | None = None,
) -> str:
    """在内存中基于原文统一应用多个编辑块，实现“全有或全无”的原子编辑。

    所有块都相对原始文件定位，经重叠/级联校验后按原文偏移一次性拼接，块与块
    之间不会因文本插入顺序不同而产生级联、BOM 不对称或混合 EOL 漂移。任一块
    校验失败、命中区间重叠/级联、或替换后体积超过 ``max_bytes``（默认 5 MiB）
    安全上限，都会抛出带块序号的 :class:`EditMatchError`（参数格式错误为
    ``ValueError``）；调用方此时不应把任何中间结果写回磁盘。
    """
    blocks = _parse_validated_edit_blocks(edits)
    effective_max_bytes = MAX_EDIT_CONTENT_BYTES if max_bytes is None else max_bytes
    total = len(blocks)

    # 多块编辑先做独立性与重叠校验，避免顺序应用产生难以察觉的错改
    if total > 1:
        _validate_independent_edits(content, blocks, path=path)

    bom, body = _split_bom(content)
    operations: list[tuple[int, int, str]] = []
    # 以完整原文（含 BOM）的字节数作为累计体积基准
    projected_bytes = _encoded_len(content)
    for index, block in enumerate(blocks):
        try:
            block_operations = _resolve_edit_operations(
                content,
                str(block["old_string"]),
                str(block["new_string"]),
                replace_all=bool(block["replace_all"]),
                path=path,
                max_bytes=effective_max_bytes,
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
        for start, end, replacement in block_operations:
            projected_bytes += _encoded_len(replacement) - _encoded_len(body[start:end])
        if projected_bytes > effective_max_bytes:
            raise EditMatchError(
                f"edits[{index}] of {total} would produce content larger than the "
                f"{_format_bytes_limit(effective_max_bytes)} safety limit; "
                "no changes were written.",
                path=path,
                reason="content_too_large",
            )
        operations.extend(block_operations)

    return _splice_operations(bom, body, operations, path)


def apply_edits_best_effort(
    content: str,
    edits: Sequence[Mapping[str, object]],
    *,
    path: str = "",
    max_bytes: int | None = None,
) -> tuple[str, list[int], list[dict[str, Any]]]:
    """容错应用多块编辑：跳过个别失配/冲突块并落盘其余合法块，返回 ``(new_content, applied_indices, failed_blocks)``。"""
    blocks = _parse_validated_edit_blocks(edits)
    effective_max_bytes = MAX_EDIT_CONTENT_BYTES if max_bytes is None else max_bytes
    bom, body = _split_bom(content)

    accepted_ops: list[tuple[int, int, str]] = []
    applied_indices: list[int] = []
    failed_blocks: list[dict[str, Any]] = []
    accepted_new_norms: list[str] = []
    accepted_old_norms: list[str] = []
    projected_bytes = _encoded_len(content)

    for index, block in enumerate(blocks):
        old_str = str(block["old_string"])
        new_str = str(block["new_string"])
        try:
            block_ops = _resolve_edit_operations(
                content,
                old_str,
                new_str,
                replace_all=bool(block["replace_all"]),
                path=path,
                max_bytes=effective_max_bytes,
            )
        except EditMatchError as exc:
            failed_blocks.append(
                {
                    "index": index,
                    "reason": exc.reason,
                    "error": str(exc),
                    "candidate_lines": list(exc.candidate_lines),
                    "closest_snippet": exc.closest_snippet,
                }
            )
            continue

        # 仅与已采纳块的区间检测重叠
        overlap = any(
            s1 < e2 and s2 < e1
            for s1, e1, _ in block_ops
            for s2, e2, _ in accepted_ops
        )
        if overlap:
            failed_blocks.append(
                {
                    "index": index,
                    "reason": "overlapping_edits",
                    "error": f"edits[{index}] overlaps with an earlier accepted edit block",
                    "candidate_lines": list(_span_lines(body, [(s, e) for s, e, _ in block_ops])),
                    "closest_snippet": "",
                }
            )
            continue

        norm_old = _normalize_for_containment(old_str, strip_bom=False)
        norm_new = _normalize_for_containment(new_str, strip_bom=bool(bom))
        cascade = bool(norm_old and any(norm_old in prev_new for prev_new in accepted_new_norms)) or bool(
            norm_new and any(prev_old and prev_old in norm_new for prev_old in accepted_old_norms)
        )
        if cascade:
            failed_blocks.append(
                {
                    "index": index,
                    "reason": "cascading_edits",
                    "error": f"edits[{index}] cascades/swaps with an earlier accepted edit block",
                    "candidate_lines": list(_span_lines(body, [(s, e) for s, e, _ in block_ops])),
                    "closest_snippet": "",
                }
            )
            continue

        delta_bytes = sum(
            _encoded_len(replacement) - _encoded_len(body[start:end])
            for start, end, replacement in block_ops
        )
        if projected_bytes + delta_bytes > effective_max_bytes:
            failed_blocks.append(
                {
                    "index": index,
                    "reason": "content_too_large",
                    "error": f"edits[{index}] exceeds {_format_bytes_limit(effective_max_bytes)} safety limit",
                    "candidate_lines": [],
                    "closest_snippet": "",
                }
            )
            continue

        accepted_ops.extend(block_ops)
        applied_indices.append(index)
        accepted_new_norms.append(norm_new)
        accepted_old_norms.append(norm_old)
        projected_bytes += delta_bytes

    if not applied_indices:
        first_fail = failed_blocks[0] if failed_blocks else {}
        summary_lines = [f"edits[{f['index']}]: {f['error']}" for f in failed_blocks]
        raise EditMatchError(
            "all edit blocks failed in best_effort mode; no changes were written:\n"
            + "\n".join(summary_lines),
            path=path,
            reason=str(first_fail.get("reason") or "not_found"),
            candidate_lines=tuple(first_fail.get("candidate_lines") or ()),
            closest_snippet=str(first_fail.get("closest_snippet") or ""),
        )

    return _splice_operations(bom, body, accepted_ops, path), applied_indices, failed_blocks
