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

import io
import json
import platform
import zipfile
from datetime import datetime, timezone
from importlib import metadata
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictFloat, StrictInt, StringConstraints
from sqlalchemy import func, select

from app.core.config import settings
from app.core.db import SessionLocal
from app.core.logging import crash_counts, crash_records, recent_log_lines, record_client_error
from app.core.security import redact_secrets
from app.models.chat import Conversation, Message

router = APIRouter(prefix="/diagnostics", tags=["diagnostics"])

RECENT_CRASH_SUMMARY_LIMIT = 5
SESSION_MESSAGE_LIMIT = 20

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
    ts: Annotated[str, StringConstraints(max_length=64)] | StrictInt | StrictFloat | None = None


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
    """递归脱敏 JSON 结构中的所有字符串，并清洗孤立代理字符。"""
    if isinstance(value, str):
        return _safe_text(redact_secrets(value))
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


def _jsonl_bytes(records: list[dict[str, Any]]) -> bytes:
    lines: list[str] = []
    for record in records:
        try:
            lines.append(json.dumps(_redacted(record), ensure_ascii=True, default=str))
        except Exception:
            # 单条坏记录只影响自己，不毁掉整个 crashes.jsonl。
            lines.append(json.dumps({"error": "record-serialization-failed"}))
    text = "\n".join(lines)
    if lines:
        text += "\n"
    return text.encode("utf-8")


def _text_bytes(lines: list[str]) -> bytes:
    safe_lines: list[str] = []
    for line in lines:
        try:
            safe_lines.append(_safe_text(redact_secrets(str(line))))
        except Exception:
            # 单条坏日志只影响自己，不毁掉整个 recent_logs.txt。
            safe_lines.append("[log line unavailable]")
    text = "\n".join(safe_lines)
    if lines:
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
        content = _zip_bytes(await _build_report_files(include_session, generated_at))
    except Exception:
        content = None
    if content is None:
        try:
            content = _zip_bytes(_minimal_report_files(generated_at))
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
async def client_error(payload: ClientErrorPayload) -> dict[str, bool]:
    """接收前端上报的错误并记入同一崩溃缓冲（已脱敏）。"""
    record_client_error(
        message=payload.message,
        stack=payload.stack,
        url=payload.url,
        ts=payload.ts,
    )
    return {"ok": True}
