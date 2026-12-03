"""Harness v2 H3 第三刀：SandboxProvider + 执行世界（ReadOnlyView / PatchOverlay /
TestSandbox / ApplyGate）。

本模块是 harness 层切片，只做**能力探测、进程执行与文件边界**，不接数据库、不发
网络、不写 ledger，也不接入 Chat / ``!command`` / MCP / hooks 的真实调用路径。

核心语义（与 docs/25 §4.5、§7.2、§7.3、§11.1 I7/I9 对齐）：

- ``probe_sandbox`` 真实调用 ``docker version``；任何异常、非 0 退出码、超时都返回
  ``full=False``（fail-closed），不抛异常。
- ``SubprocessSandbox`` 永远 ``enforcement=partial``：它只是便利边界，不是安全边界；
  命令必须是 argv 列表，``shell=False``，超时转成 ``timed_out=True`` + ``returncode=-1``。
- ``DockerSandbox`` 在 ``availability().full=False`` 时**直接抛**
  ``SandboxUnavailableError``，绝不静默回退到 ``SubprocessSandbox``（I9）。
- ``ReadOnlyView`` 只有读方法；绝对路径、``..`` 逃逸、resolve 后越界的 symlink 一律
  ``PathEscapeError``。
- ``PatchOverlay`` 只把内容放进内存字典，**不写真实文件系统**（I7）；
  ``apply_patch`` 只支持「新增文件 / 整文件替换」子集，其它格式显式
  ``UnsupportedPatchError``，不静默忽略。
- ``TestSandbox`` 复用 ``knowledge_invariants.validate_test_target``，只允许
  ``target="patch_overlay"``；执行前把 overlay materialize 到 ``tempfile.mkdtemp()``
  目录，``finally`` 删除，绝不在真实工作区执行。
- ``ApplyGate`` 只有 ``allowed-once`` + ``human_gate_passed=True`` 才写真实工作区；
  零副作用前置，逐路径校验，写入失败尽力回滚并显式报告 partial 状态。

明确的未落地边界（本刀不声称 H3 Phase 完成，逐条见 docs/39）：

- 未接 ToolPipeline / Chat 工具 / ``!command`` / Hooks / MCP；``ApplyGate`` 不写
  ``workspace/applied`` 事件，也不触发索引增量。
- Docker 执行只做 ``--network none`` + 单目录挂载，没有 seccomp / 只读根 /
  PID / CPU 配额等加固；镜像由调用方指定。
- ``PatchOverlay`` 不支持删除、重命名、多 hunk 局部合并、二进制 patch。
- ``ApplyGate`` 的回滚是尽力而为：回滚失败时不会假装文件已恢复。
"""

from __future__ import annotations

import asyncio
import codecs
import locale
import logging
import os
import re
import shutil
import signal
import stat
import subprocess
import tempfile
import threading
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path, PureWindowsPath
from typing import Any

from enum import StrEnum

from app.agent.tools.file_editing import EditMatchError, fuzzy_replace
from app.core.config import settings
from app.core.security import PathEscapeError, is_write_protected_relative_path, redact_secrets
from app.kb.patch import (
    PatchError as KBPatchError,
    _apply_hunks,
    parse_unified_diff,
    strip_code_fence,
)


class Enforcement(StrEnum):
    """沙箱与工具执行强制隔离级别。"""

    FULL = "full"
    PARTIAL = "partial"
    EXPLICIT = "explicit"
    NONE = "none"


class ApprovalOutcome(StrEnum):
    """审批决策终态枚举。"""

    ALLOWED_ONCE = "allowed-once"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class ApprovalDecision:
    """ApplyGate 使用的轻量审批决策结构。"""

    outcome: ApprovalOutcome
    request_id: str = ""
    decided_by: str = "user"
    reason: str = ""


def ensure_test_target(target: str, *, workspace_root: str | None = None) -> str:
    """校验沙箱测试目标标识：仅允许非真实路径的逻辑目标（如 patch_overlay）。"""
    raw = str(target or "").strip()
    if not raw or any(ch in raw for ch in ("\n", "\r", "\0")):
        raise ValueError(f"invalid test target {target!r}: empty or contains control chars")
    normalized = raw.replace("\\", "/").strip("/")
    if workspace_root:
        root_norm = str(workspace_root).replace("\\", "/").strip("/")
        if root_norm and normalized.startswith(root_norm):
            raise ValueError(f"invalid test target {target!r}: resolves under workspace_root")
    return normalized


logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 异常
# ---------------------------------------------------------------------------


class SandboxUnavailableError(RuntimeError):
    """Docker / 完整执行世界不可用；调用方必须 fail-closed，不得降级执行。"""


class UnsupportedPatchError(ValueError):
    """``PatchOverlay.apply_patch`` 只支持新增 / 整文件替换子集，其它格式显式拒绝。"""


class PatchConflictError(ValueError):
    """patch 格式合法，但与 overlay/base 当前内容冲突（如重复新增、hunk 不匹配）。"""


class ApplyRejectedError(RuntimeError):
    """ApplyGate 的前置条件不满足；抛出时保证一个文件都没写。"""


class ApplyPathEscapeError(ApplyRejectedError, PathEscapeError):
    """ApplyGate 的路径越界拒绝：既是 apply 拒绝，也是路径守卫语义。"""


class ApplyFailedError(RuntimeError):
    """写入真实工作区时失败；``report`` 记录已写 / 已回滚 / 回滚失败的文件。"""

    def __init__(self, message: str, *, report: ApplyFailureReport) -> None:
        super().__init__(message)
        self.report = report


# ---------------------------------------------------------------------------
# 能力探测
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class SandboxAvailability:
    """一次能力探测的结果。

    ``full`` 表示完整执行世界（Docker）可用；``partial`` 恒为 True，因为
    subprocess 永远存在，但它只是便利边界，不是安全边界（I9）。
    """

    full: bool
    partial: bool
    reason: str

    @property
    def enforcement(self) -> Enforcement:
        return Enforcement.FULL if self.full else Enforcement.PARTIAL


def _decode_process_bytes(data: bytes | bytearray) -> str:
    """按 UTF-8 优先解码子进程输出；失败时依次回退系统首选编码及常见中文 OEM/GBK 编码。"""
    raw = bytes(data)
    if not raw:
        return ""
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        pass
    candidates: list[str] = []
    preferred = locale.getpreferredencoding(False)
    if preferred:
        candidates.append(preferred)
    if os.name == "nt":
        candidates.extend(["cp936", "gbk", "cp437"])
    for enc in candidates:
        if enc.lower().replace("_", "-") == "utf-8":
            continue
        try:
            return raw.decode(enc)
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode("utf-8", "replace")


class _IncrementalTextDecoder:
    """跨块增量解码器：消除固定 64 KiB 分块切断多字节字符导致的乱码。

    纯 ASCII 分块在全部候选编码下字节一致，直接透传且**不锁定**解码器；
    直到首个含非 ASCII 字节（>=0x80）的分块才做编码探测，避免构建工具的
    英文前导把后续 GBK 输出永久误判为 UTF-8。锁定后各块沿用同一解码器，
    尾部用 ``final=True`` 冲刷残留字节。
    """

    def __init__(self) -> None:
        self._decoder: codecs.IncrementalDecoder | None = None
        self._encoding = ""

    def _ensure_decoder(self, raw: bytes) -> None:
        if self._decoder is not None:
            return
        seen = {"utf-8"}
        encodings = ["utf-8"]
        preferred = locale.getpreferredencoding(False)
        if preferred:
            norm = preferred.lower().replace("_", "-")
            if norm not in seen:
                seen.add(norm)
                encodings.append(preferred)
        if os.name == "nt":
            for enc in ("cp936", "gbk", "cp437"):
                if enc not in seen:
                    seen.add(enc)
                    encodings.append(enc)
        for enc in encodings:
            try:
                probe = codecs.getincrementaldecoder(enc)(errors="strict")
            except LookupError:
                continue
            try:
                probe.decode(raw, final=False)
            except UnicodeDecodeError as exc:
                # 只放过"块尾被截断的多字节序列"（合法，等待下一块）：UTF-8 的
                # "unexpected end of data" 与部分多字节编码的 "incomplete
                # multibyte sequence" 均属此类；其余非法字节说明该编码不匹配，
                # 例如 GBK 字节流用 UTF-8 解。
                reason = str(exc)
                if (
                    "unexpected end of data" not in reason
                    and "incomplete multibyte sequence" not in reason
                ):
                    continue
            self._decoder = codecs.getincrementaldecoder(enc)(errors="replace")
            self._encoding = enc
            return
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        self._encoding = "utf-8"

    def decode(self, raw: bytes) -> str:
        if not raw:
            return ""
        if self._decoder is None and raw.isascii():
            # 尚未遇到非 ASCII 字节：纯 ASCII 直接透传，保持编码探测延迟，
            # 否则英文头会把解码器永久锁成 UTF-8，后续 GBK 字节全部变成替换符。
            return raw.decode("ascii")
        self._ensure_decoder(raw)
        assert self._decoder is not None
        return self._decoder.decode(raw, final=False)

    def finalize(self) -> str:
        if self._decoder is None:
            return ""
        return self._decoder.decode(b"", final=True)


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, (bytes, bytearray)):
        return _decode_process_bytes(value)
    return str(value)


# 与执行服务返回给模型的展示上限保持一致：任一路超过阈值即启动实时滚动落盘。
OUTPUT_ROLL_STDOUT_CHARS = 4000
OUTPUT_ROLL_STDERR_CHARS = 2500

# P1-5：单文件/目录/内存安全上限，防止高输出命令打爆磁盘或后端 OOM。
CMD_LOG_MAX_BYTES = 16 * 1024 * 1024  # 单文件 16 MiB
CMD_LOG_KEEP_COUNT = 20  # cmd_logs 目录保留最近 20 个日志文件
OUTPUT_BUFFER_MAX_BYTES = 2 * 1024 * 1024  # 每路内存缓冲 2 MiB，超出用头尾预览

