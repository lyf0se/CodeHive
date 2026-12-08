"""诊断端点（#33）：一键导出脱敏后的崩溃、环境与会话元数据报告包。

报告包是固定文件名的 zip：

- ``summary.json``：生成时间、app version/env、python/平台、崩溃条数与最近崩溃摘要；
- ``env.json``：python/OS 与关键依赖版本（读包元数据，不触碰配置密钥）；
- ``crashes.jsonl``：进程内环形缓冲的崩溃记录（已脱敏）；
- ``recent_logs.txt``：最近 WARNING 及以上日志（已脱敏）；
- ``session_metadata.json``：仅 ``include_session=true`` 时生成，只有会话
  ID/消息数/时间与最后 N 条消息的角色和长度，不含正文、标题或密钥。

所有文本导出前统一再过一遍 ``redact_secrets``（含 URL userinfo），
即使记录阶段已被脱敏也不会漏网。端点只读：不触发 LLM 调用，也不写数据库。
"""

from __future__ import annotations

import asyncio
import io
import json
import math
import platform
import threading
import time
import zipfile
from collections import deque
from datetime import datetime, timezone
from importlib import metadata
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.routing import APIRoute
from pydantic import BaseModel, Field, StrictFloat, StrictInt, StringConstraints
from sqlalchemy import func, select

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.errors import AppError
from app.core.logging import (
    crash_counts,
    crash_records,
    recent_log_lines,
    record_client_error,
)
from app.core.security import redact_secrets, sanitize_host_paths
from app.models.chat import Conversation, Message


