"""会话级同类审批规则与白名单注册表（Phase 3）。

当用户对某次非高危工具调用选择「本会话放行同类操作」时，本模块负责：
1. 从 `(tool_name, arguments)` 推导范围受控的会话白名单规则 `ApprovalRule`
   （`command_prefix` / `write_dir` / `tool`）；
2. 对高危红线命令（`CommandRiskLevel.DANGEROUS`）或无法安全解析的请求
   **永远禁止**推导会话规则、**永远禁止**自动放行（fail-closed）；
3. 以线程安全（`threading.RLock`）的内存注册表维护每个 `conversation_id`
   的已授权规则集合。
"""

from __future__ import annotations

import json
import posixpath
import re
import threading
import time
from dataclasses import dataclass
from pathlib import PurePosixPath
from typing import Any, Literal

from app.harness.execution import (
    CommandRiskLevel,
    _executable_name,
    _has_operator_token,
    _has_unquoted_shell_operators,
    classify_command,
    normalize_command,
)

ApprovalScope = Literal["command_prefix", "write_dir", "tool"]

_COMMAND_TOOLS = frozenset({"run_command", "run_tests", "pwsh"})
_WRITE_TOOLS = frozenset({"edit_file", "write_file", "apply_patch"})
_PYTHON_BIN_RE = re.compile(r"^python(?:\d+(?:\.\d+)*)?$")

# 独立命令工具：紧跟其后的位置参数通常是目标文件或表达式，不应纳入命令主干前缀。
_SINGLE_TOKEN_COMMANDS = frozenset(
    {
        "pytest",
        "vitest",
        "jest",
        "mocha",
        "mypy",
        "pyright",
        "tsc",
        "eslint",
        "flake8",
        "black",
        "isort",
        "prettier",
        "biome",
        "ls",
        "dir",
        "cat",
        "head",
        "tail",
        "find",
        "grep",
        "rg",
        "wc",
        "echo",
        "mkdir",
        "touch",
        "cp",
        "mv",
        "curl",
        "wget",
    }
)

# 支持三级主干前缀（如 `uv run pytest`、`npm run test`、`docker compose up`）的启动器。
_THREE_TOKEN_TRIGGERS: dict[str, frozenset[str]] = {
    "uv": frozenset({"run", "pip"}),
    "poetry": frozenset({"run"}),
    "pdm": frozenset({"run"}),
    "hatch": frozenset({"run"}),
    "pipenv": frozenset({"run"}),
    "npm": frozenset({"run", "exec"}),
    "pnpm": frozenset({"run", "exec", "dlx"}),
    "yarn": frozenset({"run", "dlx"}),
    "bun": frozenset({"run", "x"}),
    "docker": frozenset({"compose"}),
    "podman": frozenset({"compose"}),
}

# 默认只取 2 个 token（主命令 + 子命令）的工具集合。
_TWO_TOKEN_COMMANDS = frozenset(
    {
        "git",
        "ruff",
        "cargo",
        "go",
        "pip",
        "pip3",
        "npx",
        "pnpx",
        "bunx",
        "make",
        "cmake",
        "mvn",
        "gradle",
        "dotnet",
        "kubectl",
        "helm",
        "terraform",
        "uv",
        "poetry",
        "pdm",
        "hatch",
        "pipenv",
        "npm",
        "pnpm",
        "yarn",
        "bun",
        "docker",
        "podman",
    }
)

_COMMON_FILE_SUFFIXES = (
    ".py",
    ".pyi",
    ".js",
    ".jsx",
    ".ts",
    ".tsx",
    ".mjs",
    ".cjs",
    ".json",
    ".yaml",
    ".yml",
    ".toml",
    ".md",
    ".txt",
    ".sh",
    ".bash",
    ".ps1",
    ".sql",
    ".css",
    ".scss",
    ".html",
    ".java",
    ".go",
    ".rs",
    ".c",
    ".cpp",
    ".h",
    ".hpp",
    ".xml",
    ".ini",
    ".cfg",
)

_STAR_PATCH_PREFIXES = (
    "*** Add File:",
    "*** Update File:",
    "*** Delete File:",
)
_WINDOWS_DRIVE_RE = re.compile(r"^[A-Za-z]:")


@dataclass(frozen=True, slots=True)
class ApprovalRule:
    """单条会话级同类放行规则。"""

    scope: ApprovalScope
    pattern: str
    label: str
    created_at: float

    def to_dict(self) -> dict[str, Any]:
        """序列化为面向前端与调试接口的稳定字典结构。"""
        return {
            "scope": self.scope,
            "pattern": self.pattern,
            "label": self.label,
            "created_at": self.created_at,
        }


