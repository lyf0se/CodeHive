from __future__ import annotations

import asyncio
import os
import re
import shlex
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

# 配置值间接引用（审计 #32）：
# - $VAR / ${VAR} / ${VAR:-default} 从环境变量解析（支持 $$ 转义字面量 $）；
# - !command 仅允许本机只读 env/.env 来源在 CODEHIVE_ALLOW_CONFIG_COMMANDS=true 时执行。
# 解析结果只用于运行时，调用方不得回写数据库或落盘。
CONFIG_COMMANDS_ENABLE_ENV = "CODEHIVE_ALLOW_CONFIG_COMMANDS"
CONFIG_COMMAND_ALLOWLIST_ENV = "CODEHIVE_CONFIG_COMMAND_ALLOWLIST"
CONFIG_COMMAND_TIMEOUT_SECONDS = 2.0
CONFIG_COMMAND_MAX_STDOUT_BYTES = 8 * 1024
# 诊断中命令表达式只保留类别标记，绝不回显命令原文或 stdout。
CONFIG_COMMAND_EXPRESSION_MASK = "!command"

DEFAULT_CONFIG_COMMAND_ALLOWLIST: frozenset[str] = frozenset(
    {
        "op",
        "vault",
        "bw",
        "pass",
        "gopass",
        "aws",
        "gcloud",
        "az",
        "secret-tool",
        "security",
    }
)
_MINIMAL_COMMAND_ENV_KEYS: tuple[str, ...] = (
    "PATH",
    "SYSTEMROOT",
    "WINDIR",
    "COMSPEC",
    "TEMP",
    "TMP",
    "HOME",
    "USERPROFILE",
    "LANG",
    "LC_ALL",
    "LC_CTYPE",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
)

# 匹配 $$ 转义、${VAR} / ${VAR:-default} / $VAR；未定义变量保留原字面量并记录诊断。
_CONFIG_VAR_PATTERN = re.compile(
    r"(?P<escaped>\$\$)"
    r"|\$\{(?P<braced>[A-Za-z_][A-Za-z0-9_]*)(?::-(?P<default>[^}]*))?\}"
    r"|\$(?P<plain>[A-Za-z_][A-Za-z0-9_]*)"
)


@dataclass(frozen=True)
class ConfigIssue:
    """一条未解析的配置间接引用诊断（不含解析后的明文值）。"""

    field: str
    expression: str
    reason: str


@dataclass(frozen=True)
class ConfigResolution:
    """单次解析结果：解析后的值与未解析诊断集合。"""

    value: Any
    issues: tuple[ConfigIssue, ...] = ()


def config_commands_enabled(environ: Mapping[str, str] | None = None) -> bool:
    """命令替换总开关：仅当 CODEHIVE_ALLOW_CONFIG_COMMANDS=true 时启用。"""
    env = os.environ if environ is None else environ
    return env.get(CONFIG_COMMANDS_ENABLE_ENV, "").strip().lower() == "true"


def _terminate_process_tree(proc: subprocess.Popen[str]) -> None:
    """超时后强制终止命令及其子进程，避免 Shell 子进程继续存活。"""
    if os.name == "nt":
        # 进程以 CREATE_NEW_PROCESS_GROUP 启动，Ctrl-Break 能终止整组子进程；
        # taskkill 在部分受限环境不可用，仅作为兜底。
        try:
            os.kill(proc.pid, signal.CTRL_BREAK_EVENT)
        except OSError:
            pass
        try:
            proc.wait(timeout=0.5)
        except subprocess.TimeoutExpired:
            pass
        try:
            subprocess.run(
                ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
                timeout=5,
            )
        except (OSError, subprocess.SubprocessError):
            pass
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except (OSError, ProcessLookupError, PermissionError):
            pass
    try:
        proc.kill()
    except OSError:
        pass


def _split_command_args(command: str) -> list[str]:
    """安全拆分命令行参数，严禁依赖 shell=True。"""
    tokens = shlex.split(command, posix=(os.name != "nt"))
    if os.name != "nt":
        return tokens
    cleaned: list[str] = []
    for token in tokens:
        if len(token) >= 2 and token[0] == token[-1] and token[0] in {'"', "'"}:
            cleaned.append(token[1:-1])
        else:
            cleaned.append(token)
    return cleaned


