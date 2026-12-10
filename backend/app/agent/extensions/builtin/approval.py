"""审批分级判定与会话级同类放行规则引擎。

核心红线：
1. ``READ_ONLY`` 工具（含只读命令探测）免批；
2. ``DANGEROUS`` 命令与带未引号保护 shell 连接/管道符的复合命令，绝不允许会话级放行；
3. 带 ``require_approval=True`` 的外部 MCP 工具在任何模式（包括 ``auto``/``full``）下都逐次确认；
4. 写目录放行按工作区相对 POSIX 目录前缀严格校验，禁止父目录、兄弟同名 prefix 目录与路径穿越。
"""

from __future__ import annotations

import json
import os
import posixpath
import re
import shlex
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath
from typing import Any, Literal

from app.agent.sandbox.execution import (
    CommandRiskLevel,
    classify_command,
    is_auto_approvable_command,
)
from app.kb.patch import strip_code_fence

ApprovalScope = Literal["command_prefix", "write_dir", "tool"]

_COMMAND_TOOLS = frozenset({"bash", "run_command", "pwsh", "run_tests"})
_WRITE_TOOLS = frozenset({"write_file", "edit_file", "apply_patch"})
_ALWAYS_PER_CALL_TOOLS = frozenset({"run_codemode"})
_READ_ONLY_BUILTIN_TOOLS = frozenset(
    {
        "read_file",
        "search_code",
        "explore_code",
        "list_dir",
        "glob",
        "grep",
        "get_memory",
        "search_memory",
        "find_affected_tests",
        "lsp_definition",
        "lsp_references",
        "todo_write",
        "ask_user",
        "run_subagent",
        "list_skills",
        "read_skill",
        "web_fetch",
        "browser_open",
        "browser_screenshot",
        "browser_console",
        "browser_eval",
        "browser_interact",
        "browser_resize",
        "browser_close",
    }
)

_READ_ONLY_VERBS = frozenset(
    {
        "read",
        "get",
        "list",
        "search",
        "find",
        "describe",
        "inspect",
        "show",
        "fetch",
        "query",
        "view",
        "check",
        "status",
        "diff",
        "log",
    }
)
_WRITE_VERBS = frozenset(
    {
        "delete",
        "remove",
        "update",
        "write",
        "create",
        "edit",
        "put",
        "post",
        "patch",
        "exec",
        "run",
        "drop",
        "kill",
        "set",
        "apply",
    }
)

_MULTI_SUBCMD_RUNNERS = frozenset(
    {"npm", "pnpm", "yarn", "npx", "cargo", "go", "mvn", "git", "poetry", "pip", "pip3"}
)
_SHELL_WRAPPERS = frozenset({"sh", "bash", "zsh", "dash", "cmd", "powershell", "pwsh"})
_STAR_PATCH_HEADER_RE = re.compile(
    r"^\*\*\*\s+(?:Add|Update|Delete)\s+File:\s+(.+?)\s*$",
    re.MULTILINE,
)
_HUNK_COUNTS_RE = re.compile(r"^@@\s+-(\d+)(?:,(\d+))?\s+\+(\d+)(?:,(\d+))?\s+@@")


@dataclass(frozen=True, slots=True)
class ApprovalRule:
    """单条会话级同类自动放行规则。"""

    scope: ApprovalScope
    pattern: str
    label: str = ""
    created_at: float = field(default_factory=time.time)

    def to_dict(self) -> dict[str, Any]:
        return {
            "scope": self.scope,
            "pattern": self.pattern,
            "label": self.label or self.pattern,
            "created_at": self.created_at,
        }


def _parse_args(raw_args: str | dict[str, Any] | None) -> dict[str, Any] | None:
    if raw_args is None:
        return {}
    if isinstance(raw_args, dict):
        return raw_args
    if isinstance(raw_args, str):
        stripped = raw_args.strip()
        if not stripped:
            return {}
        try:
            parsed = json.loads(stripped)
        except json.JSONDecodeError:
            return None
        return parsed if isinstance(parsed, dict) else None
    return None


