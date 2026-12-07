"""用户自定义动态扩展加载器与热重载管理器（#19）。

发现目录与安全边界：
1. 用户级扩展：``~/.codehive/extensions``（所有工作区可见）；
2. 项目级扩展：``<trust_root>/.codehive/extensions``（受仓库信任门约束，未写入
   ``.codehive/TRUSTED`` 且全局未开启 allow 时仅登记 ``blocked_untrusted``，绝不导入执行）；
3. 路径穿越与体积守卫：拒绝符号链接逃逸扩展目录，限制单文件 <= 512 KiB；
4. 热重载隔离：每次按文件内容摘要 + mtime 构造独立模块名，卸载旧归属后重载生效。
"""

from __future__ import annotations

import hashlib
import importlib.util
import inspect
import logging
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
from app.core.security import PathEscapeError, is_repo_exec_config_trusted, redact_secrets, resolve_within

logger = logging.getLogger(__name__)

MAX_EXTENSION_BYTES = 512 * 1024
ExtensionStatus = Literal["loaded", "error", "blocked_untrusted"]
ExtensionSource = Literal["user", "project"]

_LOADER_LOCK = threading.RLock()
_SNAPSHOTS: dict[str, list["ExtensionRecord"]] = {}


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


class _CallableExtension(Extension):
    """把模块级 ``setup(api)`` 函数包装为标准 ``Extension`` 对象。"""

    def __init__(self, *, name: str, setup_fn: Any) -> None:
        self.name = name
        self._setup_fn = setup_fn

    def setup(self, api: ExtensionAPI) -> None:
        self._setup_fn(api)


def user_extensions_dir() -> Path:
    """用户级动态扩展目录：``~/.codehive/extensions``。"""
    return (Path.home() / ".codehive" / "extensions").resolve()


def project_extensions_dir(trust_root: Path) -> Path:
    """项目级动态扩展目录：``<trust_root>/.codehive/extensions``。"""
    return (Path(trust_root).resolve() / ".codehive" / "extensions").resolve()


def _iter_extension_candidates(base_dir: Path) -> list[tuple[str, Path]]:
    """枚举合法候选入口（单层 ``*.py`` 或含 ``__init__.py`` 的包目录），拦截目录逃逸。"""
    if not base_dir.is_dir():
        return []
    items: list[tuple[str, Path]] = []
    try:
        entries = sorted(base_dir.iterdir(), key=lambda p: p.name.lower())
    except OSError:
        return []
    for entry in entries:
        if entry.name.startswith(("_", ".")):
            continue
        try:
            resolved_entry = resolve_within(base_dir, entry.name)
        except (PathEscapeError, ValueError):
            # 拒绝符号链接指向目录外的文件。
            items.append((entry.stem or entry.name, entry))
            continue
        if resolved_entry.is_file() and resolved_entry.suffix == ".py":
            items.append((resolved_entry.stem, resolved_entry))
        elif resolved_entry.is_dir():
            init_file = resolved_entry / "__init__.py"
            try:
                resolved_init = resolve_within(resolved_entry, "__init__.py")
            except (PathEscapeError, ValueError):
                items.append((resolved_entry.name, init_file))
                continue
            if resolved_init.is_file():
                items.append((resolved_entry.name, resolved_init))
    return items


def _import_extension_module(name: str, file_path: Path, mtime_ns: int, content_bytes: bytes) -> ModuleType:
    digest = hashlib.sha256(content_bytes).hexdigest()[:10]
    mod_name = f"codehive_dyn_ext_{re_safe(name)}_{mtime_ns}_{digest}"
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

    raise ValueError("extension module must define Extension subclass, create_extension(), or setup(api)")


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