def _allowed_command_names(env: Mapping[str, str]) -> frozenset[str]:
    extra_raw = env.get(CONFIG_COMMAND_ALLOWLIST_ENV, "")
    extra = {item.strip().lower() for item in extra_raw.split(",") if item.strip()}
    return DEFAULT_CONFIG_COMMAND_ALLOWLIST | extra


def _is_executable_allowed(exe: str, allowlist: frozenset[str]) -> bool:
    raw = exe.strip()
    if not raw or "/" in raw or "\\" in raw or ":" in raw:
        return False
    if Path(raw).name != raw:
        return False
    name = raw.lower()
    stem = Path(name).stem.lower() if os.name == "nt" else name
    return name in allowlist or stem in allowlist


def _minimal_command_env(env: Mapping[str, str]) -> dict[str, str]:
    """构造最小子进程环境，绝不透传 DATABASE_URL/API_TOKEN 等服务端敏感变量。"""
    return {key: str(env[key]) for key in _MINIMAL_COMMAND_ENV_KEYS if key in env and env[key]}


def _run_config_command(
    command: str,
    *,
    timeout: float,
    environ: Mapping[str, str] | None = None,
    max_stdout_bytes: int = CONFIG_COMMAND_MAX_STDOUT_BYTES,
) -> tuple[str, str | None]:
    """以无 shell 白名单子进程执行 !command，返回 (stdout.strip(), 失败原因)。

    失败原因只含稳定分类，绝不包含命令输出，防止把敏感内容写进诊断或日志。
    """
    env = os.environ if environ is None else environ
    if not command.strip():
        return "", "command_failed"
    try:
        argv = _split_command_args(command)
    except ValueError:
        return "", "command_failed"
    if not argv:
        return "", "command_failed"
    if not _is_executable_allowed(argv[0], _allowed_command_names(env)):
        return "", "command_not_allowed"

    minimal_env = _minimal_command_env(env)
    resolved_exe = shutil.which(argv[0], path=minimal_env.get("PATH"))
    if not resolved_exe:
        return "", "command_failed"
    argv[0] = resolved_exe

    creationflags = 0
    start_new_session = False
    if os.name == "nt":
        creationflags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    else:
        start_new_session = True
    try:
        proc: subprocess.Popen[bytes] = subprocess.Popen(
            argv,
            shell=False,
            env=minimal_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            creationflags=creationflags,
            start_new_session=start_new_session,
        )
    except OSError:
        return "", "command_failed"

    buf = bytearray()
    too_large = False
    read_done = threading.Event()

    def _drain_stdout() -> None:
        nonlocal too_large
        pipe = proc.stdout
        if pipe is None:
            read_done.set()
            return
        try:
            while len(buf) <= max_stdout_bytes:
                chunk = pipe.read(min(4096, max_stdout_bytes + 1 - len(buf)))
                if not chunk:
                    break
                buf.extend(chunk)
            if len(buf) > max_stdout_bytes:
                too_large = True
        except OSError:
            pass
        finally:
            try:
                pipe.close()
            except OSError:
                pass
            read_done.set()

    reader = threading.Thread(target=_drain_stdout, daemon=True)
    reader.start()
    deadline = time.monotonic() + timeout
    while not read_done.is_set():
        remaining = deadline - time.monotonic()
        if remaining <= 0 or too_large:
            break
        read_done.wait(timeout=min(0.05, remaining))

    if too_large or len(buf) > max_stdout_bytes:
        _terminate_process_tree(proc)  # type: ignore[arg-type]
        if proc.stdout is not None:
            try:
                proc.stdout.close()
            except OSError:
                pass
        reader.join(timeout=1.0)
        return "", "command_output_too_large"

    remaining = deadline - time.monotonic()
    if remaining <= 0 and proc.poll() is None:
        _terminate_process_tree(proc)  # type: ignore[arg-type]
        reader.join(timeout=1.0)
        return "", "command_timeout"
    try:
        proc.wait(timeout=max(0.01, remaining))
    except subprocess.TimeoutExpired:
        _terminate_process_tree(proc)  # type: ignore[arg-type]
        reader.join(timeout=1.0)
        return "", "command_timeout"
    reader.join(timeout=0.5)
    if proc.returncode != 0:
        return "", "command_failed"
    return bytes(buf).decode("utf-8", errors="replace").strip(), None