def _parse_json_object(arguments: str) -> dict[str, Any] | None:
    """将工具参数 JSON 字符串解析为字典；畸形或非对象返回 None。"""
    if not isinstance(arguments, str) or not arguments.strip():
        return None
    try:
        parsed = json.loads(arguments)
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def _parse_command_input(arguments: str) -> tuple[str | list[str], list[str]] | None:
    """解析命令工具的 `command` 字段并返回 `(原始命令, 归一化 argv)`。"""
    data = _parse_json_object(arguments)
    if data is None:
        return None
    raw_cmd = data.get("command")
    if isinstance(raw_cmd, str):
        cleaned = raw_cmd.strip()
        if not cleaned or _has_unquoted_shell_operators(cleaned):
            return None
        try:
            argv = normalize_command(cleaned)
        except ValueError:
            return None
        if not argv or not argv[0].strip() or _has_operator_token(argv):
            return None
        return cleaned, argv
    if isinstance(raw_cmd, list):
        argv = [str(item) for item in raw_cmd]
        if not argv or any(not part.strip() for part in argv):
            return None
        if _has_operator_token(argv):
            return None
        return argv, argv
    return None


def _normalize_argv_for_match(argv: list[str]) -> list[str]:
    """将首 token 归一化为小写无扩展名可执行标识，便于跨平台前缀比对。"""
    if not argv:
        return []
    exe = _executable_name(argv[0])
    return [exe, *argv[1:]]


def _looks_like_argument_token(token: str) -> bool:
    """判断 token 更像路径/参数值/表达式而非命令子命令名。"""
    if not token or token.startswith("-"):
        return True
    if "/" in token or "\\" in token or token.startswith("."):
        return True
    if any(ch in token for ch in ("=", ":", "*", "?", "[", "]", ",", "@", "<", ">")):
        return True
    if token.isdigit():
        return True
    lower = token.lower()
    return lower.endswith(_COMMON_FILE_SUFFIXES)


def _extract_command_prefix(argv: list[str]) -> list[str] | None:
    """提取命令主干前缀（如 `pytest`、`uv run pytest`、`python -m pytest`）。"""
    norm = _normalize_argv_for_match(argv)
    if not norm or not norm[0]:
        return None
    exe = norm[0]

    # python / python3 特殊处理：保留 `-m <module>` 或 `-c` 作为主干前缀。
    if _PYTHON_BIN_RE.match(exe):
        if len(norm) >= 3 and norm[1] == "-m" and not _looks_like_argument_token(norm[2]):
            return [exe, "-m", norm[2]]
        if len(norm) >= 2 and norm[1] == "-c":
            return [exe, "-c"]
        if len(norm) >= 2 and not _looks_like_argument_token(norm[1]):
            return [exe, norm[1]]
        return [exe]

    if exe in _SINGLE_TOKEN_COMMANDS:
        return [exe]

    prefix = [exe]
    max_tokens = 2 if exe in _TWO_TOKEN_COMMANDS else 3
    for idx, token in enumerate(norm[1:], start=1):
        if _looks_like_argument_token(token):
            break
        prefix.append(token)
        if idx == 1 and exe in _THREE_TOKEN_TRIGGERS:
            if token.lower() in _THREE_TOKEN_TRIGGERS[exe]:
                max_tokens = 3
            else:
                max_tokens = 2
        if len(prefix) >= max_tokens:
            break
    return prefix


def _normalize_relative_path(raw_path: str) -> str | None:
    """归一化工作区相对路径；拒绝空路径、绝对路径与 `..` 越界路径。"""
    if not isinstance(raw_path, str):
        return None
    cleaned = raw_path.strip().replace("\\", "/")
    if not cleaned or "\x00" in cleaned:
        return None
    if cleaned.startswith("/") or _WINDOWS_DRIVE_RE.match(cleaned):
        return None
    # 剥除成对引号（如 git diff 对含空格路径的引号包裹）。
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] == '"':
        cleaned = cleaned[1:-1].strip()
    if not cleaned:
        return None

    parts: list[str] = []
    for segment in PurePosixPath(cleaned).parts:
        if segment in ("", "."):
            continue
        if segment == "..":
            return None
        parts.append(segment)
    if not parts:
        return None
    return "/".join(parts)


def _parent_dir(rel_path: str) -> str:
    """取相对文件路径的父目录；根级文件返回 `.`。"""
    parent = posixpath.dirname(rel_path)
    return parent if parent else "."


