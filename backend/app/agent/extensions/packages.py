"""扩展与技能包管理器（#25）：支持本地受限目录/归档、Git 与 npm registry 安装/卸载/列表。

目录布局：
- 用户级包根目录：``~/.codehive/packages/<safe_name>``
- 项目级包根目录：``<trust_root>/.codehive/packages/<safe_name>``

安全防线：
1. 全局安装开关 ``packages_install_enabled`` 默认关闭；``user`` 作用域与远程 ``git``/``npm`` 包必须显式传入 ``confirm_trusted=True`` 确认信任；项目级安装/卸载严格受 ``is_repo_exec_config_trusted`` 约束；
2. 本地包来源强制限制在当前工作区根目录或显式 ``packages_local_allow_roots`` 白名单内，严禁复制 ``~/.codehive`` / ``~/.ssh`` 或密钥文件；
3. 归档解压采用流式分块实际字节统计与熔断（防伪造头 Zip/Tar 炸弹），拒绝符号链接/Windows Junction 与路径穿越；
4. Git 与 npm 强制复用 ``validate_git_url`` + ``assert_public_clone_host``（公网 ``https://`` 防 SSRF），Git 禁用 hooks/symlinks/submodules 并删除 ``.git``，npm 采用流式下载上限与 SRI 完整性校验。
"""

from __future__ import annotations

import asyncio
import base64
import datetime as _dt
import hashlib
import hmac
import io
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import threading
import zipfile
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

import httpx

from app.core.config import settings
from app.core.errors import AppError
from app.core.security import (
    PathEscapeError,
    assert_public_clone_host,
    is_repo_exec_config_trusted,
    resolve_within,
    validate_git_url,
)

PackageScope = Literal["user", "project"]
PackageSourceType = Literal["local", "git", "npm"]

_SAFE_PKG_NAME_RE = re.compile(
    r"^(?:@[a-zA-Z0-9][a-zA-Z0-9._-]*/)?[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$"
)
_SAFE_DIR_SLUG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,96}$")
_NPM_VERSION_RE = re.compile(r"^[a-zA-Z0-9._+-]{1,40}$")
_SCOPED_NPM_RE = re.compile(
    r"^@[a-zA-Z0-9][a-zA-Z0-9._-]*/[a-zA-Z0-9][a-zA-Z0-9._-]*(?:@[a-zA-Z0-9._+-]+)?$"
)

MAX_ARCHIVE_MEMBERS = 500
MAX_ARCHIVE_FILE_BYTES = 10 * 1024 * 1024
MAX_ARCHIVE_TOTAL_BYTES = 32 * 1024 * 1024
MAX_NPM_METADATA_BYTES = 4 * 1024 * 1024
_CHUNK_BYTES = 64 * 1024
DEFAULT_NPM_REGISTRY = "https://registry.npmjs.org"

_SENSITIVE_FILENAMES = frozenset(
    {"trust.key", ".env", ".env.local", ".env.production", "id_rsa", "id_ed25519"}
)
_SKIP_DIR_NAMES = frozenset({".git", "node_modules", "__pycache__", ".venv", ".codehive", ".ssh"})

_LOCK_GUARD = threading.Lock()
_PACKAGE_LOCKS: dict[str, threading.Lock] = {}


def _normalize_lock_key(scope: PackageScope, root: Path) -> str:
    norm_root = os.path.abspath(str(root))
    if os.name == "nt":
        norm_root = norm_root.lower()
    return f"{scope}:{norm_root}"


def _get_package_lock(scope: PackageScope, root: Path) -> threading.Lock:
    """按规范化目录与作用域分片获取统一的包安装/卸载互斥锁。"""
    key = _normalize_lock_key(scope, root)
    with _LOCK_GUARD:
        lock = _PACKAGE_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _PACKAGE_LOCKS[key] = lock
        return lock


def _try_acquire_unless_cancelled(
    lock: threading.Lock,
    cancelled: threading.Event,
    state_lock: threading.Lock,
    holder: list[bool],
) -> bool:
    with state_lock:
        if cancelled.is_set():
            return False
    if not lock.acquire(timeout=0.05):
        return False
    with state_lock:
        if cancelled.is_set():
            lock.release()
            return False
        holder[0] = True
        return True


@asynccontextmanager
async def _acquire_package_lock_async(lock: threading.Lock) -> AsyncIterator[None]:
    """在异步协程中安全获取共享线程互斥锁，支持取消而不泄漏锁。"""
    cancelled = threading.Event()
    state_lock = threading.Lock()
    holder = [False]
    try:
        while True:
            with state_lock:
                if holder[0]:
                    break
            await asyncio.to_thread(
                _try_acquire_unless_cancelled, lock, cancelled, state_lock, holder
            )
        yield
    except BaseException:
        with state_lock:
            cancelled.set()
        raise
    finally:
        with state_lock:
            acquired = holder[0]
            if acquired:
                holder[0] = False
        if acquired:
            lock.release()


def _rmtree_force(path: Path) -> None:
    """强制删除目录树（处理 Windows 下 .git 只读文件导致的 PermissionError）。"""

    def _handle_readonly(func: Any, target: str, _exc: Any) -> None:
        try:
            os.chmod(target, stat.S_IWRITE | stat.S_IREAD)
            func(target)
        except OSError:
            pass

    if sys.version_info >= (3, 12):
        shutil.rmtree(path, onexc=_handle_readonly)
    else:
        shutil.rmtree(path, onerror=_handle_readonly)


def _is_link(path: Path) -> bool:
    """识别 symlink 与 Windows junction（reparse point）。"""
    if path.is_symlink():
        return True
    if os.name == "nt":
        try:
            return bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        except (OSError, AttributeError):
            return False
    return False


