"""聊天多模态图片附件存储与安全校验服务。

职责：
1. 校验上传的 Base64 / Data URL 图片魔数与尺寸（仅允许 PNG/JPEG/WEBP/GIF，单张 <= 10 MB）；
2. 将二进制图片按工作区目录原子持久化，隔离跨工作区访问，并通过 UUID 防路径穿越；
3. 与历史消息 ``Message.steps`` 中的附件元数据互转，避免改动数据库迁移结构。
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from app.ai.types import ImageBlock
from app.core.config import settings
from app.core.errors import AppError, NotFoundError

_ATTACHMENTS_ROOT = settings.clone_root.parent / "chat_attachments"

ALLOWED_IMAGE_MIMES: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/webp": ".webp",
    "image/gif": ".gif",
}
_EXT_TO_MIME: dict[str, str] = {ext: mime for mime, ext in ALLOWED_IMAGE_MIMES.items()}

MAX_ATTACHMENT_BYTES = 10 * 1024 * 1024
MAX_ATTACHMENTS_PER_MESSAGE = 6
_DATA_URL_RE = re.compile(r"^data:([^;,]+);base64,(.+)$", re.IGNORECASE | re.DOTALL)
_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._\-\u4e00-\u9fff]+")


def detect_image_mime(raw: bytes) -> str | None:
    """根据二进制文件头魔数识别真实图片 MIME 类型。"""
    if len(raw) >= 8 and raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if len(raw) >= 3 and raw[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if len(raw) >= 6 and raw[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


def decode_data_url(data_url: str, fallback_mime: str = "") -> tuple[str, bytes]:
    """解析 Data URL 或纯 Base64 字符串为 ``(mime_type, raw_bytes)``。"""
    text = str(data_url or "").strip()
    if not text:
        raise AppError(400, "invalid_image_attachment", "图片数据不能为空")

    declared_mime = str(fallback_mime or "").strip().lower()
    b64_payload = text
    matched = _DATA_URL_RE.match(text)
    if matched:
        declared_mime = matched.group(1).strip().lower()
        b64_payload = matched.group(2).strip()

    # 快速粗估长度，阻止超大 Payload 消耗大量内存解码。
    if len(b64_payload) > (MAX_ATTACHMENT_BYTES * 4 // 3) + 64:
        raise AppError(400, "image_too_large", "单张图片不能超过 10 MB")

    try:
        raw = base64.b64decode(b64_payload, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise AppError(400, "invalid_image_attachment", "图片 Base64 编码无效") from exc

    if not raw:
        raise AppError(400, "invalid_image_attachment", "图片内容为空")
    if len(raw) > MAX_ATTACHMENT_BYTES:
        raise AppError(400, "image_too_large", "单张图片不能超过 10 MB")

    real_mime = detect_image_mime(raw)
    if real_mime is None or real_mime not in ALLOWED_IMAGE_MIMES:
        raise AppError(
            400,
            "invalid_image_attachment",
            "仅支持 PNG / JPEG / WEBP / GIF 格式的真实图片文件",
        )
    if declared_mime == "image/jpg":
        declared_mime = "image/jpeg"
    if declared_mime and declared_mime in ALLOWED_IMAGE_MIMES and declared_mime != real_mime:
        raise AppError(
            400,
            "invalid_image_attachment",
            f"图片内容类型（{real_mime}）与声明格式（{declared_mime}）不一致",
        )
    return real_mime, raw


def _sanitize_name(name: str, mime_type: str) -> str:
    base = Path(str(name or "").strip()).name
    cleaned = _SAFE_NAME_RE.sub("_", base).strip("._")
    ext = ALLOWED_IMAGE_MIMES.get(mime_type, ".png")
    if not cleaned:
        return f"image{ext}"
    if "." not in cleaned:
        return f"{cleaned}{ext}"
    return cleaned[:120]


def _workspace_dir(workspace_id: uuid.UUID) -> Path:
    return _ATTACHMENTS_ROOT / str(workspace_id)


def _attachment_url(workspace_id: uuid.UUID, attachment_id: str) -> str:
    return f"{settings.api_prefix}/workspaces/{workspace_id}/chat/attachments/{attachment_id}"


def save_attachment(
    workspace_id: uuid.UUID,
    *,
    name: str,
    mime_type: str,
    data_url: str,
) -> dict[str, Any]:
    """校验并原子落盘图片附件，返回标准元数据字典。"""
    real_mime, raw = decode_data_url(data_url, fallback_mime=mime_type)
    ext = ALLOWED_IMAGE_MIMES[real_mime]
    att_id = uuid.uuid4().hex
    safe_name = _sanitize_name(name, real_mime)

    ws_dir = _workspace_dir(workspace_id)
    ws_dir.mkdir(parents=True, exist_ok=True)

    img_path = ws_dir / f"{att_id}{ext}"
    meta_path = ws_dir / f"{att_id}.json"

    img_tmp = ws_dir / f"{att_id}{ext}.tmp"
    img_tmp.write_bytes(raw)
    os.replace(img_tmp, img_path)

    meta = {
        "id": att_id,
        "name": safe_name,
        "mime_type": real_mime,
        "size_bytes": len(raw),
        "ext": ext,
    }
    meta_tmp = ws_dir / f"{att_id}.json.tmp"
    meta_tmp.write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    os.replace(meta_tmp, meta_path)

    return {
        "id": att_id,
        "name": safe_name,
        "mime_type": real_mime,
        "size_bytes": len(raw),
        "url": _attachment_url(workspace_id, att_id),
    }


def _validate_attachment_id(attachment_id: str) -> str:
    raw = str(attachment_id or "").strip()
    try:
        parsed = uuid.UUID(raw)
    except ValueError as exc:
        raise NotFoundError("attachment_not_found", "图片附件不存在") from exc
    return parsed.hex


def _read_attachment_meta(workspace_id: uuid.UUID, att_id: str) -> tuple[Path, dict[str, Any]]:
    ws_dir = _workspace_dir(workspace_id)
    meta_path = ws_dir / f"{att_id}.json"
    if meta_path.is_file():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(meta, dict):
                ext = str(
                    meta.get("ext") or ALLOWED_IMAGE_MIMES.get(str(meta.get("mime_type") or ""), "")
                )
                candidate = ws_dir / f"{att_id}{ext}"
                if candidate.is_file():
                    return candidate, meta
        except Exception:
            pass
    for ext, mime in _EXT_TO_MIME.items():
        candidate = ws_dir / f"{att_id}{ext}"
        if candidate.is_file():
            return candidate, {
                "id": att_id,
                "name": f"image{ext}",
                "mime_type": mime,
                "size_bytes": candidate.stat().st_size,
                "ext": ext,
            }
    raise NotFoundError("attachment_not_found", f"图片附件 {att_id} 不存在")


def get_attachment_file(workspace_id: uuid.UUID, attachment_id: str) -> tuple[Path, str, str]:
    """根据工作区与附件 ID 定位磁盘图片文件，返回 ``(path, mime_type, name)``。"""
    att_id = _validate_attachment_id(attachment_id)
    path, meta = _read_attachment_meta(workspace_id, att_id)
    mime = str(meta.get("mime_type") or _EXT_TO_MIME.get(path.suffix.lower()) or "image/png")
    name = str(meta.get("name") or path.name)
    return path, mime, name


def resolve_attachments(workspace_id: uuid.UUID, items: Sequence[Any]) -> list[dict[str, Any]]:
    """校验或落盘 ``ChatRequest.attachments``，统一输出规范附件元数据。"""
    if not items:
        return []
    if len(items) > MAX_ATTACHMENTS_PER_MESSAGE:
        raise AppError(
            400,
            "too_many_attachments",
            f"单条消息最多附带 {MAX_ATTACHMENTS_PER_MESSAGE} 张图片",
        )
    resolved: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for item in items:
        att_id = str(
            getattr(item, "id", None) or (item.get("id") if isinstance(item, Mapping) else "") or ""
        ).strip()
        name = str(
            getattr(item, "name", None)
            or (item.get("name") if isinstance(item, Mapping) else "")
            or ""
        ).strip()
        mime_type = str(
            getattr(item, "mime_type", None)
            or (item.get("mime_type") if isinstance(item, Mapping) else "")
            or ""
        ).strip()
        data_url = str(
            getattr(item, "data_url", None)
            or (item.get("data_url") if isinstance(item, Mapping) else "")
            or ""
        ).strip()

        if att_id:
            valid_id = _validate_attachment_id(att_id)
            if valid_id in seen_ids:
                continue
            path, meta = _read_attachment_meta(workspace_id, valid_id)
            seen_ids.add(valid_id)
            resolved.append(
                {
                    "id": valid_id,
                    "name": name or str(meta.get("name") or path.name),
                    "mime_type": str(meta.get("mime_type") or "image/png"),
                    "size_bytes": int(meta.get("size_bytes") or path.stat().st_size),
                    "url": _attachment_url(workspace_id, valid_id),
                }
            )
            continue

        if data_url:
            saved = save_attachment(
                workspace_id,
                name=name or "image.png",
                mime_type=mime_type,
                data_url=data_url,
            )
            if saved["id"] not in seen_ids:
                seen_ids.add(saved["id"])
                resolved.append(saved)
            continue

        raise AppError(400, "invalid_image_attachment", "附件缺少有效的 id 或 data_url")
    return resolved


def load_image_block(workspace_id: uuid.UUID, meta: Mapping[str, Any]) -> ImageBlock | None:
    """从工作区附件目录读取图片字节并构建 ``ImageBlock``，缺失时安全忽略。"""
    att_id = str(meta.get("id") or "").strip()
    if not att_id:
        return None
    try:
        path, mime, name = get_attachment_file(workspace_id, att_id)
        raw = path.read_bytes()
    except (NotFoundError, OSError):
        return None
    if not raw:
        return None
    return ImageBlock(
        mime_type=mime,
        data=base64.b64encode(raw).decode("ascii"),
        name=str(meta.get("name") or name),
        attachment_id=att_id,
    )


def encode_attachment_steps(attachments: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """把图片附件元数据编码为 ``Message.steps`` 条目，保持零表结构变更。"""
    encoded: list[dict[str, Any]] = []
    for item in attachments:
        att_id = str(item.get("id") or "").strip()
        if not att_id:
            continue
        encoded.append(
            {
                "kind": "attachment",
                "id": att_id,
                "name": str(item.get("name") or "image.png"),
                "mime_type": str(item.get("mime_type") or "image/png"),
                "size_bytes": int(item.get("size_bytes") or 0),
                "url": str(item.get("url") or ""),
            }
        )
    return encoded


def extract_attachments_from_steps(
    steps: Sequence[Any] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """从 ``Message.steps`` 拆分出 ``(attachments, normal_steps)``。"""
    if not steps:
        return [], []
    attachments: list[dict[str, Any]] = []
    normal_steps: list[dict[str, Any]] = []
    for step in steps:
        if not isinstance(step, dict):
            continue
        if step.get("kind") == "attachment" and step.get("id"):
            attachments.append(
                {
                    "id": str(step.get("id") or ""),
                    "name": str(step.get("name") or "image.png"),
                    "mime_type": str(step.get("mime_type") or "image/png"),
                    "size_bytes": int(step.get("size_bytes") or 0),
                    "url": str(step.get("url") or ""),
                }
            )
        else:
            normal_steps.append(step)
    return attachments, normal_steps
