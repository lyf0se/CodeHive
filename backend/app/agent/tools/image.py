"""工具产出的图片处理：魔数识别、等比缩放与 Base64 编码。

参考 Pi ``image-process.ts``：服务端自动缩放到 ``<=2000x2000`` 且编码后 ``<=4.5MB``，
避免上游单图 5 MB 限制导致 400；Pillow 为可选依赖，缺失时回退原图编码（附提示）。
"""

from __future__ import annotations

import base64
import io
from dataclasses import dataclass
from typing import Any

from app.ai.types import ImageBlock

# 与 Pi image-resize-core 默认参数对齐。
MAX_IMAGE_SIDE = 2000
MAX_ENCODED_BYTES = int(4.5 * 1024 * 1024)

# 与 chat/attachments.detect_image_mime 的魔数判定保持一致；此处独立实现避免
# 工具模块反向依赖 chat 服务层，且仅识别可内联图片的四种格式。
_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_SUPPORTED_MIMES = frozenset({"image/png", "image/jpeg", "image/gif", "image/webp"})


@dataclass(frozen=True, slots=True)
class ProcessedImage:
    """图片处理结果：``data`` 为空表示无法处理，``message`` 为给模型的说明文本。"""

    data: str = ""
    mime_type: str = ""
    name: str = ""
    hints: tuple[str, ...] = ()
    message: str = ""

    @property
    def ok(self) -> bool:
        return bool(self.data)

    def to_block(self) -> ImageBlock:
        return ImageBlock(mime_type=self.mime_type, data=self.data, name=self.name)


def detect_image_mime(raw: bytes) -> str | None:
    """根据文件头魔数识别可内联图片的真实 MIME 类型。"""
    if len(raw) >= 8 and raw.startswith(_PNG_MAGIC):
        return "image/png"
    if len(raw) >= 3 and raw.startswith(_JPEG_MAGIC):
        return "image/jpeg"
    if len(raw) >= 6 and raw[:6] in (b"GIF87a", b"GIF89a"):
        return "image/gif"
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    return None


def _encoded_size(data: str) -> int:
    return len(data) * 3 // 4


def _base64_encoded_size(raw_bytes: int) -> int:
    """计算原始字节经 Base64 编码后的精确长度（不实际编码，供上限预校验）。"""
    return 4 * ((max(0, raw_bytes) + 2) // 3)


def _resize_loop(
    image: Any,
    mime_type: str,
    max_side: int,
    original_size: tuple[int, int],
) -> tuple[bytes | None, tuple[str, ...]]:
    """按最大边长与编码体积逐级缩放/降质，直到满足内联上限。"""
    working = image
    current_side = max_side
    for attempt in range(8):
        buffer = io.BytesIO()
        save_kwargs: dict[str, Any] = {}
        if mime_type in {"image/jpeg", "image/webp"}:
            save_kwargs = {"quality": max(30, 85 - attempt * 8), "optimize": True}
        working.save(buffer, format=_PIL_FORMAT[mime_type], **save_kwargs)
        raw = buffer.getvalue()
        if len(raw) <= MAX_ENCODED_BYTES:
            hints: list[str] = []
            if working.size != original_size:
                scale = original_size[0] / working.size[0]
                hints.append(
                    f"[Image: original {original_size[0]}x{original_size[1]}, "
                    f"displayed at {working.size[0]}x{working.size[1]}. "
                    f"Multiply coordinates by {scale:.2f} to map to original image.]"
                )
            return raw, tuple(hints)
        # 体积仍超限：缩小边长重编码。
        new_side = max(64, int(current_side * 0.75))
        if new_side == current_side:
            break
        current_side = new_side
        working = _fit_image(working, current_side, mime_type)
    return None, ()


_PIL_FORMAT = {"image/png": "PNG", "image/jpeg": "JPEG", "image/gif": "GIF", "image/webp": "WEBP"}


def _fit_image(image: Any, max_side: int, mime_type: str) -> Any:
    """等比缩放至不超过 max_side；GIF 动图取首帧转 RGB 以便后续编码。"""
    from PIL import Image

    if image.width <= max_side and image.height <= max_side:
        return image
    ratio = min(max_side / image.width, max_side / image.height)
    size = (max(1, int(image.width * ratio)), max(1, int(image.height * ratio)))
    return image.resize(size, Image.Resampling.LANCZOS)


def process_image(raw: bytes, name: str = "") -> ProcessedImage:
    """识别并缩放编码图片；失败时返回明确文本提示供工具结果回传。"""
    real_mime = detect_image_mime(raw)
    if real_mime is None or real_mime not in _SUPPORTED_MIMES:
        return ProcessedImage(
            message="[图片已省略：仅支持 PNG / JPEG / WEBP / GIF 格式的真实图片。]"
        )
    try:
        from PIL import Image
    except ImportError:
        # 无 Pillow 时只能原样 Base64 编码：先按编码后长度预校验，避免 5MB
        # 原图编码膨胀到约 6.7MB 后仍被回传，触发上游单图 5MB 限制报 400。
        if _base64_encoded_size(len(raw)) > MAX_ENCODED_BYTES:
            return ProcessedImage(
                message="[图片已省略：缺少 Pillow 无法缩放，原图编码后超过 4.5 MB 内联上限。]"
            )
        data = base64.b64encode(raw).decode("ascii")
        return ProcessedImage(
            data=data,
            mime_type=real_mime,
            name=name,
            hints=("[图片未缩放：服务端缺少 Pillow 可选依赖，原图可能超过上游体积限制。]",),
        )
    try:
        with Image.open(io.BytesIO(raw)) as opened:
            opened.load()
            original_size = opened.size
            image = _fit_image(opened.convert("RGB"), MAX_IMAGE_SIDE, real_mime)
        encoded, hints = _resize_loop(image, real_mime, MAX_IMAGE_SIDE, original_size)
        if encoded is None:
            return ProcessedImage(message="[图片已省略：无法缩放至内联图片体积上限。]")
        data = base64.b64encode(encoded).decode("ascii")
        if _encoded_size(data) > MAX_ENCODED_BYTES:
            return ProcessedImage(message="[图片已省略：编码后仍超过 4.5 MB 内联上限。]")
        return ProcessedImage(data=data, mime_type=real_mime, name=name, hints=tuple(hints))
    except Exception as exc:  # 损坏图片、Pillow 解码异常一律降级为文本提示
        return ProcessedImage(message=f"[图片已省略：无法解码图片（{type(exc).__name__}）。]")