def _env_var_allowed(
    name: str,
    allowed_env: Callable[[str], bool] | Collection[str] | None,
) -> bool:
    if allowed_env is None:
        return True
    if callable(allowed_env):
        return bool(allowed_env(name))
    return name in allowed_env


def _resolve_variables(
    value: str,
    *,
    field: str,
    environ: Mapping[str, str],
    issues: list[ConfigIssue],
    allowed_env: Callable[[str], bool] | Collection[str] | None = None,
) -> str:
    """替换字符串中的 $$ / $VAR / ${VAR} / ${VAR:-default}。"""

    def replace(match: re.Match[str]) -> str:
        if match.group("escaped") is not None:
            return "$"
        braced = match.group("braced")
        name = braced or match.group("plain")
        if not _env_var_allowed(name, allowed_env):
            issues.append(
                ConfigIssue(field=field, expression=match.group(0), reason="disallowed_env")
            )
            return match.group(0)
        env_value = environ.get(name)
        # 已定义且非空：直接取环境值；空串视为未提供，优先走 :- 默认值。
        if env_value:
            return env_value
        if braced is not None and match.group("default") is not None:
            return match.group("default") or ""
        if env_value is not None:
            # 已定义为空串且没有默认值：按“已定义”返回空串，不标记未解析。
            return env_value
        issues.append(ConfigIssue(field=field, expression=match.group(0), reason="unresolved"))
        return match.group(0)

    return _CONFIG_VAR_PATTERN.sub(replace, value)


def resolve_config_value(
    value: str,
    *,
    field: str = "",
    environ: Mapping[str, str] | None = None,
    allow_commands: bool | None = None,
    command_timeout: float = CONFIG_COMMAND_TIMEOUT_SECONDS,
    allowed_env: Callable[[str], bool] | Collection[str] | None = None,
) -> ConfigResolution:
    """解析单个字符串配置值（支持 $$ / \\! 转义与受控环境变量白名单）。

    未定义且无默认值的变量保留原字面量并标记 unresolved；命令替换默认关闭，
    关闭或不允许时绝不执行，失败时不抛错、不阻断应用启动。
    """
    env = os.environ if environ is None else environ
    enabled = config_commands_enabled(env) if allow_commands is None else allow_commands
    issues: list[ConfigIssue] = []
    stripped = value.lstrip()
    if stripped.startswith("\\!"):
        unescaped = value.replace("\\!", "!", 1)
        resolved_escaped = _resolve_variables(
            unescaped, field=field, environ=env, issues=issues, allowed_env=allowed_env
        )
        return ConfigResolution(resolved_escaped, tuple(issues))
    if stripped.startswith("!"):
        # 命令原文可能内嵌密钥，诊断只记录类别标记；返回值语义保持不变。
        expression = CONFIG_COMMAND_EXPRESSION_MASK
        if not enabled:
            issues.append(
                ConfigIssue(field=field, expression=expression, reason="commands_disabled")
            )
            return ConfigResolution(value, tuple(issues))
        output, reason = _run_config_command(stripped[1:], timeout=command_timeout, environ=env)
        if reason is not None:
            issues.append(ConfigIssue(field=field, expression=expression, reason=reason))
            return ConfigResolution(value, tuple(issues))
        return ConfigResolution(output, ())
    resolved = _resolve_variables(
        value, field=field, environ=env, issues=issues, allowed_env=allowed_env
    )
    return ConfigResolution(resolved, tuple(issues))


