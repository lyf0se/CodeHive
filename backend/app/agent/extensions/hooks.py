"""Hooks：在工具调用前后执行工作区自带的脚本。

配置文件：`<workspace>/.codehive/hooks.json`（项目级）与
`~/.codehive/hooks.json`（全局，先执行项目级）。

```json
{
  "hooks": {
    "pre_tool": [
      {"matcher": "read_file,search_code", "command": "python .codehive/hooks/guard.py",
       "timeout": 10, "enabled": true}
    ],
    "post_tool": [
      {"matcher": "*", "command": "python .codehive/hooks/audit.py", "enabled": true}
    ]
  }
}
```

约定（对齐 Claude Code 的 hook 语义）：

- 事件：`pre_tool`、`post_tool`；`matcher` 用逗号分隔，支持 `*` 通配。
- 脚本从 stdin 读一行 JSON：`{event, tool, arguments, output?, workspace}`。
- 退出码 2 表示阻止这次工具调用（pre_tool），原因取 stdout/stderr；
  stdout 是 `{"decision": "block", "reason": "..."}` 时同样阻止。
- 退出码 0 时，stdout 的文本（或 JSON 里的 `context` / `note`）作为附注写回工具结果。
- 命令在工具调用时执行，超时默认 10s、最长 60s，输出截断 2,000 字符；
  环境变量已过滤 KEY/TOKEN/SECRET/PASSWORD/CREDENTIAL。
- 命中危险模式（`rm -rf`、`git push`、`curl | sh` 等）的命令一律跳过并记录附注，
  不在这里引入交互确认，避免 hook 阻塞工具循环。
- 单个 hook 必须显式写 `"enabled": true`；`hooks_enabled` 是全局总开关。
"""

from __future__ import annotations

import fnmatch
import json
import logging
import os
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core.config import settings
from app.core.security import is_repo_exec_config_trusted

logger = logging.getLogger(__name__)

MAX_OUTPUT_CHARS = 2000
DEFAULT_TIMEOUT = 10.0
MAX_TIMEOUT = 60.0
EVENTS = ("pre_tool", "post_tool")


@dataclass(slots=True)
class HookSpec:
    event: str
    matcher: str
    command: str
    timeout: float
    enabled: bool

    def matches(self, tool: str) -> bool:
        patterns = [item.strip().lower() for item in self.matcher.split(",") if item.strip()]
        if not patterns or "*" in patterns:
            return True
        target = tool.lower()
        return any(fnmatch.fnmatchcase(target, pattern) for pattern in patterns)


@dataclass(slots=True)
class HookOutcome:
    allowed: bool = True
    reason: str = ""
    notes: list[str] = field(default_factory=list)


@dataclass(slots=True)
class _CachedHooks:
    mtime: float
    hooks: list[HookSpec]


_CACHE: dict[str, _CachedHooks] = {}
_CACHE_LOCK = threading.RLock()


def clear_cache(root: Path | None = None) -> None:
    """清空已解析的 Hooks 缓存；传入 ``root`` 时仅清理该工作区条目，避免串扰其他工作区。"""
    with _CACHE_LOCK:
        if root is None:
            _CACHE.clear()
            return
        proj_prefix = str(Path(root).resolve() / ".codehive" / "hooks.json")
        norm_prefix = os.path.normcase(proj_prefix)
        for key in list(_CACHE.keys()):
            path_part = key.rsplit("::", 1)[0]
            if os.path.normcase(path_part) == norm_prefix:
                _CACHE.pop(key, None)


def hook_paths(root: Path) -> list[Path]:
    """hooks.json 搜索路径；仓库级文件受信任门控制（审计发现 7）。

    信任 = 全局 WORKSPACE_EXEC_CONFIG=allow，或该工作区已通过
    "信任此仓库执行配置"端点写入 `.codehive/TRUSTED` 标记。
    """
    paths: list[Path] = []
    if is_repo_exec_config_trusted(root):
        paths.append(root / ".codehive" / "hooks.json")
    paths.append(Path.home() / ".codehive" / "hooks.json")
    return paths


def _parse_specs(data: Any, event: str) -> list[HookSpec]:
    raw_items = ((data or {}).get("hooks") or {}).get(event) or []
    if not isinstance(raw_items, list):
        return []
    specs: list[HookSpec] = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        command = str(item.get("command") or "").strip()
        if not command:
            continue
        try:
            timeout = float(item.get("timeout") or DEFAULT_TIMEOUT)
        except (TypeError, ValueError):
            timeout = DEFAULT_TIMEOUT
        specs.append(
            HookSpec(
                event=event,
                matcher=str(item.get("matcher") or "*"),
                command=command,
                timeout=max(1.0, min(timeout, MAX_TIMEOUT)),
                enabled=bool(item.get("enabled")),
            )
        )
    return specs


