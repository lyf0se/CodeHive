"""L2 测试报错降噪、Doom Loop 熔断与交付软门禁模块。

提供：
1. `summarize_test_failure`：从 pytest/unittest/vitest/jest/ruff/mypy/tsc 等失败输出中
   提取结构化摘要、工作区源码帧（过滤依赖与标准库噪音）及稳定错误指纹；
2. `VerificationTracker`：在单轮工具循环中追踪脏文件、连续失败次数、同错 Doom Loop、
   单工具重复报错纠偏及交付前软门禁提醒。
"""

from __future__ import annotations

import hashlib
import re
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

_ANSI_ESCAPE_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")

# 匹配各种堆栈与静态检查输出中的「文件路径 + 行号」引用（过滤 URL 协议中的 ://）。
_PY_TRACEBACK_FILE_RE = re.compile(r'File\s+"([^"\r\n]+)",\s*line\s+(\d+)')
_TSC_FILE_LOC_RE = re.compile(
    r"(?:(?<=^)|(?<=[\s(\"'=]))([^\s:\"'()<>]+?\.[A-Za-z0-9]{1,10})\((\d+),\s*(\d+)\)"
)
_COLON_FILE_LOC_RE = re.compile(
    r"(?:(?<=^)|(?<=[\s(\"'=❯→]))"
    r"((?:[A-Za-z]:[/\\])?[^\s:\"'()<>|]+?\.[A-Za-z0-9]{1,10}):(\d+)(?::(\d+))?"
)

# 失败用例提取正则
_PYTEST_FAILED_LINE_RE = re.compile(r"^(?:FAILED|ERROR)\s+([^\s(][^\r\n]*)$")
_PYTEST_COLLECT_ERROR_RE = re.compile(r"^ERROR\s+collecting\s+([^\r\n]+)$")
_PYTEST_SECTION_HEADER_RE = re.compile(r"^_{3,}\s+(.+?)\s+_{3,}$")
_UNITTEST_FAIL_LINE_RE = re.compile(r"^(?:FAIL|ERROR):\s+(.+?)\s*$")
_JS_FAIL_HEADER_RE = re.compile(r"^FAIL\s+(.+?)\s*$")
_JEST_BULLET_FAIL_RE = re.compile(r"^[●✕×✗]\s+(.+?)\s*$")

# 指纹规范化正则
_HEX_ADDR_RE = re.compile(r"0x[0-9a-fA-F]+")
_DURATION_RE = re.compile(
    r'(?:"?(?:duration_s|elapsed_s|duration_ms)"?\s*:\s*\d+(?:\.\d+)?|\b\d+(?:\.\d+)?\s*(?:ms|msec|s|sec|secs|second|seconds|min|mins|m)\b)',
    flags=re.IGNORECASE,
)
_TIMESTAMP_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
)
_SPILL_LOG_NAME_RE = re.compile(r"\b\d{8}T\d{6}Z-[0-9a-f]{6,16}\.log\b", flags=re.IGNORECASE)
_LINE_COL_WORD_RE = re.compile(r"\b(line|lines|col|column)\s+\d+\b", flags=re.IGNORECASE)
_ABS_PATH_PREFIX_RE = re.compile(
    r"(?:(?<=^)|(?<=[\s\"'(=,]))"
    r"(?:[A-Za-z]:)?(?:[/\\][^/\\\s:\"'()]+)+[/\\]"
    r"((?:tests?|src|app|lib|backend|frontend)[/\\][^\s:\"'()]+|[^/\\\s:\"'()]+)"
)
_INLINE_LOC_SUFFIX_RE = re.compile(r"(\.[A-Za-z0-9]{1,10}):\d+(?::\d+)?")
_TSC_INLINE_LOC_RE = re.compile(r"(\.[A-Za-z0-9]{1,10})\(\d+,\s*\d+\)")
_TRAILING_DURATION_RE = re.compile(
    r"\s*(?:\(\s*\d+(?:\.\d+)?\s*(?:ms|s)\s*\)|\[\s*[^\]]+\s*\]|\b\d+(?:\.\d+)?\s*(?:ms|s))\s*$",
    flags=re.IGNORECASE,
)

