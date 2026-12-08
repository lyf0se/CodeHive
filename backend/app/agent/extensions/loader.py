"""用户自定义动态扩展加载器与热重载管理器（#19）。

发现目录与安全边界：
1. 用户级扩展：``~/.codehive/extensions``（所有工作区可见）；
2. 项目级扩展：``<trust_root>/.codehive/extensions``（受仓库信任门约束，未写入
   ``.codehive/TRUSTED`` 且全局未开启 allow 时仅登记 ``blocked_untrusted``，绝不导入执行）；
3. 路径穿越与体积守卫：拒绝符号链接逃逸扩展目录，限制单文件 <= 512 KiB；
4. 热重载隔离：每次按文件内容摘要 + mtime 构造独立模块名，卸载旧归属后重载生效。
"""

from __future__ import annotations

import ast
import asyncio
import hashlib
import importlib.util
import inspect
import logging
import os
import sys
import threading
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any, Literal

from app.agent.extensions import hooks
from app.agent.extensions.api import Extension, ExtensionAPI, ExtensionContext, RegisteredCommand
from app.agent.extensions.runner import ExtensionRunner
from app.agent.tools.base import ToolRegistry
from app.core.config import settings
from app.core.security import (
    PathEscapeError,
    is_repo_exec_config_trusted,
    redact_secrets,
    resolve_within,
)
from app.skills.prompts import _is_link

logger = logging.getLogger(__name__)

MAX_EXTENSION_BYTES = 512 * 1024
ExtensionStatus = Literal["loaded", "error", "blocked_untrusted", "pending"]
ExtensionSource = Literal["user", "project"]

_LOADER_LOCK = threading.RLock()
_SNAPSHOTS: dict[str, list["ExtensionRecord"]] = {}
_LOADED_MODULES_BY_ROOT: dict[str, set[str]] = {}


@dataclass(frozen=True, slots=True)
class ExtensionRecord:
    """单个动态扩展的加载状态、来源、暴露工具/命令与错误快照。"""

    name: str
    path: str
    source: ExtensionSource
    status: ExtensionStatus
    version: str = ""
    description: str = ""
    error: str = ""
    tools: tuple[str, ...] = ()
    hooks: tuple[str, ...] = ()
    commands: tuple[str, ...] = ()
    mtime_ns: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "path": self.path,
            "source": self.source,
            "status": self.status,
            "version": self.version,
            "description": self.description,
            "error": self.error,
            "tools": list(self.tools),
            "hooks": list(self.hooks),
            "commands": list(self.commands),
        }


@dataclass(slots=True)
class LoadedDynamicExtension:
    """可直接挂载到 ``ExtensionRunner`` 的已加载动态扩展包装。"""

    owner: str
    source: ExtensionSource
    extension: Extension
    record: ExtensionRecord
    module_name: str = ""


class _CallableExtension(Extension):
    """把模块级 ``setup(api)`` 函数包装为标准 ``Extension`` 对象。"""

    def __init__(self, *, name: str, setup_fn: Any) -> None:
        self.name = name
        self._setup_fn = setup_fn

    def setup(self, api: ExtensionAPI) -> None:
        self._setup_fn(api)


def user_extensions_dir() -> Path:
    """用户级动态扩展目录：``~/.codehive/extensions``。"""
    return Path.home() / ".codehive" / "extensions"


def project_extensions_dir(trust_root: Path) -> Path:
    """项目级动态扩展目录：``<trust_root>/.codehive/extensions``。"""
    return Path(trust_root) / ".codehive" / "extensions"


