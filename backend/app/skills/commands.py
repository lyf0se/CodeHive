"""聊天里的 `/skill` 与 `@file` 语法，以及技能的 `$ARGUMENTS` / `!command` 展开。"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from app.core.security import (
    PathEscapeError,
    is_binary_bytes,
    is_sensitive_relative_path,
    redact_secrets,
    resolve_within,
)
from app.skills.registry import Skill, find_skill

MAX_MENTION_FILES = 3
MAX_MENTION_CHARS = 20_000
MENTION_RE = re.compile(r"(?<![\w@])@([A-Za-z0-9_][A-Za-z0-9_./\-]*\.[A-Za-z0-9]+)")

_ARG_SPLIT_RE = re.compile(r"[,\s]+")

MAX_SKILL_COMMANDS = 5
COMMAND_TIMEOUT = 10.0
COMMAND_OUTPUT_CHARS = 4000
COMMAND_LINE_RE = re.compile(r"^[ \t]*!(?P<command>[^\n]+)$", re.MULTILINE)

# `!command` 只有在技能显式声明 allowed-tools: Bash 时才执行；这些模式一律需要
# 用户逐条确认（流式接口）或在非流式接口里直接跳过。
DANGEROUS_PATTERNS = (
    re.compile(r"\brm\s+-[a-z]*[rf]", re.IGNORECASE),
    re.compile(r"\b(rmdir|del)\b.*\s/(s|q)\b", re.IGNORECASE),
    re.compile(r"remove-item.*-recurse", re.IGNORECASE),
    re.compile(r"\bgit\s+(push|reset\s+--hard|clean\s+-[a-z]*f)", re.IGNORECASE),
    re.compile(r"\b(shutdown|reboot|halt|poweroff)\b", re.IGNORECASE),
    re.compile(r"\b(format|mkfs|fdisk|diskpart)\b", re.IGNORECASE),
    re.compile(r"\bdd\s+if=", re.IGNORECASE),
    re.compile(r"\bsudo\b|\brunas\b", re.IGNORECASE),
    re.compile(r"\b(npm|yarn|pnpm)\s+publish\b", re.IGNORECASE),
    re.compile(r"\b(drop\s+(table|database)|truncate\s+table)\b", re.IGNORECASE),
    re.compile(r"\b(curl|wget)\b[^|]*\|\s*(sh|bash)\b", re.IGNORECASE),
    re.compile(r"\b(iex|invoke-expression)\b", re.IGNORECASE),
    re.compile(r">\s*(/dev/sd|[a-z]:\\\\windows)", re.IGNORECASE),
)


@dataclass(slots=True)
class MentionFile:
    path: str
    content: str
    line_count: int


def extract_mentions(text: str | None) -> list[str]:
    paths: list[str] = []
    for match in MENTION_RE.finditer(text or ""):
        path = match.group(1).lstrip("./")
        if path and path not in paths:
            paths.append(path)
    return paths


def _extract_skill_head_and_rest(stripped: str) -> tuple[str, str]:
    """解析 `/skill:<name> 参数` 或 `/<name> 参数`，支持命名空间与任意空白分隔。"""
    parts = re.split(r"\s+", stripped[1:], maxsplit=1)
    head = parts[0] if parts else ""
    rest = parts[1] if len(parts) > 1 else ""
    if head.lower().startswith("skill:"):
        head = head[6:].strip()
    return head, rest


def parse_skill_command(text: str, root: Path) -> tuple[str, Skill | None]:
    """`/skill:name 参数` 或 `/name 参数` → (问题, 技能)；不是已知技能时原样返回。"""
    stripped = (text or "").strip()
    if not stripped.startswith("/"):
        return stripped, None
    head, rest = _extract_skill_head_and_rest(stripped)
    if not head:
        return stripped, None
    skill = find_skill(root, head)
    if skill is None:
        return stripped, None
    question = rest.strip() or f"请按照技能 {skill.name} 的说明处理当前请求。"
    return question, skill


def skill_arguments(text: str) -> str:
    """`/skill:name 参数` 或 `/name 参数` 里的参数原文（含空格），不是技能调用时返回空串。"""
    stripped = (text or "").strip()
    if not stripped.startswith("/"):
        return ""
    return _extract_skill_head_and_rest(stripped)[1].strip()


_ARG_PLACEHOLDER_RE = re.compile(
    r"\$\{(ARGUMENTS|\d+|@)(?::(-?(?:\d+):(?:\d+)|[^}]*))?\}"
    r"|\$(ARGUMENTS|\d+|@)(?::(\d+):(\d+))?"
)


def _split_arguments(arguments: str) -> list[str]:
    """按空白切分参数；支持调用方传入的 JSON 字符串数组。"""
    stripped = (arguments or "").strip()
    if stripped.startswith("["):
        try:
            parsed = json.loads(stripped)
        except (ValueError, TypeError):
            parsed = None
        if isinstance(parsed, (list, tuple)):
            return [str(item) for item in parsed]
    return [item for item in _ARG_SPLIT_RE.split(stripped) if item]


def _argument_value(
    token: str,
    args: list[str],
    default: str | None = None,
    start: int | None = None,
    length: int | None = None,
) -> str:
    """计算单个占位符的替换值（支持 `:start:length` 切片与缺省值）。"""
    if token in {"ARGUMENTS", "@"}:
        value = " ".join(args)
    else:
        index = int(token) - 1
        value = args[index] if 0 <= index < len(args) else ""
    if not value and default is not None:
        # `:-0:5` 表示对「所有参数的拼接串」按字符位置切片；`${1:-abc}` 返回纯文本默认值。
        if re.fullmatch(r"-?\d+:\d+", default):
            m = re.fullmatch(r"(-?\d+):(\d+)", default)
            assert m is not None
            s, e = int(m.group(1)), int(m.group(2))
            joined = " ".join(args)
            value = joined[s : s + e] if s >= 0 else joined[:e]
        else:
            value = default
    if start is not None:
        s = max(0, start)
        value = value[s : s + length] if length is not None else value[s:]
    return value


def substitute_arguments(body: str, arguments: str) -> str:
    """替换 `$1`/`$2`/`$@`/`$ARGUMENTS` 与 `${1:-default}` 等占位符。

    兼容 Pi `prompt-templates.ts`：`$N` 取第 N 个参数，`$@` 取全部参数；
    `${...:-default}` 在参数为空时用默认值，`${@:-0:5}` 支持按字符切片默认值；
    `$N:start:length` 与 `${N:start:length}` 对单个参数做字符切片。
    正文没有任何占位符时，把参数原文附在末尾（保持旧行为）。
    """
    args = _split_arguments(arguments)

    def replace(match: re.Match[str]) -> str:
        token = match.group(1) or match.group(3)
        spec = match.group(2)
        start = int(match.group(4)) if match.group(4) is not None else None
        length = int(match.group(5)) if match.group(5) is not None else None
        default: str | None = None
        if spec is not None:
            if spec.startswith("-"):
                default = spec[1:]
            else:
                m = re.fullmatch(r"(\d+):(\d+)", spec)
                if m:
                    start, length = int(m.group(1)), int(m.group(2))
                else:
                    default = spec
        return _argument_value(token or "", args, default, start, length)

    rendered = _ARG_PLACEHOLDER_RE.sub(replace, body)
    if rendered == body and arguments and "$ARGUMENTS" not in body:
        return f"{body}\n\n本次参数：{arguments}"
    return rendered


def extract_commands(body: str) -> tuple[str, list[str]]:
    """把以 `!` 开头的命令行换成占位标记，返回 (正文, 命令列表)。"""
    commands: list[str] = []

    def replace(match: re.Match[str]) -> str:
        if len(commands) >= MAX_SKILL_COMMANDS:
            return "（超过单次命令上限，未执行）"
        commands.append(match.group("command").strip())
        return f"<<skill-command:{len(commands) - 1}>>"

    return COMMAND_LINE_RE.sub(replace, body), commands


def strip_commands(body: str) -> str:
    """技能没有声明 Bash 权限时，保留命令原文但不执行。"""
    return COMMAND_LINE_RE.sub(
        lambda match: f"（未声明 allowed-tools: Bash，未执行：{match.group('command').strip()}）",
        body,
    )


def fill_command(body: str, index: int, text: str) -> str:
    return body.replace(f"<<skill-command:{index}>>", text, 1)


def is_dangerous_command(command: str) -> bool:
    return any(pattern.search(command) for pattern in DANGEROUS_PATTERNS)


async def run_command(root: Path, command: str, timeout: float = COMMAND_TIMEOUT) -> str:
    """在技能调用时执行一条 `!command`，输出截断后作为不可信数据返回。"""
    from app.agent.sandbox.execution import ExecutionOrigin, ExecutionRequest, get_execution_service

    svc = get_execution_service()
    res = await svc.execute(
        ExecutionRequest(
            command=command,
            cwd=root,
            origin=ExecutionOrigin.SKILL_COMMAND,
            timeout_s=timeout,
        )
    )
    if not res.ok and res.returncode == -1 and "blocked by security policy" in res.stderr:
        return f"危险命令，已跳过：{res.stderr}"

    text = (res.stdout + (("\n" + res.stderr) if res.stderr else "")).strip()
    if len(text) > COMMAND_OUTPUT_CHARS:
        text = text[:COMMAND_OUTPUT_CHARS] + "\n…（输出已截断）"
    return text or f"（无输出，退出码 {res.returncode}）"


def load_mentions(root: Path, paths: list[str]) -> list[MentionFile]:
    resolved_root = root.resolve()
    files: list[MentionFile] = []
    for relative in paths[:MAX_MENTION_FILES]:
        try:
            target = resolve_within(resolved_root, relative)
        except PathEscapeError:
            continue
        if not target.is_file():
            continue
        try:
            rel_posix = target.resolve().relative_to(resolved_root).as_posix()
        except ValueError:
            continue
        # 阻断 @backend/.env、@a/../.env、@a/../.git/*、.codehive/TRUSTED 等敏感文件读取
        if is_sensitive_relative_path(rel_posix):
            continue
        try:
            raw_bytes = target.read_bytes()
        except OSError:
            continue
        if is_binary_bytes(raw_bytes):
            continue
        text = redact_secrets(raw_bytes.decode("utf-8", errors="replace"))
        files.append(
            MentionFile(
                path=rel_posix,
                content=text[:MAX_MENTION_CHARS],
                line_count=max(1, text.count("\n") + 1),
            )
        )
    return files


def render_mentions(files: list[MentionFile]) -> str:
    if not files:
        return ""
    return "\n\n".join(f'<file path="{item.path}">\n{item.content}\n</file>' for item in files)