def _ensure_no_symlink_components(path: Path, *, stop_at: Path | None = None) -> None:
    """检查目标目录及其父链上是否存在符号链接或 Windows junction。"""
    cur = path
    resolved_stop = stop_at.resolve() if stop_at is not None else None
    while True:
        if _is_link(cur):
            raise AppError(400, "unsafe_package_symlink", f"拒绝访问符号链接或挂载点：{cur.name}")
        if resolved_stop is not None:
            try:
                if cur.resolve() == resolved_stop:
                    break
            except OSError:
                break
        parent = cur.parent
        if parent == cur:
            break
        cur = parent


def _safe_resolve_within(root: Path, relative: str | Path) -> Path:
    try:
        return resolve_within(root, relative)
    except PathEscapeError as exc:
        raise AppError(400, "unsafe_package_path", str(exc)) from exc


@dataclass(frozen=True, slots=True)
class InstalledPackage:
    """已安装的扩展/技能包元数据视图。"""

    name: str
    dir_name: str
    scope: PackageScope
    source_type: PackageSourceType
    source: str
    path: str
    version: str = ""
    description: str = ""
    installed_at: str = ""
    has_extensions: bool = False
    has_skills: bool = False
    trusted: bool = True

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "dir_name": self.dir_name,
            "scope": self.scope,
            "source_type": self.source_type,
            "source": self.source,
            "path": f"{self.scope}:{self.dir_name}",
            "version": self.version,
            "description": self.description,
            "installed_at": self.installed_at,
            "has_extensions": self.has_extensions,
            "has_skills": self.has_skills,
            "trusted": self.trusted,
        }


def user_packages_dir() -> Path:
    """用户级包安装目录：``~/.codehive/packages``。"""
    return Path.home() / ".codehive" / "packages"


def project_packages_dir(trust_root: Path) -> Path:
    """项目级包安装目录：``<trust_root>/.codehive/packages``。"""
    return Path(trust_root) / ".codehive" / "packages"


def _scope_root(
    workspace_root: Path,
    scope: PackageScope,
    *,
    user_dir: Path | None = None,
) -> Path:
    if scope == "user":
        base = Path(user_dir) if user_dir is not None else user_packages_dir()
        if _is_link(base.parent):
            raise AppError(400, "unsafe_package_symlink", "用户 .codehive 目录不得为符号链接")
        if _is_link(base):
            raise AppError(400, "unsafe_package_symlink", "用户包根目录不得为符号链接")
        if base.parent.exists():
            return resolve_within(base.parent, base.name)
        return base.resolve()
    resolved_ws = Path(workspace_root).resolve()
    pkg_dir = project_packages_dir(resolved_ws)
    codehive_dir = pkg_dir.parent
    if _is_link(codehive_dir):
        raise AppError(400, "unsafe_package_symlink", ".codehive 目录不得为符号链接")
    if _is_link(pkg_dir):
        raise AppError(400, "unsafe_package_symlink", ".codehive/packages 目录不得为符号链接")
    return resolve_within(resolved_ws, ".codehive/packages")


def _normalize_pkg_dir_name(raw_name: str) -> tuple[str, str]:
    """校验包名并返回 ``(标准展示名, 安全目录名)``。"""
    cleaned = str(raw_name or "").strip()
    if not _SAFE_PKG_NAME_RE.match(cleaned) or ".." in cleaned:
        raise AppError(400, "invalid_package_name", f"非法的包名称：{cleaned}")
    dir_slug = cleaned.lstrip("@").replace("/", "__")
    if not _SAFE_DIR_SLUG_RE.match(dir_slug):
        raise AppError(400, "invalid_package_name", f"非法的包目录名：{dir_slug}")
    return cleaned, dir_slug


def _infer_name_from_source(source: str, source_type: PackageSourceType) -> str:
    src = str(source or "").strip()
    if source_type == "npm":
        if src.startswith("npm:"):
            src = src[4:].strip()
        if src.startswith("@") and "/" in src:
            scope_part, rest = src.split("/", 1)
            pkg_only = rest.split("@", 1)[0]
            return f"{scope_part}/{pkg_only}"
        return src.split("@", 1)[0]
    if source_type == "git":
        tail = src.rstrip("/").rsplit("/", 1)[-1]
        if tail.endswith(".git"):
            tail = tail[:-4]
        return tail or "git-package"
    p = Path(src)
    stem = p.name
    for suffix in (".tar.gz", ".tgz", ".zip"):
        if stem.lower().endswith(suffix):
            stem = stem[: -len(suffix)]
            break
    return stem or "local-package"


def detect_source_type(source: str, explicit_type: str | None = None) -> PackageSourceType:
    """根据显式参数或来源字符串自动识别来源类型。"""
    if explicit_type:
        val = explicit_type.strip().lower()
        if val in {"local", "git", "npm"}:
            return val  # type: ignore[return-value]
        raise AppError(400, "invalid_package_source_type", f"不支持的包来源类型：{explicit_type}")

    src = str(source or "").strip()
    if src.startswith(("git@", "ssh://", "https://", "http://")) or src.endswith(".git"):
        return "git"
    if src.startswith("npm:") or _SCOPED_NPM_RE.match(src):
        return "npm"
    candidate_path = Path(src).expanduser()
    looks_local = (
        candidate_path.exists()
        or src.startswith((".", "/", "~"))
        or (len(src) >= 2 and src[1] == ":")
        or "\\" in src
        or src.lower().endswith((".tar.gz", ".tgz", ".tar", ".zip"))
    )
    if looks_local:
        return "local"
    raise AppError(
        400,
        "ambiguous_package_source",
        f"无法识别包来源，请确认本地路径存在，或显式使用 npm:<pkg> / https://... 指定来源：{src}",
    )