def _sanitize_display_path(
    target_path: Path,
    *,
    trust_root: Path,
    user_dir: Path,
) -> str:
    """将宿主机绝对路径脱敏为工作区相对路径或 ``~/.codehive/...`` 展示路径。"""
    raw_str = str(target_path)
    for base, prefix in (
        (trust_root, ""),
        (user_dir, "~/.codehive/extensions/"),
        (user_dir.parent, "~/.codehive/"),
        (Path.home(), "~/"),
    ):
        try:
            rel = target_path.relative_to(base).as_posix()
            return f"{prefix}{rel}" if prefix else rel
        except ValueError:
            pass
        try:
            rel = target_path.resolve().relative_to(base.resolve()).as_posix()
            return f"{prefix}{rel}" if prefix else rel
        except (OSError, ValueError):
            pass
    return Path(raw_str).name


def _has_dir_symlink(base_dir: Path, *, boundary: Path | None = None) -> bool:
    """检测扩展根目录及其 `.codehive` / `packages` 父级是否为符号链接或 Windows Junction。"""
    checks: list[Path] = [base_dir]
    if base_dir.parent.name == ".codehive":
        checks.append(base_dir.parent)
    elif (
        base_dir.parent.parent.name == "packages"
        and base_dir.parent.parent.parent.name == ".codehive"
    ):
        checks.extend(
            [
                base_dir.parent,
                base_dir.parent.parent,
                base_dir.parent.parent.parent,
            ]
        )
    if boundary is not None:
        cur = base_dir
        boundary_norm = os.path.normcase(str(boundary))
        while os.path.normcase(str(cur)) != boundary_norm and cur != cur.parent:
            if cur not in checks:
                checks.append(cur)
            cur = cur.parent
    return any(_is_link(p) for p in checks if p.exists() or _is_link(p))


def _validate_package_tree(pkg_dir: Path) -> None:
    """递归校验扩展包目录下无符号链接、Junction 或路径逃逸子模块。"""
    for dirpath, dirnames, filenames in os.walk(pkg_dir, followlinks=False):
        cur = Path(dirpath)
        for dname in dirnames:
            sub = cur / dname
            if _is_link(sub):
                raise PathEscapeError(f"symlink or junction forbidden inside package: {sub.name}")
            resolve_within(pkg_dir, sub.relative_to(pkg_dir))
        for fname in filenames:
            fpath = cur / fname
            if _is_link(fpath):
                raise PathEscapeError(f"symlink forbidden inside package: {fpath.name}")
            resolve_within(pkg_dir, fpath.relative_to(pkg_dir))