def _normalize_exe_token(token: str) -> str:
    cleaned = token.strip()
    while len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
        cleaned = cleaned[1:-1].strip()
    name = Path(cleaned.replace("\\", "/")).name.lower()
    for ext in (".exe", ".cmd", ".bat"):
        if name.endswith(ext) and len(name) > len(ext):
            name = name[: -len(ext)]
            break
    if re.fullmatch(r"python(?:\d+(?:\.\d+)?)?", name):
        return "python"
    return name


def _split_command_tokens(command: str | list[Any]) -> list[str] | None:
    if isinstance(command, list):
        tokens = [str(x).strip() for x in command if str(x).strip()]
        return tokens or None
    if isinstance(command, str):
        cleaned = command.strip()
        if not cleaned:
            return None
        try:
            tokens = shlex.split(cleaned, posix=(os.name != "nt"))
        except ValueError:
            return None
        return tokens or None
    return None


def _has_unsafe_shell_constructs(
    command: str | list[Any], tokens: list[str], *, shell: str | None = None
) -> bool:
    """检测任何不允许进入会话前缀放行的 shell 连接符或包装器。"""
    if classify_command(command, shell=shell) == CommandRiskLevel.DANGEROUS:
        return True
    if any(tok in {"&&", "||", "|", ";", ">", ">>", "<", "&"} for tok in tokens):
        return True
    if any("$(" in tok or "`" in tok for tok in tokens):
        return True
    if tokens and _normalize_exe_token(tokens[0]) in _SHELL_WRAPPERS:
        return True
    return False


def _derive_command_prefix(command: Any, *, shell: str | None = None) -> str | None:
    if command is None:
        return None
    if not isinstance(command, (str, list)):
        return None
    tokens = _split_command_tokens(command)
    if not tokens or _has_unsafe_shell_constructs(command, tokens, shell=shell):
        return None

    exe = _normalize_exe_token(tokens[0])
    rest = tokens[1:]

    if exe == "uv" and rest and rest[0].lower() == "run":
        sub_tokens = [tok for tok in rest[1:] if not tok.startswith("-")]
        if not sub_tokens:
            return None
        return f"uv run {_normalize_exe_token(sub_tokens[0])}"

    if exe == "python" and len(rest) >= 2 and rest[0] == "-m":
        mod = rest[1].strip()
        if not mod or mod.startswith("-"):
            return None
        return f"python -m {mod}"

    if exe in _MULTI_SUBCMD_RUNNERS:
        for tok in rest:
            if not tok.startswith("-"):
                return f"{exe} {tok.lower()}"
        return None

    return exe


