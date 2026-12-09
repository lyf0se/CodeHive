from __future__ import annotations

import json
import logging
import os
import string
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

from app.core.config import settings
from app.core.errors import AppError

logger = logging.getLogger(__name__)

_TRUSTED_ROOTS_VERSION = 1
_TRUSTED_ROOTS_FILENAME = "trusted_roots.json"


@dataclass(frozen=True)
class AllowedRootEntry:
    """允许/信任根目录条目，记录路径、展示名称、来源及是否可在界面移除。"""

    path: Path
    label: str
    source: str  # "env" | "trusted" | "builtin"
    removable: bool


def is_local_mode() -> bool:
    """是否为本地单机模式（非 server 部署模式）。"""
    return str(getattr(settings, "workspace_mode", "local") or "local").strip().lower() != "server"


def trusted_roots_file() -> Path:
    """持久化信任根目录 JSON 路径（默认 `~/.codehive/trusted_roots.json`）。"""
    return Path(settings.clone_root).expanduser().parent / _TRUSTED_ROOTS_FILENAME


def is_filesystem_root(path: str | Path) -> bool:
    """判断路径是否为磁盘根或文件系统根目录（如 `C:\\`、`/`）。"""
    resolved = Path(path).expanduser().resolve()
    return resolved == resolved.parent


def _norm_key(path: Path) -> str:
    """生成跨平台去重键（Windows 下忽略路径大小写）。"""
    try:
        resolved = path.expanduser().resolve()
    except OSError:
        resolved = path.expanduser()
    return os.path.normcase(str(resolved))


def _parse_env_roots() -> list[Path]:
    paths: list[Path] = []
    raw_value = str(getattr(settings, "workspace_roots", "") or "")
    for raw in raw_value.split(";"):
        value = raw.strip()
        if value:
            paths.append(Path(value).expanduser())
    return paths


def _builtin_examples_root() -> Path | None:
    examples = Path(__file__).resolve().parents[3] / "examples"
    if examples.is_dir():
        return examples
    return None


