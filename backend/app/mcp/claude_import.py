"""把 Claude Code 的 MCP 配置导入到本项目。

来源：`~/.claude.json` 的全局 `mcpServers`，以及 `projects[<workspace>].mcpServers`。
只复制 command / args / env / url 字段，其余内容忽略；导入的服务器默认 `enabled: true`。
"""

from __future__ import annotations

import json
import logging
import os
from pathlib import Path

logger = logging.getLogger(__name__)

CLAUDE_CONFIG = Path.home() / ".claude.json"
COPIED_KEYS = ("command", "args", "env", "url", "headers")


def _load_claude_config() -> dict:
    if not CLAUDE_CONFIG.is_file():
        return {}
    try:
        data = json.loads(CLAUDE_CONFIG.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("cannot read %s: %s", CLAUDE_CONFIG, exc)
        return {}
    return data if isinstance(data, dict) else {}


def _project_entry(data: dict, workspace_root: Path) -> dict:
    projects = data.get("projects") or {}
    target = os.path.normcase(str(workspace_root.resolve()))
    for key, config in projects.items():
        if not isinstance(config, dict):
            continue
        try:
            candidate = os.path.normcase(str(Path(key).resolve()))
        except OSError:
            candidate = os.path.normcase(key)
        if candidate == target:
            return config
    return {}


def claude_servers(workspace_root: Path) -> dict[str, dict]:
    """项目级覆盖全局；返回可用的 MCP 服务器定义。"""
    data = _load_claude_config()
    if not data:
        return {}
    merged: dict[str, dict] = {}
    for source in (
        data.get("mcpServers") or {},
        _project_entry(data, workspace_root).get("mcpServers") or {},
    ):
        for name, config in source.items():
            if isinstance(config, dict):
                merged[str(name)] = config
    return {
        name: {key: config[key] for key in COPIED_KEYS if key in config}
        for name, config in merged.items()
        if config.get("command") or config.get("url")
    }


def import_servers(workspace_root: Path) -> tuple[Path, list[str]]:
    """把 Claude 的服务器合并进 `.codehive/mcp.json`，返回文件路径与新增项。"""
    servers = claude_servers(workspace_root)
    path = workspace_root / ".codehive" / "mcp.json"
    if not servers:
        return path, []

    existing: dict = {"mcpServers": {}}
    if path.is_file():
        try:
            existing = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            existing = {"mcpServers": {}}
    if not isinstance(existing, dict):
        existing = {"mcpServers": {}}
    entries = existing.get("mcpServers")
    if not isinstance(entries, dict):
        entries = {}
        existing["mcpServers"] = entries

    added: list[str] = []
    for name, config in servers.items():
        if name in entries:
            continue
        entries[name] = {**config, "enabled": True}
        added.append(name)

    if added:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(existing, indent=2, ensure_ascii=False), encoding="utf-8"
        )
    return path, added
