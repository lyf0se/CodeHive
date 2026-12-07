"""扩展与技能包管理器（#25）：支持本地目录/归档、Git 与 npm registry 安装/卸载/列表。

目录布局：
- 用户级包根目录：``~/.codehive/packages/<safe_name>``
- 项目级包根目录：``<trust_root>/.codehive/packages/<safe_name>``

安全防线：
1. 项目级安装与加载严格受 ``is_repo_exec_config_trusted`` 信任门约束；
2. 包名与安装目录强制通过 ``resolve_within`` 防路径穿越；
3. 归档解压（``.tar.gz`` / ``.tgz`` / ``.zip``）显式拒绝 ``..``、绝对路径、硬/软链接与超限炸弹；
4. Git 与 npm 来源采用白名单正则校验与参数隔离（``--`` + ``shell=False``），防止命令参数注入。
"""

from __future__ import annotations

import datetime as _dt
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote, urlsplit

import httpx

from app.core.errors import AppError
from app.core.security import is_repo_exec_config_trusted, resolve_within

PackageScope = Literal["user", "project"]
PackageSourceType = Literal["local", "git", "npm"]

_SAFE_PKG_NAME_RE = re.compile(r"^(?:@[a-zA-Z0-9][a-zA-Z0-9._-]*/)?[a-zA-Z0-9][a-zA-Z0-9._-]{0,63}$")
_SAFE_DIR_SLUG_RE = re.compile(r"^[a-zA-Z0-9][a-zA-Z0-9._-]{0,96}$")
_NPM_VERSION_RE = re.compile(r"^[a-zA-Z0-9._+-]{1,40}$")
_GIT_URL_RE = re.compile(r"^(?:https?://|ssh://|git@)[^\s\x00]+$", re.IGNORECASE)

MAX_ARCHIVE_MEMBERS = 500
MAX_ARCHIVE_FILE_BYTES = 10 * 1024 * 1024
MAX_ARCHIVE_TOTAL_BYTES = 32 * 1024 * 1024
DEFAULT_NPM_REGISTRY = "https://registry.npmjs.org"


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
            "path": self.path,
            "version": self.version,
            "description": self.description,
            "installed_at": self.installed_at,
            "has_extensions": self.has_extensions,
            "has_skills": self.has_skills,
            "trusted": self.trusted,
        }


def user_packages_dir() -> Path:
    """用户级包安装目录：``~/.codehive/packages``。"""
    return (Path.home() / ".codehive" / "packages").resolve()


def project_packages_dir(trust_root: Path) -> Path:
    """项目级包安装目录：``<trust_root>/.codehive/packages``。"""
    return (Path(trust_root).resolve() / ".codehive" / "packages").resolve()


def _scope_root(
    workspace_root: Path,
    scope: PackageScope,
    *,
    user_dir: Path | None = None,
) -> Path:
    if scope == "user":
        return (user_dir or user_packages_dir()).resolve()
    return project_packages_dir(workspace_root)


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
        # 去掉末尾可选版本号 @1.2.3（保留作用域前缀 @scope/name）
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
    # local path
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
    if src.startswith(("git@", "ssh://")) or src.endswith(".git") or src.startswith(("https://", "http://")):
        return "git"
    if src.startswith(("npm:",)):
        return "npm"
    candidate_path = Path(src).expanduser()
    if candidate_path.exists() or "/" not in src or src.startswith((".", "/", "~")) or (len(src) >= 2 and src[1] == ":"):
        if candidate_path.exists() or src.startswith((".", "/", "~")) or (len(src) >= 2 and src[1] == ":") or "\\" in src:
            return "local"
    return "npm"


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