def _strip_leading_common_dir(rel_parts: tuple[str, ...]) -> tuple[str, ...]:
    """剥离 npm tarball 默认的顶层 ``package/`` 前缀。"""
    if len(rel_parts) >= 2 and rel_parts[0] == "package":
        return rel_parts[1:]
    return rel_parts


def _validate_archive_rel_path(raw_name: str, *, strip_npm_root: bool = False) -> Path | None:
    norm = str(raw_name or "").replace("\\", "/").strip()
    if not norm or norm in {".", "./"}:
        return None
    if norm.startswith("/") or (len(norm) >= 2 and norm[1] == ":" and norm[0].isalpha()):
        raise AppError(400, "unsafe_archive_path", f"归档包含非法绝对路径：{raw_name}")
    parts = tuple(p for p in norm.split("/") if p and p != ".")
    if any(p == ".." for p in parts):
        raise AppError(400, "unsafe_archive_path", f"归档包含路径穿越成员：{raw_name}")
    if strip_npm_root:
        parts = _strip_leading_common_dir(parts)
    if not parts:
        return None
    return Path(*parts)


def _stream_copy_bounded(
    src_stream: Any,
    target_path: Path,
    *,
    entry_name: str,
    total_so_far: int,
) -> int:
    """分块写入并按真实解压字节数进行单文件与总体积熔断。"""
    file_bytes = 0
    try:
        with target_path.open("wb") as out:
            while True:
                chunk = src_stream.read(_CHUNK_BYTES)
                if not chunk:
                    break
                file_bytes += len(chunk)
                if file_bytes > MAX_ARCHIVE_FILE_BYTES:
                    raise AppError(
                        400, "archive_file_too_large", f"归档单文件实际解压超限：{entry_name}"
                    )
                if total_so_far + file_bytes > MAX_ARCHIVE_TOTAL_BYTES:
                    raise AppError(400, "archive_total_too_large", "归档实际解压总体积超限")
                out.write(chunk)
    except Exception:
        target_path.unlink(missing_ok=True)
        raise
    return total_so_far + file_bytes