def resolve_config_data(
    data: Any,
    *,
    field: str = "",
    environ: Mapping[str, str] | None = None,
    allow_commands: bool | None = None,
    command_timeout: float = CONFIG_COMMAND_TIMEOUT_SECONDS,
    allowed_env: Callable[[str], bool] | Collection[str] | None = None,
) -> ConfigResolution:
    """递归解析映射/列表/元组中的字符串值，路径用点号 + 下标表示。"""
    env = os.environ if environ is None else environ
    enabled = config_commands_enabled(env) if allow_commands is None else allow_commands
    issues: list[ConfigIssue] = []

    def walk(node: Any, path: str) -> Any:
        if isinstance(node, str):
            result = resolve_config_value(
                node,
                field=path,
                environ=env,
                allow_commands=enabled,
                command_timeout=command_timeout,
                allowed_env=allowed_env,
            )
            issues.extend(result.issues)
            return result.value
        if isinstance(node, Mapping):
            return {
                key: walk(item, f"{path}.{key}" if path else str(key)) for key, item in node.items()
            }
        if isinstance(node, tuple):
            return tuple(walk(item, f"{path}[{index}]") for index, item in enumerate(node))
        if isinstance(node, list):
            return [walk(item, f"{path}[{index}]") for index, item in enumerate(node)]
        return node

    return ConfigResolution(walk(data, field), tuple(issues))


async def aresolve_config_value(
    value: str,
    *,
    field: str = "",
    environ: Mapping[str, str] | None = None,
    allow_commands: bool | None = None,
    command_timeout: float = CONFIG_COMMAND_TIMEOUT_SECONDS,
    allowed_env: Callable[[str], bool] | Collection[str] | None = None,
) -> ConfigResolution:
    """异步路径专用包装：把潜在阻塞的子进程命令卸载到工作线程。"""
    return await asyncio.to_thread(
        resolve_config_value,
        value,
        field=field,
        environ=environ,
        allow_commands=allow_commands,
        command_timeout=command_timeout,
        allowed_env=allowed_env,
    )


