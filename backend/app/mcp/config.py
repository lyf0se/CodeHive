"""MCP 服务器配置。

默认读取的位置（先出现的优先，同名的后面的文件不会覆盖）：

1. `<workspace>/.agent/mcp.json`
2. `<workspace>/.codehive/mcp.json`
3. `~/.codehive/mcp.json`
4. `<workspace>/.mcp.json`（兼容 Claude Code 的约定，最后兜底）

为了安全，只有同时满足以下条件的服务器才会被启动：

- 应用设置 `mcp_enabled` 打开（默认打开）；
- 该服务器显式写了 `"enabled": true`。

默认不执行仓库自带的命令，避免克隆一个仓库就被跑任意进程。
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from pathlib import Path

logger = logging.getLogger(__name__)


@dataclass(slots=True)
class MCPServer:
    name: str
    command: str = ""
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    url: str = ""
    enabled: bool = False
    require_approval: bool = True

    @property
    def transport(self) -> str:
        return "http" if self.url else "stdio"


def _config_files(root: Path) -> list[Path]:
    from app.core.security import is_repo_exec_config_trusted

    home = Path.home()
    files: list[Path] = []
    # 仓库级 MCP 配置受信任门控制（审计发现 8）：deny 时克隆进来的
    # .codehive/mcp.json / .mcp.json 不会启动任何进程；工作区被用户标记
    # 信任（.codehive/TRUSTED）后恢复加载。
    if is_repo_exec_config_trusted(root):
        files.append(root / ".codehive" / "mcp.json")
        files.append(root / ".agents" / "mcp.json")
    files.append(home / ".codehive" / "mcp.json")
    files.append(home / ".agents" / "mcp.json")
    if is_repo_exec_config_trusted(root):
        files.append(root / ".mcp.json")
    return files


def _read_config(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("invalid MCP config %s: %s", path, exc)
        return {}
    return data if isinstance(data, dict) else {}


def load_servers(root: Path) -> list[MCPServer]:
    servers: dict[str, MCPServer] = {}
    for path in _config_files(root):
        data = _read_config(path)
        for name, config in (data.get("mcpServers") or {}).items():
            name = str(name)
            if not isinstance(config, dict) or name in servers:
                continue
            command = str(config.get("command") or "").strip()
            url = str(config.get("url") or "").strip()
            if not command and not url:
                # 目前支持 stdio（command）和 Streamable HTTP（url）两种
                continue
            servers[name] = MCPServer(
                name=name,
                command=command,
                args=[str(item) for item in (config.get("args") or [])],
                env={
                    str(key): str(value)
                    for key, value in (config.get("env") or {}).items()
                    if str(key).strip()
                },
                url=url,
                enabled=bool(config.get("enabled", False)),
                require_approval=bool(config.get("requireApproval", True)),
            )
    return list(servers.values())


def project_config_path(root: Path) -> Path:
    return root / ".codehive" / "mcp.json"


def save_server(
    root: Path,
    server: MCPServer,
    *,
    overwrite: bool = False,
    require_approval: bool = True,
) -> Path:
    """把服务器写入项目级 `.codehive/mcp.json`（同名需 overwrite）。"""
    path = project_config_path(root)
    data = _read_config(path)
    servers = data.setdefault("mcpServers", {})
    if not isinstance(servers, dict):
        servers = {}
        data["mcpServers"] = servers
    if server.name in servers and not overwrite:
        raise FileExistsError(f"MCP 服务器已存在：{server.name}")
    entry: dict[str, object] = {}
    if server.url:
        entry["url"] = server.url
    if server.command:
        entry["command"] = server.command
        if server.args:
            entry["args"] = server.args
    if server.env:
        entry["env"] = server.env
    entry["enabled"] = bool(server.enabled)
    entry["requireApproval"] = bool(require_approval)
    servers[server.name] = entry
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def update_server(
    root: Path,
    name: str,
    *,
    command: str | None = None,
    args: list[str] | None = None,
    env: dict[str, str] | None = None,
    url: str | None = None,
    enabled: bool | None = None,
    require_approval: bool | None = None,
) -> Path:
    """局部更新项目级服务器；未提供的字段保持原值，env 传 None 表示保留。"""
    path = project_config_path(root)
    data = _read_config(path)
    servers = data.get("mcpServers") or {}
    entry = servers.get(name)
    if not isinstance(entry, dict):
        raise KeyError(f"MCP 服务器不存在：{name}")
    if command is not None:
        entry["command"] = command
    if args is not None:
        entry["args"] = args
    if url is not None:
        entry["url"] = url
    if env is not None:
        entry["env"] = env
    if enabled is not None:
        entry["enabled"] = bool(enabled)
    if require_approval is not None:
        entry["requireApproval"] = bool(require_approval)
    if not str(entry.get("command") or "").strip() and not str(entry.get("url") or "").strip():
        raise ValueError("command 或 url 至少保留一个")
    servers[name] = entry
    data["mcpServers"] = servers
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path


def remove_server(root: Path, name: str) -> Path:
    path = project_config_path(root)
    data = _read_config(path)
    servers = data.get("mcpServers") or {}
    if name in servers:
        servers.pop(name)
        data["mcpServers"] = servers
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    return path