# 噪音路径片段与标准库模式
_NOISE_PATH_SEGMENTS = frozenset(
    {
        "site-packages",
        "dist-packages",
        "node_modules",
        ".venv",
        "venv",
        "__pypackages__",
        "_pytest",
        "pluggy",
    }
)
_STDLIB_PATH_RE = re.compile(
    r"(?i)(?:"
    r"/usr(?:/local)?/lib(?:64)?/python\d+(?:\.\d+)?/"
    r"|/lib(?:64)?/python\d+\.\d+/"
    r"|[/\\]python\d+(?:\.\d+)?[/\\]lib[/\\]"
    r"|[/\\]appdata[/\\]local[/\\]programs[/\\]python[/\\]"
    r"|[/\\]\.local[/\\]share[/\\]uv[/\\]python[/\\]"
    r"|[/\\]hostedtoolcache[/\\]python[/\\]"
    r")"
)
_SYNTHETIC_FRAME_RE = re.compile(r"^(?:<[^>]+>|node:.*|internal/.*)$", flags=re.IGNORECASE)
_PREMATURE_PROGRESS_RE = re.compile(
    r"(?:继续处理中|继续定位|继续排查|继续修复|正在排查|正在修复|接下来我(?:先|来|会)|下面我(?:先|来|会))"
)

# 识别核心错误行的模式，以及应该排除的测试框架样板行
_BOILERPLATE_LINE_RE = re.compile(
    r"^(?:"
    r"[=\-_]{5,}.*"
    r"|platform\s+.+"
    r"|rootdir:\s*.+"
    r"|configfile:\s*.+"
    r"|plugins:\s*.+"
    r"|cachedir:\s*.+"
    r"|collected\s+\d+\s+item.*"
    r"|collecting\s+.*"
    r"|Ran\s+\d+\s+test.*"
    r"|FAILED\s*\([^)]*\)"
    r"|Test\s+(?:Files|Suites)\s+\d+.*"
    r"|Tests\s+\d+.*"
    r"|Duration\s+\d+.*"
    r"|Time:\s*\d+.*"
    r"|Snapshots:\s*\d+.*"
    r"|={3,}\s*\d+\s+(?:failed|error|passed).*"
    r")$"
)
_CORE_ERROR_LINE_RE = re.compile(
    r"(?:"
    r"^E\s{2,}.+"
    r"|^\s*→\s+.+"
    r"|^\s*(?:Expected|Received|Difference):.*"
    r"|\b[A-Za-z_][A-Za-z0-9_]*(?:Error|Exception)\s*:"
    r"|\berror\s+TS\d+\s*:"
    r"|:\s+error:\s+"
    r"|\b(?:F|E|W|B)\d{3,4}\s+"
    r"|^AssertionError\b"
    r"|^FAIL(?:ED)?\b"
    r")"
)


def _strip_ansi(text: str) -> str:
    """移除终端 ANSI 颜色和光标控制转义码。"""
    return _ANSI_ESCAPE_RE.sub("", text)


def _append_unique(items: list[str], value: str) -> None:
    """去重保序追加非空字符串。"""
    cleaned = value.strip()
    if cleaned and cleaned not in items:
        items.append(cleaned)


def _parse_root_variants(root: Path | str | None) -> tuple[Path | None, str | None, str | None]:
    """同时保留原始根路径和 resolve 后的 posix 前缀，兼容跨平台测试路径。"""
    if root is None:
        return None, None, None
    raw_path = Path(root)
    raw_posix = raw_path.as_posix().rstrip("/")
    resolved_path = raw_path.expanduser().resolve()
    resolved_posix = resolved_path.as_posix().rstrip("/")
    return resolved_path, raw_posix or None, resolved_posix or None


def _stdlib_lib_prefixes() -> tuple[Path, ...]:
    """收集当前运行环境 Python 标准库目录前缀用于过滤。"""
    prefixes: list[Path] = []
    for base in {sys.base_prefix, sys.prefix, sys.exec_prefix}:
        if not base:
            continue
        base_path = Path(base)
        for sub in ("Lib", "lib"):
            candidate = base_path / sub
            if candidate.exists():
                prefixes.append(candidate.resolve())
    return tuple(prefixes)


_STDLIB_PREFIXES = _stdlib_lib_prefixes()