def _common_parent_dir(dirs: list[str]) -> str:
    """计算多个相对目录的公共父目录；无共同前缀时退回 `.`。"""
    if not dirs:
        return "."
    if "." in dirs:
        return "."
    split_dirs = [d.split("/") for d in dirs]
    common_parts: list[str] = []
    for group in zip(*split_dirs, strict=False):
        if len(set(group)) == 1:
            common_parts.append(group[0])
        else:
            break
    return "/".join(common_parts) if common_parts else "."


def _strip_diff_header_path(raw: str, prefix: str) -> str | None:
    """从 unified diff 头路径剥除时间后缀与 `a/` 或 `b/` 前缀。"""
    candidate = raw.split("\t", 1)[0].strip()
    if len(candidate) >= 2 and candidate[0] == candidate[-1] == '"':
        candidate = candidate[1:-1].strip()
    if not candidate or candidate == "/dev/null":
        return None
    marker = f"{prefix}/"
    if candidate.startswith(marker):
        candidate = candidate[len(marker) :]
    return candidate


def _extract_patch_paths(patch_text: str) -> list[str] | None:
    """从 `*** Begin Patch` 或 unified diff 文本提取所有受影响文件路径。"""
    if not isinstance(patch_text, str) or not patch_text.strip():
        return None
    raw_paths: list[str] = []
    for line in patch_text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        matched_star = False
        for marker in _STAR_PATCH_PREFIXES:
            if stripped.startswith(marker):
                raw_paths.append(stripped[len(marker) :].strip())
                matched_star = True
                break
        if matched_star:
            continue
        if line.startswith("+++ "):
            target = _strip_diff_header_path(line[4:], "b")
            if target is not None:
                raw_paths.append(target)
        elif line.startswith("--- "):
            target = _strip_diff_header_path(line[4:], "a")
            if target is not None:
                raw_paths.append(target)
        elif line.startswith("diff --git "):
            parts = line.split()
            if len(parts) >= 4:
                target = _strip_diff_header_path(parts[3], "b")
                if target is not None:
                    raw_paths.append(target)

    if not raw_paths:
        return None

    normalized: list[str] = []
    seen: set[str] = set()
    for raw in raw_paths:
        norm = _normalize_relative_path(raw)
        if norm is None:
            # 只要补丁里夹带越界/绝对路径，整体拒绝推导与放行。
            return None
        if norm not in seen:
            seen.add(norm)
            normalized.append(norm)
    return normalized or None


def _extract_write_paths(tool_name: str, arguments: str) -> list[str] | None:
    """提取写工具调用涉及的所有相对文件路径列表。"""
    data = _parse_json_object(arguments)
    if data is None:
        return None
    if tool_name == "apply_patch":
        patch_text = data.get("patch")
        if not isinstance(patch_text, str):
            return None
        return _extract_patch_paths(patch_text)

    raw_path = data.get("path") if data.get("path") is not None else data.get("file_path")
    if not isinstance(raw_path, str):
        return None
    norm = _normalize_relative_path(raw_path)
    return [norm] if norm is not None else None


def _is_dir_covered(target_dir: str, approved_dir: str) -> bool:
    """判定 `target_dir` 是否等于 `approved_dir` 或位于其子目录下。"""
    if approved_dir == ".":
        return True
    return target_dir == approved_dir or target_dir.startswith(f"{approved_dir}/")


def derive_session_rule(tool_name: str, arguments: str) -> ApprovalRule | None:
    """根据工具名与参数推导会话级放行规则；高危或不可解析输入返回 None。"""
    clean_tool = (tool_name or "").strip()
    if not clean_tool:
        return None

    now = time.time()

    if clean_tool in _COMMAND_TOOLS:
        parsed = _parse_command_input(arguments)
        if parsed is None:
            return None
        raw_cmd, argv = parsed
        # 安全红线：任何被判定为 DANGEROUS 的命令绝对禁止构造会话级放行规则。
        if classify_command(raw_cmd) == CommandRiskLevel.DANGEROUS:
            return None
        if classify_command(argv) == CommandRiskLevel.DANGEROUS:
            return None
        prefix = _extract_command_prefix(argv)
        if not prefix:
            return None
        pattern = " ".join(prefix)
        return ApprovalRule(
            scope="command_prefix",
            pattern=pattern,
            label=f"本会话放行命令前缀 `{pattern}`",
            created_at=now,
        )

    if clean_tool in _WRITE_TOOLS:
        paths = _extract_write_paths(clean_tool, arguments)
        if not paths:
            return None
        parents = [_parent_dir(p) for p in paths]
        target_dir = parents[0] if len(parents) == 1 else _common_parent_dir(parents)
        dir_label = "工作区根目录" if target_dir == "." else f"`{target_dir}`"
        return ApprovalRule(
            scope="write_dir",
            pattern=target_dir,
            label=f"本会话允许写入 {dir_label}",
            created_at=now,
        )

    return ApprovalRule(
        scope="tool",
        pattern=clean_tool,
        label=f"本会话放行工具 `{clean_tool}`",
        created_at=now,
    )


