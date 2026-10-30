"""MCP 服务器配置：读取工作区根目录的 `.mcp.json`（Claude Code 同名约定）。

为了安全，只有同时满足以下条件的服务器才会被启动：

- 应用设置 `mcp_enabled` 打开（默认打开）；
- 该服务器在 `.mcp.json` 里显式写了 `"enabled": true`。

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
    command: str
    args: list[str] = field(default_factory=list)
    env: dict[str, str] = field(default_factory=dict)
    enabled: bool = False


def load_servers(root: Path) -> list[MCPServer]:
    config_path = root / ".mcp.json"
    if not config_path.is_file():
        return []
    try:
        data = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.warning("invalid .mcp.json: %s", exc)
        return []

    servers: list[MCPServer] = []
    for name, config in (data.get("mcpServers") or {}).items():
        if not isinstance(config, dict):
            continue
        command = str(config.get("command") or "").strip()
        if not command:
            # 目前只支持 stdio 服务器；url 形式的 HTTP/SSE 传输后续再加
            continue
        args = [str(item) for item in (config.get("args") or [])]
        env = {
            str(key): str(value)
            for key, value in (config.get("env") or {}).items()
            if str(key).strip()
        }
        servers.append(
            MCPServer(
                name=str(name),
                command=command,
                args=args,
                env=env,
                enabled=bool(config.get("enabled", False)),
            )
        )
    return servers