def _is_noise_path(norm_path: str) -> bool:
    """判断路径是否属于第三方依赖、虚拟环境或语言标准库噪音。"""
    if not norm_path or "://" in norm_path or _SYNTHETIC_FRAME_RE.match(norm_path):
        return True
    parts = [seg.lower() for seg in norm_path.split("/") if seg and seg != "."]
    if any(seg in _NOISE_PATH_SEGMENTS for seg in parts):
        return True
    if _STDLIB_PATH_RE.search(norm_path):
        return True
    # 针对当前宿主机真实运行的 Python 标准库路径做精确归属过滤，但避开其中可能存在的 site-packages 之外的工作区。
    if Path(norm_path).is_absolute():
        try:
            resolved = Path(norm_path).resolve()
            for std_prefix in _STDLIB_PREFIXES:
                if resolved.is_relative_to(std_prefix):
                    return True
        except OSError:
            pass
    return False


def _strip_known_prefix(norm_path: str, prefix: str) -> str | None:
    """若路径位于指定根前缀之下，返回相对路径；Windows 盘符对比忽略大小写。"""
    if not prefix:
        return None
    target = prefix + "/"
    if len(norm_path) > len(target):
        head = norm_path[: len(target)]
        if head == target or head.lower() == target.lower():
            return norm_path[len(target) :]
    return None


def _normalize_workspace_frame(
    raw_path: str,
    line_num: str,
    root_info: tuple[Path | None, str | None, str | None],
) -> str | None:
    """过滤噪音路径并将属于工作区的文件引用规范化为 `rel_path:line`。"""
    cleaned = raw_path.strip().strip("\"'")
    if not cleaned or "://" in cleaned:
        return None
    norm = cleaned.replace("\\", "/")
    if _is_noise_path(norm):
        return None

    resolved_root, raw_root_posix, resolved_root_posix = root_info
    is_abs = norm.startswith("/") or bool(re.match(r"^[A-Za-z]:/", norm))

    if resolved_root is not None:
        if is_abs:
            rel: str | None = None
            for prefix in (resolved_root_posix, raw_root_posix):
                if prefix:
                    rel = _strip_known_prefix(norm, prefix)
                    if rel is not None:
                        break
            if rel is None:
                try:
                    rel = Path(cleaned).resolve().relative_to(resolved_root).as_posix()
                except (ValueError, OSError):
                    # 明确传入了工作区 root，但该绝对路径在工作区外，视为外部噪音丢弃。
                    return None
            if _is_noise_path(rel):
                return None
            norm = rel
        else:
            norm = norm.lstrip("./")
    else:
        if norm.startswith("./"):
            norm = norm[2:]

    if _is_noise_path(norm):
        return None
    return f"{norm}:{int(line_num)}"


def _extract_failed_cases(lines: list[str]) -> list[str]:
    """从 pytest/unittest/vitest/jest 失败日志中提取失败用例列表（去重保序）。"""
    cases: list[str] = []
    bullet_cases: list[str] = []
    section_fallbacks: list[str] = []

    for raw_line in lines:
        line = raw_line.strip()
        if not line:
            continue

        collect_match = _PYTEST_COLLECT_ERROR_RE.match(line)
        if collect_match:
            _append_unique(cases, collect_match.group(1).strip())
            continue

        pytest_match = _PYTEST_FAILED_LINE_RE.match(line)
        if pytest_match:
            node = pytest_match.group(1)
            # 去掉 `FAILED tests/test_a.py::test_x - AssertionError...` 后半段简述
            if " - " in node:
                node = node.split(" - ", 1)[0]
            _append_unique(cases, node.strip())
            continue

        unittest_match = _UNITTEST_FAIL_LINE_RE.match(line)
        if unittest_match:
            _append_unique(cases, unittest_match.group(1).strip())
            continue

        js_fail_match = _JS_FAIL_HEADER_RE.match(line)
        if js_fail_match:
            cleaned = _TRAILING_DURATION_RE.sub("", js_fail_match.group(1)).strip()
            if cleaned:
                _append_unique(cases, cleaned)
            continue

        bullet_match = _JEST_BULLET_FAIL_RE.match(line)
        if bullet_match:
            case_name = _TRAILING_DURATION_RE.sub("", bullet_match.group(1)).strip()
            if case_name:
                _append_unique(bullet_cases, case_name)
            continue

        sec_match = _PYTEST_SECTION_HEADER_RE.match(line)
        if sec_match:
            title = sec_match.group(1).strip()
            if title and title.upper() not in {"FAILURES", "ERRORS", "SHORT TEST SUMMARY INFO"}:
                if title.startswith("ERROR at "):
                    title = title[len("ERROR at ") :].strip()
                _append_unique(section_fallbacks, title)

    # 仅追加未被完整 `FAIL file > case` 节点覆盖的 bullet 用例，避免同条用例重复两次。
    for case_name in bullet_cases:
        if not any(
            existing == case_name
            or existing.endswith(f"> {case_name}")
            or existing.endswith(f"› {case_name}")
            or existing.endswith(f"::{case_name}")
            for existing in cases
        ):
            _append_unique(cases, case_name)

    if not cases and section_fallbacks:
        return section_fallbacks
    return cases


