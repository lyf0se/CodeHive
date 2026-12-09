"""统一执行服务 (ExecutionService)。

收口 CodeHive 所有外部进程执行入口（测试运行器、Agent 工具、技能命令、hooks、console），
统一实施：
1. 参数归一化（argv 列表，shell=False）；
2. 危险命令与路径越界策略拦截；
3. 沙箱环境路由（Docker full 隔离 vs Subprocess partial 降级，fail-closed）；
4. 审计记账与非隔离安全警示。
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
import inspect
import json
import logging
import os
import re
import shlex
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path, PureWindowsPath
from typing import Any, Literal, Sequence

from app.core.config import settings
from app.core.sandbox_settings import get_effective_sandbox_mode
from app.core.security import (
    PathEscapeError,
    find_sensitive_read_argument,
    is_repo_exec_config_trusted,
    is_sensitive_relative_path,
    redact_secrets,
)
from app.agent.sandbox.sandbox import (
    CMD_LOG_MAX_BYTES,
    DockerSandbox,
    Enforcement,
    SandboxAvailability,
    SandboxProvider,
    SandboxUnavailableError,
    SubprocessSandbox,
    _truncate_utf8_head,
    prune_cmd_logs,
    safe_cmd_log_dir,
    sanitized_environment,
)
from app.skills.commands import is_dangerous_command

logger = logging.getLogger(__name__)


def _is_windows() -> bool:
    return os.name == "nt"


def resolve_cmd_log_dir(cwd_path: Path, *, isolated: bool) -> Path:
    """为命令日志挑选安全目录（S2-P1-4）。

    未信任仓库或 Docker 隔离模式下，日志写在宿主机受控临时目录，
    绝不落在被挂载进容器、可被仓库 symlink 劫持的 ``.codehive/cache``。
    已信任的本地开发路径先经 ``safe_cmd_log_dir`` 逐级拒绝 symlink，
    校验失败同样回退到隔离临时目录。
    """
    candidate = cwd_path / ".codehive" / "cache" / "cmd_logs"
    if not isolated:
        try:
            # 工作区根是可信基准：仅校验其下 .codehive/cache/cmd_logs 相对子段。
            return safe_cmd_log_dir(candidate, trusted_root=cwd_path)
        except PathEscapeError:
            logger.warning("命令日志目录含符号链接，回退到隔离临时目录：%s", candidate)
    temp_root = Path(tempfile.gettempdir())
    base = temp_root / "codehive-cmd-logs"
    try:
        # 系统临时目录本身可能是 symlink（macOS /var -> /private/var），
        # 作为可信基准根 resolve 后再逐级校验其下相对子段。
        resolved = safe_cmd_log_dir(base, trusted_root=temp_root)
        resolved.mkdir(parents=True, exist_ok=True)
        prune_cmd_logs(resolved)
        return resolved
    except (OSError, PathEscapeError):
        return base


# 防卡死环境变量：禁用常见工具的交互式终端提示与颜色输出。
NON_INTERACTIVE_ENV: dict[str, str] = {
    "CI": "true",
    "GIT_TERMINAL_PROMPT": "0",
    "PIP_NO_INPUT": "1",
    "NPM_CONFIG_YES": "true",
}


class ExecutionOrigin(str, Enum):
    TEST = "test"
    AGENT_TOOL = "agent_tool"
    COMMAND = "command"
    SKILL_COMMAND = "skill_command"
    HOOK = "hook"
    CONSOLE = "console"


class CommandRiskLevel(str, Enum):
    """命令风险三级分类（只读探测 / 常规构建测试 / 危险破坏）。"""

    READ_ONLY = "read_only"
    STANDARD = "standard"
    DANGEROUS = "dangerous"


_SHELL_OPERATOR_TOKENS = frozenset({"&&", "||", ";", "|", ">", ">>", "<", "&", "$(", "`"})
_DESTRUCTIVE_COMMANDS = frozenset(
    {
        "rm",
        "rmdir",
        "del",
        "erase",
        "rd",
        "unlink",
        "shred",
        "mkfs",
        "fdisk",
        "diskpart",
        "format",
        "shutdown",
        "reboot",
        "halt",
        "poweroff",
        "sudo",
        "runas",
        "su",
        "dd",
        "remove-item",
        "ri",
        "iex",
        "invoke-expression",
        "stop-computer",
        "restart-computer",
        "format-volume",
        "clear-disk",
    }
)
_SHELL_WRAPPERS = frozenset({"sh", "bash", "zsh", "dash", "ksh", "cmd", "powershell", "pwsh"})
_READ_ONLY_VIEW_COMMANDS = frozenset(
    {"ls", "dir", "pwd", "cat", "head", "tail", "wc", "which", "where", "rg", "grep"}
)
_FIND_DANGEROUS_FLAGS = frozenset({"-exec", "-execdir", "-ok", "-okdir", "-delete"})
_GIT_READ_ONLY_SUBCOMMANDS = frozenset(
    {"status", "diff", "log", "show", "branch", "rev-parse", "ls-files", "describe"}
)
_GIT_DANGEROUS_SUBCOMMANDS = frozenset({"push", "reset", "clean"})
_GIT_GLOBAL_VALUE_FLAGS = frozenset(
    {"-C", "-c", "--git-dir", "--work-tree", "--namespace", "--super-prefix", "--exec-path"}
)
_GIT_BRANCH_MUTATION_FLAGS = frozenset(
    {
        "-d",
        "-D",
        "-m",
        "-M",
        "-c",
        "-C",
        "-u",
        "--delete",
        "--move",
        "--copy",
        "--edit-description",
        "--set-upstream-to",
        "--unset-upstream",
    }
)
_GIT_BRANCH_VALUE_FLAGS = frozenset(
    {
        "--list",
        "--contains",
        "--no-contains",
        "--merged",
        "--no-merged",
        "--points-at",
        "--sort",
        "--format",
        "--color",
        "--abbrev",
    }
)
_UV_RUN_VALUE_FLAGS = frozenset(
    {
        "--with",
        "-w",
        "--python",
        "-p",
        "--directory",
        "--project",
        "--env-file",
        "--from",
        "--index-url",
    }
)
_VERSION_PROBE_TOOLS = frozenset({"node", "uv", "npm"})
_PYTHON_BIN_RE = re.compile(r"^python(?:\d+(?:\.\d+)*)?$")

# auto 模式下允许放在管道下游的只读文本查看与过滤命令白名单。
# 凡是执行器（sh/bash/pwsh/python/node/iex/xargs）或写文件命令（tee）一律不入白名单。
_SAFE_PIPE_CONSUMERS = frozenset(
    {
        "head",
        "tail",
        "cat",
        "wc",
        "grep",
        "egrep",
        "fgrep",
        "rg",
        "sort",
        "uniq",
        "cut",
        "tr",
        "nl",
        "fmt",
        "fold",
        "column",
        "less",
        "more",
        "jq",
        "rev",
        "tac",
        "comm",
        "diff",
        "strings",
        "findstr",
        "find",
        # PowerShell 常见只读查看/过滤 cmdlet（含别名）
        "select-object",
        "select",
        "select-string",
        "sls",
        "where-object",
        "where",
        "measure-object",
        "measure",
        "sort-object",
        "format-table",
        "ft",
        "format-list",
        "fl",
        "out-string",
        "group-object",
        "group",
    }
)
_GIT_DESTRUCTIVE_RESET_FLAGS = frozenset({"--hard", "--merge", "--keep"})
_HARMLESS_NULL_SINKS = frozenset({"/dev/null", "nul", "$null"})
_WINDOWS_RESERVED_DEVICE_NAMES = frozenset(
    {
        "con",
        "prn",
        "aux",
        "clock$",
        *(f"com{i}" for i in range(1, 10)),
        *(f"lpt{i}" for i in range(1, 10)),
    }
)


# 输出块回调：(stream, chunk)，stream 为 "stdout" / "stderr"。
# 回调在工作线程内触发，实现方必须保证线程安全且不执行阻塞操作。
OutputChunkCallback = Callable[[str, str], None]


@dataclass(frozen=True, slots=True)
class ExecutionRequest:
    command: Sequence[str] | str
    cwd: Path | str
    origin: ExecutionOrigin | str
    timeout_s: float = 30.0
    stdin: str | None = None
    language: str | None = None
    allow_dangerous: bool = False
    extra_env: dict[str, str] | None = None
    workspace_root: Path | str | None = None
    require_isolation: bool = False
    sandbox_mode_override: Literal["auto", "subprocess", "docker"] | None = None
    abort_event: asyncio.Event | None = None
    shell: str | None = None
    # 实时输出回调：子进程每读到一块数据（约 100ms 节流）即推送；Docker 路径同样支持。
    on_output: OutputChunkCallback | None = None


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    ok: bool
    returncode: int
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool
    enforcement: Enforcement
    sandbox_mode: str
    warning: str | None = None
    log_path: str | None = None
    # False 表示滚动日志可能缺少尾部（排空线程未在等待窗口内结束）。
    log_complete: bool = True
    risk_level: CommandRiskLevel = CommandRiskLevel.STANDARD
    isolation_reason: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "returncode": self.returncode,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "duration_s": self.duration_s,
            "timed_out": self.timed_out,
            "enforcement": self.enforcement.value,
            "sandbox_mode": self.sandbox_mode,
            "warning": self.warning,
            "log_path": self.log_path,
            "log_complete": self.log_complete,
            "risk_level": self.risk_level.value,
            "isolation_reason": self.isolation_reason,
        }


def build_execution_env(extra_env: dict[str, str] | None = None) -> dict[str, str]:
    """构造脱敏且防卡死的子进程环境变量（sanitized_environment + 非交互 + extra_env）。"""
    env = sanitized_environment()
    env.update(NON_INTERACTIVE_ENV)
    if extra_env:
        for key, value in extra_env.items():
            env[str(key)] = str(value)
    return env


def _has_unquoted_shell_operators(command: str, *, shell: str | None = None) -> bool:
    """检测命令行字符串中非引号内的链式/重定向操作符，以及非单引号内的命令替换符号。

    注意跨 Shell 语义差异：
    - Windows ``cmd.exe`` 不将单引号 ``'...'`` 视为引用定界符（且未显式指定 POSIX shell 的 Windows 字符串同样禁止靠单引号豁免）；
    - ``cmd`` / ``powershell`` / ``pwsh`` 双引号内 ``\\`` 并非转义字符，禁止将 ``\\"`` 当作已转义引号从而忽略后续注入操作符。
    """
    eff_shell = (shell or "").strip().lower()
    is_posix_shell = eff_shell in {"sh", "bash", "zsh", "dash", "ksh"}
    single_quote_safe = eff_shell not in {"cmd", "cmd.exe"} and (
        bool(eff_shell) or not _is_windows()
    )
    # 仅显式 POSIX shell 或非 Windows 环境将 \" 视为双引号转义；Windows 默认/powershell/cmd 不视作转义。
    backslash_escapes_dquote = is_posix_shell or (not eff_shell and not _is_windows())

    quote: str | None = None
    i = 0
    n = len(command)
    while i < n:
        ch = command[i]
        if quote == "'":
            if ch == "'":
                quote = None
            i += 1
            continue
        if quote == '"':
            if (
                backslash_escapes_dquote
                and ch == "\\"
                and i + 1 < n
                and command[i + 1] in ("\\", '"', "$", "`")
            ):
                i += 2
                continue
            if ch == "`" or (ch == "$" and i + 1 < n and command[i + 1] == "("):
                return True
            if ch == '"':
                quote = None
            i += 1
            continue

        if ch == '"':
            quote = ch
            i += 1
            continue
        if ch == "'" and single_quote_safe:
            quote = ch
            i += 1
            continue
        two = command[i : i + 2]
        if two in ("&&", "||", ">>", "$("):
            return True
        if ch in (";", "|", ">", "<", "`", "&", "\n", "\r"):
            return True
        i += 1
    return False


def _has_operator_token(argv: Sequence[str]) -> bool:
    """检测 argv 中是否存在独立的 shell 操作符 token 或命令替换片段。"""
    for token in argv:
        if token in _SHELL_OPERATOR_TOKENS:
            return True
        if "$(" in token or "`" in token:
            return True
    return False


def _executable_name(token: str) -> str:
    """把可执行文件路径/名称归一化为小写无扩展名标识。"""
    cleaned = token.strip()
    while len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in ('"', "'"):
        cleaned = cleaned[1:-1].strip()
    name = Path(cleaned.replace("\\", "/")).name.lower()
    for ext in (".exe", ".cmd", ".bat"):
        if name.endswith(ext) and len(name) > len(ext):
            return name[: -len(ext)]
    return name


def _classify_static_tool(tool: str, args: Sequence[str]) -> CommandRiskLevel | None:
    """对支持直接或 `python -m` 调用的静态检查与测试工具做风险分级。"""
    lowered_args = [arg.lower() for arg in args]
    if tool == "ruff":
        if args and args[0].lower() == "check":
            fix_flags = {"--fix", "--fix-only", "--unsafe-fixes", "--add-noqa"}
            if any(a in fix_flags or a.startswith("--fix=") for a in lowered_args[1:]):
                return CommandRiskLevel.STANDARD
            return CommandRiskLevel.READ_ONLY
        return CommandRiskLevel.STANDARD

    if tool in {"mypy", "pyright"}:
        return CommandRiskLevel.READ_ONLY

    if tool == "tsc":
        if "--noemit" in lowered_args:
            return CommandRiskLevel.READ_ONLY
        return CommandRiskLevel.STANDARD

    if tool == "eslint":
        fix_or_output = {"--fix", "--fix-type", "-o", "--output-file"}
        if any(a in fix_or_output or a.startswith(("--fix=", "--fix-type=")) for a in lowered_args):
            return CommandRiskLevel.STANDARD
        return CommandRiskLevel.READ_ONLY

    if tool == "pytest":
        if "--collect-only" in lowered_args:
            return CommandRiskLevel.READ_ONLY
        return CommandRiskLevel.STANDARD

    return None


def _classify_git(args: Sequence[str]) -> CommandRiskLevel:
    """解析 git 全局选项与子命令并判定风险级别。"""
    subcmd: str | None = None
    sub_args: list[str] = []
    skip_next = False
    for index, token in enumerate(args):
        if skip_next:
            skip_next = False
            continue
        if token in _GIT_GLOBAL_VALUE_FLAGS:
            skip_next = True
            continue
        if token.startswith("-"):
            continue
        subcmd = token.lower()
        sub_args = list(args[index + 1 :])
        break

    if subcmd is None:
        return CommandRiskLevel.STANDARD
    if subcmd in _GIT_DANGEROUS_SUBCOMMANDS:
        return CommandRiskLevel.DANGEROUS
    if subcmd == "checkout" and "--" in sub_args:
        return CommandRiskLevel.DANGEROUS
    if subcmd not in _GIT_READ_ONLY_SUBCOMMANDS:
        return CommandRiskLevel.STANDARD

    if subcmd == "branch":
        return _classify_git_branch(sub_args)

    if any(arg == "--output" or arg.startswith("--output=") for arg in sub_args):
        return CommandRiskLevel.STANDARD
    return CommandRiskLevel.READ_ONLY


def _classify_git_branch(sub_args: Sequence[str]) -> CommandRiskLevel:
    """仅无修改/新建参数的 `git branch` 属于只读探测。"""
    skip_next = False
    for arg in sub_args:
        if skip_next:
            skip_next = False
            continue
        if arg in _GIT_BRANCH_MUTATION_FLAGS or arg.startswith(
            ("--set-upstream-to=", "--delete=", "--move=", "--copy=")
        ):
            return CommandRiskLevel.STANDARD
        if arg.startswith("-") and not arg.startswith("--") and any(c in "dDmMcC" for c in arg[1:]):
            return CommandRiskLevel.STANDARD
        if arg in _GIT_BRANCH_VALUE_FLAGS:
            skip_next = True
            continue
        if arg.startswith("-"):
            continue
        # 非选项的位置参数表示新建或重命名目标分支，不属于只读。
        return CommandRiskLevel.STANDARD
    return CommandRiskLevel.READ_ONLY


def _unwrap_uv_run(args: Sequence[str]) -> list[str]:
    """剥除 `uv run` 本身的选项前缀，返回待执行的内部命令 argv。"""
    index = 0
    while index < len(args):
        token = args[index]
        if token in _UV_RUN_VALUE_FLAGS:
            index += 2
            continue
        if token.startswith("-"):
            index += 1
            continue
        return list(args[index:])
    return []


_PS_CMD_FLAGS = frozenset({"-c", "-co", "-com", "-comm", "-comma", "-comman", "-command"})
_PS_ENC_FLAGS = frozenset(
    {
        "-e",
        "-en",
        "-enc",
        "-enco",
        "-encod",
        "-encode",
        "-encoded",
        "-encodedc",
        "-encodedco",
        "-encodedcom",
        "-encodedcomm",
        "-encodedcomma",
        "-encodedcomman",
        "-encodedcommand",
        "-ec",
    }
)
_PS_VALUE_FLAGS = frozenset(
    {
        "-executionpolicy",
        "-ep",
        "-windowstyle",
        "-w",
        "-inputformat",
        "-if",
        "-outputformat",
        "-of",
        "-version",
        "-v",
        "-settingsfile",
        "-configurationname",
        "-custompipename",
    }
)
_PS_FILE_FLAGS = frozenset({"-f", "-fi", "-fil", "-file"})


def _classify_shell_wrapper(
    args: Sequence[str], *, shell_name: str | None = None
) -> CommandRiskLevel:
    """对 `sh -c` / `cmd /c` / `powershell -Command` 等包装执行检查内层命令。"""
    eff_shell = (shell_name or "").strip().lower()
    lowered = [arg.lower() for arg in args]

    if eff_shell in {"powershell", "pwsh"}:
        skip_next = False
        file_mode = False
        for idx, raw_flag in enumerate(lowered):
            if skip_next:
                skip_next = False
                continue
            flag = "-" + raw_flag[1:] if raw_flag.startswith("/") else raw_flag
            if flag in _PS_ENC_FLAGS:
                return CommandRiskLevel.DANGEROUS
            if flag in _PS_CMD_FLAGS:
                inner = " ".join(str(a) for a in args[idx + 1 :]).strip()
                if (
                    inner
                    and classify_command(inner, shell=shell_name) == CommandRiskLevel.DANGEROUS
                ):
                    return CommandRiskLevel.DANGEROUS
                return CommandRiskLevel.STANDARD
            if flag in _PS_FILE_FLAGS:
                file_mode = True
                skip_next = True
                continue
            if flag in _PS_VALUE_FLAGS:
                skip_next = True
                continue
            if flag.startswith("-"):
                continue
            if file_mode:
                return CommandRiskLevel.STANDARD
            # PowerShell 省略 -Command 时，将位置脚本片段整体视为命令字符串校验
            inner = " ".join(str(a) for a in args[idx:]).strip()
            if inner and classify_command(inner, shell=shell_name) == CommandRiskLevel.DANGEROUS:
                return CommandRiskLevel.DANGEROUS
            return CommandRiskLevel.STANDARD
        return CommandRiskLevel.STANDARD

    if eff_shell in {"cmd", "cmd.exe"}:
        for idx, flag in enumerate(lowered):
            if flag in {"/c", "/k", "-c", "-k"}:
                inner = " ".join(str(a) for a in args[idx + 1 :]).strip()
                if inner and classify_command(inner, shell="cmd") == CommandRiskLevel.DANGEROUS:
                    return CommandRiskLevel.DANGEROUS
                return CommandRiskLevel.STANDARD
            if flag.startswith(("/c:", "/k:", "-c:", "-k:")):
                inner = " ".join([str(args[idx])[3:], *(str(a) for a in args[idx + 1 :])]).strip()
                if inner and classify_command(inner, shell="cmd") == CommandRiskLevel.DANGEROUS:
                    return CommandRiskLevel.DANGEROUS
                return CommandRiskLevel.STANDARD
        return CommandRiskLevel.STANDARD

    if any(flag in {"-encodedcommand", "-enc"} for flag in lowered):
        return CommandRiskLevel.DANGEROUS
    for idx, flag in enumerate(lowered):
        if flag == "--":
            break
        is_c_flag = flag in {"-c", "-command", "--command"} or (
            flag.startswith("-") and not flag.startswith("--") and "c" in flag[1:]
        )
        if is_c_flag and idx + 1 < len(args):
            cmd_idx = idx + 1
            if lowered[cmd_idx] == "--" and cmd_idx + 1 < len(args):
                cmd_idx += 1
            if classify_command(args[cmd_idx], shell=shell_name) == CommandRiskLevel.DANGEROUS:
                return CommandRiskLevel.DANGEROUS
            return CommandRiskLevel.STANDARD
    return CommandRiskLevel.STANDARD


def _classify_argv(argv: list[str]) -> CommandRiskLevel:
    """基于归一化 argv 列表判定命令风险级别。"""
    if not argv:
        return CommandRiskLevel.STANDARD
    if _has_operator_token(argv) or is_dangerous_command(" ".join(argv)):
        return CommandRiskLevel.DANGEROUS

    exe = _executable_name(argv[0])
    rest = argv[1:]

    if exe in _DESTRUCTIVE_COMMANDS:
        return CommandRiskLevel.DANGEROUS

    if exe in _SHELL_WRAPPERS:
        return _classify_shell_wrapper(rest, shell_name=exe)

    if exe == "uv" and rest and rest[0].lower() == "run":
        inner = _unwrap_uv_run(rest[1:])
        if inner and classify_command(inner) == CommandRiskLevel.DANGEROUS:
            return CommandRiskLevel.DANGEROUS
        return CommandRiskLevel.STANDARD

    if exe == "find":
        if any(arg.lower() in _FIND_DANGEROUS_FLAGS for arg in rest):
            return CommandRiskLevel.DANGEROUS
        return CommandRiskLevel.READ_ONLY

    if exe == "git":
        return _classify_git(rest)

    if _PYTHON_BIN_RE.match(exe):
        if len(rest) == 1 and rest[0] in {"--version", "-V"}:
            return CommandRiskLevel.READ_ONLY
        if len(rest) >= 2 and rest[0] == "-m":
            mod_level = _classify_static_tool(_executable_name(rest[1]), rest[2:])
            if mod_level is not None:
                return mod_level
        return CommandRiskLevel.STANDARD

    tool_level = _classify_static_tool(exe, rest)
    if tool_level is not None:
        return tool_level

    if exe in _READ_ONLY_VIEW_COMMANDS:
        return CommandRiskLevel.READ_ONLY

    if exe in _VERSION_PROBE_TOOLS and len(rest) == 1 and rest[0] in {"--version", "-v", "-V"}:
        return CommandRiskLevel.READ_ONLY

    return CommandRiskLevel.STANDARD


def classify_command(
    command: Sequence[str] | str,
    *,
    shell: str | None = None,
) -> CommandRiskLevel:
    """对外部命令进行三级风险分级：只读探测 (READ_ONLY) / 常规 (STANDARD) / 危险 (DANGEROUS)。"""
    if isinstance(command, str):
        cleaned = command.strip()
        if not cleaned:
            return CommandRiskLevel.STANDARD
        if _has_unquoted_shell_operators(cleaned, shell=shell) or is_dangerous_command(cleaned):
            return CommandRiskLevel.DANGEROUS
        try:
            argv = normalize_command(cleaned, shell=shell)
        except ValueError:
            # 未闭合引号等无法解析的命令字符串保守判定为高风险。
            return CommandRiskLevel.DANGEROUS
        return _classify_argv(argv)

    argv = [str(arg) for arg in command]
    # 终端工具最终会用 list2cmdline 把 argv 拼成一条字符串交给 shell 重新解析
    # （见 chat_tools.resolve_terminal_shell_argv），因此换行、孤立 `&` 这类
    # 链式操作符在 list 形式里同样必须视为 DANGEROUS。
    if _has_unquoted_shell_operators(subprocess.list2cmdline(argv), shell=shell):
        return CommandRiskLevel.DANGEROUS
    return _classify_argv(argv)


def _shell_quote_rules(shell: str | None) -> tuple[bool, bool]:
    """返回 `(single_quote_safe, backslash_escapes_dquote)` 跨 Shell 引用语义配置。"""
    eff_shell = (shell or "").strip().lower()
    is_posix_shell = eff_shell in {"sh", "bash", "zsh", "dash", "ksh", "git_bash"}
    single_quote_safe = eff_shell not in {"cmd", "cmd.exe"} and (
        bool(eff_shell) or not _is_windows()
    )
    backslash_escapes_dquote = is_posix_shell or (not eff_shell and not _is_windows())
    return single_quote_safe, backslash_escapes_dquote


def _is_safe_soft_git_reset(argv: Sequence[str]) -> bool:
    """仅当命令为不带 `--hard` / `--merge` / `--keep` 的 `git reset` 时返回 True。"""
    if not argv or _executable_name(argv[0]) != "git":
        return False
    subcmd: str | None = None
    sub_args: list[str] = []
    skip_next = False
    for index, token in enumerate(argv[1:]):
        if skip_next:
            skip_next = False
            continue
        if token in _GIT_GLOBAL_VALUE_FLAGS:
            skip_next = True
            continue
        if token.startswith("-"):
            continue
        subcmd = token.lower()
        sub_args = list(argv[index + 2 :])
        break
    if subcmd != "reset":
        return False
    for arg in sub_args:
        low = arg.lower()
        if low in _GIT_DESTRUCTIVE_RESET_FLAGS or low.startswith(("--hard=", "--merge=", "--keep=")):
            return False
    return True


def _is_safe_workspace_redirect_target(raw_target: str, *, single_quote_safe: bool) -> bool:
    """校验重定向目标为无害空设备或工作区内安全的非敏感相对路径。"""
    cleaned = raw_target.strip()
    if len(cleaned) >= 2 and cleaned[0] == cleaned[-1]:
        if cleaned[0] == '"' or (cleaned[0] == "'" and single_quote_safe):
            cleaned = cleaned[1:-1].strip()
    if not cleaned:
        return False
    if cleaned.lower() in _HARMLESS_NULL_SINKS:
        return True
    if any(ch in cleaned for ch in ("\x00", "\n", "\r", "$", "%", "*", "?", "{", "}", "~", '"')):
        return False
    if single_quote_safe and "'" in cleaned:
        return False
    if cleaned.startswith(("/", "\\")):
        return False
    win = PureWindowsPath(cleaned)
    if win.drive or win.root or win.is_absolute():
        return False
    parts = [p for p in cleaned.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return False
    leaf_stem = parts[-1].split(".", 1)[0].lower()
    if parts[-1].lower() in _WINDOWS_RESERVED_DEVICE_NAMES or leaf_stem in _WINDOWS_RESERVED_DEVICE_NAMES:
        return False
    norm = "/".join(parts)
    if is_sensitive_relative_path(norm):
        return False
    return True


def _consume_redirect_target(
    text: str, start: int, *, single_quote_safe: bool, backslash_escapes_dquote: bool
) -> tuple[str, int] | None:
    """从重定向符号之后读取目标路径 token（支持带引号路径），失败返回 None。"""
    n = len(text)
    idx = start
    while idx < n and text[idx] in (" ", "\t"):
        idx += 1
    if idx >= n:
        return None

    quote: str | None = None
    buf: list[str] = []
    while idx < n:
        ch = text[idx]
        if quote == "'":
            buf.append(ch)
            if ch == "'":
                quote = None
            idx += 1
            continue
        if quote == '"':
            if (
                backslash_escapes_dquote
                and ch == "\\"
                and idx + 1 < n
                and text[idx + 1] in ("\\", '"', "$", "`")
            ):
                buf.append(text[idx : idx + 2])
                idx += 2
                continue
            if ch == "`" or (ch == "$" and idx + 1 < n and text[idx + 1] == "("):
                return None
            buf.append(ch)
            if ch == '"':
                quote = None
            idx += 1
            continue

        if ch in (" ", "\t"):
            break
        if ch in ("<", ">", "|", ";", "&", "`", "\n", "\r") or (
            ch == "$" and idx + 1 < n and text[idx + 1] == "("
        ):
            return None
        if ch == '"' or (ch == "'" and single_quote_safe):
            quote = ch
            buf.append(ch)
            idx += 1
            continue
        buf.append(ch)
        idx += 1

    if quote is not None:
        return None
    token = "".join(buf).strip()
    return (token, idx) if token else None


def _strip_safe_redirections(segment: str, *, shell: str | None) -> str | None:
    """校验并剥除段内的安全流合并及工作区内输出重定向；含危险重定向则返回 None。"""
    single_quote_safe, backslash_escapes_dquote = _shell_quote_rules(shell)
    quote: str | None = None
    out: list[str] = []
    i = 0
    n = len(segment)

    while i < n:
        ch = segment[i]
        if quote == "'":
            out.append(ch)
            if ch == "'":
                quote = None
            i += 1
            continue
        if quote == '"':
            if (
                backslash_escapes_dquote
                and ch == "\\"
                and i + 1 < n
                and segment[i + 1] in ("\\", '"', "$", "`")
            ):
                out.append(segment[i : i + 2])
                i += 2
                continue
            if ch == "`" or (ch == "$" and i + 1 < n and segment[i + 1] == "("):
                return None
            out.append(ch)
            if ch == '"':
                quote = None
            i += 1
            continue

        if ch == '"':
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch == "'" and single_quote_safe:
            quote = ch
            out.append(ch)
            i += 1
            continue
        if ch in ("<", "`", "\n", "\r") or (ch == "$" and i + 1 < n and segment[i + 1] == "("):
            return None

        at_token_start = i == 0 or segment[i - 1] in (" ", "\t")

        # 识别 `2>&1` / `1>&2`（仅允许流合并到 stdout/stderr）
        if at_token_start and segment[i : i + 4] in ("2>&1", "1>&2"):
            end = i + 4
            if end == n or segment[end] in (" ", "\t"):
                out.append(" ")
                i = end
                continue
            return None

        # 识别带前缀的重定向：`1>` / `2>` / `1>>` / `2>>` / `&>` / `&>>` / `*>` / `*>>`
        if at_token_start and ch in ("1", "2", "&", "*") and i + 1 < n and segment[i + 1] == ">":
            op_len = 3 if segment[i + 1 : i + 3] == ">>" else 2
            consumed = _consume_redirect_target(
                segment,
                i + op_len,
                single_quote_safe=single_quote_safe,
                backslash_escapes_dquote=backslash_escapes_dquote,
            )
            if consumed is None:
                return None
            target, next_idx = consumed
            if not _is_safe_workspace_redirect_target(
                target, single_quote_safe=single_quote_safe
            ):
                return None
            out.append(" ")
            i = next_idx
            continue

        # 未知数字文件描述符重定向（如 `3>`）或孤立 `&` 一律拦截
        if at_token_start and ch.isdigit() and i + 1 < n and segment[i + 1] == ">":
            return None
        if ch == "&":
            return None

        if ch == ">":
            if segment[i : i + 3] in (">&1", ">&2"):
                end = i + 3
                if end == n or segment[end] in (" ", "\t"):
                    out.append(" ")
                    i = end
                    continue
                return None
            if i + 1 < n and segment[i + 1] == "&":
                return None
            op_len = 2 if i + 1 < n and segment[i + 1] == ">" else 1
            consumed = _consume_redirect_target(
                segment,
                i + op_len,
                single_quote_safe=single_quote_safe,
                backslash_escapes_dquote=backslash_escapes_dquote,
            )
            if consumed is None:
                return None
            target, next_idx = consumed
            if not _is_safe_workspace_redirect_target(
                target, single_quote_safe=single_quote_safe
            ):
                return None
            out.append(" ")
            i = next_idx
            continue

        out.append(ch)
        i += 1

    if quote is not None:
        return None
    cleaned = "".join(out).strip()
    return cleaned or None


def _split_safe_compound(command: str, *, shell: str | None) -> list[list[str]] | None:
    """按跨 Shell 引号规则拆分为 `[流水线 -> [段]]`；含未保护高危操作符时返回 None。"""
    single_quote_safe, backslash_escapes_dquote = _shell_quote_rules(shell)
    quote: str | None = None
    pipelines: list[list[str]] = []
    cur_pipeline: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(command)

    def _flush_segment() -> bool:
        seg = "".join(buf).strip()
        buf.clear()
        if not seg:
            return False
        cur_pipeline.append(seg)
        return True

    def _flush_pipeline() -> bool:
        if not _flush_segment():
            return False
        pipelines.append(list(cur_pipeline))
        cur_pipeline.clear()
        return True

    while i < n:
        ch = command[i]
        if quote == "'":
            buf.append(ch)
            if ch == "'":
                quote = None
            i += 1
            continue
        if quote == '"':
            if (
                backslash_escapes_dquote
                and ch == "\\"
                and i + 1 < n
                and command[i + 1] in ("\\", '"', "$", "`")
            ):
                buf.append(command[i : i + 2])
                i += 2
                continue
            if ch == "`" or (ch == "$" and i + 1 < n and command[i + 1] == "("):
                return None
            buf.append(ch)
            if ch == '"':
                quote = None
            i += 1
            continue

        if ch == '"':
            quote = ch
            buf.append(ch)
            i += 1
            continue
        if ch == "'" and single_quote_safe:
            quote = ch
            buf.append(ch)
            i += 1
            continue

        if ch in ("<", "`", "\n", "\r") or (ch == "$" and i + 1 < n and command[i + 1] == "("):
            return None

        two = command[i : i + 2]
        if two in ("&&", "||"):
            if not _flush_pipeline():
                return None
            i += 2
            continue
        if ch == ";":
            if not _flush_pipeline():
                return None
            i += 1
            continue
        if ch == "|":
            if not _flush_segment():
                return None
            i += 1
            continue
        if ch == "&":
            # 仅允许紧跟在 `>` 后的 fd 合并（2>&1）以及 `&>` 合并重定向，其余孤立 `&` 一律拦截
            is_fd_dup = i >= 1 and command[i - 1] == ">"
            is_merge_redir = (
                i + 1 < n
                and command[i + 1] == ">"
                and (i == 0 or command[i - 1] in (" ", "\t"))
            )
            if not (is_fd_dup or is_merge_redir):
                return None

        buf.append(ch)
        i += 1

    if quote is not None:
        return None
    if not _flush_pipeline():
        return None
    return pipelines


def _unwrap_shell_wrapper_for_auto(argv: Sequence[str]) -> tuple[str, str | None] | None:
    """把单层 `pwsh -Command ...` / `sh -c ...` / `cmd /c ...` 列表拆包为内层字符串。"""
    if not argv:
        return None
    exe = _executable_name(argv[0])
    if exe not in _SHELL_WRAPPERS:
        return None
    args = list(argv[1:])
    lowered = [arg.lower() for arg in args]

    if exe in {"powershell", "pwsh"}:
        skip_next = False
        for idx, raw_flag in enumerate(lowered):
            if skip_next:
                skip_next = False
                continue
            flag = "-" + raw_flag[1:] if raw_flag.startswith("/") else raw_flag
            if flag in _PS_ENC_FLAGS or flag in _PS_FILE_FLAGS:
                return None
            if flag in _PS_CMD_FLAGS:
                inner = " ".join(str(a) for a in args[idx + 1 :]).strip()
                return (inner, exe) if inner else None
            if flag in _PS_VALUE_FLAGS:
                skip_next = True
                continue
            if flag.startswith("-"):
                continue
            inner = " ".join(str(a) for a in args[idx:]).strip()
            return (inner, exe) if inner else None
        return None

    if exe in {"cmd", "cmd.exe"}:
        for idx, flag in enumerate(lowered):
            if flag in {"/c", "/k", "-c", "-k"}:
                inner = " ".join(str(a) for a in args[idx + 1 :]).strip()
                return (inner, "cmd") if inner else None
            if flag.startswith(("/c:", "/k:", "-c:", "-k:")):
                inner = " ".join([str(args[idx])[3:], *(str(a) for a in args[idx + 1 :])]).strip()
                return (inner, "cmd") if inner else None
        return None

    if any(flag in {"-encodedcommand", "-enc"} for flag in lowered):
        return None
    for idx, flag in enumerate(lowered):
        if flag == "--":
            break
        is_c_flag = flag in {"-c", "-command", "--command"} or (
            flag.startswith("-") and not flag.startswith("--") and "c" in flag[1:]
        )
        if is_c_flag and idx + 1 < len(args):
            cmd_idx = idx + 1
            if lowered[cmd_idx] == "--" and cmd_idx + 1 < len(args):
                cmd_idx += 1
            if cmd_idx != len(args) - 1:
                return None
            inner = str(args[cmd_idx]).strip()
            return (inner, exe) if inner else None
    return None


def is_auto_approvable_command(
    command: Sequence[str] | str,
    *,
    shell: str | None = None,
) -> bool:
    """判断命令在 `auto`（帮我批准）模式下是否可免弹窗安全放行。

    保持 `classify_command` 严格分级与执行层底线不变，额外放行：
    1. 每段均非高危的安全链式命令（`&&` / `||` / `;`）；
    2. 无害流合并（`2>&1`）与工作区内安全相对路径输出重定向；
    3. 下游为只读查看/过滤工具白名单的管道（`|`）；
    4. 不含 `--hard` / `--merge` / `--keep` 的软 `git reset`。
    删除命令（`rm`/`del`/`Remove-Item`）、`git push`/`clean`/`checkout --`、命令替换等仍强制拦截。
    """
    if isinstance(command, str):
        cmd_str = command.strip()
        if not cmd_str:
            return True
        if classify_command(cmd_str, shell=shell) != CommandRiskLevel.DANGEROUS:
            return True
    else:
        argv = [str(arg) for arg in command]
        if not argv:
            return True
        if classify_command(argv, shell=shell) != CommandRiskLevel.DANGEROUS:
            return True
        unwrapped = _unwrap_shell_wrapper_for_auto(argv)
        if unwrapped is not None:
            inner_cmd, inner_shell = unwrapped
            return is_auto_approvable_command(inner_cmd, shell=inner_shell or shell)
        if any("\n" in arg or "\r" in arg for arg in argv):
            return False
        cmd_str = subprocess.list2cmdline(argv) if (shell == "cmd" or _is_windows()) else shlex.join(argv)

    if is_dangerous_command(cmd_str):
        return False

    pipelines = _split_safe_compound(cmd_str, shell=shell)
    if not pipelines:
        return False

    single_quote_safe, _ = _shell_quote_rules(shell)
    for pipeline in pipelines:
        for seg_idx, raw_seg in enumerate(pipeline):
            clean_seg = _strip_safe_redirections(raw_seg, shell=shell)
            if not clean_seg:
                return False
            try:
                seg_argv = normalize_command(clean_seg, shell=shell)
            except ValueError:
                return False
            # 在 cmd / 未开启单引号语义的环境中，若残留未配对单引号或异常拼接（如 `'&& calc'`），保守拦截
            if not single_quote_safe and any(tok.startswith("'") or tok.endswith("'") for tok in seg_argv):
                return False
            if not _is_safe_soft_git_reset(seg_argv):
                if _classify_argv(seg_argv) == CommandRiskLevel.DANGEROUS:
                    return False
            if seg_idx >= 1 and _executable_name(seg_argv[0]) not in _SAFE_PIPE_CONSUMERS:
                return False

    return True


def _truncate_stream(text: str, limit: int, log_path: str | None) -> str:
    """按约 35% 首部 + 省略提示（含完整日志路径与字符数）+ 约 65% 尾部截断单路流。"""
    total = len(text)
    if total <= limit:
        return text
    if limit <= 0:
        return ""

    location_hint = f"，完整日志见: {log_path}" if log_path else ""
    sample_marker = f"\n... [已省略 {total} 字符（共 {total} 字符）{location_hint}] ...\n"
    budget = limit - len(sample_marker)
    if budget < 40:
        head_len = max(1, int(limit * 0.35))
        tail_len = max(0, limit - head_len)
        omitted = max(0, total - head_len - tail_len)
        marker = f"\n... [已省略 {omitted} 字符（共 {total} 字符）{location_hint}] ...\n"
        head = text[:head_len]
        tail = text[total - tail_len :] if tail_len > 0 else ""
        return f"{head}{marker}{tail}"

    head_len = int(budget * 0.35)
    tail_len = budget - head_len
    omitted = total - head_len - tail_len
    marker = f"\n... [已省略 {omitted} 字符（共 {total} 字符）{location_hint}] ...\n"
    overflow = head_len + len(marker) + tail_len - limit
    if overflow > 0:
        tail_len = max(0, tail_len - overflow)
        omitted = total - head_len - tail_len
        marker = f"\n... [已省略 {omitted} 字符（共 {total} 字符）{location_hint}] ...\n"
    head = text[:head_len]
    tail = text[total - tail_len :] if tail_len > 0 else ""
    return f"{head}{marker}{tail}"


def summarize_command_output(
    stdout: str,
    stderr: str,
    *,
    max_stdout: int = 4000,
    max_stderr: int = 2500,
    log_dir: Path | None = None,
    existing_log_path: str | None = None,
) -> tuple[str, str, str | None]:
    """未超限时原样返回；超限时按首尾保留策略截断输出并返回完整日志路径。

    执行引擎若已实时滚动写入日志（``existing_log_path``），这里直接复用该路径，
    不再等进程结束后重写一遍，从而保持“执行中即可读取完整日志”的语义。
    """
    needs_log = len(stdout) > max_stdout or len(stderr) > max_stderr
    if not needs_log and existing_log_path is None:
        return stdout, stderr, None

    log_path_str = existing_log_path
    if needs_log and log_path_str is None:
        from app.agent.sandbox.sandbox import prune_cmd_logs, safe_cmd_log_dir

        target_dir_orig = (
            log_dir if log_dir is not None else (Path.cwd() / ".codehive" / "cache" / "cmd_logs")
        )
        try:
            target_dir = safe_cmd_log_dir(target_dir_orig)
        except PathEscapeError:
            logger.warning("命令日志目录含符号链接，拒绝写入：%s", target_dir_orig)
            target_dir = None
        if target_dir is not None:
            try:
                target_dir.mkdir(parents=True, exist_ok=True)
                prune_cmd_logs(target_dir)
                stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
                log_file = target_dir / f"{stamp}-{uuid.uuid4().hex[:8]}.log"
                full_log = (
                    f"=== STDOUT ({len(stdout)} chars) ===\n{stdout}\n\n"
                    f"=== STDERR ({len(stderr)} chars) ===\n{stderr}\n"
                )
                # 落盘前统一脱敏，并施加与滚动日志一致的单文件字节上限。
                full_log = redact_secrets(full_log)
                encoded = full_log.encode("utf-8", "replace")
                if len(encoded) > CMD_LOG_MAX_BYTES:
                    marker = f"\n=== [日志超过 {CMD_LOG_MAX_BYTES} 字节上限，已截断] ===\n"
                    budget = max(0, CMD_LOG_MAX_BYTES - len(marker.encode("utf-8")))
                    full_log = (
                        _truncate_utf8_head(encoded, budget).decode("utf-8", "replace") + marker
                    )
                log_file.write_text(full_log, encoding="utf-8", errors="replace")
                log_path_str = str(log_file)
            except OSError as exc:
                logger.warning("Failed to persist command log under %s: %s", target_dir, exc)

    return (
        _truncate_stream(stdout, max_stdout, log_path_str),
        _truncate_stream(stderr, max_stderr, log_path_str),
        log_path_str,
    )


def _accepts_kwarg(func: Any, name: str) -> bool:
    """检查目标方法是否接受指定关键字参数，兼容未更新签名的自定义 Provider 替身。"""
    try:
        sig = inspect.signature(func)
    except (ValueError, TypeError):
        return False
    for param in sig.parameters.values():
        if param.kind == inspect.Parameter.VAR_KEYWORD:
            return True
        if param.name == name and param.kind in (
            inspect.Parameter.KEYWORD_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        ):
            return True
    return False


def parse_json_command_array(raw: str) -> list[str] | None:
    """尝试将 JSON 数组字符串形式的命令解包为 argv 列表；不匹配则返回 None。"""
    cleaned = raw.strip()
    if not (cleaned.startswith("[") and cleaned.endswith("]")):
        return None
    try:
        parsed = json.loads(cleaned)
    except ValueError:
        return None
    if not isinstance(parsed, list):
        return None
    if any(not isinstance(item, (str, int, float)) or isinstance(item, bool) for item in parsed):
        return None
    argv = [str(item) for item in parsed if str(item)]
    if not argv:
        raise ValueError("command must not be empty")
    return argv


def normalize_command(
    command: Sequence[str] | str,
    *,
    shell: str | None = None,
) -> list[str]:
    """把命令安全转为 argv 数组；防止 shell 字符串注入。"""
    if isinstance(command, str):
        cleaned = command.strip()
        if not cleaned:
            raise ValueError("command must not be empty")
        json_argv = parse_json_command_array(cleaned)
        if json_argv is not None:
            return json_argv
        eff_shell = (shell or "").strip().lower()
        use_posix = (eff_shell in {"bash", "sh", "zsh", "dash", "ksh", "git_bash"}) or (
            not eff_shell and not _is_windows()
        )
        try:
            argv = shlex.split(cleaned, posix=use_posix)
        except ValueError as exc:
            raise ValueError(f"failed to parse command line: {exc}") from exc
        if not use_posix:
            # Windows / cmd 下 posix=False 会保留路径反斜杠，但也会把外层成对双引号留在 token 内，
            # 直接传给 subprocess.run(..., shell=False) 会触发 WinError 5；对 cmd 不把单引号当作引号剥除。
            strip_quotes = (
                ('"',) if eff_shell in {"cmd", "cmd.exe"} or _is_windows() else ('"', "'")
            )
            argv = [
                token[1:-1]
                if len(token) >= 2 and token[0] == token[-1] and token[0] in strip_quotes
                else token
                for token in argv
            ]
        if not argv:
            raise ValueError("command must not be empty after splitting")
        return argv
    argv = [str(arg) for arg in command]
    if not argv:
        raise ValueError("command sequence must not be empty")
    return argv


_DOCKER_UNAVAILABLE_PREFIX: dict[str | None, str] = {
    "untrusted_workspace": "Docker sandbox required for untrusted workspace",
    "require_isolation": "Docker sandbox required by isolation policy",
    "override_docker": "Docker sandbox requested via override but unavailable",
    "sandbox_mode_docker": "Docker sandbox unavailable",
}


class ExecutionService:
    """统一执行收口服务。"""

    def __init__(
        self,
        *,
        sandbox_mode: str | None = None,
        docker_provider: SandboxProvider | None = None,
        subprocess_provider: SandboxProvider | None = None,
    ) -> None:
        self._explicit_mode = sandbox_mode.strip().lower() if sandbox_mode else None
        self._docker = docker_provider or DockerSandbox(
            docker_bin="docker",
            image=settings.sandbox_python_image,
        )
        self._subprocess = subprocess_provider or SubprocessSandbox()

    @property
    def sandbox_mode(self) -> str:
        if self._explicit_mode is not None:
            return self._explicit_mode
        return get_effective_sandbox_mode()

    @property
    def _mode(self) -> str:
        return self.sandbox_mode

    def probe_docker(self) -> SandboxAvailability:
        """探测宿主机 Docker 沙箱实时可用性（不依赖当前是否激活 Docker 模式）。"""
        return self._docker.availability()

    def probe(self, *, workspace_root: Path | str | None = None) -> SandboxAvailability:
        """探测沙箱可用性；未信任工作区始终按 Docker 强隔离需求返回探测结果。"""
        if workspace_root is not None:
            trust_root = Path(workspace_root).expanduser().resolve()
            if not is_repo_exec_config_trusted(trust_root):
                return self._docker.availability()
        if self.sandbox_mode == "docker":
            return self._docker.availability()
        return self._subprocess.availability()

    def _resolve_sandbox_route(
        self, *, cwd_path: Path, req: ExecutionRequest
    ) -> tuple[str, str | None]:
        """按安全优先级判定目标沙箱与隔离原因（未信任仓库绝不可降级绕过）。"""
        trust_root = (
            Path(req.workspace_root).expanduser().resolve()
            if req.workspace_root is not None
            else cwd_path
        )
        trusted = is_repo_exec_config_trusted(trust_root)
        if not trusted:
            return "docker", "untrusted_workspace"
        if req.require_isolation:
            return "docker", "require_isolation"
        if req.sandbox_mode_override == "docker":
            return "docker", "override_docker"
        if self.sandbox_mode == "docker" and req.sandbox_mode_override != "subprocess":
            return "docker", "sandbox_mode_docker"
        return "subprocess", None

    def will_use_docker(
        self,
        *,
        cwd: Path | str,
        workspace_root: Path | str | None = None,
        require_isolation: bool = False,
        sandbox_mode_override: Literal["auto", "subprocess", "docker"] | None = None,
    ) -> bool:
        """判定目标执行路由是否会进入 Docker 容器。"""
        cwd_path = Path(cwd).expanduser().resolve()
        req = ExecutionRequest(
            command=["true"],
            cwd=cwd_path,
            origin=ExecutionOrigin.COMMAND,
            workspace_root=workspace_root,
            require_isolation=require_isolation,
            sandbox_mode_override=sandbox_mode_override,
        )
        mode, _reason = self._resolve_sandbox_route(cwd_path=cwd_path, req=req)
        return mode == "docker"

    async def execute(self, req: ExecutionRequest) -> ExecutionResult:
        started = time.monotonic()
        risk_level = classify_command(req.command, shell=req.shell)
        cwd_path = Path(req.cwd).expanduser().resolve()
        if not cwd_path.is_dir():
            return ExecutionResult(
                ok=False,
                returncode=-1,
                stdout="",
                stderr=f"working directory does not exist: {cwd_path}",
                duration_s=0.0,
                timed_out=False,
                enforcement=Enforcement.PARTIAL,
                sandbox_mode=self._mode,
                warning="工作目录不存在",
                risk_level=risk_level,
            )

        # 1. 参数归一化
        try:
            argv = normalize_command(req.command, shell=req.shell)
        except ValueError as exc:
            return ExecutionResult(
                ok=False,
                returncode=-1,
                stdout="",
                stderr=str(exc),
                duration_s=0.0,
                timed_out=False,
                enforcement=Enforcement.PARTIAL,
                sandbox_mode=self._mode,
                warning=f"命令行参数非法: {exc}",
                risk_level=risk_level,
            )

        cmd_repr = " ".join(argv)

        # 2a. 敏感路径读取拦截：只读命令同样不得读取工作区内的 VCS 元数据与
        # .env，也不得读取 /proc 下的进程环境（与文件工具同一策略，硬拒而非询问）。
        sensitive_arg = find_sensitive_read_argument(
            argv, req.workspace_root if req.workspace_root is not None else cwd_path
        )
        if sensitive_arg is not None:
            logger.warning(
                "Execution blocked sensitive path read: %s (origin=%s)",
                cmd_repr,
                req.origin,
            )
            return ExecutionResult(
                ok=False,
                returncode=-1,
                stdout="",
                stderr=(
                    "blocked by security policy: sensitive path is not readable "
                    f"by commands ('{sensitive_arg}')"
                ),
                duration_s=time.monotonic() - started,
                timed_out=False,
                enforcement=Enforcement.FULL if self._mode == "docker" else Enforcement.PARTIAL,
                sandbox_mode=self._mode,
                warning="敏感路径已被安全策略拦截",
                risk_level=risk_level,
            )

        # 2. 危险命令策略拦截（同时校验三级分类 DANGEROUS 与危险模式表，未授权绝不放行）
        if not req.allow_dangerous and (
            risk_level == CommandRiskLevel.DANGEROUS or is_dangerous_command(cmd_repr)
        ):
            logger.warning(
                "Execution blocked dangerous command: %s (origin=%s)",
                cmd_repr,
                req.origin,
            )
            return ExecutionResult(
                ok=False,
                returncode=-1,
                stdout="",
                stderr=(
                    "blocked by security policy: "
                    f"dangerous command pattern detected in '{cmd_repr}'"
                ),
                duration_s=time.monotonic() - started,
                timed_out=False,
                enforcement=Enforcement.FULL if self._mode == "docker" else Enforcement.PARTIAL,
                sandbox_mode=self._mode,
                warning="危险命令已被安全策略拦截",
                risk_level=risk_level,
            )

        # 3. 路由到沙箱 Provider（未信任仓库与强隔离场景强制 DockerSandbox，fail-closed）
        target_mode, isolation_reason = self._resolve_sandbox_route(
            cwd_path=cwd_path,
            req=req,
        )
        timeout_s = max(1.0, min(float(req.timeout_s), 600.0))
        log_dir = resolve_cmd_log_dir(cwd_path, isolated=target_mode == "docker")

        if target_mode == "docker":
            availability = self._docker.availability()
            if not availability.full:
                # fail-closed: 未信任仓库或强隔离要求下 Docker 不可用绝不静默降级为宿主机执行！
                prefix = _DOCKER_UNAVAILABLE_PREFIX.get(
                    isolation_reason, "Docker sandbox unavailable"
                )
                msg = (
                    f"{prefix} (fail-closed, isolation_reason={isolation_reason}): "
                    f"{availability.reason}"
                )
                logger.error(msg)
                raise SandboxUnavailableError(msg)

            provider = self._docker
            # 如果是默认的 DockerSandbox 且指定了不同的语言镜像
            if isinstance(provider, DockerSandbox) and req.language:
                norm_lang = req.language.strip().lower()
                target_image = (
                    settings.sandbox_python_image
                    if norm_lang == "python"
                    else settings.sandbox_java_image
                    if norm_lang == "java"
                    else provider._image
                )
                if target_image != provider._image:
                    provider = DockerSandbox(
                        docker_bin=provider._docker_bin,
                        image=target_image,
                        runner=provider._runner,
                        probe_runner=provider._probe_runner,
                    )

            run_kwargs: dict[str, Any] = {
                "cwd": str(cwd_path),
                "timeout_s": timeout_s,
            }
            if req.stdin is not None and _accepts_kwarg(provider.run_command, "stdin"):
                run_kwargs["stdin"] = req.stdin
            if _accepts_kwarg(provider.run_command, "env"):
                docker_env = dict(NON_INTERACTIVE_ENV)
                if req.extra_env:
                    docker_env.update({str(k): str(v) for k, v in req.extra_env.items()})
                run_kwargs["env"] = docker_env
            if req.abort_event is not None and _accepts_kwarg(provider.run_command, "abort_event"):
                run_kwargs["abort_event"] = req.abort_event
            if _accepts_kwarg(provider.run_command, "log_dir"):
                run_kwargs["log_dir"] = str(log_dir)
            if req.on_output is not None and _accepts_kwarg(provider.run_command, "on_output"):
                run_kwargs["on_output"] = req.on_output

            cmd_res = await provider.run_command(argv, **run_kwargs)
            stdout, stderr, log_path = summarize_command_output(
                cmd_res.stdout,
                cmd_res.stderr,
                log_dir=log_dir,
                existing_log_path=getattr(cmd_res, "log_path", None),
            )
            return ExecutionResult(
                ok=cmd_res.ok,
                returncode=cmd_res.returncode,
                stdout=stdout,
                stderr=stderr,
                duration_s=cmd_res.duration_s,
                timed_out=cmd_res.timed_out,
                enforcement=Enforcement.FULL,
                sandbox_mode="docker",
                warning=None,
                log_path=log_path,
                log_complete=getattr(cmd_res, "log_complete", True),
                risk_level=risk_level,
                isolation_reason=isolation_reason,
            )

        # Subprocess 模式（仅限已信任工作区或开发调试便利模式）
        run_kwargs = {
            "cwd": str(cwd_path),
            "timeout_s": timeout_s,
        }
        if req.stdin is not None and _accepts_kwarg(self._subprocess.run_command, "stdin"):
            run_kwargs["stdin"] = req.stdin
        if _accepts_kwarg(self._subprocess.run_command, "env"):
            run_kwargs["env"] = build_execution_env(req.extra_env)
        if req.abort_event is not None and _accepts_kwarg(
            self._subprocess.run_command, "abort_event"
        ):
            run_kwargs["abort_event"] = req.abort_event
        if _accepts_kwarg(self._subprocess.run_command, "log_dir"):
            run_kwargs["log_dir"] = str(log_dir)
        if req.on_output is not None and _accepts_kwarg(self._subprocess.run_command, "on_output"):
            run_kwargs["on_output"] = req.on_output

        cmd_res = await self._subprocess.run_command(argv, **run_kwargs)
        stdout, stderr, log_path = summarize_command_output(
            cmd_res.stdout,
            cmd_res.stderr,
            log_dir=log_dir,
            existing_log_path=getattr(cmd_res, "log_path", None),
        )
        return ExecutionResult(
            ok=cmd_res.ok,
            returncode=cmd_res.returncode,
            stdout=stdout,
            stderr=stderr,
            duration_s=cmd_res.duration_s,
            timed_out=cmd_res.timed_out,
            enforcement=Enforcement.PARTIAL,
            sandbox_mode="subprocess",
            warning="执行运行在宿主机进程中（未隔离），仅供本地开发调试使用",
            log_path=log_path,
            log_complete=getattr(cmd_res, "log_complete", True),
            risk_level=risk_level,
            isolation_reason=None,
        )


_global_execution_service: ExecutionService | None = None


def get_execution_service() -> ExecutionService:
    global _global_execution_service
    if _global_execution_service is None:
        _global_execution_service = ExecutionService()
    return _global_execution_service
