"""全局 + 项目级 ``settings.json`` 分层合并（审计 #15）。

- 全局：``~/.codehive/settings.json``（用户所有，始终加载）；
- 项目：``<workspace>/.codehive/settings.json``（仅当仓库执行配置受信任时加载，
  与 hooks / mcp / skills / 指令文件共用同一信任门；Worktree 会话可用
  ``trust_root`` 指定主仓根做信任判定）；
- 合并：JSON 对象递归深合并，项目值覆盖全局；数组与标量整体替换；
- 容错：缺失、非法 JSON、非对象、超限或读取失败只记录诊断并跳过，不阻断启动。

当前消费方是分层指令：``instructions.files`` 可追加额外指令文件（相对工作区
根，越界与敏感路径会被忽略）。后续功能可复用 :func:`load_layered_settings`
读取同一份合并结果。
"""

from __future__ import annotations

import json
import os
import stat
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.security import PathEscapeError, is_repo_exec_config_trusted, resolve_within

SETTINGS_NAME = "settings.json"
CONFIG_DIR_NAME = ".codehive"
MAX_SETTINGS_BYTES = 256 * 1024
_MAX_MERGE_DEPTH = 32


@dataclass(frozen=True, slots=True)
class SettingsSource:
    """一个配置文件来源及其加载结果（诊断用）。"""

    scope: str  # global | project
    path: str
    loaded: bool
    error: str = ""


@dataclass(slots=True)
class LayeredSettings:
    """全局 + 项目 settings 合并后的有效配置。"""

    data: dict[str, Any] = field(default_factory=dict)
    sources: list[SettingsSource] = field(default_factory=list)
    project_trusted: bool = False

    @property
    def errors(self) -> list[str]:
        return [item.error for item in self.sources if item.error]


def global_settings_path() -> Path:
    return Path.home() / CONFIG_DIR_NAME / SETTINGS_NAME


def _is_link(path: Path) -> bool:
    """识别 symlink 与 Windows junction（后者 is_symlink() 为 False）。"""
    if path.is_symlink():
        return True
    if os.name == "nt":
        try:
            return bool(path.lstat().st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
        except (OSError, AttributeError):
            return False
    return False


def project_settings_path(root: str | Path) -> Path:
    return Path(root) / CONFIG_DIR_NAME / SETTINGS_NAME


def deep_merge(base: Mapping[str, Any], overrides: Mapping[str, Any]) -> dict[str, Any]:
    """递归合并 JSON 对象：``overrides`` 覆盖 ``base``，嵌套对象逐层合并。"""
    return _merge_dicts(dict(base), dict(overrides), depth=0)


def _merge_dicts(base: dict[str, Any], overrides: dict[str, Any], *, depth: int) -> dict[str, Any]:
    if depth >= _MAX_MERGE_DEPTH:
        # 病态深嵌套直接以覆盖值为准，避免无限递归。
        return dict(overrides)
    merged = dict(base)
    for key, value in overrides.items():
        current = merged.get(key)
        if isinstance(current, Mapping) and isinstance(value, Mapping):
            merged[key] = _merge_dicts(dict(current), dict(value), depth=depth + 1)
        else:
            merged[key] = value
    return merged


def _load_json_object(path: Path) -> tuple[dict[str, Any] | None, str]:
    """读取一个 JSON 对象；任何异常都转成诊断字符串，不向外抛。"""
    try:
        if not path.is_file():
            return None, ""
        size = path.stat().st_size
        if size > MAX_SETTINGS_BYTES:
            return None, f"{path}: 文件超过 {MAX_SETTINGS_BYTES} 字节，已忽略"
        raw = path.read_text(encoding="utf-8", errors="replace")
        payload = json.loads(raw)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError) as exc:
        return None, f"{path}: {type(exc).__name__}: {exc}"
    if not isinstance(payload, dict):
        return None, f"{path}: 顶层必须是 JSON 对象"
    return payload, ""


def load_layered_settings(
    root: str | Path, *, trust_root: str | Path | None = None
) -> LayeredSettings:
    """加载并合并全局/项目 settings；未信任工作区的项目配置完全不读取。

    ``trust_root`` 仅用于信任判定（Worktree 会话传主仓根，否则 worktree 路径
    无法命中信任标记）；项目 settings 的读取路径始终基于 ``root``。
    """
    root_path = Path(root)
    trust_path = Path(trust_root) if trust_root is not None else root_path
    project_trusted = is_repo_exec_config_trusted(trust_path)
    result = LayeredSettings(project_trusted=project_trusted)

    global_path = global_settings_path()
    # 全局配置目录本身若是 symlink/junction，可能整体指向敏感目录，直接跳过（R3-4）。
    if _is_link(global_path.parent):
        result.sources.append(
            SettingsSource(
                scope="global",
                path=str(global_path),
                loaded=False,
                error=f"{global_path.parent}: 全局配置目录是符号链接，已忽略",
            )
        )
    else:
        global_data, global_error = _load_json_object(global_path)
        result.sources.append(
            SettingsSource(
                scope="global",
                path=str(global_path),
                loaded=global_data is not None,
                error=global_error,
            )
        )
        if global_data is not None:
            result.data = deep_merge(result.data, global_data)

    project_path = project_settings_path(root_path)
    if not project_trusted:
        # 信任边界：未信任仓库的 settings.json 与 hooks/mcp/skills 一样不生效。
        result.sources.append(
            SettingsSource(
                scope="project",
                path=str(project_path),
                loaded=False,
                error="",
            )
        )
        return result

    try:
        # 解析符号链接后再校验边界，防止 .codehive/settings.json 指向工作区外。
        project_path = resolve_within(root_path, project_path)
    except (PathEscapeError, OSError, ValueError) as exc:
        result.sources.append(
            SettingsSource(
                scope="project",
                path=str(project_path),
                loaded=False,
                error=f"{project_path}: {type(exc).__name__}: {exc}",
            )
        )
        return result

    project_data, project_error = _load_json_object(project_path)
    result.sources.append(
        SettingsSource(
            scope="project",
            path=str(project_path),
            loaded=project_data is not None,
            error=project_error,
        )
    )
    if project_data is not None:
        result.data = deep_merge(result.data, project_data)
    return result