def _extract_workspace_frames(
    lines: list[str], root_info: tuple[Path | None, str | None, str | None]
) -> list[str]:
    """从堆栈或诊断行中提取属于工作区源码的 `file:line` 引用。"""
    frames: list[str] = []
    for line in lines:
        for match in _PY_TRACEBACK_FILE_RE.finditer(line):
            frame = _normalize_workspace_frame(match.group(1), match.group(2), root_info)
            if frame:
                _append_unique(frames, frame)

        for match in _TSC_FILE_LOC_RE.finditer(line):
            frame = _normalize_workspace_frame(match.group(1), match.group(2), root_info)
            if frame:
                _append_unique(frames, frame)

        for match in _COLON_FILE_LOC_RE.finditer(line):
            frame = _normalize_workspace_frame(match.group(1), match.group(2), root_info)
            if frame:
                _append_unique(frames, frame)
    return frames


def _extract_error_lines(lines: list[str]) -> list[str]:
    """抽取核心报错、断言与异常消息行，过滤横幅和统计样板行。"""
    errors: list[str] = []
    for raw_line in lines:
        stripped = raw_line.strip()
        if not stripped or _BOILERPLATE_LINE_RE.match(stripped):
            continue
        if _CORE_ERROR_LINE_RE.search(stripped):
            # 清理 pytest 断言前缀中过多的缩进空格，提升紧凑度
            if stripped.startswith("E "):
                normalized = "E " + stripped[1:].lstrip()
            else:
                normalized = stripped
            _append_unique(errors, normalized)
    return errors


def _normalize_for_fingerprint(
    text: str, root_info: tuple[Path | None, str | None, str | None]
) -> str:
    """剥离行号、列号、内存地址、耗时、绝对路径前缀等易变因素以生成稳定签名。"""
    cleaned = _strip_ansi(text).replace("\\", "/")
    _, raw_root_posix, resolved_root_posix = root_info
    for prefix in (resolved_root_posix, raw_root_posix):
        if prefix:
            cleaned = re.sub(
                re.escape(prefix.rstrip("/") + "/"),
                "",
                cleaned,
                flags=re.IGNORECASE,
            )

    cleaned = _ABS_PATH_PREFIX_RE.sub(lambda m: m.group(1).replace("\\", "/"), cleaned)
    cleaned = _SPILL_LOG_NAME_RE.sub("<SPILL_LOG>", cleaned)
    cleaned = _HEX_ADDR_RE.sub("<HEX>", cleaned)
    cleaned = _TIMESTAMP_RE.sub("<TS>", cleaned)
    cleaned = _DURATION_RE.sub("<DUR>", cleaned)
    cleaned = _INLINE_LOC_SUFFIX_RE.sub(r"\1:<LOC>", cleaned)
    cleaned = _TSC_INLINE_LOC_RE.sub(r"\1(<LOC>)", cleaned)
    cleaned = _LINE_COL_WORD_RE.sub(lambda m: f"{m.group(1).lower()} <N>", cleaned)
    cleaned = re.sub(r"\s+", " ", cleaned).strip()
    return cleaned