def _read_raw_trusted_roots() -> list[Path]:
    """读取本地持久化的原始信任根目录列表（仅 local 模式生效）。"""
    if not is_local_mode():
        return []
    file_path = trusted_roots_file()
    if not file_path.is_file():
        return []
    try:
        payload = json.loads(file_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        logger.warning("读取信任根目录配置失败（%s）：%s", file_path, exc)
        return []
    if not isinstance(payload, dict) or not isinstance(payload.get("roots"), list):
        return []
    result: list[Path] = []
    seen: set[str] = set()
    for item in payload["roots"]:
        if not isinstance(item, str) or not item.strip():
            continue
        candidate = Path(item.strip()).expanduser()
        key = _norm_key(candidate)
        if key in seen:
            continue
        seen.add(key)
        result.append(candidate)
    return result


def load_trusted_roots() -> list[Path]:
    """加载有效（存在、为目录且非磁盘根）的持久化信任根目录。"""
    valid: list[Path] = []
    for candidate in _read_raw_trusted_roots():
        try:
            resolved = candidate.resolve(strict=True)
        except OSError:
            continue
        if not resolved.is_dir() or is_filesystem_root(resolved):
            continue
        valid.append(resolved)
    return valid


def save_trusted_roots(paths: Iterable[Path]) -> list[Path]:
    """规范化去重后原子写入 `trusted_roots.json`。"""
    normalized: list[Path] = []
    seen: set[str] = set()
    for path in paths:
        try:
            resolved = Path(path).expanduser().resolve()
        except OSError:
            resolved = Path(path).expanduser()
        key = _norm_key(resolved)
        if key in seen:
            continue
        seen.add(key)
        normalized.append(resolved)

    file_path = trusted_roots_file()
    file_path.parent.mkdir(parents=True, exist_ok=True)
    data = {
        "version": _TRUSTED_ROOTS_VERSION,
        "roots": [str(item) for item in normalized],
    }
    text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"

    fd, tmp_name = tempfile.mkstemp(
        prefix=".trusted_roots_",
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
    return normalized


def list_allowed_root_entries() -> list[AllowedRootEntry]:
    """合并环境变量、本地信任配置与内置示例目录，返回有效根目录条目。"""
    entries: list[AllowedRootEntry] = []
    seen: set[str] = set()

    def _append(path: Path, *, source: str, removable: bool) -> None:
        try:
            resolved = path.expanduser().resolve(strict=True)
        except OSError:
            return
        if not resolved.is_dir():
            return
        key = _norm_key(resolved)
        if key in seen:
            return
        seen.add(key)
        entries.append(
            AllowedRootEntry(
                path=resolved,
                label=resolved.name or str(resolved),
                source=source,
                removable=removable,
            )
        )

    for env_root in _parse_env_roots():
        _append(env_root, source="env", removable=False)
    for trusted_root in load_trusted_roots():
        _append(trusted_root, source="trusted", removable=True)
    builtin = _builtin_examples_root()
    if builtin is not None:
        _append(builtin, source="builtin", removable=False)
    return entries


def list_allowed_root_paths() -> list[Path]:
    """返回所有允许根目录路径（供 `settings.workspace_root_paths` 校验使用）。"""
    paths: list[Path] = []
    seen: set[str] = set()

    for env_root in _parse_env_roots():
        key = _norm_key(env_root)
        if key not in seen:
            seen.add(key)
            paths.append(env_root)

    for trusted_root in load_trusted_roots():
        key = _norm_key(trusted_root)
        if key not in seen:
            seen.add(key)
            paths.append(trusted_root)

    builtin = _builtin_examples_root()
    if builtin is not None:
        key = _norm_key(builtin)
        if key not in seen:
            seen.add(key)
            paths.append(builtin)
    return paths


def is_path_trusted(path: str | Path) -> bool:
    """判断给定目录是否位于任一已允许或已信任的根目录之内。"""
    try:
        candidate = Path(path).expanduser().resolve(strict=True)
    except OSError:
        return False
    if not candidate.is_dir():
        return False
    for entry in list_allowed_root_entries():
        root = entry.path
        if candidate == root or root in candidate.parents:
            return True
    return False


def add_trusted_root(path: str | Path) -> AllowedRootEntry:
    """在本地模式下将指定目录加入持久化信任根目录列表。"""
    if not is_local_mode():
        raise AppError(403, "server_mode_forbidden", "服务端模式不允许在界面修改允许的根目录")
    try:
        resolved = Path(path).expanduser().resolve(strict=True)
    except (OSError, ValueError) as exc:
        raise AppError(400, "invalid_path", f"目录不存在或无法访问：{exc}") from exc
    if not resolved.is_dir():
        raise AppError(400, "invalid_path", "所选路径不是有效目录")
    if is_filesystem_root(resolved):
        raise AppError(400, "invalid_path", "不能将磁盘或文件系统根目录直接设为信任根目录")

    target_key = _norm_key(resolved)
    for existing in list_allowed_root_entries():
        if _norm_key(existing.path) == target_key:
            return existing

    current = load_trusted_roots()
    current.append(resolved)
    save_trusted_roots(current)
    return AllowedRootEntry(
        path=resolved,
        label=resolved.name or str(resolved),
        source="trusted",
        removable=True,
    )


def remove_trusted_root(path: str | Path) -> None:
    """在本地模式下从持久化信任列表中移除指定目录（env/builtin 不可移除）。"""
    if not is_local_mode():
        raise AppError(403, "server_mode_forbidden", "服务端模式不允许在界面修改允许的根目录")

    target_key = _norm_key(Path(path))
    raw_roots = _read_raw_trusted_roots()
    kept = [item for item in raw_roots if _norm_key(item) != target_key]
    if len(kept) != len(raw_roots):
        save_trusted_roots(kept)
        return

    for existing in list_allowed_root_entries():
        if _norm_key(existing.path) == target_key and not existing.removable:
            raise AppError(
                400,
                "readonly_root",
                "该目录来自环境变量或内置配置，无法在界面移除",
            )
    raise AppError(404, "root_not_found", "未找到该信任根目录")


def list_system_browse_roots() -> list[tuple[str, Path]]:
    """列出本地模式下可供自由浏览的顶层入口（用户主目录与本机磁盘）。"""
    if not is_local_mode():
        return []

    roots: list[tuple[str, Path]] = []
    seen: set[str] = set()

    def _add(label: str, path: Path) -> None:
        try:
            resolved = path.expanduser().resolve(strict=True)
            if not resolved.is_dir():
                return
        except OSError:
            return
        key = _norm_key(resolved)
        if key in seen:
            return
        seen.add(key)
        roots.append((label, resolved))

    home = Path.home()
    home_label = f"主目录 ({home.name})" if home.name else str(home)
    _add(home_label, home)

    if os.name == "nt":
        for letter in string.ascii_uppercase:
            drive = Path(f"{letter}:\\")
            _add(f"{letter}:\\", drive)
    else:
        _add("/", Path("/"))

    return roots
