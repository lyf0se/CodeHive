from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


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