def _safe_validation_value(value: Any) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        return str(value)
    if isinstance(value, dict):
        return {k: _safe_validation_value(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_safe_validation_value(v) for v in value]
    return value


class _SafeDiagnosticsRoute(APIRoute):
    """确保包含 NaN/Inf 等非法 JSON 常量的校验错误返回 422 而非 500。"""

    def get_route_handler(self):
        original = super().get_route_handler()

        async def handler(request: Request):
            try:
                return await original(request)
            except RequestValidationError as exc:
                safe_errors = [_safe_validation_value(err) for err in exc.errors()]
                return JSONResponse(status_code=422, content={"detail": safe_errors})

        return handler


router = APIRouter(prefix="/diagnostics", tags=["diagnostics"], route_class=_SafeDiagnosticsRoute)

RECENT_CRASH_SUMMARY_LIMIT = 5
SESSION_MESSAGE_LIMIT = 20
MAX_REPORT_TOTAL_BYTES = 4 * 1024 * 1024
CLIENT_ERROR_RATE_LIMIT_MAX = 30
CLIENT_ERROR_RATE_LIMIT_WINDOW_S = 60.0
_client_error_hits: dict[str, deque[float]] = {}
_client_error_rate_lock = threading.Lock()


def reset_client_error_rate_limit() -> None:
    """清空 /client-error 限流窗口（供测试隔离使用）。"""
    with _client_error_rate_lock:
        _client_error_hits.clear()


_DEPENDENCY_NAMES = (
    "fastapi",
    "pydantic",
    "pydantic-settings",
    "sqlalchemy",
    "asyncpg",
    "alembic",
    "httpx",
    "uvicorn",
)


class ClientErrorPayload(BaseModel):
    """前端上报的错误；字段与前端约定的 message/stack/url/ts 对齐。"""

    message: str = Field(default="", max_length=4_000)
    stack: str = Field(default="", max_length=20_000)
    url: str = Field(default="", max_length=2_000)
    # 字符串时间戳限制长度；数字分支用 Strict 类型，避免超长数字字符串
    # 被强制转成 int 而绕过字符串长度校验。
    ts: (
        Annotated[str, StringConstraints(max_length=64)]
        | Annotated[StrictInt, Field(ge=0, le=9_999_999_999_999)]
        | Annotated[StrictFloat, Field(ge=0, le=9_999_999_999_999, allow_inf_nan=False)]
        | None
    ) = None


def _safe_text(value: str) -> str:
    """清洗孤立 UTF-16 代理字符，保证文本总能安全编码为 UTF-8。

    崩溃消息、traceback 与前端上报的栈里都可能出现 ``\\ud800`` 这类
    孤立代理项；直接 ``encode("utf-8")`` 会抛 UnicodeEncodeError，使整个
    报告包在进程重启前持续生成失败。
    """
    try:
        return value.encode("utf-8", errors="replace").decode("utf-8")
    except Exception:
        return "[unencodable-text]"


def _redacted(value: Any) -> Any:
    """递归脱敏 JSON 结构中的所有字符串、替换宿主机路径并清洗孤立代理字符。"""
    if isinstance(value, str):
        return _safe_text(sanitize_host_paths(redact_secrets(value)))
    if isinstance(value, dict):
        return {_safe_text(str(key)): _redacted(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_redacted(item) for item in value]
    return value


def _json_bytes(payload: Any) -> bytes:
    # ensure_ascii=True：即使有代理字符漏过清洗，也会被转义成 \uXXXX，
    # 保证 .encode("utf-8") 不会失败；整体序列化失败时降级为占位 JSON。
    try:
        return json.dumps(_redacted(payload), ensure_ascii=True, indent=2, default=str).encode(
            "utf-8"
        )
    except Exception:
        return b'{"error": "serialization-failed"}'


def _jsonl_lines(records: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for record in records:
        try:
            lines.append(json.dumps(_redacted(record), ensure_ascii=True, default=str))
        except Exception:
            # 单条坏记录只影响自己，不毁掉整个 crashes.jsonl。
            lines.append(json.dumps({"error": "record-serialization-failed"}))
    return lines


def _trim_lines_tail_bytes(lines: list[str], max_bytes: int) -> bytes:
    """按完整行与 UTF-8 边界从尾部保留，预算 <=0 返回空串，避免 [-0:] 切片陷阱。"""
    if max_bytes <= 0 or not lines:
        return b""
    kept_rev: list[bytes] = []
    used = 0
    for line in reversed(lines):
        encoded = (line + "\n").encode("utf-8")
        if used + len(encoded) > max_bytes:
            if not kept_rev:
                continue
            break
        kept_rev.append(encoded)
        used += len(encoded)
    kept_rev.reverse()
    return b"".join(kept_rev)


def _jsonl_bytes(records: list[dict[str, Any]], *, max_bytes: int | None = None) -> bytes:
    lines = _jsonl_lines(records)
    if max_bytes is not None:
        return _trim_lines_tail_bytes(lines, max_bytes)
    text = "\n".join(lines)
    if lines:
        text += "\n"
    return text.encode("utf-8")


def _safe_log_lines(lines: list[str]) -> list[str]:
    safe_lines: list[str] = []
    for line in lines:
        try:
            safe_lines.append(_safe_text(sanitize_host_paths(redact_secrets(str(line)))))
        except Exception:
            # 单条坏日志只影响自己，不毁掉整个 recent_logs.txt。
            safe_lines.append("[log line unavailable]")
    return safe_lines


def _text_bytes(lines: list[str], *, max_bytes: int | None = None) -> bytes:
    safe_lines = _safe_log_lines(lines)
    if max_bytes is not None:
        return _trim_lines_tail_bytes(safe_lines, max_bytes)
    text = "\n".join(safe_lines)
    if safe_lines:
        text += "\n"
    return text.encode("utf-8")


def _package_versions() -> dict[str, str]:
    versions: dict[str, str] = {}
    for name in _DEPENDENCY_NAMES:
        try:
            versions[name] = metadata.version(name)
        except metadata.PackageNotFoundError:
            versions[name] = "not-installed"
        except Exception:
            # 某个包的元数据损坏不应拖垮整份环境信息。
            versions[name] = "unknown"
    return versions


def _environment_payload() -> dict[str, Any]:
    """环境信息只取 OS/python 与依赖版本，绝不读配置里的密钥。"""
    return {
        "python_version": platform.python_version(),
        "python_implementation": platform.python_implementation(),
        "platform": platform.platform(),
        "system": platform.system(),
        "release": platform.release(),
        "machine": platform.machine(),
        "dependencies": _package_versions(),
    }


def _isoformat(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


async def collect_session_metadata(limit: int = SESSION_MESSAGE_LIMIT) -> dict[str, Any] | None:
    """读取最近会话的元数据；读取失败或无会话时返回 None（端点据此降级）。

    只统计角色与长度：消息正文、会话标题都不进报告包，避免把用户内容
    或其中的凭据带出去。
    """
    try:
        async with SessionLocal() as session:
            conversation = (
                await session.execute(
                    select(Conversation).order_by(Conversation.updated_at.desc()).limit(1)
                )
            ).scalar_one_or_none()
            if conversation is None:
                return None
            message_count = int(
                await session.scalar(
                    select(func.count())
                    .select_from(Message)
                    .where(Message.conversation_id == conversation.id)
                )
                or 0
            )
            rows = (
                await session.execute(
                    select(Message.role, Message.created_at, func.length(Message.content))
                    .where(Message.conversation_id == conversation.id)
                    .order_by(Message.created_at.desc(), Message.id.desc())
                    .limit(limit)
                )
            ).all()
            return {
                "conversation_id": str(conversation.id),
                "message_count": message_count,
                "created_at": _isoformat(conversation.created_at),
                "updated_at": _isoformat(conversation.updated_at),
                "last_messages": [
                    {
                        "role": str(role),
                        "length": int(length or 0),
                        "created_at": _isoformat(created_at),
                    }
                    for role, created_at, length in reversed(rows)
                ],
                "note": "仅包含角色与长度元数据，不包含消息正文",
            }
    except Exception:
        # 数据库不可用/查询失败都不应阻断报告包生成。
        return None


def _zip_bytes(files: dict[str, bytes]) -> bytes:
    total_bytes = sum(len(content) for content in files.values())
    if total_bytes > MAX_REPORT_TOTAL_BYTES:
        raise ValueError(f"report payload exceeds {MAX_REPORT_TOTAL_BYTES} bytes")
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            # 固定安全文件名 + 固定时间戳，避免把本机路径/时区写进 zip 头。
            info = zipfile.ZipInfo(filename=name, date_time=(1980, 1, 1, 0, 0, 0))
            info.compress_type = zipfile.ZIP_DEFLATED
            info.external_attr = 0o600 << 16
            archive.writestr(info, content)
    return buffer.getvalue()


async def _build_report_files(include_session: bool, generated_at: datetime) -> dict[str, bytes]:
    """组装报告包内的全部文件；任何单文件生成失败都已在其内部降级。"""
    crashes = crash_records()
    counts = crash_counts()
    log_lines = recent_log_lines()

    session_metadata: dict[str, Any] | None = None
    if include_session:
        try:
            session_metadata = await collect_session_metadata()
        except Exception:
            # 双重保险：采集函数内部已兜底，这里仍保证报告包继续生成。
            session_metadata = None

    summary = {
        "generated_at": generated_at.isoformat(),
        "app_version": settings.app_version,
        "env": settings.env,
        "python_version": platform.python_version(),
        "platform": platform.platform(),
        "crash_count": len(crashes),
        "server_crash_count": counts["server"],
        "client_crash_count": counts["client"],
        "recent_log_lines": len(log_lines),
        "session_requested": include_session,
        "session_included": session_metadata is not None,
        "recent_crashes": [
            {
                key: record.get(key)
                for key in (
                    "ts",
                    "source",
                    "exception_type",
                    "message",
                    "request_id",
                    "method",
                    "path",
                )
            }
            for record in crashes[-RECENT_CRASH_SUMMARY_LIMIT:]
        ],
    }

    files: dict[str, bytes] = {
        "summary.json": _json_bytes(summary),
        "env.json": _json_bytes(_environment_payload()),
        "crashes.jsonl": _jsonl_bytes(crashes),
        "recent_logs.txt": _text_bytes(log_lines),
    }
    if session_metadata is not None:
        files["session_metadata.json"] = _json_bytes(session_metadata)
    # 超过总体积上限时优先从尾部按完整 JSONL 行与 UTF-8 行边界裁剪，避免 [-0:] 与断行乱码。
    if sum(len(content) for content in files.values()) > MAX_REPORT_TOTAL_BYTES:
        budget = max(
            0, MAX_REPORT_TOTAL_BYTES - len(files["summary.json"]) - len(files["env.json"])
        )
        if len(files["crashes.jsonl"]) > budget // 2:
            files["crashes.jsonl"] = _jsonl_bytes(crashes, max_bytes=budget // 2)
        remain = max(0, budget - len(files["crashes.jsonl"]))
        if len(files["recent_logs.txt"]) > remain:
            files["recent_logs.txt"] = _text_bytes(log_lines, max_bytes=remain)
        if (
            "session_metadata.json" in files
            and sum(len(content) for content in files.values()) > MAX_REPORT_TOTAL_BYTES
        ):
            files.pop("session_metadata.json", None)
    return files


def _minimal_report_files(generated_at: datetime) -> dict[str, bytes]:
    """极端降级：只保证四个固定文件存在、可解压且内容一定可编码。"""
    summary = {
        "generated_at": generated_at.isoformat(),
        "app_version": settings.app_version,
        "env": settings.env,
        "degraded": True,
        "degraded_reason": "report serialization failed",
        "crash_count": 0,
        "recent_crashes": [],
    }
    return {
        "summary.json": _json_bytes(summary),
        "env.json": _json_bytes({"degraded": True}),
        "crashes.jsonl": b"",
        "recent_logs.txt": b"",
    }


@router.get("/crash-report")
async def crash_report(
    request: Request,
    include_session: bool = Query(default=False),
) -> Response:
    """一键问题报告包；默认不含任何会话数据。"""
    # 报告生成过程中的意外不再写入崩溃缓冲，避免“报告失败 → 记录崩溃 →
    # 下次报告继续失败”的自我放大；其他业务请求不受影响。
    request.state.suppress_crash_recording = True
    generated_at = datetime.now(timezone.utc)

    content: bytes | None = None
    try:
        files = await _build_report_files(include_session, generated_at)
        content = await asyncio.to_thread(_zip_bytes, files)
    except Exception:
        content = None
    if content is None:
        try:
            content = await asyncio.to_thread(_zip_bytes, _minimal_report_files(generated_at))
        except Exception:
            # 连降级包都写不出来时返回显式 500（不抛异常，因此不会被
            # 全局异常处理器记成新崩溃）。
            return JSONResponse(
                status_code=500,
                content={
                    "error": {
                        "code": "CRASH_REPORT_FAILED",
                        "message": "报告包生成失败",
                        "details": {},
                    }
                },
                headers={"Cache-Control": "no-store"},
            )

    filename = f"crash-report-{generated_at.strftime('%Y%m%d-%H%M%S')}.zip"
    return Response(
        content=content,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/client-error")
async def client_error(request: Request, payload: ClientErrorPayload) -> dict[str, bool]:
    """接收前端上报的错误并记入同一崩溃缓冲（已脱敏，带按来源限流）。"""
    client_key = (
        request.client.host if request.client and request.client.host else "unknown"
    ).strip()[:64] or "unknown"
    now = time.monotonic()
    with _client_error_rate_lock:
        cutoff = now - CLIENT_ERROR_RATE_LIMIT_WINDOW_S
        if len(_client_error_hits) > 1024 and client_key not in _client_error_hits:
            stale_keys = [k for k, q in _client_error_hits.items() if not q or q[-1] <= cutoff]
            for stale_key in stale_keys:
                _client_error_hits.pop(stale_key, None)
            while len(_client_error_hits) >= 1024:
                oldest_key = min(
                    _client_error_hits,
                    key=lambda k: _client_error_hits[k][-1] if _client_error_hits[k] else 0.0,
                )
                _client_error_hits.pop(oldest_key, None)
        hits = _client_error_hits.setdefault(client_key, deque())
        while hits and hits[0] <= cutoff:
            hits.popleft()
        if len(hits) >= CLIENT_ERROR_RATE_LIMIT_MAX:
            raise AppError(429, "client_error_rate_limited", "前端错误上报过于频繁，请稍后再试")
        hits.append(now)

    record_client_error(
        message=payload.message,
        stack=payload.stack,
        url=payload.url,
        ts=payload.ts,
    )
    return {"ok": True}