def _compute_error_fingerprint(
    failed_cases: list[str],
    error_lines: list[str],
    fallback_lines: list[str],
    root_info: tuple[Path | None, str | None, str | None],
) -> str:
    """根据核心报错与失败用例构造稳定的 16 位错误指纹。"""
    signature_parts: list[str] = []
    if failed_cases:
        signature_parts.extend(failed_cases[:10])
    if error_lines:
        signature_parts.extend(error_lines[:10])
    elif not signature_parts and fallback_lines:
        signature_parts.extend(fallback_lines[-8:])

    normalized_lines = [
        norm for part in signature_parts if (norm := _normalize_for_fingerprint(part, root_info))
    ]
    payload = "\n".join(normalized_lines) if normalized_lines else "empty"
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def _fit_section_lines(header: str, items: list[str], budget: int) -> str:
    """按字符预算组装单节摘要，尽可能保留更多前置高信噪比条目。"""
    if budget <= len(header) + 2 or not items:
        return ""
    lines = [header]
    used = len(header)
    for idx, item in enumerate(items):
        candidate = f"- {item}"
        # +1 计入换行符
        if used + 1 + len(candidate) > budget:
            remaining = len(items) - idx
            if remaining > 0:
                more_line = f"- ... (+{remaining} more)"
                if used + 1 + len(more_line) <= budget:
                    lines.append(more_line)
            break
        lines.append(candidate)
        used += 1 + len(candidate)
    return "\n".join(lines) if len(lines) > 1 else ""


def _build_compact_summary(
    failed_cases: list[str],
    error_lines: list[str],
    workspace_frames: list[str],
    fallback_lines: list[str],
    max_chars: int,
) -> str:
    """按「失败用例 + 核心报错 + 工作区帧」优先级构建紧凑可读摘要。"""
    if max_chars <= 0:
        return ""

    effective_errors = (
        error_lines
        or [line for line in fallback_lines if not _BOILERPLATE_LINE_RE.match(line)][-6:]
    )
    if not failed_cases and not effective_errors and not workspace_frames:
        raw_fallback = "\n".join(fallback_lines[-8:]).strip()
        if len(raw_fallback) <= max_chars:
            return raw_fallback
        return (
            (raw_fallback[: max_chars - 3] + "...") if max_chars > 3 else raw_fallback[:max_chars]
        )

    # 优先完整构建，若不超限直接返回。
    sections: list[str] = []
    if failed_cases:
        sections.append("Failed cases:\n" + "\n".join(f"- {c}" for c in failed_cases[:10]))
    if effective_errors:
        sections.append("Error details:\n" + "\n".join(f"- {e}" for e in effective_errors[:10]))
    if workspace_frames:
        sections.append("Workspace frames:\n" + "\n".join(f"- {f}" for f in workspace_frames[:10]))
    full_summary = "\n\n".join(sections)
    if len(full_summary) <= max_chars:
        return full_summary

    # 超出预算时按比例拆分各节配额，避免单节撑爆挤掉核心报错或工作区帧。
    active_weights: list[tuple[str, list[str], float]] = []
    if failed_cases:
        active_weights.append(("Failed cases:", failed_cases, 0.35))
    if effective_errors:
        active_weights.append(("Error details:", effective_errors, 0.45))
    if workspace_frames:
        active_weights.append(("Workspace frames:", workspace_frames, 0.20))

    total_weight = sum(w for _, _, w in active_weights) or 1.0
    separator_overhead = max(0, (len(active_weights) - 1) * 2)
    usable_budget = max(0, max_chars - separator_overhead)

    fitted_sections: list[str] = []
    for header, items, weight in active_weights:
        sec_budget = int(usable_budget * (weight / total_weight))
        sec_text = _fit_section_lines(header, items, sec_budget)
        if sec_text:
            fitted_sections.append(sec_text)

    if fitted_sections:
        compact = "\n\n".join(fitted_sections)
    else:
        # 极小 max_chars 兜底：拼接核心文本并强制截断
        compact = " | ".join([*failed_cases[:2], *effective_errors[:2], *workspace_frames[:2]])

    if len(compact) <= max_chars:
        return compact
    if max_chars <= 3:
        return compact[:max_chars]
    return compact[: max_chars - 3] + "..."