async def aresolve_config_data(
    data: Any,
    *,
    field: str = "",
    environ: Mapping[str, str] | None = None,
    allow_commands: bool | None = None,
    command_timeout: float = CONFIG_COMMAND_TIMEOUT_SECONDS,
    allowed_env: Callable[[str], bool] | Collection[str] | None = None,
) -> ConfigResolution:
    """异步递归解析包装，避免阻塞 FastAPI 事件循环。"""
    return await asyncio.to_thread(
        resolve_config_data,
        data,
        field=field,
        environ=environ,
        allow_commands=allow_commands,
        command_timeout=command_timeout,
        allowed_env=allowed_env,
    )


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=(".env", "../.env"),
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls,
        init_settings,
        env_settings,
        dotenv_settings,
        file_secret_settings,
    ):
        """Prefer the project .env over ambient shell variables (CR-13 决策).

        环境变量优先是 pydantic 默认顺序，但对本机开发不安全：shell 里可能
        有其他项目的 DATABASE_URL（真实发生过）。本地优先 = .env 赢；
        容器场景不受影响，因为 Docker Compose 的 environment: 本来就
        覆盖 env_file:。
        """

        return (init_settings, dotenv_settings, env_settings, file_secret_settings)

    app_name: str = "CodeHive"
    app_version: str = "0.1.0"
    env: str = "dev"
    api_prefix: str = "/api"

    database_url: str = "postgresql+asyncpg://codehive:codehive@localhost:5433/codehive"

    # 分号分隔的允许根目录；浏览器只能浏览这些目录。
    # 默认为空（平台无关）：示例目录始终自动可用，其他根请显式配置。
    workspace_roots: str = ""
    workspace_mode: str = "local"  # local | server
    clone_root: Path = Field(default_factory=lambda: Path.home() / ".codehive" / "clones")
    worktree_root: Path = Field(default_factory=lambda: Path.home() / ".codehive" / "worktrees")
    # clone 目标主机的私网检查：解析 DNS 并拒绝解析到私网/环回的地址。
    # 开发机挂着 fake-IP 代理（所有域名解析到 198.18.0.0/15）时可设 false，
    # 仅保留 IP 字面量检查；内部 Git 服务器用 allowlist 放行。
    clone_resolve_hosts: bool = True
    clone_private_host_allowlist: str = ""
    max_file_bytes: int = 1_000_000
    max_workspace_files: int = 50_000

    supported_languages: str = "python,java"

    embedding_provider: str = "hash"  # hash | openai | local
    embedding_model: str = "hash-1024"
    embedding_dim: int = 1024
    openai_base_url: str = "https://api.deepseek.com/v1"
    openai_api_key: str = ""

    llm_base_url: str = "https://api.deepseek.com/v1"
    llm_api_key: str = ""
    llm_model: str = "deepseek-chat"
    # 网页/文档抓取（web_fetch）默认使用 DeepSeek Fetch API（POST https://api.deepseek.com/v1/tools/fetch）
    web_fetch_url: str = "https://api.deepseek.com/v1/tools/fetch"
    web_fetch_api_key: str = ""
    # 按角色覆盖对话模型；JSON，例如 {"planner":"qwen-max","coder":"qwen-plus"}。
    llm_role_models: str = ""
    llm_temperature: float = 0.1
    llm_max_tokens: int = 8192
    # 上下文窗口大小（token），用于在 AI 面板展示用量；按所用模型调整。
    llm_context_window: int = 1_000_000

    # ---- 出站网络治理（审计 #12） ----
    # 显式代理地址（http:// / https://）。留空表示不额外指定代理；
    # 此时是否沿用 HTTP_PROXY / HTTPS_PROXY 由 llm_trust_env_proxy 决定。
    llm_proxy_url: str = ""
    # 是否信任环境变量代理（httpx trust_env）。设为 false 可完全绕开系统代理。
    llm_trust_env_proxy: bool = True
    # 共享 HTTP 客户端的单次操作超时（connect/read/write/pool，秒）。
    llm_http_timeout_s: float = 120.0
    # 流式读取空闲超时（秒）：SSE 两次数据之间超过该间隔即中断为可重试错误。
    # 0 表示关闭独立看门狗（仍受上面的 HTTP 操作超时约束）。
    llm_stream_idle_timeout_s: float = 0.0
    # 全局自定义请求头（JSON 对象），对全部供应商生效。
    # 合并顺序：供应商预设 < 全局自定义 < provider 级自定义 < 鉴权头。
    llm_custom_headers: str = ""
    # provider / profile 级自定义请求头（JSON 对象，键为 provider 或 profile id）。
    llm_provider_headers: str = ""

    # Anthropic Prompt Cache 保留档位：short（默认 5 分钟）| long（1 小时）。
    # long 仅在模型目录声明了 1h TTL 能力时下发；缓存写入会按 1h 费率计费。
    llm_cache_retention: str = "short"

    sandbox_mode: str = "subprocess"  # subprocess | docker
    # Agent 终端命令工具（pwsh）默认使用的终端 Shell：powershell | pwsh | bash | git_bash | cmd | sh
    default_terminal_shell: str = "powershell"
    # 仓库级执行配置信任门（审计发现 7/8/9）：deny（默认）时，被摄取仓库
    # 自带的 .codehive|agents 下的 hooks.json / mcp.json / skills 与
    # .mcp.json 一律不生效，只有用户 home 目录下的配置会加载——克隆一个
    # 恶意仓库不应获得执行命令的能力。设为 allow 恢复旧行为。
    workspace_exec_config: str = "deny"  # deny | allow
    # MCP：总开关；单个服务器还要在 .mcp.json 里显式 enabled=true 才会被启动
    mcp_enabled: bool = True
    # Deferred Tools：当动态/MCP 工具较多时默认按需检索激活，避免前缀膨胀。
    deferred_tools_enabled: bool = True
    deferred_tools_threshold: int = 8
    # 用户自定义动态扩展加载与 /reload 热重载开关（项目级扩展仍受 TRUSTED 信任门控制）。
    dynamic_extensions_enabled: bool = True
    # 扩展/技能包安装开关与允许的本地包根目录（分号或 os.pathsep 分隔；默认仅允许工作区自身）。
    packages_install_enabled: bool = False
    packages_local_allow_roots: str = ""
    # Codemode 脚本化工具编排开关、单次调用步数与超时上限（默认关闭，需显式开启）。
    codemode_enabled: bool = False
    codemode_max_calls: int = 25
    codemode_timeout_s: float = 30.0
    # Hooks：总开关；单个 hook 还要在 .codehive/hooks.json 里显式 enabled=true
    hooks_enabled: bool = True
    # LSP：常驻语言服务器跨文件语义诊断开关与空闲自动回收超时（秒）
    lsp_enabled: bool = True
    lsp_idle_timeout_s: float = 300.0
    # 请求日志：达到该耗时（毫秒）或状态码 >=400 时用 INFO，其余用 DEBUG。
    request_log_slow_ms: int = 500
    # 可选的 API Token；为空时不做鉴权（local-first 默认）。
    api_token: str = ""
    # H2 收口 6（docs/65）：messages writer feature flag。
    # False（默认）= 现有 persist 直写 messages，生产行为与切换前逐行一致；
    # True = 不直接插 Message 行，改由 ledger 投影（MessageProjector.project）生成，
    # 避免 persist 与 projector 双写。默认关闭，仅作迁移准备，不代表 H2 完成。
    chat_ledger_projection_writer: bool = False
    # Coding 模式默认不每轮前置自动 hybrid_search（由 Agent 按需调用检索工具）。
    chat_auto_rag_enabled: bool = False
    # Agent 工具循环与子代理轮次上限。
    # 工具循环轮数：一轮 = 模型一次工具调用回合。35 轮用于支撑 Coding 多步探查与修复闭环。
    agent_max_tool_rounds: int = 35
    agent_subagent_rounds: int = 4
    # Prompt Cache 生命周期管理（审计 #26）：会话级 TTL 预热开关与最小预期节省
    # 门槛（美元）。模型目录没有 TTL 元数据（如本地网关）时预热自动停用。
    agent_prompt_cache_warming: bool = True
    agent_prompt_cache_warming_min_savings_usd: float = 0.05
    # 分层记忆：core memory 保留在 memory.md，归档记忆进 Postgres。
    memory_v2_enabled: bool = True
    memory_auto_extract_enabled: bool = True
    memory_extract_model: str = ""
    memory_extract_max_chars: int = 8000
    memory_retrieval_top_k: int = 8
    memory_inject_max_chars: int = 1200
    memory_core_limit: int = 4000
    memory_reflect_interval_hours: int = 24
    memory_retention_days: int = 180
    sandbox_python_image: str = "codehive/sandbox-python:0.1"
    sandbox_java_image: str = "codehive/sandbox-java:0.1"
    sandbox_java_cache_volume: str = "codehive-m2"
    sandbox_timeout_python: int = 120
    sandbox_timeout_java: int = 300
    sandbox_memory_python: str = "512m"
    sandbox_memory_java: str = "1g"

    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    @property
    def workspace_root_paths(self) -> list[Path]:
        paths: list[Path] = []
        for raw in self.workspace_roots.split(";"):
            value = raw.strip()
            if value:
                paths.append(Path(value).expanduser())

        # Ship the bundled examples as an always-available demo root.
        examples = Path(__file__).resolve().parents[3] / "examples"
        if examples.is_dir() and examples not in paths:
            paths.append(examples)
        return paths

    @property
    def supported_language_list(self) -> list[str]:
        return [
            item.strip().lower() for item in self.supported_languages.split(",") if item.strip()
        ]

    @property
    def cors_origin_list(self) -> list[str]:
        return [item.strip() for item in self.cors_origins.split(",") if item.strip()]

    @property
    def clone_private_allowlist_set(self) -> set[str]:
        return {
            item.strip() for item in self.clone_private_host_allowlist.split(",") if item.strip()
        }

    @property
    def workspace_exec_config_allows_repo(self) -> bool:
        return self.workspace_exec_config.strip().lower() == "allow"

    def ensure_dirs(self) -> None:
        self.clone_root.mkdir(parents=True, exist_ok=True)
        self.worktree_root.mkdir(parents=True, exist_ok=True)

    @property
    def llm_configured(self) -> bool:
        return bool(self.llm_api_key.strip())

    @property
    def embedding_configured(self) -> bool:
        return self.embedding_provider == "hash" or bool(self.openai_api_key.strip())


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()


settings = get_settings()
