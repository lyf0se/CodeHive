"""聊天里的 `/skill` 与 `@file` 语法，以及技能的 `$ARGUMENTS` / `!command` 展开。"""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass
from pathlib import Path

from app.core.security import PathEscapeError, resolve_within
from app.sandbox.subprocess_runner import sanitized_environment
from app.skills.registry import Skill, find_skill

MAX_MENTION_FILES = 3
MAX_MENTION_CHARS = 20_000
MENTION_RE = re.compile(r"(?<![\w@])@([A-Za-z0-9_][A-Za-z0-9_./\-]*\.[A-Za-z0-9]+)")

MAX_SKILL_COMMANDS = 5
COMMAND_TIMEOUT = 10.0
COMMAND_OUTPUT_CHARS = 4000
COMMAND_LINE_RE = re.compile(r"^[ \t]*!(?P<command>[^\n]+)$", re.MULTILINE)
MARKER_RE = re.compile(r"<<skill-command:(\d+)>>")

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


def parse_skill_command(text: str, root: Path) -> tuple[str, Skill | None]:
    """`/name 参数` → (问题, 技能)；不是已知技能时原样返回。"""
    stripped = (text or "").strip()
    if not stripped.startswith("/"):
        return stripped, None
    head, _, rest = stripped[1:].partition(" ")
    skill = find_skill(root, head)
    if skill is None:
        return stripped, None
    question = rest.strip() or f"请按照技能 {skill.name} 的说明处理当前请求。"
    return question, skill


def skill_arguments(text: str) -> str:
    """`/name 参数` 里的参数原文（含空格），不是技能调用时返回空串。"""
    stripped = (text or "").strip()
    if not stripped.startswith("/"):
        return ""
    return stripped[1:].partition(" ")[2].strip()


def substitute_arguments(body: str, arguments: str) -> str:
    """把 `$ARGUMENTS` 换成调用参数；正文没写占位符时把参数附在末尾。"""
    if "$ARGUMENTS" in body:
        return body.replace("$ARGUMENTS", arguments)
    if arguments:
        return f"{body}\n\n本次参数：{arguments}"
    return body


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
    try:
        process = await asyncio.create_subprocess_shell(
            command,
            cwd=str(root),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            env=sanitized_environment(),
        )
    except OSError as exc:
        return f"命令启动失败：{exc}"
    try:
        output, _ = await asyncio.wait_for(process.communicate(), timeout=timeout)
        code = process.returncode
    except asyncio.TimeoutError:
        process.kill()
        await process.communicate()
        return f"命令超时（{timeout:g}s）：{command}"
    text = output.decode("utf-8", "replace").strip()
    if len(text) > COMMAND_OUTPUT_CHARS:
        text = text[:COMMAND_OUTPUT_CHARS] + "\n…（输出已截断）"
    return text or f"（无输出，退出码 {code}）"


def load_mentions(root: Path, paths: list[str]) -> list[MentionFile]:
    files: list[MentionFile] = []
    for relative in paths[:MAX_MENTION_FILES]:
        try:
            target = resolve_within(root, relative)
        except PathEscapeError:
            continue
        if not target.is_file():
            continue
        try:
            text = target.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        files.append(
            MentionFile(
                path=relative,
                content=text[:MAX_MENTION_CHARS],
                line_count=max(1, text.count("\n") + 1),
            )
        )
    return files


def render_mentions(files: list[MentionFile]) -> str:
    if not files:
        return ""
    return "\n\n".join(
        f'<file path="{item.path}">\n{item.content}\n</file>' for item in files
    )