def summarize_test_failure(
    stdout: str,
    stderr: str,
    *,
    root: Path | str | None = None,
    max_chars: int = 2000,
) -> dict[str, Any]:
    """从测试或静态检查失败输出中提取高信噪比结构化摘要。

    返回包含 `failed_cases`、`error_fingerprint`、`workspace_frames`、
    `compact_summary` 的字典。
    """
    clean_stdout = _strip_ansi(stdout or "")
    clean_stderr = _strip_ansi(stderr or "")
    combined_lines = [
        line for line in [*clean_stdout.splitlines(), *clean_stderr.splitlines()] if line.strip()
    ]

    root_info = _parse_root_variants(root)
    failed_cases = _extract_failed_cases(combined_lines)
    workspace_frames = _extract_workspace_frames(combined_lines, root_info)
    error_lines = _extract_error_lines(combined_lines)
    error_fingerprint = _compute_error_fingerprint(
        failed_cases, error_lines, combined_lines, root_info
    )
    compact_summary = _build_compact_summary(
        failed_cases, error_lines, workspace_frames, combined_lines, max_chars
    )

    return {
        "failed_cases": failed_cases,
        "error_fingerprint": error_fingerprint,
        "workspace_frames": workspace_frames,
        "compact_summary": compact_summary,
    }