def _load_file(path: Path, event: str) -> tuple[float, list[HookSpec]]:
    try:
        mtime = path.stat().st_mtime
    except OSError:
        return 0.0, []
    try:
        data = json.loads(path.read_text(encoding="utf-8", errors="replace"))
    except (OSError, json.JSONDecodeError):
        logger.warning("invalid hooks config: %s", path)
        return mtime, []
    return mtime, _parse_specs(data, event)


def load_hooks(root: Path, event: str) -> list[HookSpec]:
    if not settings.hooks_enabled:
        return []
    hooks: list[HookSpec] = []
    for path in hook_paths(root):
        key = f"{path}::{event}"
        try:
            mtime = path.stat().st_mtime
        except OSError:
            with _CACHE_LOCK:
                _CACHE.pop(key, None)
            continue
        with _CACHE_LOCK:
            cached = _CACHE.get(key)
        if cached is None or cached.mtime != mtime:
            _, specs = _load_file(path, event)
            cached = _CachedHooks(mtime=mtime, hooks=specs)
            with _CACHE_LOCK:
                _CACHE[key] = cached
        hooks.extend(cached.hooks)
    return [spec for spec in hooks if spec.enabled]


def _payload(event: str, tool: str, arguments: str, root: Path) -> str:
    payload: dict[str, Any] = {
        "event": event,
        "tool": tool,
        "arguments": arguments,
        "workspace": str(root),
    }
    return json.dumps(payload, ensure_ascii=False)


async def _run_spec(spec: HookSpec, stdin_data: str, root: Path) -> tuple[int, str]:
    from app.agent.sandbox.execution import ExecutionOrigin, ExecutionRequest, get_execution_service

    svc = get_execution_service()
    res = await svc.execute(
        ExecutionRequest(
            command=spec.command,
            cwd=root,
            origin=ExecutionOrigin.HOOK,
            timeout_s=spec.timeout,
            stdin=stdin_data,
        )
    )
    if not res.ok and res.returncode == -1 and "dangerous command pattern" in res.stderr:
        return -1, "危险命令，已跳过"
    text = (res.stdout + (("\n" + res.stderr) if res.stderr else "")).strip()
    return res.returncode, text[:MAX_OUTPUT_CHARS]


def _blocked(text: str) -> str:
    """返回阻止原因；空串表示不阻止。"""
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return ""
    if not isinstance(data, dict):
        return ""
    if data.get("block") or data.get("decision") == "block":
        return str(data.get("reason") or "hook blocked the tool call")[:300]
    return ""


def _note(text: str) -> str:
    try:
        data = json.loads(text)
    except json.JSONDecodeError:
        return text.strip()
    if isinstance(data, dict):
        return str(data.get("context") or data.get("note") or "").strip()
    return text.strip()


async def pre_tool(root: Path, tool: str, arguments: str) -> HookOutcome:
    outcome = HookOutcome()
    for spec in load_hooks(root, "pre_tool"):
        if not spec.matches(tool):
            continue
        code, text = await _run_spec(spec, _payload("pre_tool", tool, arguments, root), root)
        if code == -1:
            outcome.notes.append(f"{spec.command}: {text}")
            continue
        reason = _blocked(text)
        if code == 2 or reason:
            outcome.allowed = False
            outcome.reason = reason or text or "hook blocked the tool call"
            return outcome
        note = _note(text)
        if note:
            outcome.notes.append(note[:500])
    return outcome


async def post_tool(root: Path, tool: str, arguments: str, output: dict[str, Any]) -> HookOutcome:
    outcome = HookOutcome()
    for spec in load_hooks(root, "post_tool"):
        if not spec.matches(tool):
            continue
        payload = json.loads(_payload("post_tool", tool, arguments, root))
        payload["output"] = output
        code, text = await _run_spec(spec, json.dumps(payload, ensure_ascii=False), root)
        if code == -1:
            outcome.notes.append(f"{spec.command}: {text}")
            continue
        if code == 2:
            outcome.notes.append(f"hook 失败：{text or spec.command}")
            continue
        note = _note(text)
        if note:
            outcome.notes.append(note[:500])
    return outcome


def has_hooks(root: Path) -> bool:
    return any(load_hooks(root, event) for event in EVENTS)