def _normalize_rel_file(raw_path: str) -> str | None:
    cleaned = str(raw_path or "").strip()
    if not cleaned or "\x00" in cleaned:
        return None
    if cleaned.startswith(("/", "\\")):
        return None
    win = PureWindowsPath(cleaned)
    if win.drive or win.root or win.is_absolute():
        return None
    parts = [p for p in cleaned.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    return "/".join(parts)


def extract_write_paths(tool_name: str, args: dict[str, Any]) -> list[str] | None:
    """提取写工具涉及的所有合法相对文件路径；存在任意非法路径时返回 ``None``。"""
    if tool_name in {"write_file", "edit_file"}:
        rel = _normalize_rel_file(str(args.get("path") or ""))
        return [rel] if rel is not None else None

    if tool_name == "apply_patch":
        patch_text = strip_code_fence(str(args.get("patch") or args.get("diff") or ""))
        if not patch_text.strip():
            return None
        candidates: list[str] = []
        if "*** Begin Patch" in patch_text:
            for raw_line in patch_text.splitlines():
                if raw_line.startswith("*** Begin Patch"):
                    continue
                if raw_line.startswith("*** End Patch"):
                    break
                match = _STAR_PATCH_HEADER_RE.match(raw_line)
                if match:
                    item = match.group(1).strip().strip('"')
                    if item:
                        candidates.append(item)
            if not candidates:
                return None
        else:
            # 仅在非 hunk 正文行解析 unified diff 文件头（--- / +++），防止正文伪造路径或顶包绕过。
            in_hunk = False
            old_rem = 0
            new_rem = 0
            for raw_line in patch_text.splitlines():
                if in_hunk:
                    if raw_line.startswith("-"):
                        old_rem = max(0, old_rem - 1)
                    elif raw_line.startswith("+"):
                        new_rem = max(0, new_rem - 1)
                    elif raw_line.startswith(" ") or raw_line == "":
                        old_rem = max(0, old_rem - 1)
                        new_rem = max(0, new_rem - 1)
                    elif raw_line.startswith("\\"):
                        pass
                    else:
                        in_hunk = False
                    if in_hunk and old_rem == 0 and new_rem == 0:
                        in_hunk = False
                    if in_hunk:
                        continue
                if raw_line.startswith("@@"):
                    m_hunk = _HUNK_COUNTS_RE.match(raw_line)
                    if m_hunk:
                        old_rem = int(m_hunk.group(2)) if m_hunk.group(2) is not None else 1
                        new_rem = int(m_hunk.group(4)) if m_hunk.group(4) is not None else 1
                        in_hunk = old_rem > 0 or new_rem > 0
                    continue
                if raw_line.startswith(("--- ", "+++ ")):
                    item = raw_line[4:].split("\t", 1)[0].strip().strip('"')
                    if item.startswith(("a/", "b/")):
                        item = item[2:].strip('"')
                    if item and item != "/dev/null":
                        candidates.append(item)
        if not candidates:
            return None
        normalized: list[str] = []
        for item in candidates:
            rel = _normalize_rel_file(item)
            if rel is None:
                return None
            if rel not in normalized:
                normalized.append(rel)
        return normalized
    return None


def _parent_dir(rel_file: str) -> str:
    parent = posixpath.dirname(rel_file)
    return parent if parent else "."


def _common_parent_dir(parents: list[str]) -> str:
    if not parents:
        return "."
    if "." in parents:
        return "."
    split_parts = [p.split("/") for p in parents]
    prefix: list[str] = []
    for group in zip(*split_parts, strict=False):
        if len(set(group)) == 1:
            prefix.append(group[0])
        else:
            break
    return "/".join(prefix) if prefix else "."


def _dir_is_within(child_dir: str, allowed_dir: str) -> bool:
    if allowed_dir == ".":
        return True
    if child_dir == allowed_dir:
        return True
    return child_dir.startswith(allowed_dir + "/")


def derive_session_rule(
    tool_name: str, raw_args: str | dict[str, Any] | None
) -> ApprovalRule | None:
    """从工具名与参数推导出安全的会话级同类放行规则；不符合红线返回 ``None``。"""
    args = _parse_args(raw_args)
    if args is None:
        return None

    if tool_name in _ALWAYS_PER_CALL_TOOLS:
        return None

    if tool_name in _COMMAND_TOOLS:
        prefix = _derive_command_prefix(args.get("command"), shell=args.get("shell"))
        if prefix is None:
            return None
        return ApprovalRule(
            scope="command_prefix",
            pattern=prefix,
            label=f"命令前缀 {prefix}",
        )

    if tool_name in _WRITE_TOOLS:
        paths = extract_write_paths(tool_name, args)
        if not paths:
            return None
        parents = [_parent_dir(p) for p in paths]
        common = _common_parent_dir(parents)
        return ApprovalRule(
            scope="write_dir",
            pattern=common,
            label=f"目录 {common}/" if common != "." else "工作区目录",
        )

    if tool_name in _READ_ONLY_BUILTIN_TOOLS:
        return None

    return ApprovalRule(
        scope="tool",
        pattern=tool_name,
        label=f"工具 {tool_name}",
    )


class SessionApprovalRegistry:
    """进程内线程安全的会话级同类自动放行规则注册表。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rules: dict[str, list[ApprovalRule]] = {}

    def can_allow_session(self, tool_name: str, raw_args: str | dict[str, Any] | None) -> bool:
        return derive_session_rule(tool_name, raw_args) is not None

    def allow_for_session(
        self,
        conversation_id: str,
        tool_name: str,
        raw_args: str | dict[str, Any] | None,
    ) -> ApprovalRule | None:
        rule = derive_session_rule(tool_name, raw_args)
        if rule is None:
            return None
        cid = str(conversation_id or "")
        with self._lock:
            bucket = self._rules.setdefault(cid, [])
            for existing in bucket:
                if existing.scope == rule.scope and existing.pattern == rule.pattern:
                    return existing
            bucket.append(rule)
            return rule

    def is_allowed_in_session(
        self,
        conversation_id: str,
        tool_name: str,
        raw_args: str | dict[str, Any] | None,
    ) -> bool:
        cid = str(conversation_id or "")
        with self._lock:
            rules = list(self._rules.get(cid, ()))
        if not rules:
            return False

        args = _parse_args(raw_args)
        if args is None:
            return False

        if tool_name in _COMMAND_TOOLS:
            prefix = _derive_command_prefix(args.get("command"), shell=args.get("shell"))
            if prefix is None:
                return False
            return any(r.scope == "command_prefix" and r.pattern == prefix for r in rules)

        if tool_name in _WRITE_TOOLS:
            paths = extract_write_paths(tool_name, args)
            if not paths:
                return False
            parents = [_parent_dir(p) for p in paths]
            return any(
                r.scope == "write_dir" and all(_dir_is_within(p, r.pattern) for p in parents)
                for r in rules
            )

        return any(r.scope == "tool" and r.pattern == tool_name for r in rules)

    def list_rules(self, conversation_id: str) -> list[dict[str, Any]]:
        cid = str(conversation_id or "")
        with self._lock:
            return [r.to_dict() for r in self._rules.get(cid, ())]

    def clear(self, conversation_id: str | None = None) -> None:
        with self._lock:
            if conversation_id is None:
                self._rules.clear()
            else:
                self._rules.pop(str(conversation_id), None)


_SESSION_APPROVALS = SessionApprovalRegistry()


def get_session_approvals() -> SessionApprovalRegistry:
    return _SESSION_APPROVALS


def tool_is_read_only(name: str) -> bool:
    """启发式判断外部/MCP 工具名是否属于只读操作。"""
    short = name.split("__")[-1].lower()
    tokens = [tok for tok in re.split(r"[^a-z0-9]+", short) if tok]
    if any(tok in _WRITE_VERBS for tok in tokens):
        return False
    if any(tok in _READ_ONLY_VERBS for tok in tokens):
        return True
    return False


def mcp_approval_required(
    tool_name: str,
    mapping: Mapping[str, Any],
    approval_mode: str,
) -> bool:
    """判断外部 MCP 工具调用是否需要审批确认。"""
    entry = mapping.get(tool_name)
    if entry is None:
        return False
    server = entry[0] if isinstance(entry, tuple) and entry else entry
    if getattr(server, "require_approval", False):
        return True
    mode = str(approval_mode or "ask").strip().lower()
    if mode == "full":
        return False
    if mode == "auto":
        return not tool_is_read_only(tool_name)
    return True


def builtin_approval_required(
    tool_name: str,
    raw_args: str | dict[str, Any] | None,
    approval_mode: str,
    *,
    tool_read_only: bool | None = None,
    tool_is_builtin: bool | None = None,
) -> bool:
    """根据 ``ask / auto / full`` 权限模式判定内置及动态工具是否需要弹窗确认。"""
    mode = str(approval_mode or "ask").strip().lower()
    if mode == "full":
        return False

    if tool_name in _ALWAYS_PER_CALL_TOOLS:
        return mode in {"ask", "auto"}

    if tool_name in _READ_ONLY_BUILTIN_TOOLS:
        return False

    if tool_name in _WRITE_TOOLS:
        return mode == "ask"

    if tool_name in _COMMAND_TOOLS:
        args = _parse_args(raw_args)
        if args is None:
            return False
        cmd = args.get("command")
        if cmd is None:
            if tool_name == "run_tests":
                return mode == "ask"
            return False
        risk = classify_command(cmd, shell=args.get("shell"))
        if risk == CommandRiskLevel.READ_ONLY:
            return False
        if risk == CommandRiskLevel.DANGEROUS:
            if mode == "auto" and is_auto_approvable_command(cmd, shell=args.get("shell")):
                return False
            return True
        return mode == "ask"

    if tool_read_only is False and tool_is_builtin is False:
        return mode in {"ask", "auto"}

    return False


def needs_command_approval(approval_mode: str, command: str | list[str]) -> bool:
    """兼容旧签名的命令审批判断辅助函数。"""
    return builtin_approval_required("bash", {"command": command}, approval_mode)