def _iter_extension_candidates(
    base_dir: Path,
    *,
    boundary: Path | None = None,
) -> list[tuple[str, Path, str | None]]:
    """枚举合法候选入口（单层 ``*.py`` 或含 ``__init__.py`` 的包目录），拦截链接与逃逸。"""
    if _has_dir_symlink(base_dir, boundary=boundary):
        return [
            (
                base_dir.name or "extensions",
                base_dir,
                "extension directory symlink or junction is forbidden",
            )
        ]
    if boundary is not None and base_dir.exists():
        try:
            rel = base_dir.relative_to(boundary)
            resolve_within(boundary, rel)
        except (PathEscapeError, ValueError) as exc:
            return [(base_dir.name or "extensions", base_dir, str(exc))]
    if not base_dir.is_dir():
        return []
    resolved_base = base_dir.resolve()
    items: list[tuple[str, Path, str | None]] = []
    try:
        entries = sorted(resolved_base.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    for entry in entries:
        if entry.name.startswith(("_", ".")):
            continue
        if _is_link(entry):
            items.append(
                (entry.stem or entry.name, entry, "symlink or junction extension is forbidden")
            )
            continue
        try:
            resolved_entry = resolve_within(resolved_base, entry.name)
        except (PathEscapeError, ValueError) as exc:
            items.append((entry.stem or entry.name, entry, str(exc)))
            continue
        if resolved_entry.is_file() and resolved_entry.suffix == ".py":
            items.append((resolved_entry.stem, resolved_entry, None))
        elif resolved_entry.is_dir():
            init_file = resolved_entry / "__init__.py"
            if _is_link(init_file):
                items.append((resolved_entry.name, init_file, "symlink package entry is forbidden"))
                continue
            try:
                resolved_init = resolve_within(resolved_entry, "__init__.py")
            except (PathEscapeError, ValueError) as exc:
                items.append((resolved_entry.name, init_file, str(exc)))
                continue
            if resolved_init.is_file():
                try:
                    _validate_package_tree(resolved_entry)
                except (PathEscapeError, ValueError) as exc:
                    items.append((resolved_entry.name, resolved_init, str(exc)))
                    continue
                items.append((resolved_entry.name, resolved_init, None))
    return items


def _import_extension_module(
    name: str, file_path: Path, mtime_ns: int, content_bytes: bytes
) -> ModuleType:
    digest = hashlib.sha256(content_bytes).hexdigest()[:10]
    path_tag = hashlib.sha256(str(file_path).encode("utf-8")).hexdigest()[:6]
    mod_name = f"codehive_dyn_ext_{re_safe(name)}_{path_tag}_{mtime_ns}_{digest}"
    spec = importlib.util.spec_from_file_location(mod_name, str(file_path))
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot create module spec for {file_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = module
    try:
        spec.loader.exec_module(module)
    except Exception:
        sys.modules.pop(mod_name, None)
        raise
    return module


def _extract_module_description(module: ModuleType, ext: Extension) -> str:
    """安全提取扩展描述文本，避免空文档换行切片越界。"""
    raw = (
        getattr(module, "EXTENSION_DESCRIPTION", "")
        or getattr(ext, "description", "")
        or inspect.getdoc(module)
        or ""
    )
    first_line = str(raw).splitlines()[0].strip() if str(raw).strip() else ""
    return first_line[:200]


def _extract_ast_metadata(source_text: str, fallback_name: str) -> tuple[str, str, str]:
    """纯静态解析扩展文件 AST（不执行任何代码），提取扩展名、版本与描述。"""
    tree = ast.parse(source_text)
    ext_name = fallback_name
    version = ""
    description = ""
    for node in tree.body:
        if (
            isinstance(node, ast.Assign)
            and isinstance(node.value, ast.Constant)
            and isinstance(node.value.value, str)
        ):
            val = node.value.value.strip()
            for target in node.targets:
                if isinstance(target, ast.Name):
                    if target.id == "EXTENSION_NAME" and val:
                        ext_name = val
                    elif target.id == "__version__":
                        version = val
                    elif target.id == "EXTENSION_DESCRIPTION" and val:
                        description = val
    if not description:
        doc = ast.get_docstring(tree) or ""
        if doc.strip():
            description = doc.strip().splitlines()[0].strip()
    return ext_name, version[:64], description[:200]


def re_safe(raw: str) -> str:
    return "".join(ch if (ch.isalnum() or ch == "_") else "_" for ch in raw) or "ext"


def _resolve_extension_instance(module: ModuleType, fallback_name: str) -> Extension:
    ext_obj = getattr(module, "extension", None)
    if isinstance(ext_obj, Extension):
        return ext_obj

    factory = getattr(module, "create_extension", None)
    if callable(factory):
        created = factory()
        if isinstance(created, Extension):
            return created
        raise TypeError("create_extension() must return an Extension instance")

    for attr in vars(module).values():
        if (
            inspect.isclass(attr)
            and issubclass(attr, Extension)
            and attr is not Extension
            and attr.__module__ == module.__name__
        ):
            return attr()

    setup_fn = getattr(module, "setup", None)
    if callable(setup_fn):
        ext_name = str(getattr(module, "EXTENSION_NAME", "") or fallback_name).strip()
        return _CallableExtension(name=ext_name, setup_fn=setup_fn)

    raise ValueError(
        "extension module must define Extension subclass, create_extension(), or setup(api)"
    )


def _probe_loaded_capabilities(
    ext: Extension, *, owner: str, source: ExtensionSource
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """在隔离空注册表预挂载一次以校验安全契约并采集工具/钩子/命令清单。"""
    probe_reg = ToolRegistry()
    probe_api = ExtensionAPI(probe_reg)
    with probe_api.scoped(owner, source=source):
        ext.setup(probe_api)
    tools = tuple(sorted(probe_reg.names()))
    hook_names = tuple(
        sorted(
            f"{hook}:{h_name}"
            for hook in ("before_agent_start", "context", "tool_call", "tool_result", "turn_end")
            for h_name, _fn in probe_api.handlers_for(hook)  # type: ignore[arg-type]
        )
    )
    commands = tuple(sorted(probe_api.commands().keys()))
    return tools, hook_names, commands


def _collect_mounted_capabilities(
    api: ExtensionAPI,
    owner: str,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[str, ...]]:
    """从已完成真实挂载的 ``ExtensionAPI`` 中采集指定 ``owner`` 暴露的清单，避免二次 setup。"""
    tools = tuple(
        sorted(name for name, item_owner in api._tool_owners.items() if item_owner == owner)
    )
    hook_names = tuple(
        sorted(
            f"{hook}:{h_name}"
            for hook in ("before_agent_start", "context", "tool_call", "tool_result", "turn_end")
            for (h_name, _fn), item_owner in zip(
                api._handlers.get(hook, ()),  # type: ignore[arg-type]
                api._handler_owners.get(hook, ()),  # type: ignore[arg-type]
                strict=False,
            )
            if item_owner == owner
        )
    )
    commands = tuple(sorted(name for name, cmd in api._commands.items() if cmd.owner == owner))
    return tools, hook_names, commands


def _resolve_scan_roots(
    trust_root: Path,
    *,
    user_dir: Path | None = None,
) -> tuple[Path, Path, list[tuple[ExtensionSource, Path, bool, Path | None]]]:
    resolved_root = Path(trust_root).resolve()
    from app.agent.extensions.packages import discover_package_extension_dirs

    raw_user_ext = Path(user_dir) if user_dir is not None else user_extensions_dir()
    pkg_user_dir = (raw_user_ext.parent / "packages") if user_dir is not None else None
    dirs_to_scan: list[tuple[ExtensionSource, Path, bool, Path | None]] = [
        ("user", raw_user_ext, True, None),
        (
            "project",
            project_extensions_dir(resolved_root),
            is_repo_exec_config_trusted(resolved_root),
            resolved_root,
        ),
    ]
    for pkg_scope, pkg_ext_dir, pkg_trusted in discover_package_extension_dirs(
        resolved_root,
        user_dir=pkg_user_dir,
    ):
        dirs_to_scan.append(
            (pkg_scope, pkg_ext_dir, pkg_trusted, resolved_root if pkg_scope == "project" else None)
        )
    return resolved_root, raw_user_ext, dirs_to_scan


def scan_dynamic_extension_records(
    trust_root: Path,
    *,
    user_dir: Path | None = None,
) -> list[ExtensionRecord]:
    """纯只读静态扫描动态扩展元数据（绝不导入或执行任何 Python 扩展代码）。"""
    resolved_root = Path(trust_root).resolve()
    if not settings.dynamic_extensions_enabled:
        return []
    resolved_root, resolved_user_ext, dirs_to_scan = _resolve_scan_roots(
        resolved_root, user_dir=user_dir
    )
    records: list[ExtensionRecord] = []
    for source, base_dir, trusted, boundary in dirs_to_scan:
        for ext_name, entry_path, reject_reason in _iter_extension_candidates(
            base_dir, boundary=boundary
        ):
            disp_path = _sanitize_display_path(
                entry_path, trust_root=resolved_root, user_dir=resolved_user_ext
            )
            if reject_reason:
                records.append(
                    ExtensionRecord(
                        name=ext_name,
                        path=disp_path,
                        source=source,
                        status="error",
                        error=redact_secrets(reject_reason)[:400],
                    )
                )
                continue
            if not trusted:
                records.append(
                    ExtensionRecord(
                        name=ext_name,
                        path=disp_path,
                        source=source,
                        status="blocked_untrusted",
                        error="当前工作区尚未授予执行配置信任，已拒绝加载项目级动态扩展。",
                    )
                )
                continue
            try:
                resolved_base = base_dir.resolve()
                rel_name = entry_path.relative_to(resolved_base).as_posix()
                safe_path = resolve_within(resolved_base, rel_name)
                stat_res = safe_path.stat()
                if stat_res.st_size > MAX_EXTENSION_BYTES:
                    raise ValueError(
                        f"extension file exceeds {MAX_EXTENSION_BYTES // 1024} KiB limit"
                    )
                raw_text = safe_path.read_text(encoding="utf-8")
                parsed_name, version, desc = _extract_ast_metadata(raw_text, ext_name)
                records.append(
                    ExtensionRecord(
                        name=parsed_name,
                        path=_sanitize_display_path(
                            safe_path, trust_root=resolved_root, user_dir=resolved_user_ext
                        ),
                        source=source,
                        status="pending",
                        version=version,
                        description=desc,
                        mtime_ns=stat_res.st_mtime_ns,
                    )
                )
            except Exception as exc:
                records.append(
                    ExtensionRecord(
                        name=ext_name,
                        path=disp_path,
                        source=source,
                        status="error",
                        error=redact_secrets(f"{type(exc).__name__}: {exc}")[:400],
                    )
                )
    return records


def load_dynamic_extensions(
    trust_root: Path,
    *,
    user_dir: Path | None = None,
    probe: bool = True,
) -> tuple[list[LoadedDynamicExtension], list[ExtensionRecord]]:
    """发现并安全加载用户级与受信任项目级的全部动态扩展。"""
    resolved_root = Path(trust_root).resolve()
    if not settings.dynamic_extensions_enabled:
        with _LOADER_LOCK:
            _SNAPSHOTS[str(resolved_root)] = []
        return [], []

    loaded: list[LoadedDynamicExtension] = []
    records: list[ExtensionRecord] = []
    loaded_mod_names: set[str] = set()

    resolved_root, resolved_user_ext, dirs_to_scan = _resolve_scan_roots(
        resolved_root, user_dir=user_dir
    )

    for source, base_dir, trusted, boundary in dirs_to_scan:
        for ext_name, entry_path, reject_reason in _iter_extension_candidates(
            base_dir, boundary=boundary
        ):
            disp_path = _sanitize_display_path(
                entry_path, trust_root=resolved_root, user_dir=resolved_user_ext
            )
            if reject_reason:
                records.append(
                    ExtensionRecord(
                        name=ext_name,
                        path=disp_path,
                        source=source,
                        status="error",
                        error=redact_secrets(reject_reason)[:400],
                    )
                )
                continue
            if not trusted:
                records.append(
                    ExtensionRecord(
                        name=ext_name,
                        path=disp_path,
                        source=source,
                        status="blocked_untrusted",
                        error="当前工作区尚未授予执行配置信任，已拒绝加载项目级动态扩展。",
                    )
                )
                continue

            try:
                resolved_base = base_dir.resolve()
                rel_name = entry_path.relative_to(resolved_base).as_posix()
                safe_path = resolve_within(resolved_base, rel_name)
                stat = safe_path.stat()
                if stat.st_size > MAX_EXTENSION_BYTES:
                    raise ValueError(
                        f"extension file exceeds {MAX_EXTENSION_BYTES // 1024} KiB limit"
                    )
                raw_bytes = safe_path.read_bytes()
                path_hash = hashlib.sha256(str(safe_path).encode("utf-8")).hexdigest()[:8]
                owner = f"{source}:{ext_name}:{path_hash}"
                module = _import_extension_module(ext_name, safe_path, stat.st_mtime_ns, raw_bytes)
                loaded_mod_names.add(module.__name__)
                ext = _resolve_extension_instance(module, ext_name)
                version = str(
                    getattr(module, "__version__", "") or getattr(ext, "version", "") or ""
                )
                desc = _extract_module_description(module, ext)
                if probe:
                    tools, hook_names, commands = _probe_loaded_capabilities(
                        ext, owner=owner, source=source
                    )
                else:
                    tools, hook_names, commands = (), (), ()
                clean_path = _sanitize_display_path(
                    safe_path, trust_root=resolved_root, user_dir=resolved_user_ext
                )
                rec = ExtensionRecord(
                    name=str(getattr(ext, "name", "") or ext_name),
                    path=clean_path,
                    source=source,
                    status="loaded",
                    version=version,
                    description=desc,
                    tools=tools,
                    hooks=hook_names,
                    commands=commands,
                    mtime_ns=stat.st_mtime_ns,
                )
                loaded.append(
                    LoadedDynamicExtension(
                        owner=owner,
                        source=source,
                        extension=ext,
                        record=rec,
                        module_name=module.__name__,
                    )
                )
                records.append(rec)
            except Exception as exc:
                safe_err = redact_secrets(f"{type(exc).__name__}: {exc}")[:400]
                logger.warning("dynamic extension load failed (%s): %s", disp_path, safe_err)
                records.append(
                    ExtensionRecord(
                        name=ext_name,
                        path=disp_path,
                        source=source,
                        status="error",
                        error=safe_err,
                    )
                )

    root_key = str(resolved_root)
    with _LOADER_LOCK:
        _SNAPSHOTS[root_key] = list(records)
        _LOADED_MODULES_BY_ROOT.setdefault(root_key, set()).update(loaded_mod_names)
    return loaded, records


def mount_dynamic_extensions(
    runner: ExtensionRunner,
    trust_root: Path,
    *,
    user_dir: Path | None = None,
) -> list[ExtensionRecord]:
    """安全挂载全部动态扩展到 ``runner``，单扩展失败自动隔离并保留状态记录。"""
    loaded_items, records = load_dynamic_extensions(trust_root, user_dir=user_dir, probe=False)
    updated_records = list(records)
    idx_by_path = {rec.path: idx for idx, rec in enumerate(updated_records)}
    for item in loaded_items:
        try:
            runner.mount(
                item.extension,
                owner=item.owner,
                source=item.source,
                module_name=item.module_name,
            )
            tools, hook_names, commands = _collect_mounted_capabilities(runner.api, item.owner)
            rec_idx = idx_by_path.get(item.record.path)
            if rec_idx is not None:
                prev = updated_records[rec_idx]
                updated_records[rec_idx] = ExtensionRecord(
                    name=prev.name,
                    path=prev.path,
                    source=prev.source,
                    status=prev.status,
                    version=prev.version,
                    description=prev.description,
                    error=prev.error,
                    tools=tools,
                    hooks=hook_names,
                    commands=commands,
                    mtime_ns=prev.mtime_ns,
                )
        except Exception as exc:
            safe_err = redact_secrets(f"{type(exc).__name__}: {exc}")[:400]
            logger.warning("mount dynamic extension failed (%s): %s", item.owner, safe_err)
            rec_idx = idx_by_path.get(item.record.path)
            if rec_idx is not None:
                prev = updated_records[rec_idx]
                updated_records[rec_idx] = ExtensionRecord(
                    name=prev.name,
                    path=prev.path,
                    source=prev.source,
                    status="error",
                    version=prev.version,
                    description=prev.description,
                    error=safe_err,
                )
    with _LOADER_LOCK:
        _SNAPSHOTS[str(Path(trust_root).resolve())] = list(updated_records)
    return updated_records


def reset_workspace_before_reload(trust_root: Path) -> None:
    """清理目标工作区关联的 hooks 缓存与旧动态模块引用。"""
    resolved_root = Path(trust_root).resolve()
    root_key = str(resolved_root)
    hooks.clear_cache(root=resolved_root)
    with _LOADER_LOCK:
        old_mods = _LOADED_MODULES_BY_ROOT.pop(root_key, set())
        for mod_name in old_mods:
            sys.modules.pop(mod_name, None)


def reload_workspace_extensions(
    trust_root: Path,
    *,
    user_dir: Path | None = None,
    probe: bool = True,
) -> tuple[list[LoadedDynamicExtension], list[ExtensionRecord]]:
    """清理目标工作区 hooks 缓存及旧动态模块并热重载动态扩展。"""
    with _LOADER_LOCK:
        reset_workspace_before_reload(trust_root)
        return load_dynamic_extensions(trust_root, user_dir=user_dir, probe=probe)


def get_dynamic_extension_records(trust_root: Path) -> list[ExtensionRecord]:
    """返回最近一次加载快照；尚未加载时执行纯只读静态扫描（绝不执行扩展代码）。"""
    key = str(Path(trust_root).resolve())
    with _LOADER_LOCK:
        cached = _SNAPSHOTS.get(key)
        if cached is not None:
            return list(cached)
    return scan_dynamic_extension_records(Path(trust_root))


def _has_candidate_extension_roots(
    trust_root: Path,
    *,
    user_dir: Path | None = None,
) -> bool:
    if not settings.dynamic_extensions_enabled:
        return False
    resolved_root = Path(trust_root).resolve()
    _, _, dirs_to_scan = _resolve_scan_roots(resolved_root, user_dir=user_dir)
    return any(
        trusted and (base_dir.is_dir() or _is_link(base_dir))
        for _src, base_dir, trusted, _boundary in dirs_to_scan
    )


def registered_dynamic_commands(
    trust_root: Path,
    *,
    user_dir: Path | None = None,
) -> dict[str, RegisteredCommand]:
    """返回当前已加载动态扩展注册的全部自定义斜杠命令。"""
    if not _has_candidate_extension_roots(trust_root, user_dir=user_dir):
        return {}
    reg = ToolRegistry()
    runner = ExtensionRunner(reg)
    try:
        mount_dynamic_extensions(runner, trust_root, user_dir=user_dir)
        return runner.api.commands()
    finally:
        runner.unload_dynamic()


async def execute_dynamic_command(
    trust_root: Path,
    command_name: str,
    args_text: str,
    *,
    workspace_id: str = "",
    conversation_id: str = "",
    user_dir: Path | None = None,
    ui_events: list[dict[str, Any]] | None = None,
) -> tuple[bool, str]:
    """尝试执行动态扩展注册的斜杠命令；返回 ``(是否命中, 输出文本)``。"""
    cmd_key = str(command_name or "").strip().lstrip("/").lower()
    if not cmd_key:
        return False, ""
    if not _has_candidate_extension_roots(trust_root, user_dir=user_dir):
        return False, ""
    reg = ToolRegistry()
    runner = ExtensionRunner(reg)
    try:
        await asyncio.to_thread(mount_dynamic_extensions, runner, trust_root, user_dir=user_dir)
        cmd = runner.api.commands().get(cmd_key)
        if cmd is None:
            return False, ""

        def _emit_event(ev_name: str, ev_payload: dict[str, Any]) -> None:
            if ui_events is not None and ev_name == "ui_slot" and isinstance(ev_payload, dict):
                ui_events.append(dict(ev_payload))

        resolved_root = Path(trust_root).resolve()
        ctx = ExtensionContext(
            workspace_root=resolved_root,
            workspace_root_origin=resolved_root,
            workspace_id=workspace_id,
            conversation_id=conversation_id,
            is_repo_trusted=is_repo_exec_config_trusted(resolved_root),
            emit_event=_emit_event if ui_events is not None else None,
        )
        res = cmd.handler(args_text, ctx)
        if inspect.isawaitable(res):
            res = await res
        return True, str(res if res is not None else f"命令 /{cmd.name} 已执行。")
    finally:
        runner.unload_dynamic()