def _safe_extract_tar_stream(fileobj: Any, dest_dir: Path, *, strip_npm_root: bool = False) -> None:
    """流式安全解压 ``.tar`` / ``.tar.gz`` / ``.tgz``，防炸弹与符号链接逃逸。"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    total_size = 0
    declared_total = 0
    member_count = 0
    try:
        tf = tarfile.open(fileobj=fileobj, mode="r:*")
    except tarfile.TarError as exc:
        raise AppError(400, "invalid_archive", f"无法解析 tar 归档：{exc}") from exc

    try:
        with tf:
            for member in tf:
                member_count += 1
                if member_count > MAX_ARCHIVE_MEMBERS:
                    raise AppError(400, "archive_too_many_files", "归档内文件数量超过上限")
                if member.size < 0:
                    raise AppError(400, "invalid_archive", f"归档成员大小非法：{member.name}")
                if member.size > MAX_ARCHIVE_FILE_BYTES:
                    raise AppError(400, "archive_file_too_large", f"归档单文件超限：{member.name}")
                declared_total += member.size
                if declared_total > MAX_ARCHIVE_TOTAL_BYTES:
                    raise AppError(400, "archive_total_too_large", "归档声明总大小超过上限")
                if (
                    member.issym()
                    or member.islnk()
                    or member.ischr()
                    or member.isblk()
                    or member.isfifo()
                ):
                    raise AppError(
                        400,
                        "unsafe_archive_entry",
                        f"拒绝解压归档中的链接或设备文件：{member.name}",
                    )
                rel = _validate_archive_rel_path(member.name, strip_npm_root=strip_npm_root)
                if rel is None:
                    continue
                target = _safe_resolve_within(dest_dir, rel.as_posix())
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if not member.isfile():
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                fobj = tf.extractfile(member)
                if fobj is None:
                    continue
                with fobj:
                    total_size = _stream_copy_bounded(
                        fobj,
                        target,
                        entry_name=member.name,
                        total_so_far=total_size,
                    )
    except AppError:
        raise
    except (tarfile.TarError, EOFError, OSError) as exc:
        raise AppError(400, "invalid_archive", f"解析 tar 流失败：{exc}") from exc


def _safe_extract_tar_bytes(
    raw_bytes: bytes, dest_dir: Path, *, strip_npm_root: bool = False
) -> None:
    """兼容包装：安全流式解压字节缓冲内的 tar 归档。"""
    _safe_extract_tar_stream(io.BytesIO(raw_bytes), dest_dir, strip_npm_root=strip_npm_root)


def _safe_extract_zip_file(zip_path: Path, dest_dir: Path) -> None:
    """分块流式安全解压 ``.zip``，按真实解压字节拦截 Zip Slip、符号链接与 Zip 炸弹。"""
    if _is_link(zip_path):
        raise AppError(400, "unsafe_package_symlink", f"拒绝读取符号链接归档：{zip_path.name}")
    if zip_path.stat().st_size > MAX_ARCHIVE_TOTAL_BYTES * 2:
        raise AppError(400, "archive_total_too_large", "本地 zip 归档体积超过上限")
    dest_dir.mkdir(parents=True, exist_ok=True)
    total_size = 0
    try:
        zf = zipfile.ZipFile(zip_path, "r")
    except zipfile.BadZipFile as exc:
        raise AppError(400, "invalid_archive", f"无法解析 zip 归档：{exc}") from exc

    with zf:
        infos = zf.infolist()
        if len(infos) > MAX_ARCHIVE_MEMBERS:
            raise AppError(400, "archive_too_many_files", "归档内文件数量超过上限")
        for info in infos:
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                raise AppError(
                    400, "unsafe_archive_entry", f"拒绝解压 zip 符号链接：{info.filename}"
                )
            rel = _validate_archive_rel_path(info.filename, strip_npm_root=False)
            if rel is None:
                continue
            target = _safe_resolve_within(dest_dir, rel.as_posix())
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if info.file_size > MAX_ARCHIVE_FILE_BYTES:
                raise AppError(400, "archive_file_too_large", f"归档单文件超限：{info.filename}")
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info, "r") as zmember:
                total_size = _stream_copy_bounded(
                    zmember,
                    target,
                    entry_name=info.filename,
                    total_so_far=total_size,
                )


def _allowed_local_source_roots(
    workspace_root: Path,
    extra_roots: Sequence[Path] | None = None,
) -> list[Path]:
    roots: list[Path] = [workspace_root.resolve()]
    raw_cfg = str(getattr(settings, "packages_local_allow_roots", "") or "").strip()
    if raw_cfg:
        # Windows 路径含盘符冒号（C:\），仅按 ';' 分隔；POSIX 同时兼容 ';' 与 ':'。
        raw_items = raw_cfg.split(";") if os.name == "nt" else re.split(r"[;:]", raw_cfg)
        for item in raw_items:
            cleaned = item.strip()
            if cleaned:
                roots.append(Path(cleaned).expanduser().resolve())
    if extra_roots:
        for root in extra_roots:
            roots.append(Path(root).expanduser().resolve())
    return roots


def _validate_local_package_source(
    source: str,
    workspace_root: Path,
    extra_roots: Sequence[Path] | None = None,
) -> Path:
    raw = str(source or "").strip()
    if not raw or "\x00" in raw:
        raise AppError(400, "unsafe_local_package_source", "非法的本地包路径")
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = workspace_root / candidate
    if _is_link(candidate):
        raise AppError(400, "unsafe_package_symlink", f"拒绝从符号链接安装本地包：{source}")
    resolved = candidate.resolve()

    # 显式封禁全局敏感目录（~/.codehive 与 ~/.ssh）及未授权目录后再判存在性，防 404/403 路径探测。
    home_resolved = Path.home().resolve()
    forbidden_roots = [(home_resolved / ".codehive").resolve(), (home_resolved / ".ssh").resolve()]
    for forb in forbidden_roots:
        if resolved == forb or forb in resolved.parents:
            raise AppError(403, "unsafe_local_package_source", "禁止从宿主机敏感目录安装本地包")

    allowed = _allowed_local_source_roots(workspace_root, extra_roots)
    if not any(resolved == root or root in resolved.parents for root in allowed):
        raise AppError(
            403,
            "unsafe_local_package_source",
            "本地包来源必须在当前工作区或受允许的本地包白名单根目录内",
        )
    if not resolved.exists():
        raise AppError(404, "package_source_not_found", f"本地包来源不存在：{source}")
    return resolved


def _copy_local_dir_safe(src_dir: Path, dest_dir: Path) -> None:
    """安全复制本地包目录：跳过敏感/依赖目录，拒绝符号链接并执行字节上限校验。"""
    if _is_link(src_dir):
        raise AppError(400, "unsafe_package_symlink", f"拒绝复制符号链接目录：{src_dir.name}")
    resolved_src = src_dir.resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    total_bytes = 0
    for root, dirs, files in os.walk(resolved_src, followlinks=False):
        root_path = Path(root)
        kept_dirs: list[str] = []
        for d in dirs:
            d_path = root_path / d
            if _is_link(d_path):
                raise AppError(400, "unsafe_package_symlink", f"本地包包含符号链接目录：{d}")
            if d.lower() in _SKIP_DIR_NAMES:
                continue
            kept_dirs.append(d)
        dirs[:] = kept_dirs
        rel_root = root_path.relative_to(resolved_src)
        for fname in files:
            src_file = root_path / fname
            if _is_link(src_file):
                raise AppError(400, "unsafe_package_symlink", f"拒绝复制符号链接文件：{fname}")
            if fname.lower() in _SENSITIVE_FILENAMES or fname.lower().endswith((".key", ".pem")):
                continue
            copied += 1
            if copied > MAX_ARCHIVE_MEMBERS:
                raise AppError(400, "package_too_many_files", "本地包文件数量超过上限")
            try:
                fsize = src_file.stat().st_size
            except OSError as exc:
                raise AppError(400, "package_read_failed", f"读取本地包文件失败：{fname}") from exc
            if fsize > MAX_ARCHIVE_FILE_BYTES:
                raise AppError(400, "archive_file_too_large", f"本地包单文件超限：{fname}")
            total_bytes += fsize
            if total_bytes > MAX_ARCHIVE_TOTAL_BYTES:
                raise AppError(400, "archive_total_too_large", "本地包总大小超过上限")
            rel_path = (rel_root / fname).as_posix()
            dst_file = _safe_resolve_within(dest_dir, rel_path)
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file)


def _read_manifest_info(pkg_dir: Path, fallback_name: str) -> tuple[str, str, str]:
    """安全提取 ``codehive-package.json`` / ``package.json`` 中的 ``(name, version, description)``。"""
    for manifest_name in ("codehive-package.json", "package.json"):
        manifest_path = _safe_resolve_within(pkg_dir, manifest_name)
        if _is_link(manifest_path) or not manifest_path.is_file():
            continue
        try:
            if manifest_path.stat().st_size > 256 * 1024:
                continue
            data = json.loads(manifest_path.read_text(encoding="utf-8"))
        except Exception:
            continue
        if isinstance(data, dict):
            return (
                str(data.get("name") or fallback_name),
                str(data.get("version") or ""),
                str(data.get("description") or "")[:300],
            )
    return fallback_name, "", ""


def _parse_npm_spec(spec: str) -> tuple[str, str]:
    raw = str(spec or "").strip()
    if raw.startswith("npm:"):
        raw = raw[4:].strip()
    version = "latest"
    pkg_name = raw
    if raw.startswith("@") and "/" in raw:
        scope_part, rest = raw.split("/", 1)
        if "@" in rest:
            pkg_only, ver = rest.split("@", 1)
            pkg_name = f"{scope_part}/{pkg_only}"
            version = ver.strip() or "latest"
    elif "@" in raw:
        pkg_name, ver = raw.split("@", 1)
        version = ver.strip() or "latest"
    _normalize_pkg_dir_name(pkg_name)
    if version != "latest" and not _NPM_VERSION_RE.match(version):
        raise AppError(400, "invalid_npm_version", f"非法的 npm 版本声明：{version}")
    return pkg_name, version


def _validate_public_https_url(raw_url: str, *, error_code: str, resolve_hosts: bool) -> str:
    try:
        cleaned = validate_git_url(raw_url)
        assert_public_clone_host(
            cleaned,
            resolve_hosts=resolve_hosts,
            private_allowlist=frozenset(getattr(settings, "clone_private_allowlist_set", ()) or ()),
        )
    except ValueError as exc:
        raise AppError(400, error_code, f"非法的安全下载地址：{exc}") from exc
    return cleaned


def _verify_sri_or_shasum(raw_bytes: bytes, dist: dict[str, Any]) -> None:
    integrity = str(dist.get("integrity") or "").strip()
    shasum = str(dist.get("shasum") or "").strip().lower()
    if not integrity and not shasum:
        raise AppError(
            400, "npm_integrity_missing", "npm 元数据缺少 dist.integrity / shasum 校验摘要"
        )

    if integrity:
        tokens = integrity.split()
        matched_algo = False
        for token in tokens:
            if "-" not in token:
                continue
            algo, b64_digest = token.split("-", 1)
            algo_l = algo.strip().lower()
            if algo_l == "sha512":
                digest = base64.b64encode(hashlib.sha512(raw_bytes).digest()).decode("ascii")
            elif algo_l == "sha256":
                digest = base64.b64encode(hashlib.sha256(raw_bytes).digest()).decode("ascii")
            else:
                continue
            matched_algo = True
            if not hmac.compare_digest(digest, b64_digest.strip()):
                raise AppError(400, "npm_integrity_mismatch", "npm tarball SRI 完整性校验失败")
            return
        if not matched_algo:
            raise AppError(400, "npm_integrity_unsupported", f"不支持的 SRI 算法声明：{integrity}")

    if shasum:
        actual = hashlib.sha1(raw_bytes).hexdigest().lower()  # noqa: S324
        if not hmac.compare_digest(actual, shasum):
            raise AppError(400, "npm_integrity_mismatch", "npm tarball shasum 完整性校验失败")


async def _download_bounded_bytes(
    client: httpx.AsyncClient,
    url: str,
    *,
    resolve_hosts: bool,
    max_bytes: int = MAX_ARCHIVE_TOTAL_BYTES,
    allow_redirects: bool = True,
    url_error_code: str = "invalid_npm_tarball",
    fail_error_code: str = "npm_tarball_failed",
    too_large_code: str = "archive_total_too_large",
    label: str = "npm tarball",
) -> bytes:
    current_url = _validate_public_https_url(
        url, error_code=url_error_code, resolve_hosts=resolve_hosts
    )
    max_hops = 3 if allow_redirects else 1
    for _ in range(max_hops):
        async with client.stream("GET", current_url, follow_redirects=False) as resp:
            if resp.status_code in {301, 302, 303, 307, 308}:
                if not allow_redirects:
                    raise AppError(
                        502,
                        fail_error_code,
                        f"{label} 请求禁止重定向（HTTP {resp.status_code}）",
                    )
                loc = str(resp.headers.get("location") or "").strip()
                if not loc:
                    raise AppError(502, fail_error_code, f"{label} 重定向缺少 Location")
                current_url = _validate_public_https_url(
                    loc, error_code=url_error_code, resolve_hosts=resolve_hosts
                )
                continue
            if 300 <= resp.status_code < 400:
                raise AppError(
                    502,
                    fail_error_code,
                    f"{label} 返回未预期重定向状态（HTTP {resp.status_code}）",
                )
            if resp.status_code >= 400:
                raise AppError(
                    502,
                    fail_error_code,
                    f"下载 {label} 失败（HTTP {resp.status_code}）",
                )
            buf = bytearray()
            async for chunk in resp.aiter_bytes(_CHUNK_BYTES):
                if not chunk:
                    continue
                if len(buf) + len(chunk) > max_bytes:
                    raise AppError(400, too_large_code, f"{label} 下载体积超过上限")
                buf.extend(chunk)
            return bytes(buf)
    raise AppError(502, fail_error_code, f"{label} 重定向次数过多")


async def _install_from_npm(
    spec: str,
    target_dir: Path,
    *,
    registry_url: str = DEFAULT_NPM_REGISTRY,
    http_client: httpx.AsyncClient | None = None,
) -> tuple[str, str, str]:
    pkg_name, version = _parse_npm_spec(spec)
    encoded_pkg = quote(pkg_name, safe="@")
    reg = registry_url.rstrip("/")
    resolve_hosts = (
        bool(getattr(settings, "clone_resolve_hosts", True)) if http_client is None else False
    )
    meta_url = _validate_public_https_url(
        f"{reg}/{encoded_pkg}",
        error_code="invalid_npm_registry",
        resolve_hosts=resolve_hosts,
    )

    own_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=30.0)
    try:
        meta_bytes = await _download_bounded_bytes(
            client,
            meta_url,
            resolve_hosts=resolve_hosts,
            max_bytes=MAX_NPM_METADATA_BYTES,
            allow_redirects=False,
            url_error_code="invalid_npm_registry",
            fail_error_code="npm_metadata_failed",
            too_large_code="npm_metadata_too_large",
            label="npm 元数据",
        )
        try:
            meta = json.loads(meta_bytes.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise AppError(502, "npm_metadata_invalid", "npm 元数据格式非法") from exc
        if not isinstance(meta, dict):
            raise AppError(502, "npm_metadata_invalid", "npm 元数据格式非法")
        if version == "latest":
            dist_tags = meta.get("dist-tags") or {}
            resolved_ver = str(dist_tags.get("latest") or "")
        else:
            resolved_ver = version
        versions = meta.get("versions") or {}
        ver_obj = versions.get(resolved_ver)
        if not isinstance(ver_obj, dict):
            raise AppError(404, "npm_version_not_found", f"未找到 {pkg_name}@{resolved_ver}")
        dist = ver_obj.get("dist") or {}
        tarball_url = str(dist.get("tarball") or "").strip()
        tb_bytes = await _download_bounded_bytes(client, tarball_url, resolve_hosts=resolve_hosts)
        _verify_sri_or_shasum(tb_bytes, dist if isinstance(dist, dict) else {})
        _safe_extract_tar_bytes(tb_bytes, target_dir, strip_npm_root=True)
        return (
            str(ver_obj.get("name") or pkg_name),
            str(ver_obj.get("version") or resolved_ver),
            str(ver_obj.get("description") or "")[:300],
        )
    finally:
        if own_client:
            await client.aclose()


def _run_git_clone_sync(url: str, target_dir: Path) -> None:
    env = {**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_CONFIG_NOSYSTEM": "1"}
    hooks_null = "NUL" if os.name == "nt" else "/dev/null"
    try:
        proc = subprocess.run(
            [
                "git",
                "clone",
                "--depth",
                "1",
                "--single-branch",
                "--no-recurse-submodules",
                "-c",
                "core.symlinks=false",
                "-c",
                f"core.hooksPath={hooks_null}",
                "-c",
                "core.fsmonitor=false",
                "-c",
                "http.followRedirects=false",
                "-c",
                "protocol.file.allow=never",
                "-c",
                "protocol.http.allow=never",
                "-c",
                "protocol.ssh.allow=never",
                "-c",
                "protocol.ext.allow=never",
                "--",
                url,
                str(target_dir),
            ],
            capture_output=True,
            text=True,
            timeout=60,
            shell=False,
            env=env,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise AppError(504, "git_clone_timeout", "Git 克隆包超时（>60s）") from exc
    except FileNotFoundError as exc:
        raise AppError(
            503, "git_not_installed", "宿主机未安装 git 命令，无法从 Git 源安装包"
        ) from exc

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:300]
        raise AppError(502, "git_clone_failed", f"Git 克隆失败：{detail or proc.returncode}")

    # 删除 .git 元数据目录并扫描残留符号链接，确保只留下安全纯内容（兼容 Windows 只读文件）。
    git_meta = target_dir / ".git"
    if _is_link(git_meta):
        git_meta.unlink(missing_ok=True)
    elif git_meta.exists():
        _rmtree_force(git_meta)

    file_count = 0
    total_bytes = 0
    for root, dirs, files in os.walk(target_dir, followlinks=False):
        root_path = Path(root)
        for d in dirs:
            if _is_link(root_path / d):
                raise AppError(
                    400, "unsafe_package_symlink", f"Git 仓库包含非法的符号链接目录：{d}"
                )
        for fname in files:
            fpath = root_path / fname
            if _is_link(fpath):
                raise AppError(
                    400, "unsafe_package_symlink", f"Git 仓库包含非法的符号链接文件：{fname}"
                )
            file_count += 1
            if file_count > MAX_ARCHIVE_MEMBERS:
                raise AppError(400, "package_too_many_files", "Git 仓库文件数量超过上限")
            try:
                fsize = fpath.stat().st_size
            except OSError:
                fsize = 0
            if fsize > MAX_ARCHIVE_FILE_BYTES:
                raise AppError(400, "archive_file_too_large", f"Git 仓库单文件超限：{fname}")
            total_bytes += fsize
            if total_bytes > MAX_ARCHIVE_TOTAL_BYTES:
                raise AppError(400, "archive_total_too_large", "Git 仓库总大小超过上限")


async def _install_from_git(url: str, target_dir: Path) -> None:
    cleaned = str(url or "").strip()
    if cleaned.startswith("-"):
        raise AppError(400, "invalid_git_url", f"非法的 Git 仓库地址：{cleaned}")
    try:
        cleaned = validate_git_url(cleaned)
        assert_public_clone_host(
            cleaned,
            resolve_hosts=bool(getattr(settings, "clone_resolve_hosts", True)),
            private_allowlist=frozenset(getattr(settings, "clone_private_allowlist_set", ()) or ()),
        )
    except ValueError as exc:
        raise AppError(400, "invalid_git_url", f"非法的 Git 仓库地址：{exc}") from exc

    await asyncio.to_thread(_run_git_clone_sync, cleaned, target_dir)


async def install_package(
    workspace_root: Path,
    *,
    source: str,
    scope: PackageScope = "user",
    source_type: str | None = None,
    name: str | None = None,
    confirm_trusted: bool = False,
    allowed_local_roots: Sequence[Path] | None = None,
    user_dir: Path | None = None,
    npm_registry: str = DEFAULT_NPM_REGISTRY,
    http_client: httpx.AsyncClient | None = None,
) -> InstalledPackage:
    """从受限本地路径/归档、Git 或 npm 安装扩展与技能包。"""
    if not getattr(settings, "packages_install_enabled", False):
        raise AppError(
            403,
            "packages_install_disabled",
            "包安装功能默认关闭；请先在配置中显式启用 packages_install_enabled。",
        )

    resolved_ws = Path(workspace_root).resolve()
    if scope not in {"user", "project"}:
        raise AppError(400, "invalid_package_scope", f"非法包作用域：{scope}")
    if scope == "project" and not is_repo_exec_config_trusted(resolved_ws):
        raise AppError(
            403,
            "workspace_untrusted",
            "当前工作区尚未标记信任（TRUSTED），禁止安装项目级扩展包；请先授予工作区信任。",
        )

    detected_type = detect_source_type(source, source_type)
    if (scope == "user" or detected_type in {"git", "npm"}) and not confirm_trusted:
        raise AppError(
            403,
            "trust_confirmation_required",
            "安装用户级或远程（git/npm）扩展包需要显式确认信任（confirm_trusted=True），防止未经授权的扩展代码执行。",
        )

    raw_name = name or _infer_name_from_source(source, detected_type)
    pkg_name, dir_slug = _normalize_pkg_dir_name(raw_name)

    root = _scope_root(resolved_ws, scope, user_dir=user_dir)
    lock = _get_package_lock(scope, root)
    async with _acquire_package_lock_async(lock):
        root.mkdir(parents=True, exist_ok=True)
        _ensure_no_symlink_components(root)
        target_dir = _safe_resolve_within(root, dir_slug)
        if target_dir.exists() and _is_link(target_dir):
            raise AppError(400, "unsafe_package_symlink", f"拒绝覆盖符号链接包目录：{dir_slug}")
        staging_dir = Path(tempfile.mkdtemp(prefix=f".staging_{dir_slug}_", dir=str(root)))
        backup_dir: Path | None = None
        ver = ""
        desc = ""
        try:
            if detected_type == "local":
                src_path = _validate_local_package_source(source, resolved_ws, allowed_local_roots)
                if src_path.is_dir():
                    _copy_local_dir_safe(src_path, staging_dir)
                elif src_path.name.lower().endswith((".tar.gz", ".tgz", ".tar")):
                    if src_path.stat().st_size > MAX_ARCHIVE_TOTAL_BYTES:
                        raise AppError(400, "archive_total_too_large", "本地 tar 归档文件体积超限")
                    with src_path.open("rb") as fp:
                        _safe_extract_tar_stream(fp, staging_dir)
                elif src_path.name.lower().endswith(".zip"):
                    _safe_extract_zip_file(src_path, staging_dir)
                else:
                    raise AppError(
                        400, "unsupported_local_package", f"不支持的本地包格式：{src_path.name}"
                    )
                manifest_name, ver, desc = _read_manifest_info(staging_dir, pkg_name)
                pkg_name = manifest_name or pkg_name
            elif detected_type == "git":
                await _install_from_git(source, staging_dir)
                manifest_name, ver, desc = _read_manifest_info(staging_dir, pkg_name)
                pkg_name = manifest_name or pkg_name
            else:
                npm_name, ver, desc = await _install_from_npm(
                    source,
                    staging_dir,
                    registry_url=npm_registry,
                    http_client=http_client,
                )
                pkg_name = npm_name or pkg_name

            installed_at = _dt.datetime.now(_dt.timezone.utc).isoformat()
            meta_payload = {
                "name": pkg_name,
                "dir_name": dir_slug,
                "scope": scope,
                "source_type": detected_type,
                "source": str(source),
                "version": ver,
                "description": desc,
                "installed_at": installed_at,
                "trusted": bool(confirm_trusted or scope == "project"),
            }
            (staging_dir / ".codehive-meta.json").write_text(
                json.dumps(meta_payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )

            # 原子备份替换，避免先删后替失败导致旧包丢失。
            if target_dir.exists():
                backup_dir = Path(tempfile.mkdtemp(prefix=f".backup_{dir_slug}_", dir=str(root)))
                shutil.rmtree(backup_dir)
                target_dir.replace(backup_dir)
            try:
                staging_dir.replace(target_dir)
            except PermissionError:
                shutil.copytree(staging_dir, target_dir, dirs_exist_ok=True)
                shutil.rmtree(staging_dir, ignore_errors=True)
            except Exception:
                if backup_dir is not None and backup_dir.exists() and not target_dir.exists():
                    try:
                        backup_dir.replace(target_dir)
                    except OSError:
                        pass
                raise

            if backup_dir is not None and backup_dir.exists():
                shutil.rmtree(backup_dir, ignore_errors=True)

            return InstalledPackage(
                name=pkg_name,
                dir_name=dir_slug,
                scope=scope,
                source_type=detected_type,
                source=str(source),
                path=str(target_dir),
                version=ver,
                description=desc,
                installed_at=installed_at,
                has_extensions=(target_dir / "extensions").is_dir(),
                has_skills=(target_dir / "skills").is_dir(),
                trusted=bool(meta_payload["trusted"]),
            )
        finally:
            if staging_dir.exists():
                shutil.rmtree(staging_dir, ignore_errors=True)


def list_installed_packages(
    workspace_root: Path,
    *,
    user_dir: Path | None = None,
) -> list[InstalledPackage]:
    """列出用户级与当前工作区已安装的包（跳过任何符号链接目录）。"""
    resolved_ws = Path(workspace_root).resolve()
    ws_trusted = is_repo_exec_config_trusted(resolved_ws)
    results: list[InstalledPackage] = []

    for scope, root_dir, base_trusted in (
        ("user", Path(user_dir) if user_dir is not None else user_packages_dir(), True),
        ("project", project_packages_dir(resolved_ws), ws_trusted),
    ):
        if _is_link(root_dir.parent) or _is_link(root_dir) or not root_dir.is_dir():
            continue
        try:
            resolved_root = resolve_within(root_dir.parent, root_dir.name)
        except (PathEscapeError, OSError):
            continue
        for entry in sorted(resolved_root.iterdir(), key=lambda p: p.name.lower()):
            if _is_link(entry) or not entry.is_dir() or entry.name.startswith("."):
                continue
            try:
                resolved_entry = resolve_within(resolved_root, entry.name)
            except PathEscapeError:
                continue
            meta_file = resolved_entry / ".codehive-meta.json"
            meta: dict[str, Any] = {}
            if not _is_link(meta_file) and meta_file.is_file():
                try:
                    loaded = json.loads(meta_file.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        meta = loaded
                except Exception:
                    meta = {}
            manifest_name, ver, desc = _read_manifest_info(resolved_entry, entry.name)
            pkg_name = str(meta.get("name") or manifest_name or entry.name)
            src_type = str(meta.get("source_type") or "local")
            if src_type not in {"local", "git", "npm"}:
                src_type = "local"
            ext_sub = resolved_entry / "extensions"
            skill_sub = resolved_entry / "skills"
            pkg_trusted = base_trusted and bool(meta.get("trusted", True))
            results.append(
                InstalledPackage(
                    name=pkg_name,
                    dir_name=entry.name,
                    scope=scope,  # type: ignore[arg-type]
                    source_type=src_type,  # type: ignore[arg-type]
                    source=str(meta.get("source") or str(resolved_entry)),
                    path=str(resolved_entry),
                    version=str(meta.get("version") or ver),
                    description=str(meta.get("description") or desc),
                    installed_at=str(meta.get("installed_at") or ""),
                    has_extensions=(not _is_link(ext_sub) and ext_sub.is_dir()),
                    has_skills=(not _is_link(skill_sub) and skill_sub.is_dir()),
                    trusted=pkg_trusted,
                )
            )
    return results


def remove_package(
    workspace_root: Path,
    package_name: str,
    *,
    scope: PackageScope = "user",
    user_dir: Path | None = None,
) -> bool:
    """卸载指定作用域下已安装的包；返回是否实际删除。"""
    resolved_ws = Path(workspace_root).resolve()
    if scope not in {"user", "project"}:
        raise AppError(400, "invalid_package_scope", f"非法包作用域：{scope}")
    if scope == "project" and not is_repo_exec_config_trusted(resolved_ws):
        raise AppError(
            403,
            "workspace_untrusted",
            "当前工作区尚未标记信任（TRUSTED），禁止卸载项目级扩展包。",
        )

    root = _scope_root(resolved_ws, scope, user_dir=user_dir)
    lock = _get_package_lock(scope, root)
    with lock:
        if not root.is_dir():
            return False

        # 先按展示名/目录名反查（支持展示名含空格），再做目录名规范化直查。
        cleaned_query = str(package_name or "").strip().lower()
        matched = next(
            (
                pkg
                for pkg in list_installed_packages(resolved_ws, user_dir=user_dir)
                if pkg.scope == scope
                and (
                    pkg.name.strip().lower() == cleaned_query
                    or pkg.dir_name.lower() == cleaned_query
                )
            ),
            None,
        )
        if matched is not None:
            target = _safe_resolve_within(root, matched.dir_name)
        else:
            _, dir_slug = _normalize_pkg_dir_name(package_name)
            target = _safe_resolve_within(root, dir_slug)
            if not target.exists():
                return False

        if _is_link(target):
            raise AppError(400, "unsafe_package_symlink", "拒绝删除符号链接目录")
        _rmtree_force(target)
        return True


def discover_package_extension_dirs(
    workspace_root: Path,
    *,
    user_dir: Path | None = None,
) -> list[tuple[Literal["user", "project"], Path, bool]]:
    """返回所有已安装包内的 ``extensions/`` 目录及其信任状态（排除符号链接）。"""
    out: list[tuple[Literal["user", "project"], Path, bool]] = []
    for pkg in list_installed_packages(workspace_root, user_dir=user_dir):
        pkg_root = Path(pkg.path)
        ext_dir = pkg_root / "extensions"
        if _is_link(ext_dir) or not ext_dir.is_dir():
            continue
        resolved = _safe_resolve_within(pkg_root, "extensions")
        out.append((pkg.scope, resolved, pkg.trusted))
    return out


def discover_package_skill_dirs(
    workspace_root: Path,
    *,
    user_dir: Path | None = None,
) -> list[tuple[Path, str]]:
    """返回所有已信任已安装包内的 ``skills/`` 目录（供 ``SkillRegistry`` 扫描，排除符号链接）。"""
    out: list[tuple[Path, str]] = []
    for pkg in list_installed_packages(workspace_root, user_dir=user_dir):
        if not pkg.trusted:
            continue
        pkg_root = Path(pkg.path)
        skill_dir = pkg_root / "skills"
        if _is_link(skill_dir) or not skill_dir.is_dir():
            continue
        resolved = _safe_resolve_within(pkg_root, "skills")
        out.append((resolved, f"package:{pkg.scope}"))
    return out