def _safe_extract_tar_bytes(raw_bytes: bytes, dest_dir: Path, *, strip_npm_root: bool = False) -> None:
    """安全解压 ``.tar`` / ``.tar.gz`` / ``.tgz``，拦截 Tar Slip 与符号链接。"""
    dest_dir.mkdir(parents=True, exist_ok=True)
    total_size = 0
    try:
        tf = tarfile.open(fileobj=io.BytesIO(raw_bytes), mode="r:*")
    except tarfile.TarError as exc:
        raise AppError(400, "invalid_archive", f"无法解析 tar 归档：{exc}") from exc

    with tf:
        members = tf.getmembers()
        if len(members) > MAX_ARCHIVE_MEMBERS:
            raise AppError(400, "archive_too_many_files", "归档内文件数量超过上限")
        for member in members:
            if member.issym() or member.islnk() or member.ischr() or member.isblk() or member.isfifo():
                raise AppError(400, "unsafe_archive_entry", f"拒绝解压归档中的链接或设备文件：{member.name}")
            rel = _validate_archive_rel_path(member.name, strip_npm_root=strip_npm_root)
            if rel is None:
                continue
            target = resolve_within(dest_dir, rel.as_posix())
            if member.isdir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if not member.isfile():
                continue
            if member.size > MAX_ARCHIVE_FILE_BYTES:
                raise AppError(400, "archive_file_too_large", f"归档单文件超限：{member.name}")
            total_size += member.size
            if total_size > MAX_ARCHIVE_TOTAL_BYTES:
                raise AppError(400, "archive_total_too_large", "归档解压总体积超限")
            target.parent.mkdir(parents=True, exist_ok=True)
            fobj = tf.extractfile(member)
            if fobj is None:
                continue
            with fobj:
                target.write_bytes(fobj.read())


def _safe_extract_zip_file(zip_path: Path, dest_dir: Path) -> None:
    """安全解压 ``.zip``，拦截 Zip Slip 与符号链接条目。"""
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
            # external_attr 高 16 位为 Unix file mode；0120000 (0xA000) 为 symlink
            unix_mode = (info.external_attr >> 16) & 0o170000
            if unix_mode == 0o120000:
                raise AppError(400, "unsafe_archive_entry", f"拒绝解压 zip 符号链接：{info.filename}")
            rel = _validate_archive_rel_path(info.filename, strip_npm_root=False)
            if rel is None:
                continue
            target = resolve_within(dest_dir, rel.as_posix())
            if info.is_dir():
                target.mkdir(parents=True, exist_ok=True)
                continue
            if info.file_size > MAX_ARCHIVE_FILE_BYTES:
                raise AppError(400, "archive_file_too_large", f"归档单文件超限：{info.filename}")
            total_size += info.file_size
            if total_size > MAX_ARCHIVE_TOTAL_BYTES:
                raise AppError(400, "archive_total_too_large", "归档解压总体积超限")
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(zf.read(info.filename))


def _copy_local_dir_safe(src_dir: Path, dest_dir: Path) -> None:
    """安全复制本地包目录：跳过 ``.git`` / ``node_modules`` / 符号链接。"""
    resolved_src = src_dir.resolve()
    dest_dir.mkdir(parents=True, exist_ok=True)
    copied = 0
    for root, dirs, files in os.walk(resolved_src, followlinks=False):
        dirs[:] = [
            d
            for d in dirs
            if d not in {".git", "node_modules", "__pycache__", ".venv"}
            and not (Path(root) / d).is_symlink()
        ]
        rel_root = Path(root).relative_to(resolved_src)
        for fname in files:
            src_file = Path(root) / fname
            if src_file.is_symlink():
                raise AppError(400, "unsafe_package_symlink", f"拒绝复制符号链接文件：{fname}")
            copied += 1
            if copied > MAX_ARCHIVE_MEMBERS:
                raise AppError(400, "package_too_many_files", "本地包文件数量超过上限")
            rel_path = (rel_root / fname).as_posix()
            dst_file = resolve_within(dest_dir, rel_path)
            dst_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src_file, dst_file)


