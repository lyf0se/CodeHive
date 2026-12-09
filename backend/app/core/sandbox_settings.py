from __future__ import annotations

import json
import logging
import os
import tempfile
from pathlib import Path

from app.core.config import settings
from app.core.errors import AppError
from app.core.trusted_roots import is_local_mode

logger = logging.getLogger(__name__)

VALID_SANDBOX_MODES = ("subprocess", "docker")
_SANDBOX_SETTINGS_VERSION = 1
_SANDBOX_SETTINGS_FILENAME = "sandbox_settings.json"


def sandbox_settings_file() -> Path:
    """持久化执行沙箱配置的本地文件（默认 `~/.codehive/sandbox_settings.json`）。"""
    return Path(settings.clone_root).expanduser().parent / _SANDBOX_SETTINGS_FILENAME


def _normalize_mode(value: str | None) -> str | None:
    if not isinstance(value, str):
        return None
    mode = value.strip().lower()
    return mode if mode in VALID_SANDBOX_MODES else None


def load_saved_sandbox_mode() -> str | None:
    """读取本机持久化的沙箱模式；仅 local 模式生效，server 模式一律忽略。"""
    if not is_local_mode():
        return None
    file_path = sandbox_settings_file()
    if not file_path.is_file():
        return None
    try:
        payload = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("读取沙箱配置失败（%s）：%s", file_path, exc)
        return None
    if not isinstance(payload, dict):
        return None
    return _normalize_mode(payload.get("sandbox_mode"))


def get_effective_sandbox_mode() -> str:
    """返回当前生效的执行沙箱模式（local 模式优先读取持久化配置，其次回退 env）。"""
    saved = load_saved_sandbox_mode()
    if saved is not None:
        return saved
    env_mode = _normalize_mode(getattr(settings, "sandbox_mode", "subprocess"))
    return env_mode or "subprocess"


def set_sandbox_mode(mode: str) -> str:
    """在本地模式下热切换并持久化执行沙箱模式。"""
    if not is_local_mode():
        raise AppError(403, "server_mode_forbidden", "服务端模式不允许在界面切换执行沙箱模式")
    normalized = _normalize_mode(mode)
    if normalized is None:
        raise AppError(400, "invalid_sandbox_mode", "沙箱模式仅支持 subprocess 或 docker")

    file_path = sandbox_settings_file()
    file_path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "version": _SANDBOX_SETTINGS_VERSION,
        "sandbox_mode": normalized,
    }
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"

    fd, tmp_name = tempfile.mkstemp(
        prefix=".sandbox_settings_",
        suffix=".tmp",
        dir=str(file_path.parent),
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(tmp_name, file_path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise

    settings.sandbox_mode = normalized
    return normalized
