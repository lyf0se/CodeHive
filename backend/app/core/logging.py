"""进程内诊断缓冲（#33）：有界崩溃记录 + WARNING 及以上日志尾巴。

设计约束：

- 只保存在当前进程内存里，重启即清空；崩溃默认最多 20 条、日志尾巴默认
  最多 500 条，``deque(maxlen=...)`` 提供硬上限，长期运行也不会内存膨胀。
- 所有入库文本先经 ``security.redact_secrets``（token 正则与 URL userinfo）
  脱敏；脱敏本身失败时写占位符而不是回退到原文。
- 记录函数吞掉一切内部异常：诊断记录绝不能反过来影响原异常处理或日志输出。
- 不记录请求体；服务端崩溃只保存 request_id / method / path 与异常本身。
"""

from __future__ import annotations

import logging
import sys
import threading
import traceback
from collections import deque
from datetime import datetime, timezone
from typing import Any

from app.core.config import settings
from app.core.security import redact_secrets, sanitize_host_paths

MAX_SERVER_CRASH_RECORDS = 20
MAX_CLIENT_CRASH_RECORDS = 20
MAX_CRASH_RECORDS = MAX_SERVER_CRASH_RECORDS
MAX_RECENT_LOG_LINES = 500
MAX_TRACEBACK_CHARS = 12_000
MAX_MESSAGE_CHARS = 2_000
MAX_STACK_CHARS = 12_000
MAX_URL_CHARS = 2_000
MAX_LOG_LINE_CHARS = 4_000

_CAPTURE_HANDLER_NAME = "codehive-diagnostics-ring"
_LOG_FORMAT = "%(asctime)s %(levelname)s %(name)s :: %(message)s"

# 进程级分桶环形缓冲：服务端崩溃与前端 client-error 隔离计数，防止高频前端上报挤掉服务端崩溃。
_server_crashes: deque[tuple[int, dict[str, Any]]] = deque(maxlen=MAX_SERVER_CRASH_RECORDS)
_client_crashes: deque[tuple[int, dict[str, Any]]] = deque(maxlen=MAX_CLIENT_CRASH_RECORDS)
_crash_seq = 0
_crashes_lock = threading.Lock()

_recent_logs: deque[str] = deque(maxlen=MAX_RECENT_LOG_LINES)
_recent_logs_lock = threading.Lock()

_capture_handler: logging.Handler | None = None
_capture_lock = threading.Lock()


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _redact(value: Any, limit: int) -> str:
    """脱敏、路径清洗、清洗孤立代理字符并截断；失败时返回占位符，绝不回退到原文。"""
    try:
        text = sanitize_host_paths(redact_secrets(str(value)))
        text = text.encode("utf-8", errors="replace").decode("utf-8")
    except Exception:  # 诊断路径必须自保，不能把记录失败抛给调用方
        return "[REDACTED:redaction-failed]"
    if len(text) > limit:
        text = text[:limit] + "…[truncated]"
    return text


def _append_crash(record: dict[str, Any]) -> None:
    global _crash_seq
    try:
        with _crashes_lock:
            _crash_seq += 1
            item = (_crash_seq, record)
            if record.get("source") == "client":
                _client_crashes.append(item)
            else:
                _server_crashes.append(item)
    except Exception:
        pass


def record_unhandled_exception(
    exc: BaseException,
    *,
    method: str | None = None,
    path: str | None = None,
    request_id: str | None = None,
) -> None:
    """记录一条未处理异常；任何内部失败都不会向外抛出。"""
    try:
        traceback_text = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
        record = {
            "ts": _utc_now(),
            "source": "server",
            "request_id": _redact(request_id, 128) if request_id else None,
            "method": _redact(method, 16) if method else None,
            "path": _redact(path, MAX_URL_CHARS) if path else None,
            "exception_type": type(exc).__name__,
            "message": _redact(exc, MAX_MESSAGE_CHARS),
            "traceback": _redact(traceback_text, MAX_TRACEBACK_CHARS),
            "app_version": settings.app_version,
            "env": settings.env,
        }
        _append_crash(record)
    except Exception:
        pass


def record_client_error(
    *,
    message: Any = "",
    stack: Any = "",
    url: Any = "",
    ts: Any = None,
) -> None:
    """记录前端上报的错误，与服务端崩溃共用同一环形缓冲。"""
    try:
        record = {
            "ts": _utc_now(),
            "source": "client",
            "message": _redact(message, MAX_MESSAGE_CHARS),
            "stack": _redact(stack, MAX_STACK_CHARS),
            "url": _redact(url, MAX_URL_CHARS),
            "client_ts": _redact(ts, 64) if ts is not None else None,
            "app_version": settings.app_version,
            "env": settings.env,
        }
        _append_crash(record)
    except Exception:
        pass


def crash_records() -> list[dict[str, Any]]:
    """按时间顺序归并服务端与客户端分桶的崩溃记录快照（旧 → 新）。"""
    try:
        with _crashes_lock:
            merged = sorted((*_server_crashes, *_client_crashes), key=lambda pair: pair[0])
            return [dict(item) for _, item in merged]
    except Exception:
        return []


def crash_counts() -> dict[str, int]:
    """返回分桶后的崩溃条数统计（server / client / total）。"""
    try:
        with _crashes_lock:
            srv = len(_server_crashes)
            cli = len(_client_crashes)
            return {"server": srv, "client": cli, "total": srv + cli}
    except Exception:
        return {"server": 0, "client": 0, "total": 0}


def recent_log_lines() -> list[str]:
    """返回最近 WARNING 及以上日志快照（旧 → 新）。"""
    try:
        with _recent_logs_lock:
            return list(_recent_logs)
    except Exception:
        return []


def reset_diagnostics() -> None:
    """清空分桶崩溃缓冲与日志缓冲（测试与人工排障用）。"""
    global _crash_seq
    with _crashes_lock:
        _server_crashes.clear()
        _client_crashes.clear()
        _crash_seq = 0
    with _recent_logs_lock:
        _recent_logs.clear()


class _DiagnosticsRingHandler(logging.Handler):
    """把 WARNING 及以上日志追加进有界环形缓冲，文本先脱敏。"""

    def __init__(self) -> None:
        super().__init__(level=logging.WARNING)
        self.setFormatter(logging.Formatter(_LOG_FORMAT))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = _redact(self.format(record), MAX_LOG_LINE_CHARS)
            with _recent_logs_lock:
                _recent_logs.append(line)
        except Exception:
            # 捕获失败时静默丢弃：既不能递归写日志，也不能把原文漏到 stderr。
            pass


def install_log_capture() -> logging.Handler:
    """确保根 logger 上挂着本进程唯一的诊断捕获 handler。"""
    global _capture_handler
    with _capture_lock:
        if _capture_handler is None:
            _capture_handler = _DiagnosticsRingHandler()
            _capture_handler.set_name(_CAPTURE_HANDLER_NAME)
        root = logging.getLogger()
        if not any(handler.get_name() == _CAPTURE_HANDLER_NAME for handler in root.handlers):
            root.addHandler(_capture_handler)
        return _capture_handler


def configure_logging(level: str = "INFO") -> None:
    logging.basicConfig(
        level=level,
        format=_LOG_FORMAT,
        stream=sys.stdout,
        force=True,
    )
    # basicConfig(force=True) 会清掉旧 handler，重新挂上诊断缓冲。
    install_log_capture()
    logging.getLogger("sqlalchemy.engine").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)