def _read_manifest_info(pkg_dir: Path, fallback_name: str) -> tuple[str, str, str]:
    """提取 ``codehive-package.json`` / ``package.json`` 中的 ``(name, version, description)``。"""
    for manifest_name in ("codehive-package.json", "package.json"):
        manifest_path = pkg_dir / manifest_name
        if not manifest_path.is_file():
            continue
        try:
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
    meta_url = f"{reg}/{encoded_pkg}"

    own_client = http_client is None
    client = http_client or httpx.AsyncClient(timeout=30.0)
    try:
        resp = await client.get(meta_url)
        if resp.status_code >= 400:
            raise AppError(
                502,
                "npm_metadata_failed",
                f"获取 npm 包元数据失败（HTTP {resp.status_code}）：{pkg_name}",
            )
        meta = resp.json()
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
        tarball_url = str(((ver_obj.get("dist") or {}).get("tarball")) or "").strip()
        parsed_tb = urlsplit(tarball_url)
        if parsed_tb.scheme.lower() not in {"https", "http"} or not parsed_tb.netloc:
            raise AppError(400, "invalid_npm_tarball", f"非法的 tarball 下载地址：{tarball_url}")
        tb_resp = await client.get(tarball_url)
        if tb_resp.status_code >= 400:
            raise AppError(
                502,
                "npm_tarball_failed",
                f"下载 npm tarball 失败（HTTP {tb_resp.status_code}）",
            )
        _safe_extract_tar_bytes(tb_resp.content, target_dir, strip_npm_root=True)
        return (
            str(ver_obj.get("name") or pkg_name),
            str(ver_obj.get("version") or resolved_ver),
            str(ver_obj.get("description") or "")[:300],
        )
    finally:
        if own_client:
            await client.aclose()


def _install_from_git(url: str, target_dir: Path) -> None:
    cleaned = str(url or "").strip()
    if cleaned.startswith("-") or not _GIT_URL_RE.match(cleaned):
        raise AppError(400, "invalid_git_url", f"非法的 Git 仓库地址：{cleaned}")
    # 严禁 shell=True，使用 -- 分隔参数避免命令行选项注入。
    proc = subprocess.run(
        ["git", "clone", "--depth", "1", "--", cleaned, str(target_dir)],
        capture_output=True,
        text=True,
        timeout=60,
        shell=False,
        check=False,
    )
    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()[:300]
        raise AppError(502, "git_clone_failed", f"Git 克隆失败：{detail or proc.returncode}")


async def install_package(
    workspace_root: Path,
    *,
    source: str,
    scope: PackageScope = "user",
    source_type: str | None = None,
    name: str | None = None,
    user_dir: Path | None = None,
    npm_registry: str = DEFAULT_NPM_REGISTRY,
    http_client: httpx.AsyncClient | None = None,
) -> InstalledPackage:
    """从本地路径/归档、Git 或 npm 安装扩展与技能包。"""
    resolved_ws = Path(workspace_root).resolve()
    if scope not in {"user", "project"}:
        raise AppError(400, "invalid_package_scope", f"非法包作用域：{scope}")
    if scope == "project" and not is_repo_exec_config_trusted(resolved_ws):
        raise AppError(
            403,
            "workspace_untrusted",
            "当前工作区尚未标记信任（TRUSTED），禁止安装项目级扩展包；请改用 user 作用域或先授予工作区信任。",
        )

    detected_type = detect_source_type(source, source_type)
    raw_name = name or _infer_name_from_source(source, detected_type)
    pkg_name, dir_slug = _normalize_pkg_dir_name(raw_name)

    root = _scope_root(resolved_ws, scope, user_dir=user_dir)
    root.mkdir(parents=True, exist_ok=True)
    target_dir = resolve_within(root, dir_slug)
    staging_dir = resolve_within(root, f".staging_{dir_slug}")
    if staging_dir.exists():
        shutil.rmtree(staging_dir, ignore_errors=True)

    ver = ""
    desc = ""
    try:
        if detected_type == "local":
            src_path = Path(source).expanduser().resolve()
            if not src_path.exists():
                raise AppError(404, "package_source_not_found", f"本地包来源不存在：{source}")
            if src_path.is_dir():
                _copy_local_dir_safe(src_path, staging_dir)
            elif src_path.name.lower().endswith((".tar.gz", ".tgz", ".tar")):
                _safe_extract_tar_bytes(src_path.read_bytes(), staging_dir)
            elif src_path.name.lower().endswith(".zip"):
                _safe_extract_zip_file(src_path, staging_dir)
            else:
                raise AppError(400, "unsupported_local_package", f"不支持的本地包格式：{src_path.name}")
            manifest_name, ver, desc = _read_manifest_info(staging_dir, pkg_name)
            pkg_name = manifest_name or pkg_name
        elif detected_type == "git":
            _install_from_git(source, staging_dir)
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

        if target_dir.exists():
            shutil.rmtree(target_dir)
        try:
            staging_dir.replace(target_dir)
        except PermissionError:
            shutil.copytree(staging_dir, target_dir, dirs_exist_ok=True)
            shutil.rmtree(staging_dir, ignore_errors=True)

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
        }
        (target_dir / ".codehive-meta.json").write_text(
            json.dumps(meta_payload, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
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
            trusted=True,
        )
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)