# W2-P1-1：实时流式输出上限。单块限制推送体积，单工具累计达到上限后只保留
# 尾窗并停止继续推送，避免高频刷屏命令把 SSE、前端与 SessionRun.events 撑爆。
TOOL_UPDATE_BLOCK_MAX_BYTES = 8 * 1024  # 单次推送块上限 8 KiB
TOOL_UPDATE_STREAM_MAX_BYTES = 512 * 1024  # 单工具单路累计推送上限 512 KiB
TOOL_UPDATE_TAIL_WINDOW_BYTES = 64 * 1024  # 超限后保留的尾部窗口 64 KiB
TOOL_UPDATE_OMITTED_MARKER = "\n... [实时输出超过上限，已折叠中间内容] ...\n"


def _is_relative_to(path: Path, base: Path) -> bool:
    try:
        path.relative_to(base)
        return True
    except ValueError:
        return False


def _is_symlink_or_junction(path: Path) -> bool:
    """判断路径是否为 symlink 或 Windows junction（含目标已删除的悬空联接）。"""
    try:
        if path.is_symlink():
            return True
    except OSError:
        pass
    if os.name != "nt":
        return False
    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None:
        try:
            if isjunction(path):
                return True
        except OSError:
            pass
    # junction 的 is_symlink() 为 False，且悬空 junction 的 exists() 也为 False；
    # 必须直接读取 lstat 的 reparse point 属性（不依赖目标存在）。
    try:
        attrs = getattr(path.lstat(), "st_file_attributes", 0)
    except OSError:
        return False
    return bool(attrs & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _select_trusted_base(raw: Path, trusted_root: str | Path | None) -> tuple[Path, Path]:
    """选出可信基准根，返回（原始绝对形式, resolve 后形式）。

    只把 ``trusted_root`` / ``tempfile.gettempdir()`` / 当前工作目录这类已信任
    的根当作基准：基准根本身即使是 symlink（macOS ``/var -> /private/var``）
    也不逐级拒绝，仅校验其下相对子段。
    """
    candidates: list[Path] = []
    if trusted_root is not None:
        candidates.append(Path(trusted_root))
    candidates.append(Path(tempfile.gettempdir()))
    candidates.append(Path.cwd())
    for candidate in candidates:
        base_raw = candidate.absolute()
        try:
            base_resolved = base_raw.resolve()
        except OSError:
            base_resolved = base_raw
        if _is_relative_to(raw, base_raw):
            return base_raw, base_resolved
        if _is_relative_to(raw, base_resolved):
            return base_resolved, base_resolved
    # 兜底：以路径锚点（磁盘根或 /）为基准，仍只校验其下相对子段。
    anchor = Path(raw.anchor) if raw.anchor else Path("/")
    try:
        return anchor, anchor.resolve()
    except OSError:
        return anchor, anchor


def safe_cmd_log_dir(log_dir: str | Path, *, trusted_root: str | Path | None = None) -> Path:
    """解析命令日志目录，拒绝可信基准根之下任一级的符号链接逃逸。

    先对可信基准根（``trusted_root`` / 系统临时目录 / 当前工作目录）做
    ``resolve()``，再只校验基准根之下的相对子段。这样 macOS 的系统级
    ``/var -> /private/var`` 不会被误判为逃逸，而 ``.codehive`` / ``cache`` /
    ``cmd_logs`` 中任意一级 symlink 或 junction 仍会被拒绝。Windows 使用
    ``lstat()`` / ``os.path.isjunction()`` 检查 reparse point，可拦住悬空联接。
    """
    raw = Path(log_dir).absolute()
    base_raw, base_resolved = _select_trusted_base(raw, trusted_root)
    relative: Path | None = None
    for base in (base_raw, base_resolved):
        if _is_relative_to(raw, base):
            relative = raw.relative_to(base)
            break
    if relative is None:  # 兜底：基准根必然是祖先路径
        relative = raw.relative_to(base_raw)
    cursor = base_resolved
    for part in relative.parts:
        cursor = cursor / part
        if _is_symlink_or_junction(cursor):
            raise PathEscapeError(f"命令日志路径含符号链接：{cursor}")
    try:
        return cursor.resolve()
    except OSError:
        return cursor


def prune_cmd_logs(log_dir: Path) -> None:
    """保留最近 ``CMD_LOG_KEEP_COUNT`` 个日志文件，淘汰最旧的（P1-5）。"""
    try:
        files = sorted(
            (p for p in log_dir.glob("*.log") if p.is_file()),
            key=lambda p: p.stat().st_mtime,
            reverse=True,
        )
    except OSError:
        return
    for stale in files[CMD_LOG_KEEP_COUNT:]:
        try:
            stale.unlink()
        except OSError:
            pass


def _truncate_utf8_head(data: bytes, limit: int) -> bytes:
    """把字节串从头部截断到 ``limit`` 字节，并回退到完整 UTF-8 字符边界。"""
    if limit <= 0:
        return b""
    if len(data) <= limit:
        return data
    # 从截断点向前最多回退 3 个续字节，找到最后一个字符的起始字节。
    for back in range(1, 5):
        index = limit - back
        if index < 0:
            break
        byte = data[index]
        if byte & 0xC0 == 0x80:  # 续字节：继续向前找起始字节
            continue
        if byte < 0x80:  # ASCII 单字节，截断点本身是合法边界
            return data[:limit]
        expected = 2 if byte < 0xE0 else 3 if byte < 0xF0 else 4
        # 起始字节 + 期望长度未越过 limit 才完整，否则丢弃这个残缺字符。
        return data[:limit] if index + expected <= limit else data[:index]
    return data[:limit]


def _sanitize_utf8_chunk(data: bytes) -> bytes:
    """丢弃分块首部孤立的 UTF-8 续字节与尾部残缺的多字节序列。"""
    if not data:
        return b""
    start = 0
    while start < len(data) and (data[start] & 0xC0) == 0x80:
        start += 1
    trimmed = data[start:]
    if not trimmed:
        return b""
    end = len(trimmed)
    for back in range(1, min(5, end + 1)):
        index = end - back
        byte = trimmed[index]
        if byte & 0xC0 == 0x80:
            continue
        if byte < 0x80:
            return trimmed
        expected = 2 if byte < 0xE0 else 3 if byte < 0xF0 else 4
        return trimmed if index + expected <= end else trimmed[:index]
    return trimmed


def _tail_text_within_bytes(text: str, max_bytes: int, *, marker: str = "") -> str:
    """按 UTF-8 字节数从尾部保留文本，开头被切断的续字节会被丢弃。"""
    if max_bytes <= 0:
        return ""
    data = text.encode("utf-8", "replace")
    if len(data) <= max_bytes:
        return text
    budget = max(0, max_bytes - len(marker.encode("utf-8")))
    tail = data[-budget:] if budget > 0 else b""
    start = 0
    while start < len(tail) and (tail[start] & 0xC0) == 0x80:
        start += 1
    return marker + tail[start:].decode("utf-8", "replace")


class _RollingOutputLog:
    """执行期实时滚动日志（线程安全）。

    在 stdout/stderr 任一路超过展示阈值后立即创建临时日志，并把**已产生**的
    输出与后续每一块输出按到达顺序追加写入；因此模型读取结果时日志已经可用，
    不必等进程结束再做一次性落盘。
    """

    def __init__(
        self,
        log_dir: str | Path,
        *,
        stdout_limit: int = OUTPUT_ROLL_STDOUT_CHARS,
        stderr_limit: int = OUTPUT_ROLL_STDERR_CHARS,
    ) -> None:
        self._log_dir = Path(log_dir)
        self._stdout_limit = max(1, int(stdout_limit))
        self._stderr_limit = max(1, int(stderr_limit))
        self._lock = threading.Lock()
        self._counts: dict[str, int] = {"stdout": 0, "stderr": 0}
        self._pending: list[str] = []
        self._file: Any | None = None
        self._path: Path | None = None
        self._failed = False
        self._closed = False
        self._bytes_written = 0
        self._truncated = False

    @property
    def path(self) -> str | None:
        with self._lock:
            return str(self._path) if self._path is not None and not self._failed else None

    @property
    def is_closed(self) -> bool:
        with self._lock:
            return self._closed

    def append(self, stream: str, text: str) -> None:
        if not text:
            return
        key = "stderr" if stream == "stderr" else "stdout"
        with self._lock:
            if self._closed:
                return
            self._counts[key] += len(text)
            if self._file is None and not self._failed:
                if (
                    self._counts["stdout"] > self._stdout_limit
                    or self._counts["stderr"] > self._stderr_limit
                ):
                    self._activate()
                else:
                    self._pending.append(text)
                    return
            if self._file is not None:
                self._write(text)

    def _activate(self) -> None:
        try:
            safe_dir = safe_cmd_log_dir(self._log_dir)
            safe_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
            path = safe_dir / f"{stamp}-{uuid.uuid4().hex[:8]}.log"
            self._file = path.open("w", encoding="utf-8", errors="replace")
            self._path = path
            self._file.write("=== COMMAND OUTPUT (streaming, stdout/stderr) ===\n")
            self._bytes_written = len("=== COMMAND OUTPUT (streaming, stdout/stderr) ===\n")
            for text in self._pending:
                self._write(text)
            self._pending.clear()
            # 必须传已校验并 resolve 的目录，避免对未解析路径做 glob 时再次踩到链接。
            prune_cmd_logs(safe_dir)
        except OSError as exc:
            self._failed = True
            self._file = None
            logger.warning("Failed to persist rolling command log under %s: %s", self._log_dir, exc)
        except PathEscapeError as exc:
            self._failed = True
            self._file = None
            logger.warning("Refused symlinked rolling log dir %s: %s", self._log_dir, exc)

    def _write(self, text: str) -> None:
        if self._file is None or self._truncated:
            return
        encoded_size = len(text.encode("utf-8", "replace"))
        if self._bytes_written + encoded_size > CMD_LOG_MAX_BYTES:
            # 单文件达到上限：写截断标记后停写，避免磁盘打爆（P1-5）。
            marker = f"\n=== [日志超过 {CMD_LOG_MAX_BYTES} 字节上限，已截断] ===\n"
            try:
                self._file.write(marker)
                self._file.flush()
            except OSError:
                pass
            self._truncated = True
            return
        try:
            # 磁盘日志可能被工具读取或同步到 UI：写入前统一脱敏密钥/令牌。
            self._file.write(redact_secrets(text))
            self._file.flush()
            self._bytes_written += encoded_size
        except OSError as exc:
            self._failed = True
            try:
                self._file.close()
            except OSError:
                pass
            self._file = None
            logger.warning("Rolling command log write failed: %s", exc)

    def mark_incomplete(self, detail: str = "排空线程超时") -> None:
        """在日志尾部标记“可能未完整落盘”（排空线程未在等待窗口内结束）。"""
        with self._lock:
            if self._closed or self._file is None:
                return
            self._write(f"\n=== [日志未完整落盘：{detail}] ===\n")

    def finalize(self) -> str | None:
        """关闭日志并返回路径；未触发阈值或写入失败时返回 ``None``。"""
        with self._lock:
            self._closed = True
            if self._file is None:
                return None
            try:
                self._file.flush()
                self._file.close()
            except OSError:
                self._failed = True
                self._file = None
                return None
            self._file = None
            return str(self._path) if self._path is not None else None


OUTPUT_UPDATE_THROTTLE_S = 0.1


class _ThrottledOutputEmitter:
    """把子进程输出块按约 100ms 节流推送给回调（线程安全）。

    每路输出各自缓冲；距上次推送不足节流窗口时合并到下一窗，窗口到期立即推送。
    进程结束时调用 ``flush()`` 保证尾部块不丢失；abort 时同样会 flush 已收到的数据。

    推送前统一 ``redact_secrets()``，并对单块 / 单工具累计推送字节设上限：
    累计超限后只保留最近 ``TOOL_UPDATE_TAIL_WINDOW_BYTES`` 的尾窗，达到
    ``TOOL_UPDATE_STREAM_MAX_BYTES`` 后停止推送（完整输出仍写入磁盘日志）。
    """

    def __init__(
        self,
        callback: Callable[[str, str], None] | None,
        *,
        throttle_s: float = OUTPUT_UPDATE_THROTTLE_S,
    ) -> None:
        self._callback = callback
        self._throttle_s = max(0.0, float(throttle_s))
        self._lock = threading.Lock()
        self._pending: dict[str, list[str]] = {"stdout": [], "stderr": []}
        self._pending_bytes: dict[str, int] = {"stdout": 0, "stderr": 0}
        self._received_bytes: dict[str, int] = {"stdout": 0, "stderr": 0}
        self._emitted_bytes: dict[str, int] = {"stdout": 0, "stderr": 0}
        self._overflowed: dict[str, bool] = {"stdout": False, "stderr": False}
        self._last_flush = 0.0
        self._closed = False

    def push(self, stream: str, text: str) -> None:
        if self._callback is None or not text:
            return
        key = "stderr" if stream == "stderr" else "stdout"
        size = len(text.encode("utf-8", "replace"))
        with self._lock:
            if self._closed:
                return
            self._received_bytes[key] += size
            if self._received_bytes[key] > TOOL_UPDATE_STREAM_MAX_BYTES:
                self._overflowed[key] = True
            self._pending[key].append(text)
            self._pending_bytes[key] += size
            self._trim_pending_locked(key)
            now = time.monotonic()
            if self._last_flush == 0.0:
                self._last_flush = now
            if now - self._last_flush >= self._throttle_s:
                self._flush_locked()

    def flush(self) -> None:
        if self._callback is None:
            return
        with self._lock:
            if self._closed:
                return
            self._flush_locked()

    def close(self) -> None:
        """停止接收并清空缓冲：abort 清理时调用，不再推送迟到输出。"""
        with self._lock:
            self._closed = True
            for key in self._pending:
                self._pending[key].clear()
                self._pending_bytes[key] = 0

    def _trim_pending_locked(self, key: str) -> None:
        """累计超限后只保留尾窗，防止短时间内巨量输出撑爆内存。"""
        if not self._overflowed[key]:
            return
        if self._pending_bytes[key] <= TOOL_UPDATE_TAIL_WINDOW_BYTES:
            return
        merged = "".join(self._pending[key])
        tail = _tail_text_within_bytes(merged, TOOL_UPDATE_TAIL_WINDOW_BYTES)
        self._pending[key] = [tail] if tail else []
        self._pending_bytes[key] = len(tail.encode("utf-8", "replace"))

    def _flush_locked(self) -> None:
        for key in ("stdout", "stderr"):
            chunks = self._pending[key]
            if not chunks:
                continue
            self._pending[key] = []
            self._pending_bytes[key] = 0
            text = "".join(chunks)
            if self._overflowed[key] and TOOL_UPDATE_OMITTED_MARKER not in text:
                text = TOOL_UPDATE_OMITTED_MARKER + text
            # 单次推送块上限：超限只保留尾部窗口并留折叠提示。
            text = _tail_text_within_bytes(
                text, TOOL_UPDATE_BLOCK_MAX_BYTES, marker=TOOL_UPDATE_OMITTED_MARKER
            )
            # 推送前脱敏，避免命令打印的凭据经 SSE 明文泄露。
            text = redact_secrets(text)
            remaining = TOOL_UPDATE_STREAM_MAX_BYTES - self._emitted_bytes[key]
            if remaining <= 0:
                # 单工具累计推送已达上限：停止实时推送，完整输出仍在磁盘日志。
                continue
            if len(text.encode("utf-8", "replace")) > remaining:
                text = _tail_text_within_bytes(text, remaining, marker=TOOL_UPDATE_OMITTED_MARKER)
            self._emitted_bytes[key] += len(text.encode("utf-8", "replace"))
            try:
                self._callback(key, text)  # type: ignore[misc]
            except Exception:
                logger.warning("command output callback failed", exc_info=True)
        self._last_flush = time.monotonic()


def _force_remove_docker_container(docker_bin: str, container_name: str | None) -> None:
    """超时或异常退出时尽力强制删除指定 Docker 容器，避免孤儿容器泄漏。"""
    if not container_name:
        return
    try:
        subprocess.run(  # noqa: S603 - 强制清理指定名称沙箱容器
            [docker_bin, "rm", "-f", container_name],
            capture_output=True,
            timeout=5.0,
            check=False,
        )
    except Exception:
        pass


def probe_sandbox(
    *,
    docker_bin: str = "docker",
    runner: Callable[..., Any] | None = None,
) -> SandboxAvailability:
    """真实探测 ``docker version``，任何失败都 fail-closed。

    默认 runner 是 ``subprocess.run``；注入 runner 只为测试，签名需要接受
    ``[docker_bin, "version"], capture_output=True, timeout=5``。

    返回 ``full=False`` 的情况：runner 抛异常（含超时）、返回码非 0、返回对象
    没有整数 ``returncode``。本函数**永不抛出**探测失败。
    """
    if not isinstance(docker_bin, str) or not docker_bin.strip():
        return SandboxAvailability(full=False, partial=True, reason="docker binary name is empty")
    run = runner if runner is not None else subprocess.run
    try:
        completed = run([docker_bin, "version"], capture_output=True, timeout=5)
    except subprocess.TimeoutExpired:
        return SandboxAvailability(
            full=False, partial=True, reason="docker probe timed out after 5s"
        )
    except Exception as exc:  # noqa: BLE001 - 探测失败必须 fail-closed，不能外抛
        return SandboxAvailability(
            full=False,
            partial=True,
            reason=f"docker probe failed: {type(exc).__name__}: {exc}",
        )

    returncode = getattr(completed, "returncode", None)
    if not isinstance(returncode, int) or isinstance(returncode, bool):
        return SandboxAvailability(
            full=False,
            partial=True,
            reason="docker probe returned an object without an integer returncode",
        )
    if returncode != 0:
        stderr = _text(getattr(completed, "stderr", "")).strip()
        detail = f" (stderr: {stderr[:200]})" if stderr else ""
        return SandboxAvailability(
            full=False,
            partial=True,
            reason=f"docker version exited with {returncode}{detail}",
        )
    return SandboxAvailability(full=True, partial=True, reason="docker version succeeded")


# ---------------------------------------------------------------------------
# 命令执行
# ---------------------------------------------------------------------------

_SENSITIVE_MARKERS = ("KEY", "TOKEN", "SECRET", "PASSWORD", "CREDENTIAL")


def sanitized_environment() -> dict[str, str]:
    """过滤敏感环境变量并注入标准非交互输出标识。"""
    environment: dict[str, str] = {}
    for key, value in os.environ.items():
        if any(marker in key.upper() for marker in _SENSITIVE_MARKERS):
            continue
        environment[key] = value
    environment["PYTHONIOENCODING"] = "utf-8"
    environment["PYTHONUNBUFFERED"] = "1"
    environment["NO_COLOR"] = "1"
    return environment


@dataclass(frozen=True)
class CommandResult:
    """一次受控进程执行的结果（不可变）。

    ``timed_out=True`` 时 ``returncode`` 恒为 ``-1``；超时不会抛出异常。
    ``log_path`` 在执行过程中输出超过阈值时指向实时滚动写入的完整日志。
    """

    returncode: int
    stdout: str
    stderr: str
    duration_s: float
    enforcement: Enforcement
    timed_out: bool
    log_path: str | None = None
    # False 表示有排空线程未在等待窗口内结束，滚动日志可能缺少尾部内容。
    log_complete: bool = True

    @property
    def ok(self) -> bool:
        return self.returncode == 0 and not self.timed_out


def _validated_command(command: Sequence[str]) -> list[str]:
    """只接受 argv 列表，绝不接受一段 shell 字符串。"""
    if isinstance(command, (str, bytes)):
        raise TypeError(
            "command must be a sequence of arguments, not a shell string; shell=False is mandatory"
        )
    argv = list(command)
    if not argv:
        raise ValueError("command must not be empty")
    for index, argument in enumerate(argv):
        if not isinstance(argument, str):
            raise TypeError(f"command argument #{index} must be str, got {type(argument).__name__}")
        if "\x00" in argument:
            raise ValueError(f"command argument #{index} contains a null byte")
    return argv


def _validate_timeout(timeout_s: float) -> float:
    if not isinstance(timeout_s, (int, float)) or isinstance(timeout_s, bool):
        raise TypeError("timeout_s must be a number")
    if timeout_s <= 0:
        raise ValueError("timeout_s must be positive")
    return float(timeout_s)


def _kill_process_tree(proc: subprocess.Popen[Any]) -> None:
    """尽力杀掉超时子进程及其派生出的整棵进程树，避免孙进程锁死文件或句柄。"""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        try:
            subprocess.run(  # noqa: S603 - 固定参数清理指定 PID 进程树
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=5.0,
                check=False,
            )
        except Exception:  # noqa: BLE001 - taskkill 不可用或异常时退回直接 kill
            pass
        if proc.poll() is None:
            try:
                proc.kill()
            except OSError:
                pass
        return

    killpg_fn = getattr(os, "killpg", None)
    sigkill = getattr(signal, "SIGKILL", None)
    if killpg_fn is not None and sigkill is not None:
        try:
            killpg_fn(proc.pid, sigkill)
            return
        except OSError:
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _close_pipes_quietly(proc: subprocess.Popen[Any]) -> None:
    for pipe in (proc.stdin, proc.stdout, proc.stderr):
        if pipe is not None:
            try:
                pipe.close()
            except OSError:
                pass


def _drain_process_pipe(
    pipe: Any,
    bucket: list[bytes],
    stream: str,
    decoder: _IncrementalTextDecoder,
    rolling: _RollingOutputLog | None,
    emitter: _ThrottledOutputEmitter,
) -> None:
    """排空一条子进程输出管道，跨块增量解码后写入滚动日志与节流回调。

    主线程在超时/取消后会调用 ``_close_pipes_quietly`` 强制关闭仍被本线程
    ``read()`` 的管道：Windows 上这会让读取端抛 ``ValueError``（read of
    closed file），与 ``OSError`` 一样属于预期的清理竞态，必须静默退出，
    不能在排空线程里冒出未捕获异常。
    """
    if pipe is None:
        return
    buffered = 0
    notice = b"\n... [output truncated in memory; see full log] ...\n"
    tail_holder: list[bytes] = []

    def _append_bounded(raw: bytes) -> None:
        nonlocal buffered
        # 必须同时要求尚未进入截断状态：首次截断把 buffered 重置到约 1 MiB 后，
        # 后续分块若再次满足大小条件会插到 notice 之后并突破 2 MiB 上限。
        if not tail_holder and buffered + len(raw) <= OUTPUT_BUFFER_MAX_BYTES:
            bucket.append(raw)
            buffered += len(raw)
            return
        if not tail_holder:
            # 首次超限：头部只保留一半（头预览），插入提示，后续只覆盖尾部预览。
            # 截断点回退到完整 UTF-8 字符边界，避免 Windows 下解码整篇乱码。
            head = _truncate_utf8_head(b"".join(bucket), OUTPUT_BUFFER_MAX_BYTES // 2)
            bucket[:] = [head, notice]
            buffered = len(head) + len(notice)
            tail_holder.append(b"")
        tail_holder[0] = raw  # 仅保留最近一块作为尾部预览

    try:
        while True:
            data = pipe.read(65536)
            if not data:
                break
            raw = data if isinstance(data, bytes) else str(data).encode("utf-8", "replace")
            _append_bounded(raw)
            # 增量解码：跨块的多字节字符不再被切成替换符。
            text = decoder.decode(raw)
            if rolling is not None:
                rolling.append(stream, text)
            emitter.push(stream, text)
        tail = decoder.finalize()
        if tail:
            if rolling is not None:
                rolling.append(stream, tail)
            emitter.push(stream, tail)
    except (OSError, ValueError):
        pass
    finally:
        if tail_holder and tail_holder[0]:
            sanitized_tail = _sanitize_utf8_chunk(tail_holder[0])
            if sanitized_tail:
                bucket.append(sanitized_tail)
        try:
            pipe.close()
        except (OSError, ValueError):
            pass


def _collect_timed_out_output(
    proc: subprocess.Popen[Any],
    exc: subprocess.TimeoutExpired,
) -> tuple[str, str]:
    """清理超时进程树并回收已捕获的部分 stdout / stderr。"""
    _kill_process_tree(proc)
    rest_out: Any = ""
    rest_err: Any = ""
    try:
        rest_out, rest_err = proc.communicate(timeout=2.0)
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        _close_pipes_quietly(proc)
        try:
            proc.wait(timeout=1.0)
        except (subprocess.TimeoutExpired, OSError):
            pass
    except OSError:
        _close_pipes_quietly(proc)

    stdout = _text(exc.stdout) + _text(rest_out)
    stderr = _text(exc.stderr) + _text(rest_err)
    return stdout, stderr


def _execute_with_runner(
    argv: list[str],
    *,
    cwd: str | None,
    timeout_s: float,
    enforcement: Enforcement,
    runner: Callable[..., Any],
    stdin: str | None = None,
    env: dict[str, str] | None = None,
    started: float,
) -> CommandResult:
    """使用测试注入的 runner 执行，保持与旧签名的兼容性。"""
    extra_kwargs: dict[str, Any] = {}
    if stdin is not None:
        extra_kwargs["input"] = stdin
    if env is not None:
        extra_kwargs["env"] = env
    try:
        completed = runner(
            argv,
            cwd=cwd,
            capture_output=True,
            timeout=timeout_s,
            text=True,
            encoding="utf-8",
            errors="replace",
            check=False,
            shell=False,
            **extra_kwargs,
        )
    except subprocess.TimeoutExpired as exc:
        return CommandResult(
            returncode=-1,
            stdout=_text(exc.stdout),
            stderr=_text(exc.stderr) or f"command timed out after {timeout_s:g}s",
            duration_s=time.monotonic() - started,
            enforcement=enforcement,
            timed_out=True,
        )
    returncode = getattr(completed, "returncode", None)
    if not isinstance(returncode, int) or isinstance(returncode, bool):
        return CommandResult(
            returncode=-1,
            stdout=_text(getattr(completed, "stdout", "")),
            stderr="command runner returned an object without an integer returncode",
            duration_s=time.monotonic() - started,
            enforcement=enforcement,
            timed_out=False,
        )
    return CommandResult(
        returncode=returncode,
        stdout=_text(getattr(completed, "stdout", "")),
        stderr=_text(getattr(completed, "stderr", "")),
        duration_s=time.monotonic() - started,
        enforcement=enforcement,
        timed_out=False,
    )


def _execute_cancellable(
    argv: list[str],
    *,
    cwd: str | None,
    timeout_s: float,
    enforcement: Enforcement,
    popen_kwargs: dict[str, Any],
    stdin: str | None,
    started: float,
    cancel_event: threading.Event,
    docker_bin: str = "docker",
    container_name: str | None = None,
    log_dir: str | None = None,
    on_output: Callable[[str, str], None] | None = None,
) -> CommandResult:
    """支持通过 cancel_event 立刻打断并清理整棵进程树（含 Docker 容器）的执行路径。"""
    if cancel_event.is_set():
        return CommandResult(
            returncode=-1,
            stdout="",
            stderr="command aborted by user",
            duration_s=0.0,
            enforcement=enforcement,
            timed_out=False,
        )

    proc = subprocess.Popen(argv, **popen_kwargs)  # noqa: S603 - 参数为 argv 列表且 shell=False
    out_chunks: list[bytes] = []
    err_chunks: list[bytes] = []
    rolling = _RollingOutputLog(log_dir) if log_dir else None
    emitter = _ThrottledOutputEmitter(on_output)
    out_decoder = _IncrementalTextDecoder()
    err_decoder = _IncrementalTextDecoder()

    def _drain(
        pipe: Any, bucket: list[bytes], stream: str, decoder: _IncrementalTextDecoder
    ) -> None:
        _drain_process_pipe(pipe, bucket, stream, decoder, rolling, emitter)

    def _feed_stdin(pipe: Any, data: str | bytes) -> None:
        try:
            payload = data.encode("utf-8") if isinstance(data, str) else data
            pipe.write(payload)
        except (OSError, BrokenPipeError, ValueError):
            pass
        finally:
            try:
                pipe.close()
            except OSError:
                pass

    # 先启动 stdout/stderr 排空线程，再异步写入 stdin，避免大输入触发双管道缓冲区死锁。
    t_out = threading.Thread(
        target=_drain, args=(proc.stdout, out_chunks, "stdout", out_decoder), daemon=True
    )
    t_err = threading.Thread(
        target=_drain, args=(proc.stderr, err_chunks, "stderr", err_decoder), daemon=True
    )
    t_in: threading.Thread | None = None
    deadline = started + timeout_s
    aborted = False
    timed_out = False
    try:
        t_out.start()
        t_err.start()
        if stdin is not None and proc.stdin is not None:
            t_in = threading.Thread(target=_feed_stdin, args=(proc.stdin, stdin), daemon=True)
            t_in.start()

        while proc.poll() is None:
            if cancel_event.is_set():
                aborted = True
                break
            if time.monotonic() >= deadline:
                timed_out = True
                break
            time.sleep(0.08)
    except BaseException:
        emitter.close()
        _kill_process_tree(proc)
        _force_remove_docker_container(docker_bin, container_name)
        _close_pipes_quietly(proc)
        if rolling is not None:
            rolling.mark_incomplete("执行异常中断")
            rolling.finalize()
        raise

    # 从进程收尾到结果构造全程受 finally 保护：任一步骤异常（join/解码等）
    # 都必须关闭滚动日志句柄，避免文件描述符泄漏。
    try:
        if aborted or timed_out:
            _kill_process_tree(proc)
            _force_remove_docker_container(docker_bin, container_name)
            try:
                proc.wait(timeout=1.5)
            except (subprocess.TimeoutExpired, OSError):
                pass

        t_out.join(timeout=1.5)
        t_err.join(timeout=1.5)
        if t_in is not None:
            t_in.join(timeout=1.5)
        drains_done = not (t_out.is_alive() or t_err.is_alive())
        if not drains_done:
            # 排空线程仍卡在 read()：主动关闭管道，强制其退出，避免线程与 fd 泄漏。
            _close_pipes_quietly(proc)
        # 排空线程结束后 flush 尾部缓冲，保证最后一次节流窗口内的输出不丢失。
        emitter.flush()
        stdout_text = _decode_process_bytes(b"".join(out_chunks))
        stderr_text = _decode_process_bytes(b"".join(err_chunks))
        log_complete = drains_done
        log_path: str | None = None
        if rolling is not None:
            if not drains_done:
                rolling.mark_incomplete("排空线程 1.5s 内未结束")
                logger.warning(
                    "Command output drain thread still alive after timeout; "
                    "rolling log may be incomplete"
                )
            log_path = rolling.finalize()

        if aborted:
            return CommandResult(
                returncode=-1,
                stdout=stdout_text,
                stderr=stderr_text or "command aborted by user",
                duration_s=time.monotonic() - started,
                enforcement=enforcement,
                timed_out=False,
                log_path=log_path,
                log_complete=log_complete,
            )
        if timed_out:
            return CommandResult(
                returncode=-1,
                stdout=stdout_text,
                stderr=stderr_text or f"command timed out after {timeout_s:g}s",
                duration_s=time.monotonic() - started,
                enforcement=enforcement,
                timed_out=True,
                log_path=log_path,
                log_complete=log_complete,
            )
        returncode = proc.returncode if isinstance(proc.returncode, int) else -1
        return CommandResult(
            returncode=returncode,
            stdout=stdout_text,
            stderr=stderr_text,
            duration_s=time.monotonic() - started,
            enforcement=enforcement,
            timed_out=False,
            log_path=log_path,
            log_complete=log_complete,
        )
    finally:
        # 即使构造 CommandResult 抛异常，也确保滚动日志句柄被关闭。
        if rolling is not None and not rolling.is_closed:
            rolling.finalize()


def _execute(
    argv: list[str],
    *,
    cwd: str | None,
    timeout_s: float,
    enforcement: Enforcement,
    runner: Callable[..., Any] | None = None,
    stdin: str | None = None,
    env: dict[str, str] | None = None,
    cancel_event: threading.Event | None = None,
    docker_bin: str = "docker",
    container_name: str | None = None,
    log_dir: str | None = None,
    on_output: Callable[[str, str], None] | None = None,
) -> CommandResult:
    """同步执行（由 ``asyncio.to_thread`` 调用）；``shell=False`` 是硬约束。

    ``runner`` 只在测试里注入；默认走 ``subprocess.Popen`` 并在超时或取消时清理整棵进程树。
    """
    started = time.monotonic()
    if runner is not None:
        return _execute_with_runner(
            argv,
            cwd=cwd,
            timeout_s=timeout_s,
            enforcement=enforcement,
            runner=runner,
            stdin=stdin,
            env=env,
            started=started,
        )

    popen_kwargs: dict[str, Any] = {
        "cwd": cwd,
        "stdin": subprocess.PIPE if stdin is not None else subprocess.DEVNULL,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "shell": False,
    }
    if env is not None:
        popen_kwargs["env"] = env
    if os.name == "nt":
        # Windows 独立进程组配合 taskkill /F /T 确保清理子进程树。
        popen_kwargs["creationflags"] = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        popen_kwargs["start_new_session"] = True

    if cancel_event is not None or log_dir is not None or on_output is not None:
        # 需要取消响应、实时滚动落盘或实时输出推送时统一走流式读取路径；
        # 无取消需求时用永不触发的事件复用同一实现。
        return _execute_cancellable(
            argv,
            cwd=cwd,
            timeout_s=timeout_s,
            enforcement=enforcement,
            popen_kwargs=popen_kwargs,
            stdin=stdin,
            started=started,
            cancel_event=cancel_event if cancel_event is not None else threading.Event(),
            docker_bin=docker_bin,
            container_name=container_name,
            log_dir=log_dir,
            on_output=on_output,
        )

    proc = subprocess.Popen(argv, **popen_kwargs)  # noqa: S603 - 参数为 argv 列表且 shell=False
    stdin_bytes = stdin.encode("utf-8") if stdin is not None else None
    try:
        stdout_text, stderr_text = proc.communicate(input=stdin_bytes, timeout=timeout_s)
    except subprocess.TimeoutExpired as exc:
        partial_stdout, partial_stderr = _collect_timed_out_output(proc, exc)
        _force_remove_docker_container(docker_bin, container_name)
        return CommandResult(
            returncode=-1,
            stdout=partial_stdout,
            stderr=partial_stderr or f"command timed out after {timeout_s:g}s",
            duration_s=time.monotonic() - started,
            enforcement=enforcement,
            timed_out=True,
        )
    except BaseException:
        _kill_process_tree(proc)
        _force_remove_docker_container(docker_bin, container_name)
        _close_pipes_quietly(proc)
        raise

    returncode = proc.returncode if isinstance(proc.returncode, int) else -1
    return CommandResult(
        returncode=returncode,
        stdout=_text(stdout_text),
        stderr=_text(stderr_text),
        duration_s=time.monotonic() - started,
        enforcement=enforcement,
        timed_out=False,
    )


async def _run_execute_with_abort(
    abort_event: asyncio.Event | None,
    *,
    argv: list[str],
    cwd: str | None,
    timeout_s: float,
    enforcement: Enforcement,
    runner: Callable[..., Any] | None = None,
    stdin: str | None = None,
    env: dict[str, str] | None = None,
    docker_bin: str = "docker",
    container_name: str | None = None,
    log_dir: str | None = None,
    on_output: Callable[[str, str], None] | None = None,
) -> CommandResult:
    """将异步 abort_event 桥接为线程安全取消事件，供工作线程立刻杀掉子进程。"""
    if abort_event is None or runner is not None:
        return await asyncio.to_thread(
            _execute,
            argv,
            cwd=cwd,
            timeout_s=timeout_s,
            enforcement=enforcement,
            runner=runner,
            stdin=stdin,
            env=env,
            docker_bin=docker_bin,
            container_name=container_name,
            log_dir=log_dir,
            on_output=on_output,
        )
    if abort_event.is_set():
        return CommandResult(
            returncode=-1,
            stdout="",
            stderr="command aborted by user",
            duration_s=0.0,
            enforcement=enforcement,
            timed_out=False,
        )
    cancel_event = threading.Event()

    async def _watch_abort() -> None:
        await abort_event.wait()
        cancel_event.set()

    watch_task = asyncio.create_task(_watch_abort())
    try:
        return await asyncio.to_thread(
            _execute,
            argv,
            cwd=cwd,
            timeout_s=timeout_s,
            enforcement=enforcement,
            runner=None,
            stdin=stdin,
            env=env,
            cancel_event=cancel_event,
            docker_bin=docker_bin,
            container_name=container_name,
            log_dir=log_dir,
            on_output=on_output,
        )
    finally:
        cancel_event.set()
        watch_task.cancel()
        try:
            await watch_task
        except (asyncio.CancelledError, Exception):
            pass


class SandboxProvider(ABC):
    """执行世界的抽象：subprocess（partial）或 Docker（full）。"""

    name: str

    @abstractmethod
    def availability(self) -> SandboxAvailability:
        """返回当前能力事实；不得把不可用伪装成可用。"""

    @abstractmethod
    async def run_command(
        self,
        command: list[str],
        *,
        cwd: str | None = None,
        timeout_s: float = 30.0,
        stdin: str | None = None,
        env: dict[str, str] | None = None,
    ) -> CommandResult:
        """在受控世界执行一条 argv 命令。"""

    @abstractmethod
    async def run_tests(
        self,
        *,
        target: str,
        command: list[str],
        cwd: str | None = None,
    ) -> CommandResult:
        """执行测试命令；``target`` 的合法性由 ``TestSandbox`` 负责。"""


def _resolve_host_executable(
    argv: list[str],
    *,
    cwd: str | None,
    env: dict[str, str] | None,
) -> list[str]:
    """按目标工作区虚拟环境与 PATH 顺序解析裸命令可执行路径。

    Windows 的 CreateProcessW 在 argv[0] 无路径分隔符时会先检索调用进程镜像所在目录
    （如 uv base Python 目录），导致绕过 PATH 首项的 .venv/Scripts；提前 via shutil.which
    解析为完整路径即可尊重工作区 .venv 与当前运行环境 PATH。
    """
    if not argv:
        return argv
    cmd = argv[0]
    if not cmd or "/" in cmd or "\\" in cmd:
        return argv

    search_dirs: list[str] = []
    if cwd:
        cwd_path = Path(cwd)
        if cwd_path.is_dir():
            venv_bin = "Scripts" if os.name == "nt" else "bin"
            for venv_name in (".venv", "venv"):
                candidate_dir = cwd_path / venv_name / venv_bin
                if candidate_dir.is_dir():
                    search_dirs.append(str(candidate_dir))

    env_path = (
        (env.get("PATH") or env.get("Path"))
        if env is not None
        else (os.environ.get("PATH") or os.environ.get("Path"))
    )
    if env_path:
        search_dirs.append(env_path)

    search_path = os.pathsep.join(search_dirs) if search_dirs else None
    resolved = shutil.which(cmd, path=search_path)
    if not resolved:
        return argv
    return [resolved, *argv[1:]]


class SubprocessSandbox(SandboxProvider):
    """本机 subprocess 执行：``enforcement=PARTIAL``，永远不是安全边界。"""

    name = "subprocess"

    def availability(self) -> SandboxAvailability:
        return SandboxAvailability(
            full=False,
            partial=True,
            reason=(
                "subprocess runs on the host with no kernel isolation; "
                "enforcement is partial and must not be used as a security boundary"
            ),
        )

    async def run_command(
        self,
        command: list[str],
        *,
        cwd: str | None = None,
        timeout_s: float = 30.0,
        stdin: str | None = None,
        env: dict[str, str] | None = None,
        abort_event: asyncio.Event | None = None,
        log_dir: str | None = None,
        on_output: Callable[[str, str], None] | None = None,
    ) -> CommandResult:
        argv = _validated_command(command)
        argv = _resolve_host_executable(argv, cwd=cwd, env=env)
        timeout = _validate_timeout(timeout_s)
        try:
            return await _run_execute_with_abort(
                abort_event,
                argv=argv,
                cwd=cwd,
                timeout_s=timeout,
                enforcement=Enforcement.PARTIAL,
                stdin=stdin,
                env=env,
                log_dir=log_dir,
                on_output=on_output,
            )
        except OSError as exc:
            return CommandResult(
                returncode=-1,
                stdout="",
                stderr=f"failed to start command: {type(exc).__name__}: {exc}",
                duration_s=0.0,
                enforcement=Enforcement.PARTIAL,
                timed_out=False,
            )

    async def run_tests(
        self,
        *,
        target: str,
        command: list[str],
        cwd: str | None = None,
        timeout_s: float = 120.0,
    ) -> CommandResult:
        del target  # 目标合法性由 TestSandbox 校验；provider 只负责执行
        return await self.run_command(command, cwd=cwd, timeout_s=timeout_s)


class DockerSandbox(SandboxProvider):
    """Docker 执行世界：``enforcement=FULL``。

    **fail-closed**：``availability().full=False`` 时 ``run_command`` / ``run_tests``
    直接抛 ``SandboxUnavailableError``，绝不回退到 ``SubprocessSandbox`` 静默执行。
    Docker 运行期异常消失（``OSError``）同样转为 ``SandboxUnavailableError``。
    容器固定 ``--network none``，只挂载调用方给定的 ``cwd``（默认必须显式提供）。
    """

    name = "docker"

    def __init__(
        self,
        *,
        docker_bin: str = "docker",
        image: str = "python:3.12-slim",
        probe_runner: Callable[..., Any] | None = None,
        runner: Callable[..., Any] | None = None,
    ) -> None:
        if not isinstance(docker_bin, str) or not docker_bin.strip():
            raise ValueError("docker_bin must be a non-empty string")
        if not isinstance(image, str) or not image.strip():
            raise ValueError("image must be a non-empty string")
        self._docker_bin = docker_bin
        self._image = image
        self._probe_runner = probe_runner
        self._runner = runner

    def availability(self) -> SandboxAvailability:
        return probe_sandbox(docker_bin=self._docker_bin, runner=self._probe_runner)

    def _argv(
        self,
        command: list[str],
        *,
        cwd: str | None,
        interactive_stdin: bool = False,
        env: dict[str, str] | None = None,
        container_name: str | None = None,
    ) -> list[str]:
        if cwd is None:
            raise ValueError("DockerSandbox requires an explicit cwd to mount into the container")
        resolved = Path(cwd).expanduser().resolve()
        if not resolved.is_dir():
            raise ValueError(f"docker cwd is not a directory: {cwd}")
        argv = [
            self._docker_bin,
            "run",
            "--rm",
        ]
        if container_name:
            argv.extend(["--name", container_name])
        # 仅在需要透传标准输入时附加 -i，保持默认非交互 argv 与现有契约一致。
        if interactive_stdin:
            argv.append("-i")
        # 审计发现 14：容器此前只有 --rm + --network none，工作区以可写方式挂入
        # 且没有任何资源或能力约束。这里补齐最小化的容器硬化参数；不加
        # --read-only，因为 java 镜像需要写 ${HOME}/.m2。
        memory_limit = (
            settings.sandbox_memory_java
            if "java" in str(self._image).lower()
            else settings.sandbox_memory_python
        )
        argv.extend(
            [
                "--pids-limit",
                "512",
                "--memory",
                memory_limit,
                "--cpus",
                "2",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--tmpfs",
                "/tmp:rw,size=256m",
                "--network",
                "none",
                "-v",
                f"{resolved}:/workspace",
                "-w",
                "/workspace",
            ]
        )
        # 仅在显式提供容器环境变量时添加 -e 参数，不改变未传 env 时的既有 _argv。
        if env:
            for key, value in env.items():
                key_str = str(key)
                val_str = str(value)
                if not key_str or "=" in key_str or "\x00" in key_str or "\x00" in val_str:
                    raise ValueError(f"invalid environment variable: {key_str!r}")
                argv.extend(["-e", f"{key_str}={val_str}"])
        argv.extend(
            [
                self._image,
                *command,
            ]
        )
        return argv

    async def _run(
        self,
        argv: list[str],
        *,
        timeout_s: float,
        stdin: str | None = None,
        env: dict[str, str] | None = None,
        abort_event: asyncio.Event | None = None,
        container_name: str | None = None,
        log_dir: str | None = None,
        on_output: Callable[[str, str], None] | None = None,
    ) -> CommandResult:
        # 容器内环境已通过 _argv 的 -e 传入；宿主机 docker CLI 不应被局部容器 env 覆盖 PATH。
        runner_env = env if self._runner is not None else None
        try:
            return await _run_execute_with_abort(
                abort_event,
                argv=argv,
                cwd=None,
                timeout_s=timeout_s,
                enforcement=Enforcement.FULL,
                runner=self._runner,
                stdin=stdin,
                env=runner_env,
                docker_bin=self._docker_bin,
                container_name=container_name,
                log_dir=log_dir,
                on_output=on_output,
            )
        except OSError as exc:
            raise SandboxUnavailableError(
                "docker disappeared while starting the container "
                f"({type(exc).__name__}: {exc}); refusing to fall back to a bare shell"
            ) from exc

    async def run_command(
        self,
        command: list[str],
        *,
        cwd: str | None = None,
        timeout_s: float = 30.0,
        stdin: str | None = None,
        env: dict[str, str] | None = None,
        abort_event: asyncio.Event | None = None,
        log_dir: str | None = None,
        on_output: Callable[[str, str], None] | None = None,
    ) -> CommandResult:
        availability = self.availability()
        if not availability.full:
            raise SandboxUnavailableError(
                f"sandbox_unavailable: {availability.reason}; "
                "refusing to execute instead of downgrading to subprocess"
            )
        argv = _validated_command(command)
        timeout = _validate_timeout(timeout_s)
        container_name = f"codehive-sbx-{uuid.uuid4().hex[:12]}"
        return await self._run(
            self._argv(
                argv,
                cwd=cwd,
                interactive_stdin=(stdin is not None),
                env=env,
                container_name=container_name,
            ),
            timeout_s=timeout,
            stdin=stdin,
            env=env,
            abort_event=abort_event,
            container_name=container_name,
            log_dir=log_dir,
            on_output=on_output,
        )

    async def run_tests(
        self,
        *,
        target: str,
        command: list[str],
        cwd: str | None = None,
        timeout_s: float = 300.0,
    ) -> CommandResult:
        del target  # 目标合法性由 TestSandbox 校验；provider 只负责执行
        return await self.run_command(command, cwd=cwd, timeout_s=timeout_s)


# ---------------------------------------------------------------------------
# ReadOnlyView
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FileStat:
    """``ReadOnlyView.stat`` 的结果（只读快照，不暴露可变句柄）。"""

    path: str
    size: int
    mtime: float
    is_file: bool
    is_dir: bool


def _normalize_relative(relative_path: str | Path) -> str:
    """把相对路径规范成 POSIX 风格；拒绝绝对路径、``..`` 与空路径。"""
    if not isinstance(relative_path, (str, Path)):
        raise TypeError("relative path must be str or Path")
    raw = str(relative_path)
    if not raw.strip():
        raise PathEscapeError("relative path must not be empty")
    if "\x00" in raw:
        raise PathEscapeError("path contains a null byte")
    if raw.startswith(("/", "\\")):
        raise PathEscapeError(f"absolute paths are not allowed: {raw!r}")
    windows = PureWindowsPath(raw)
    if windows.drive or windows.root or windows.is_absolute():
        raise PathEscapeError(f"absolute paths are not allowed: {raw!r}")
    parts = [part for part in raw.replace("\\", "/").split("/") if part not in ("", ".")]
    if not parts:
        raise PathEscapeError(f"relative path must not be empty: {raw!r}")
    if any(part == ".." for part in parts):
        raise PathEscapeError(f"path escapes root: {raw!r}")
    return "/".join(parts)


def _resolve_in_root(root: Path, relative_path: str | Path) -> Path:
    """规范路径后 resolve，并断言结果仍在 root 内（symlink 逃逸同样被拒绝）。"""
    normalized = _normalize_relative(relative_path)
    candidate = (root / normalized).resolve()
    if candidate != root and root not in candidate.parents:
        raise PathEscapeError(f"path escapes root through a symlink: {relative_path!r}")
    return candidate


class ReadOnlyView:
    """绑定真实工作区 root 的只读视图：只有读方法，没有任何写方法。"""

    def __init__(self, root: Path) -> None:
        resolved = Path(root).expanduser().resolve()
        if not resolved.is_dir():
            raise ValueError(f"ReadOnlyView root is not a directory: {root}")
        self._root = resolved

    @property
    def root(self) -> Path:
        return self._root

    def __repr__(self) -> str:
        return f"ReadOnlyView(root={str(self._root)!r})"

    def read(self, relative_path: str) -> str:
        target = _resolve_in_root(self._root, relative_path)
        if not target.exists():
            raise FileNotFoundError(f"no such file in read-only view: {relative_path!r}")
        if target.is_dir():
            raise IsADirectoryError(f"path is a directory: {relative_path!r}")
        return target.read_text(encoding="utf-8")

    def list_files(self, pattern: str = "**/*") -> list[str]:
        """按 glob 列出文件；越界 symlink 被跳过，不跟随到 root 之外。"""
        normalized = _normalize_relative(pattern)
        found: list[str] = []
        for candidate in self._root.glob(normalized):
            try:
                resolved = candidate.resolve()
            except OSError:
                continue
            if resolved != self._root and self._root not in resolved.parents:
                continue
            if not resolved.is_file():
                continue
            try:
                relative = candidate.relative_to(self._root).as_posix()
            except ValueError:
                continue
            found.append(relative)
        return sorted(dict.fromkeys(found))

    def exists(self, relative_path: str) -> bool:
        return _resolve_in_root(self._root, relative_path).exists()

    def stat(self, relative_path: str) -> FileStat:
        target = _resolve_in_root(self._root, relative_path)
        if not target.exists():
            raise FileNotFoundError(f"no such file in read-only view: {relative_path!r}")
        stat_result = target.stat()
        return FileStat(
            path=target.relative_to(self._root).as_posix(),
            size=stat_result.st_size,
            mtime=stat_result.st_mtime,
            is_file=target.is_file(),
            is_dir=target.is_dir(),
        )


# ---------------------------------------------------------------------------
# PatchOverlay
# ---------------------------------------------------------------------------

_BEGIN_PATCH = "*** Begin Patch"
_END_PATCH = "*** End Patch"
_ADD_FILE = "*** Add File: "
_UPDATE_FILE = "*** Update File: "
_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def _join_lines(lines: Sequence[str]) -> str:
    """把行列表还原成文本；非空内容统一带一个结尾换行。"""
    if not lines:
        return ""
    return "\n".join(lines) + "\n"


def _content_lines(content: str) -> list[str]:
    return content.splitlines()


def _make_unified_diff(path: str, old_content: str, new_content: str) -> str:
    """为单个文件变更生成标准 unified diff。"""
    import difflib

    old_lines = old_content.splitlines(keepends=True)
    new_lines = new_content.splitlines(keepends=True)
    diff = difflib.unified_diff(
        old_lines,
        new_lines,
        fromfile=f"a/{path}",
        tofile=f"b/{path}",
    )
    return "".join(diff)


def _patch_conflict_from_match_error(exc: EditMatchError) -> PatchConflictError:
    """将 file_editing 的诊断异常转为 PatchConflictError，并确保歧义错误含 disambiguate。"""
    msg = str(exc)
    if exc.candidate_lines and "disambiguate" not in msg:
        msg = f"{msg}; provide more surrounding context to disambiguate or set replace_all=True"
    return PatchConflictError(msg)


class PatchOverlay:
    """纯内存覆盖层：``write`` 只改内存字典，绝不落盘（I7）。

    读取顺序是 overlay → base（``ReadOnlyView``）。支持：
    - 精确与缩进容错代码块编辑：``edit(path, old_string, new_string)``；
    - 快速全量 Unified Diff 导出：``unified_diff()``；
    - 补丁导入：``apply_patch`` 支持 ``*** Begin Patch`` 与 unified diff。
    """

    def __init__(self, base: ReadOnlyView | None = None) -> None:
        if base is not None and not isinstance(base, ReadOnlyView):
            raise TypeError("base must be a ReadOnlyView or None")
        self._base = base
        self._files: dict[str, str] = {}

    @property
    def base(self) -> ReadOnlyView | None:
        return self._base

    def __repr__(self) -> str:
        return f"PatchOverlay(base={self._base!r}, changed={self.changed_paths()!r})"

    def write(self, relative_path: str, content: str) -> None:
        if not isinstance(content, str):
            raise TypeError("overlay content must be str")
        normalized = _normalize_relative(relative_path)
        self._files[normalized] = content

    def edit(
        self,
        relative_path: str,
        old_string: str,
        new_string: str,
        *,
        replace_all: bool = False,
    ) -> str:
        """在 overlay 中对既有文件执行精确或容错代码块替换，返回对应文件的 unified diff。"""
        normalized = _normalize_relative(relative_path)
        current = self._known_content(normalized)
        if current is None:
            raise FileNotFoundError(f"cannot edit non-existent file in overlay: {normalized!r}")
        try:
            updated = fuzzy_replace(
                current, old_string, new_string, replace_all=replace_all, path=normalized
            )
        except EditMatchError as exc:
            raise _patch_conflict_from_match_error(exc) from exc
        self._files[normalized] = updated
        return _make_unified_diff(normalized, current, updated)

    def unified_diff(self) -> str:
        """生成当前 overlay 所有改动相对于 base 的完整 unified diff。"""
        diffs: list[str] = []
        for path in self.changed_paths():
            current = self._files[path]
            original = ""
            if self._base is not None and self._base.exists(path):
                original = self._base.read(path)
            diff_text = _make_unified_diff(path, original, current)
            if diff_text:
                diffs.append(diff_text)
        return "\n".join(diffs)

    def read(self, relative_path: str) -> str:
        normalized = _normalize_relative(relative_path)
        if normalized in self._files:
            return self._files[normalized]
        if self._base is not None:
            return self._base.read(normalized)
        raise FileNotFoundError(f"path is not present in the overlay: {relative_path!r}")

    def exists(self, relative_path: str) -> bool:
        normalized = _normalize_relative(relative_path)
        if normalized in self._files:
            return True
        return self._base.exists(normalized) if self._base is not None else False

    def files(self) -> dict[str, str]:
        """overlay 内容的浅拷贝；materialize / apply 只读这里。"""
        return dict(self._files)

    def changed_paths(self) -> list[str]:
        return sorted(self._files)

    def to_dict(self) -> dict[str, Any]:
        return {
            "base_root": str(self._base.root) if self._base is not None else None,
            "files": dict(self._files),
            "changed_paths": self.changed_paths(),
        }

    # -- patch 解析 -------------------------------------------------------

    def apply_patch(self, patch_text: str) -> list[str]:
        """应用最小 patch 子集；格式错误 / 冲突时不修改 overlay 并抛异常。"""
        if not isinstance(patch_text, str):
            raise TypeError("patch_text must be str")
        changes = self._parse_patch(patch_text)
        if not changes:
            raise UnsupportedPatchError("patch does not contain any file change")
        # 先全量校验，再一次性提交，避免半应用状态。
        staged: dict[str, str] = {}
        for path, content in changes:
            if path in staged:
                raise UnsupportedPatchError(f"patch changes the same path more than once: {path!r}")
            staged[path] = content
        self._files.update(staged)
        return sorted(staged)

    def _known_content(self, path: str) -> str | None:
        if path in self._files:
            return self._files[path]
        if self._base is not None and self._base.exists(path):
            return self._base.read(path)
        return None

    def _parse_patch(self, patch_text: str) -> list[tuple[str, str]]:
        stripped = strip_code_fence(patch_text)
        lines = stripped.splitlines()
        first = next((line for line in lines if line.strip()), "")
        if first.startswith(_BEGIN_PATCH):
            return self._parse_star_patch(lines)
        if (
            first.startswith("--- ")
            or first.startswith("diff --git ")
            or any(line.startswith("--- ") for line in lines)
        ):
            return self._apply_unified_diff(stripped)
        raise UnsupportedPatchError(
            "unsupported patch format: expected '*** Begin Patch' or a unified diff "
            "starting with '--- a/<path>'"
        )

    def _parse_star_patch(self, lines: Sequence[str]) -> list[tuple[str, str]]:
        index = 0
        while index < len(lines) and not lines[index].strip():
            index += 1
        if index >= len(lines) or not lines[index].startswith(_BEGIN_PATCH):
            raise UnsupportedPatchError("missing '*** Begin Patch' marker")
        index += 1
        changes: list[tuple[str, str]] = []
        while index < len(lines):
            line = lines[index]
            if not line.strip():
                index += 1
                continue
            if line.startswith(_END_PATCH):
                return changes
            is_add = line.startswith(_ADD_FILE)
            is_update = line.startswith(_UPDATE_FILE)
            if not (is_add or is_update):
                raise UnsupportedPatchError(
                    f"unsupported '***' directive: {line!r}; only Add File / Update File "
                    "are supported"
                )
            marker = _ADD_FILE if is_add else _UPDATE_FILE
            raw_path = line[len(marker) :].strip()
            if not raw_path:
                raise UnsupportedPatchError(f"missing path after {marker!r}")
            path = _normalize_relative(raw_path)
            if is_write_protected_relative_path(path):
                # 星形补丁必须与 unified diff 共用同一套写入策略，否则模型可以
                # 借 `*** Add File: .git/hooks/...` 绕过敏感路径黑名单。
                raise UnsupportedPatchError(f"unsafe patch path (protected by policy): {path!r}")
            index += 1
            content_lines: list[str] = []
            while index < len(lines):
                body = lines[index]
                if body.startswith("***"):
                    break
                if body.startswith("+"):
                    content_lines.append(body[1:])
                elif not body.strip():
                    pass
                else:
                    raise UnsupportedPatchError(
                        f"unsupported line in {marker!r} section (only '+' content "
                        f"lines are allowed): {body!r}"
                    )
                index += 1
            current = self._known_content(path)
            if is_add:
                if current is not None:
                    raise PatchConflictError(f"'*** Add File' target already exists: {path!r}")
            elif current is None:
                raise PatchConflictError(f"'*** Update File' target does not exist: {path!r}")
            changes.append((path, _join_lines(content_lines)))
        raise UnsupportedPatchError("missing '*** End Patch' marker")

    def _apply_unified_diff(self, patch_text: str) -> list[tuple[str, str]]:
        try:
            file_patches = parse_unified_diff(patch_text)
        except KBPatchError as exc:
            msg = str(exc)
            if any(
                term in msg
                for term in (
                    "deletion",
                    "rename",
                    "empty diff",
                    "unsafe patch",
                    "unexpected diff line",
                    "missing",
                )
            ):
                raise UnsupportedPatchError(msg) from exc
            raise PatchConflictError(msg) from exc

        changes: list[tuple[str, str]] = []
        for fp in file_patches:
            path = _normalize_relative(fp.path)
            current = self._known_content(path)
            if fp.is_new:
                if current is not None:
                    raise PatchConflictError(f"new-file patch target already exists: {path!r}")
                original_lines: list[str] = []
            else:
                if current is None:
                    raise PatchConflictError(f"update patch target does not exist: {path!r}")
                original_lines = _content_lines(current)

            try:
                new_lines = _apply_hunks(original_lines, fp.hunks, path)
            except KBPatchError as exc:
                raise PatchConflictError(str(exc)) from exc

            changes.append((path, _join_lines(new_lines)))
        return changes


# ---------------------------------------------------------------------------
# TestSandbox
# ---------------------------------------------------------------------------


def _copy_base_tree(source: Path, target: Path) -> None:
    """将工作区源码文件轻量镜像到临时沙箱，跳过版本控制与缓存目录。"""
    ignored_names = {
        ".git",
        ".venv",
        "venv",
        "node_modules",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
        ".codehive",
    }
    try:
        for item in source.iterdir():
            if item.name in ignored_names:
                continue
            dest = target / item.name
            if item.is_dir():
                shutil.copytree(
                    item,
                    dest,
                    ignore=shutil.ignore_patterns(*ignored_names, "*.pyc", "*.pyo"),
                    symlinks=True,
                    dirs_exist_ok=True,
                )
            elif item.is_file():
                shutil.copy2(item, dest)
    except OSError as exc:
        logger.warning("failed to copy base tree to test sandbox: %s", exc)


class TestSandbox:
    """只在 overlay materialize 出来的临时目录里执行测试（绝不在真实工作区）。"""

    # pytest 会把以 Test 开头的名字当作测试类收集；这是执行世界组件，不是测试类。
    __test__ = False

    def __init__(self, provider: SandboxProvider, overlay: PatchOverlay) -> None:
        if not isinstance(overlay, PatchOverlay):
            raise TypeError("overlay must be a PatchOverlay")
        self._provider = provider
        self._overlay = overlay

    async def run(self, *, target: str, command: list[str]) -> CommandResult:
        # 先校验 target：非 patch_overlay 直接 ValueError（复用 K6 的策略判定）。
        ensure_test_target(target)
        directory = Path(tempfile.mkdtemp(prefix="codehive-test-sandbox-")).resolve()
        try:
            if self._overlay.base is not None and self._overlay.base.root.is_dir():
                _copy_base_tree(self._overlay.base.root, directory)
            for relative_path, content in self._overlay.files().items():
                destination = _resolve_in_root(directory, relative_path)
                destination.parent.mkdir(parents=True, exist_ok=True)
                destination.write_text(content, encoding="utf-8", newline="")
            return await self._provider.run_tests(
                target=target, command=command, cwd=str(directory)
            )
        finally:
            shutil.rmtree(directory, ignore_errors=True)


# ---------------------------------------------------------------------------
# ApplyGate
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ApplyFailureReport:
    """写入失败后的可观测状态；``partial=True`` 表示磁盘可能不是原状。"""

    written: tuple[str, ...] = ()
    rolled_back: tuple[str, ...] = ()
    dangling: tuple[str, ...] = ()
    error: str = ""

    @property
    def partial(self) -> bool:
        return bool(self.dangling)


class ApplyGate:
    """审批后的唯一真实工作区写入口（I7 的 Apply 半侧）。

    前置条件按**零副作用优先**顺序检查：``decision is None``、outcome 不是
    ``allowed-once``、``human_gate_passed=False`` 任一命中都抛
    ``ApplyRejectedError``，此时不会创建目录、不会写任何文件。
    """

    def __init__(self, overlay: PatchOverlay, *, workspace_root: Path) -> None:
        if not isinstance(overlay, PatchOverlay):
            raise TypeError("overlay must be a PatchOverlay")
        root = Path(workspace_root).expanduser().resolve()
        if not root.is_dir():
            raise ValueError(f"workspace_root is not a directory: {workspace_root}")
        self._overlay = overlay
        self._workspace_root = root
        self._last_failure: ApplyFailureReport | None = None

    @property
    def workspace_root(self) -> Path:
        return self._workspace_root

    @property
    def last_failure(self) -> ApplyFailureReport | None:
        return self._last_failure

    def apply(
        self,
        decision: ApprovalDecision | None,
        *,
        human_gate_passed: bool,
    ) -> list[str]:
        """把 overlay 写入真实 workspace；返回成功写入的相对路径（排序后）。

        拒绝（零副作用）抛 ``ApplyRejectedError``；写入中途失败抛
        ``ApplyFailedError``（``report`` 说明已写 / 已回滚 / 回滚失败）。
        """
        self._last_failure = None
        if decision is None:
            raise ApplyRejectedError(
                "apply rejected: an allowed-once ApprovalDecision is required; "
                "no approval decision means zero side effects"
            )
        outcome = getattr(decision, "outcome", None)
        if outcome is not ApprovalOutcome.ALLOWED_ONCE:
            value = getattr(outcome, "value", repr(outcome))
            raise ApplyRejectedError(
                f"apply rejected: approval outcome is {value!r}; only 'allowed-once' "
                "may write the workspace"
            )
        if not human_gate_passed:
            raise ApplyRejectedError(
                "apply rejected: human gate has not passed; zero files were written"
            )

        files = self._overlay.files()
        if not files:
            return []

        # 所有目标路径先预检（含 symlink 逃逸），任何一条越界都一个字节也不写。
        targets: dict[str, Path] = {}
        for relative_path in sorted(files):
            if is_write_protected_relative_path(relative_path):
                raise ApplyRejectedError(
                    f"apply rejected: path is protected by the write policy: {relative_path!r}"
                )
            try:
                targets[relative_path] = _resolve_in_root(self._workspace_root, relative_path)
            except PathEscapeError as exc:
                raise ApplyPathEscapeError(
                    f"apply rejected: overlay path escapes workspace_root: "
                    f"{relative_path!r} ({exc})"
                ) from exc

        backups: dict[str, tuple[Path, bytes | None]] = {}
        written: list[str] = []
        try:
            for relative_path, target in targets.items():
                existed = target.exists()
                if existed and target.is_dir():
                    raise IsADirectoryError(
                        f"cannot apply file over an existing directory: {relative_path!r}"
                    )
                original = target.read_bytes() if existed else None
                # 先登记备份，再写：即使写到一半失败也能回滚。
                backups[relative_path] = (target, original)
                target.parent.mkdir(parents=True, exist_ok=True)
                # 保真换行风格：overlay 内容恒为 \n（读入即规范化），
                # 落盘按原文件字节判断风格——CRLF 源文件编辑后仍写回
                # CRLF，LF 文件不被平台 os.linesep 翻译污染（Windows 上
                # write_text 默认会把 \n 整体改写成 \r\n）。
                content = files[relative_path].replace("\r\n", "\n").replace("\r", "\n")
                if original is not None and b"\r\n" in original:
                    content = content.replace("\n", "\r\n")
                target.write_text(content, encoding="utf-8", newline="")
                written.append(relative_path)
        except Exception as exc:  # noqa: BLE001 - 失败必须回滚并显式报告
            report = self._rollback(backups, written=written, error=exc)
            self._last_failure = report
            dangling = (
                f"; rollback failed for {list(report.dangling)}, disk may be partial"
                if report.dangling
                else ""
            )
            raise ApplyFailedError(
                f"apply failed while writing (written before failure: "
                f"{list(report.written)}; rolled back: {list(report.rolled_back)}; "
                f"cause: {type(exc).__name__}: {exc}){dangling}",
                report=report,
            ) from exc

        return written

    def _rollback(
        self,
        backups: dict[str, tuple[Path, bytes | None]],
        *,
        written: Sequence[str],
        error: BaseException,
    ) -> ApplyFailureReport:
        rolled_back: list[str] = []
        dangling: list[str] = []
        for relative_path in reversed(list(backups)):
            target, original = backups[relative_path]
            try:
                if original is None:
                    if target.exists() and not target.is_dir():
                        target.unlink()
                else:
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(original)
                rolled_back.append(relative_path)
            except Exception:  # noqa: BLE001 - 回滚是尽力而为，失败必须被记录
                dangling.append(relative_path)
        return ApplyFailureReport(
            written=tuple(written),
            rolled_back=tuple(rolled_back),
            dangling=tuple(dangling),
            error=f"{type(error).__name__}: {error}",
        )