class VerificationTracker:
    """在单轮工具循环内维护代码变更、验证状态、Doom Loop 熔断与软门禁状态。"""

    def __init__(
        self,
        *,
        doom_threshold: int = 2,
        max_consecutive_failures: int = 3,
        max_tool_error_repeats: int = 3,
        max_silent_probe_streak: int = 5,
        root: Path | str | None = None,
    ) -> None:
        self._doom_threshold = max(1, int(doom_threshold))
        self._max_consecutive_failures = max(1, int(max_consecutive_failures))
        self._max_tool_error_repeats = max(1, int(max_tool_error_repeats))
        self._max_silent_probe_streak = max(2, int(max_silent_probe_streak))
        self._root = root

        self.dirty_files: list[str] = []
        self.verified_after_last_edit: bool = True
        self.interactive_html_files: list[str] = []
        self.interactive_verified_after_last_edit: bool = True
        self.pending_diagnostics: dict[str, list[dict[str, Any]]] = {}

        self._last_error_fingerprint: str | None = None
        self._same_fingerprint_streak: int = 0
        self._consecutive_failures: int = 0
        self._tool_error_streaks: dict[tuple[str, str], int] = {}
        self._soft_nudge_emitted: bool = False
        self._silent_probe_streak: int = 0
        self._silent_probe_nudged_at: int = 0
        self.last_browser_error_count: int = 0
        self.last_browser_error_summary: str = ""

    def record_edit(
        self,
        path: str,
        *,
        diagnostics: list[dict[str, Any]] | None = None,
        interactive_html: bool = False,
    ) -> None:
        """记录文件修改：标记脏文件、重置已验证状态并刷新待修复错误诊断。"""
        cleaned_path = str(path).strip()
        if cleaned_path and cleaned_path not in self.dirty_files:
            self.dirty_files.append(cleaned_path)
        self.verified_after_last_edit = False
        if cleaned_path and (interactive_html or cleaned_path in self.interactive_html_files):
            if cleaned_path not in self.interactive_html_files:
                self.interactive_html_files.append(cleaned_path)
            self.interactive_verified_after_last_edit = False

        if not cleaned_path:
            return
        if diagnostics:
            errors = [
                item
                for item in diagnostics
                if str(item.get("severity", "error")).strip().lower() == "error"
            ]
            if errors:
                self.pending_diagnostics[cleaned_path] = list(errors)
                return
        self.pending_diagnostics.pop(cleaned_path, None)

    def record_verification(
        self,
        tool_name: str,
        command: str,
        *,
        ok: bool,
        stdout: str = "",
        stderr: str = "",
        interactive: bool = False,
    ) -> str | None:
        """记录一次测试或检查命令的结果，并在触发 Doom Loop 条件时返回强熔断指导。"""
        if ok:
            self.verified_after_last_edit = True
            if interactive:
                self.interactive_verified_after_last_edit = True
            self._consecutive_failures = 0
            self._same_fingerprint_streak = 0
            self._last_error_fingerprint = None
            return None

        summary = summarize_test_failure(stdout, stderr, root=self._root)
        fingerprint = summary["error_fingerprint"]
        self._consecutive_failures += 1

        if fingerprint == self._last_error_fingerprint:
            self._same_fingerprint_streak += 1
        else:
            self._last_error_fingerprint = fingerprint
            self._same_fingerprint_streak = 1

        hit_same_fp = self._same_fingerprint_streak >= self._doom_threshold
        hit_total_fail = self._consecutive_failures >= self._max_consecutive_failures
        if not (hit_same_fp or hit_total_fail):
            return None

        reason = (
            f"同一错误签名（{fingerprint}）已连续出现 {self._same_fingerprint_streak} 次"
            if hit_same_fp
            else f"验证命令已连续失败 {self._consecutive_failures} 次"
        )
        return (
            f"[Doom Loop 熔断警示] 检测到{reason}（最近命令：{tool_name} `{command}`）。\n"
            "请立即暂停继续盲目修改代码，不要重复当前无效修复循环，改为执行以下步骤：\n"
            "1. 使用 `read_file` 重新完整阅读相关文件与调用链，核对根因与前置假设；\n"
            "2. 如已偏离安全状态，可利用 Checkpoint 回退到修改前的稳定版本；\n"
            "3. 若仍无法定位或需要环境/需求澄清，请调用 `ask_user` 向用户汇报已尝试方向与当前卡点。\n"
            f"当前错误摘要：\n{summary['compact_summary']}"
        )

    @staticmethod
    def _tool_target_key(tool_name: str, target: str) -> tuple[str, str]:
        return (str(tool_name).strip().lower(), str(target).strip().replace("\\", "/"))

    def record_tool_error(self, tool_name: str, target: str, error: str) -> str | None:
        """累计同一工具针对同一目标的连续报错次数，达到阈值后返回熔断纠偏建议。"""
        key = self._tool_target_key(tool_name, target)
        count = self._tool_error_streaks.get(key, 0) + 1
        self._tool_error_streaks[key] = count

        if count < self._max_tool_error_repeats:
            return None

        norm_tool = key[0]
        target_hint = f"目标 `{target}`" if str(target).strip() else "相同参数"
        if norm_tool in {"edit_file", "write_file", "apply_patch", "patch"}:
            action_hint = (
                "请不要继续重复相同编辑参数：先调用 `read_file` 重新获取最新文件行号与精确上下文后再使用 `edit_file`，"
                "或改用其他编辑/回退方式，必要时调用 `ask_user` 向用户确认。"
            )
        else:
            action_hint = (
                f"请停止用相同参数重试 `{tool_name}`：核对参数格式与前置条件，尝试改换其他工具，"
                "或调用 `ask_user` 向用户确认所需信息。"
            )
        return (
            f"[工具重复报错熔断] `{tool_name}` 针对{target_hint}已连续失败 {count} 次"
            f"（最近报错：{error.strip()[:300]}）。\n{action_hint}"
        )

    def clear_tool_error(self, tool_name: str, target: str) -> None:
        """在某工具针对目标调用成功后清零其连续错误计数。"""
        self._tool_error_streaks.pop(self._tool_target_key(tool_name, target), None)

    def record_probe_activity(
        self,
        tool_name: str,
        *,
        is_probe: bool,
        resets_probe: bool = False,
    ) -> str | None:
        """追踪无报错只读探针的连续调用；连续盲探未读改源码时返回收敛预警。"""
        if resets_probe:
            self._silent_probe_streak = 0
            self._silent_probe_nudged_at = 0
            return None
        if not is_probe:
            return None

        self._silent_probe_streak += 1
        should_nudge = self._silent_probe_streak >= self._max_silent_probe_streak and (
            self._silent_probe_nudged_at == 0
            or (self._silent_probe_streak - self._silent_probe_nudged_at)
            >= self._max_silent_probe_streak
        )
        if not should_nudge:
            return None

        self._silent_probe_nudged_at = self._silent_probe_streak
        return (
            f"[无报错空转预警] 已连续执行 {self._silent_probe_streak} 次无报错只读探针"
            f"（最近工具：`{tool_name}`），期间未读取源码或修改代码。\n"
            "请立即停止碎片化单点盲测，改为：\n"
            "1. 使用 `read_file` 直接精读相关核心函数源码（如矩阵变换、着色器、物理步进、事件绑定），从代码逻辑确认根因；\n"
            "2. 若确需运行时诊断，请把多项关键指标合并进单次 `browser_eval` 脚本一次性采集；\n"
            "3. 定位清楚后立即用 `edit_file` 批量修复，再用 `browser_open` / `browser_interact(..., screenshot=True)` 验收。"
        )

    def record_browser_status(
        self,
        *,
        error_count: int,
        recent_errors: Sequence[Any] = (),
    ) -> None:
        """记录最近一次内置浏览器检查的报错计数与摘要。"""
        count = max(0, int(error_count))
        self.last_browser_error_count = count
        if count <= 0:
            self.last_browser_error_summary = ""
            return
        snippets: list[str] = []
        for item in recent_errors:
            if isinstance(item, dict):
                txt = str(item.get("text") or item.get("message") or "").strip()
            else:
                txt = str(item or "").strip()
            if txt:
                snippets.append(txt[:160])
            if len(snippets) >= 2:
                break
        self.last_browser_error_summary = " | ".join(snippets)

    def soft_completion_nudge(self, *, last_assistant_text: str = "") -> str | None:
        """交付软门禁检查：存在未验证修改、浏览器未清零报错或未完成假收尾时返回温和提醒（最多 1 次）。"""
        if self._soft_nudge_emitted:
            return None

        if self.dirty_files and not self.verified_after_last_edit:
            self._soft_nudge_emitted = True
            files_text = ", ".join(self.dirty_files)
            diag_note = ""
            if self.pending_diagnostics:
                diag_files = ", ".join(self.pending_diagnostics.keys())
                diag_note = (
                    f"\n注意：以下文件仍有未清零的静态 Error 诊断，请优先检查修复：{diag_files}。"
                )

            return (
                f"[交付前验证提醒] 本轮已修改文件（{files_text}），但最后一次修改后尚未运行验证命令。"
                f"{diag_note}\n"
                "建议先调用 `find_affected_tests`、`run_tests` 或静态检查工具确认改动无误后再交付；"
                "若当前项目没有现成测试环境或缺少运行依赖，请在最终答复中明确说明未验证原因与范围后直接交付。"
            )

        if self.last_browser_error_count > 0:
            self._soft_nudge_emitted = True
            err_detail = (
                f"（最近报错：{self.last_browser_error_summary}）"
                if self.last_browser_error_summary
                else ""
            )
            return (
                f"[交付前浏览器报错未清零提醒] 最近一次内置浏览器检查仍存在 {self.last_browser_error_count} 个未解决错误{err_detail}。\n"
                "请不要在此状态下直接停止或结束本轮；请立即使用 `read_file` 精读定位并修复代码，"
                "再重新调用 `browser_open` / `browser_interact(..., screenshot=True)` 确认 `error_count == 0` 且画面正常后再交付。"
            )

        if self.interactive_html_files and not self.interactive_verified_after_last_edit:
            self._soft_nudge_emitted = True
            html_text = ", ".join(self.interactive_html_files)
            return (
                f"[交付前交互验证提醒] 本轮修改了包含交互控件或画布的页面（{html_text}），"
                "但目前仅执行了静态加载/截图检查，尚未对核心交互做真实操作验证。\n"
                "注意：点击/拖拽导致的 NaN 物体消失、切换颜色或模式未生效等静默逻辑 Bug 不会报 console error；"
                "请立即调用 `browser_interact(..., screenshot=True)` 实测核心交互（如点击、拖拽、切换色块/模式、滑块与重置），"
                "并对照截图或状态探针确认画面与状态确实按预期变化后再交付；若受环境限制无法实测，请在最终答复中明确说明。"
            )

        cleaned_text = str(last_assistant_text or "").strip()
        if (
            (self.dirty_files or self.last_browser_error_count > 0)
            and 0 < len(cleaned_text) < 300
            and _PREMATURE_PROGRESS_RE.search(cleaned_text)
        ):
            self._soft_nudge_emitted = True
            return (
                "[未完成续跑提醒] 你在上一条输出中声明正在继续定位/修复，但未发起任何工具调用导致本轮提前中止。\n"
                "请立即直接发起工具调用完成剩余定位、修复与浏览器交互验收，或基于已验证事实给出完整最终交付说明。"
            )

        return None