def list_installed_packages(
    workspace_root: Path,
    *,
    user_dir: Path | None = None,
) -> list[InstalledPackage]:
    """列出用户级与当前工作区已安装的包。"""
    resolved_ws = Path(workspace_root).resolve()
    ws_trusted = is_repo_exec_config_trusted(resolved_ws)
    results: list[InstalledPackage] = []

    for scope, root_dir, trusted in (
        ("user", (user_dir or user_packages_dir()).resolve(), True),
        ("project", project_packages_dir(resolved_ws), ws_trusted),
    ):
        if not root_dir.is_dir():
            continue
        for entry in sorted(root_dir.iterdir(), key=lambda p: p.name.lower()):
            if not entry.is_dir() or entry.name.startswith("."):
                continue
            meta_file = entry / ".codehive-meta.json"
            meta: dict[str, Any] = {}
            if meta_file.is_file():
                try:
                    loaded = json.loads(meta_file.read_text(encoding="utf-8"))
                    if isinstance(loaded, dict):
                        meta = loaded
                except Exception:
                    meta = {}
            manifest_name, ver, desc = _read_manifest_info(entry, entry.name)
            pkg_name = str(meta.get("name") or manifest_name or entry.name)
            src_type = str(meta.get("source_type") or "local")
            if src_type not in {"local", "git", "npm"}:
                src_type = "local"
            results.append(
                InstalledPackage(
                    name=pkg_name,
                    dir_name=entry.name,
                    scope=scope,  # type: ignore[arg-type]
                    source_type=src_type,  # type: ignore[arg-type]
                    source=str(meta.get("source") or str(entry)),
                    path=str(entry),
                    version=str(meta.get("version") or ver),
                    description=str(meta.get("description") or desc),
                    installed_at=str(meta.get("installed_at") or ""),
                    has_extensions=(entry / "extensions").is_dir(),
                    has_skills=(entry / "skills").is_dir(),
                    trusted=trusted,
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
    _, dir_slug = _normalize_pkg_dir_name(package_name)
    root = _scope_root(resolved_ws, scope, user_dir=user_dir)
    if not root.is_dir():
        return False
    target = resolve_within(root, dir_slug)
    if not target.exists():
        # 兼容按展示名（含 manifest name）反查目录
        matched = next(
            (
                pkg
                for pkg in list_installed_packages(resolved_ws, user_dir=user_dir)
                if pkg.scope == scope and pkg.name.lower() == package_name.strip().lower()
            ),
            None,
        )
        if matched is None:
            return False
        target = resolve_within(root, matched.dir_name)
    shutil.rmtree(target)
    return True


def discover_package_extension_dirs(
    workspace_root: Path,
    *,
    user_dir: Path | None = None,
) -> list[tuple[Literal["user", "project"], Path, bool]]:
    """返回所有已安装包内的 ``extensions/`` 目录及其信任状态。"""
    out: list[tuple[Literal["user", "project"], Path, bool]] = []
    for pkg in list_installed_packages(workspace_root, user_dir=user_dir):
        ext_dir = Path(pkg.path) / "extensions"
        if ext_dir.is_dir():
            out.append((pkg.scope, ext_dir.resolve(), pkg.trusted))
    return out


def discover_package_skill_dirs(
    workspace_root: Path,
    *,
    user_dir: Path | None = None,
) -> list[tuple[Path, str]]:
    """返回所有已信任已安装包内的 ``skills/`` 目录（供 ``SkillRegistry`` 扫描）。"""
    out: list[tuple[Path, str]] = []
    for pkg in list_installed_packages(workspace_root, user_dir=user_dir):
        if not pkg.trusted:
            continue
        skill_dir = Path(pkg.path) / "skills"
        if skill_dir.is_dir():
            out.append((skill_dir.resolve(), f"package:{pkg.scope}"))
    return out
