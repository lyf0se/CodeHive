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
    home = Path.home()
    return [
        root / ".codehive" / "mcp.json",
        root / ".agents" / "mcp.json",
        home / ".codehive" / "mcp.json",
        home / ".agents" / "mcp.json",
        root / ".mcp.json",
    ]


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