def load_dynamic_extensions(
    trust_root: Path,
    *,
    user_dir: Path | None = None,
) -> tuple[list[LoadedDynamicExtension], list[ExtensionRecord]]:
    """发现并安全加载用户级与受信任项目级的全部动态扩展。"""
    resolved_root = Path(trust_root).resolve()
    if not settings.dynamic_extensions_enabled:
        with _LOADER_LOCK:
            _SNAPSHOTS[str(resolved_root)] = []
        return [], []

    loaded: list[LoadedDynamicExtension] = []
    records: list[ExtensionRecord] = []

    from app.agent.extensions.packages import discover_package_extension_dirs

    resolved_user_ext = (user_dir or user_extensions_dir()).resolve()
    # 当测试显式传入隔离 user_dir 时，同步探测其同级 packages/ 目录（不回落到真实 HOME）。
    pkg_user_dir = (resolved_user_ext.parent / "packages").resolve() if user_dir is not None else None
    dirs_to_scan: list[tuple[ExtensionSource, Path, bool]] = [
        ("user", resolved_user_ext, True),
        ("project", project_extensions_dir(resolved_root), is_repo_exec_config_trusted(resolved_root)),
    ]
    for pkg_scope, pkg_ext_dir, pkg_trusted in discover_package_extension_dirs(
        resolved_root,
        user_dir=pkg_user_dir,
    ):
        dirs_to_scan.append((pkg_scope, pkg_ext_dir, pkg_trusted))

    for source, base_dir, trusted in dirs_to_scan:
        for ext_name, entry_path in _iter_extension_candidates(base_dir):
            owner = f"{source}:{ext_name}"
            if not trusted:
                records.append(
                    ExtensionRecord(
                        name=ext_name,
                        path=str(entry_path),
                        source=source,
                        status="blocked_untrusted",
                        error="当前工作区尚未授予执行配置信任，已拒绝加载项目级动态扩展。",
                    )
                )
                continue

            try:
                rel_name = entry_path.relative_to(base_dir).as_posix()
                safe_path = resolve_within(base_dir, rel_name)
                stat = safe_path.stat()
                if stat.st_size > MAX_EXTENSION_BYTES:
                    raise ValueError(f"extension file exceeds {MAX_EXTENSION_BYTES // 1024} KiB limit")
                raw_bytes = safe_path.read_bytes()
                module = _import_extension_module(ext_name, safe_path, stat.st_mtime_ns, raw_bytes)
                ext = _resolve_extension_instance(module, ext_name)
                version = str(getattr(module, "__version__", "") or getattr(ext, "version", "") or "")
                desc = str(
                    getattr(module, "EXTENSION_DESCRIPTION", "")
                    or getattr(ext, "description", "")
                    or (inspect.getdoc(module) or "").splitlines()[0:1][0]
                    if (getattr(module, "EXTENSION_DESCRIPTION", "") or getattr(ext, "description", "") or inspect.getdoc(module))
                    else ""
                )[:200]
                tools, hook_names, commands = _probe_loaded_capabilities(
                    ext, owner=owner, source=source
                )
                rec = ExtensionRecord(
                    name=str(getattr(ext, "name", "") or ext_name),
                    path=str(safe_path),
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
                    )
                )
                records.append(rec)
            except Exception as exc:
                safe_err = redact_secrets(f"{type(exc).__name__}: {exc}")[:400]
                logger.warning("dynamic extension load failed (%s): %s", entry_path, safe_err)
                records.append(
                    ExtensionRecord(
                        name=ext_name,
                        path=str(entry_path),
                        source=source,
                        status="error",
                        error=safe_err,
                    )
                )

    with _LOADER_LOCK:
        _SNAPSHOTS[str(resolved_root)] = list(records)
    return loaded, records


def mount_dynamic_extensions(
    runner: ExtensionRunner,
    trust_root: Path,
    *,
    user_dir: Path | None = None,
) -> list[ExtensionRecord]:
    """安全挂载全部动态扩展到 ``runner``，单扩展失败自动隔离并保留状态记录。"""
    loaded_items, records = load_dynamic_extensions(trust_root, user_dir=user_dir)
    updated_records = list(records)
    idx_by_path = {rec.path: idx for idx, rec in enumerate(updated_records)}
    for item in loaded_items:
        try:
            runner.mount(item.extension, owner=item.owner, source=item.source)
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


def reload_workspace_extensions(
    trust_root: Path,
    *,
    user_dir: Path | None = None,
) -> tuple[list[LoadedDynamicExtension], list[ExtensionRecord]]:
    """清理 hooks 缓存并热重载工作区关联的全部动态扩展。"""
    hooks.clear_cache()
    return load_dynamic_extensions(trust_root, user_dir=user_dir)


def get_dynamic_extension_records(trust_root: Path) -> list[ExtensionRecord]:
    """读取最近一次扫描缓存；若尚未扫描则按当前信任态执行只读探测。"""
    key = str(Path(trust_root).resolve())
    with _LOADER_LOCK:
        cached = _SNAPSHOTS.get(key)
        if cached is not None:
            return list(cached)
    _, records = load_dynamic_extensions(Path(trust_root))
    return records


def registered_dynamic_commands(
    trust_root: Path,
    *,
    user_dir: Path | None = None,
) -> dict[str, RegisteredCommand]:
    """返回当前已加载动态扩展注册的全部自定义斜杠命令。"""
    reg = ToolRegistry()
    runner = ExtensionRunner(reg)
    mount_dynamic_extensions(runner, trust_root, user_dir=user_dir)
    return runner.api.commands()


async def execute_dynamic_command(
    trust_root: Path,
    command_name: str,
    args_text: str,
    *,
    workspace_id: str = "",
    conversation_id: str = "",
    user_dir: Path | None = None,
) -> tuple[bool, str]:
    """尝试执行动态扩展注册的斜杠命令；返回 ``(是否命中, 输出文本)``。"""
    cmd_key = str(command_name or "").strip().lstrip("/").lower()
    if not cmd_key:
        return False, ""
    reg = ToolRegistry()
    runner = ExtensionRunner(reg)
    mount_dynamic_extensions(runner, trust_root, user_dir=user_dir)
    cmd = runner.api.commands().get(cmd_key)
    if cmd is None:
        return False, ""
    ctx = ExtensionContext(
        workspace_root=Path(trust_root).resolve(),
        workspace_root_origin=Path(trust_root).resolve(),
        workspace_id=workspace_id,
        conversation_id=conversation_id,
        is_repo_trusted=is_repo_exec_config_trusted(trust_root),
    )
    res = cmd.handler(args_text, ctx)
    if inspect.isawaitable(res):
        res = await res
    return True, str(res if res is not None else f"命令 /{cmd.name} 已执行。")