class SessionApprovalRegistry:
    """线程安全的会话级同类审批白名单注册表（按 `conversation_id` 隔离）。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._rules: dict[str, list[ApprovalRule]] = {}

    def can_allow_session(self, tool_name: str, arguments: str) -> bool:
        """判断本次审批请求是否允许向前端提供「本会话同类放行」选项。"""
        return derive_session_rule(tool_name, arguments) is not None

    def allow_for_session(
        self, conversation_id: str, tool_name: str, arguments: str
    ) -> ApprovalRule | None:
        """校验非红线并推导规则，写入指定会话白名单（按 `(scope, pattern)` 去重）。"""
        clean_conv = (conversation_id or "").strip()
        if not clean_conv:
            return None
        rule = derive_session_rule(tool_name, arguments)
        if rule is None:
            return None
        with self._lock:
            existing_list = self._rules.setdefault(clean_conv, [])
            for existing in existing_list:
                if existing.scope == rule.scope and existing.pattern == rule.pattern:
                    return existing
            existing_list.append(rule)
            return rule

    def is_allowed_in_session(
        self, conversation_id: str, tool_name: str, arguments: str
    ) -> bool:
        """校验工具调用是否命中该会话已授权规则；高危红线或越界请求永远返回 False。"""
        clean_conv = (conversation_id or "").strip()
        clean_tool = (tool_name or "").strip()
        if not clean_conv or not clean_tool:
            return False

        if clean_tool in _COMMAND_TOOLS:
            parsed = _parse_command_input(arguments)
            if parsed is None:
                return False
            raw_cmd, argv = parsed
            # 纵使前缀已放行，高危命令与危险连接符仍必须一票否决。
            if classify_command(raw_cmd) == CommandRiskLevel.DANGEROUS:
                return False
            if classify_command(argv) == CommandRiskLevel.DANGEROUS:
                return False
            norm_argv = _normalize_argv_for_match(argv)
            if not norm_argv:
                return False
            with self._lock:
                rules = [
                    r
                    for r in self._rules.get(clean_conv, ())
                    if r.scope == "command_prefix"
                ]
            for rule in rules:
                prefix_tokens = rule.pattern.split(" ")
                if (
                    prefix_tokens
                    and len(norm_argv) >= len(prefix_tokens)
                    and norm_argv[: len(prefix_tokens)] == prefix_tokens
                ):
                    return True
            return False

        if clean_tool in _WRITE_TOOLS:
            paths = _extract_write_paths(clean_tool, arguments)
            if not paths:
                return False
            target_dirs = [_parent_dir(p) for p in paths]
            with self._lock:
                rules = [
                    r for r in self._rules.get(clean_conv, ()) if r.scope == "write_dir"
                ]
            if not rules:
                return False
            # 对多文件补丁要求所有目标文件所在目录都在已授权目录范围内。
            return all(
                any(_is_dir_covered(tdir, rule.pattern) for rule in rules)
                for tdir in target_dirs
            )

        with self._lock:
            return any(
                r.scope == "tool" and r.pattern == clean_tool
                for r in self._rules.get(clean_conv, ())
            )

    def list_rules(self, conversation_id: str) -> list[dict[str, Any]]:
        """返回指定会话当前生效的放行规则快照列表。"""
        clean_conv = (conversation_id or "").strip()
        if not clean_conv:
            return []
        with self._lock:
            return [rule.to_dict() for rule in self._rules.get(clean_conv, ())]

    def clear(self, conversation_id: str | None = None) -> None:
        """清理指定会话或全部会话的放行规则。"""
        with self._lock:
            if conversation_id is None:
                self._rules.clear()
            else:
                self._rules.pop(conversation_id.strip(), None)


_GLOBAL_SESSION_APPROVALS = SessionApprovalRegistry()


def get_session_approvals() -> SessionApprovalRegistry:
    """获取进程级共享的 `SessionApprovalRegistry` 单例。"""
    return _GLOBAL_SESSION_APPROVALS
