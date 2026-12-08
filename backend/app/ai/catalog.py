"""Provider presets for LLM and embedding configuration.

Presets only pre-fill the settings form. Every field stays editable, so a
local gateway, a proxy or a model id published tomorrow can be used without
touching code.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal


@dataclass(frozen=True)
class ModelPreset:
    """内置目录的一条模型记录（离线元数据，不需要密钥即可列出）。"""

    id: str
    label: str
    # 0 表示未知，交由 model_directory 的 suggest_* 按命名推断。
    context_tokens: int = 0
    max_output_tokens: int = 0
    # chat / vision / embedding / classifier / image（#31 多类型模型运行时）
    modality: str = "chat"
    # 模型类型与线协议画像，例如 {"model_type": "classifier", "protocol": "openai"}。
    meta: dict[str, Any] = field(default_factory=dict)
    reasoning: bool | None = None
    thinking_level_map: dict[str, str | None] | None = None
    input_modalities: tuple[str, ...] | None = None
    pricing: dict[str, float] | None = None
    adaptive_thinking: bool = False
    # Prompt Cache 生命周期（秒），仅收录可确认的上游 TTL：
    # short 对应默认短暂缓存（如 Anthropic 5 分钟），long 对应显式长缓存（如 1 小时）。
    # 0 表示未知/不适用——本地网关没有 TTL 信息时，缓存预热会自动停用。
    prompt_cache_ttl_short_s: int = 0
    prompt_cache_ttl_long_s: int = 0


@dataclass(frozen=True)
class ProviderCompat:
    """OpenAI / Anthropic 兼容网关声明式参数差异。"""

    max_tokens_field: Literal["max_tokens", "max_completion_tokens"] = "max_tokens"
    thinking_format: Literal[
        "openai", "openrouter", "deepseek", "together", "zai", "qwen", "anthropic"
    ] = "openai"
    supports_store: bool = True
    supports_developer_role: bool = True
    requires_reasoning_content: bool = False
    supports_reasoning_effort: bool = True
    force_adaptive_thinking: bool = False


@dataclass(frozen=True)
class ProviderPreset:
    id: str
    label: str
    description: str
    base_url: str
    models: tuple[ModelPreset, ...]
    default_model: str
    docs_url: str = ""
    requires_key: bool = True
    supports_dimensions: bool = False
    custom: bool = False
    default_dim: int = 1024
    extra_body: dict[str, Any] = field(default_factory=dict)
    # 工具调用专用覆盖：少数推理模型关闭思考链后不再发起 tool call，
    # 这里只对 complete_with_tools 重新打开。
    tool_extra_body: dict[str, Any] = field(default_factory=dict)
    # 默认线协议（openai | responses | anthropic）。
    protocol: str = "openai"
    # 供应商附加静态请求头。
    headers: dict[str, str] = field(default_factory=dict)
    # 兼容参数开关（思考参数名、max_tokens 字段等）。
    compat: ProviderCompat = field(default_factory=ProviderCompat)
    # 分组类别：primary | gateway | global | domestic | local。
    category: str = "domestic"
    # 未在界面填写密钥时依次尝试的环境变量（第一个非空值生效）。
    env_keys: tuple[str, ...] = ()


_QWEN_MODELS = (
    ModelPreset("qwen3.8-max", "qwen3.8-max · 旗舰", 256_000, 32_768),
    ModelPreset("qwen3.7-plus", "qwen3.7-plus · 均衡", 131_072, 16_384),
    ModelPreset("qwen3.8-flash", "qwen3.8-flash · 快速", 131_072, 8_192),
    ModelPreset("qwen3-coder-plus", "qwen3-coder-plus · 代码", 131_072, 16_384),
)

LLM_PROVIDERS: tuple[ProviderPreset, ...] = (
    ProviderPreset(
        id="deepseek",
        label="DeepSeek",
        description="DeepSeek 官方接口，支持实时同步推理与长上下文模型。",
        base_url="https://api.deepseek.com/v1",
        models=(
            ModelPreset(
                "deepseek-flash",
                "deepseek-flash · 极速推理",
                1_000_000,
                65_536,
                reasoning=True,
                thinking_level_map={
                    "off": "none",
                    "minimal": None,
                    "low": "low",
                    "medium": "medium",
                    "high": "high",
                    "xhigh": None,
                    "max": "max",
                },
                input_modalities=("text", "image"),
            ),
            ModelPreset(
                "deepseek-v4-pro",
                "deepseek-v4-pro · 旗舰推理",
                1_000_000,
                65_536,
                reasoning=True,
                thinking_level_map={
                    "off": "none",
                    "minimal": None,
                    "low": "low",
                    "medium": "medium",
                    "high": "high",
                    "xhigh": None,
                    "max": "max",
                },
                input_modalities=("text", "image"),
            ),
        ),
        default_model="deepseek-flash",
        docs_url="https://api-docs.deepseek.com/",
        compat=ProviderCompat(
            supports_store=False,
            thinking_format="deepseek",
            requires_reasoning_content=True,
        ),
        category="domestic",
        env_keys=("DEEPSEEK_API_KEY",),
    ),
    ProviderPreset(
        id="zai",
        label="智谱 Coding Plan · 国际",
        description="Z.AI Coding Plan 国际端点，内置 GLM-4.7 / GLM-5 系列。",
        base_url="https://api.z.ai/api/coding/paas/v4",
        models=(
            ModelPreset("glm-5.2", "glm-5.2 · 旗舰", 204_800, 16_384),
            ModelPreset("glm-5-turbo", "glm-5-turbo · 快速", 204_800, 16_384),
            ModelPreset("glm-4.7", "glm-4.7 · 编程", 204_800, 16_384),
        ),
        default_model="glm-5.2",
        docs_url="https://docs.z.ai/",
        compat=ProviderCompat(
            supports_store=False,
            thinking_format="zai",
            requires_reasoning_content=True,
        ),
        category="domestic",
        env_keys=("ZAI_API_KEY",),
    ),
    ProviderPreset(
        id="zai-coding-cn",
        label="智谱 Coding Plan · 国内",
        description="BigModel 国内 Coding Plan 专属端点，低延迟国内直连。",
        base_url="https://open.bigmodel.cn/api/coding/paas/v4",
        models=(
            ModelPreset("glm-5.3", "glm-5.3 · 旗舰", 204_800, 16_384),
            ModelPreset("glm-5.3-flash", "glm-5.3-flash · 快速", 204_800, 16_384),
            ModelPreset("glm-4.6v", "glm-4.6v · 多模态", 131_072, 8_192, "vision"),
        ),
        default_model="glm-5.3",
        docs_url="https://open.bigmodel.cn/dev/api",
        compat=ProviderCompat(
            supports_store=False,
            thinking_format="zai",
            requires_reasoning_content=True,
        ),
        category="domestic",
        env_keys=("ZAI_CODING_CN_API_KEY",),
    ),
    ProviderPreset(
        id="minimax",
        label="MiniMax · 国际",
        description="MiniMax 国际 Anthropic 兼容端点。",
        base_url="https://api.minimax.io/anthropic",
        models=(
            ModelPreset("MiniMax-M2.7", "MiniMax-M2.7", 204_800, 16_384),
            ModelPreset("MiniMax-M2.7-highspeed", "MiniMax-M2.7-highspeed · 极速", 204_800, 16_384),
        ),
        default_model="MiniMax-M2.7",
        docs_url="https://platform.minimax.io/docs",
        protocol="anthropic",
        category="domestic",
        env_keys=("MINIMAX_API_KEY",),
    ),
    ProviderPreset(
        id="minimax-cn",
        label="MiniMax · 国内",
        description="MiniMax 国内开放平台 Anthropic 兼容端点。",
        base_url="https://api.minimaxi.com/anthropic",
        models=(
            ModelPreset("MiniMax-M2.7", "MiniMax-M2.7", 204_800, 16_384),
            ModelPreset("MiniMax-M2.7-highspeed", "MiniMax-M2.7-highspeed · 极速", 204_800, 16_384),
        ),
        default_model="MiniMax-M2.7",
        docs_url="https://platform.minimaxi.com/docs",
        protocol="anthropic",
        category="domestic",
        env_keys=("MINIMAX_CN_API_KEY",),
    ),
    ProviderPreset(
        id="moonshotai",
        label="Moonshot AI · 国际",
        description="Moonshot 国际平台，内置 Kimi K2 / K3 系列模型。",
        base_url="https://api.moonshot.ai/v1",
        models=(
            ModelPreset(
                "kimi-k2.5",
                "kimi-k2.5 · 旗舰",
                262_144,
                16_384,
                reasoning=True,
                input_modalities=("text", "image"),
            ),
            ModelPreset(
                "kimi-k2-thinking", "kimi-k2-thinking · 推理", 262_144, 16_384, reasoning=True
            ),
        ),
        default_model="kimi-k2.5",
        docs_url="https://platform.moonshot.ai/docs",
        compat=ProviderCompat(
            supports_store=False,
            thinking_format="deepseek",
            requires_reasoning_content=True,
        ),
        category="domestic",
        env_keys=("MOONSHOT_API_KEY",),
    ),
    ProviderPreset(
        id="moonshotai-cn",
        label="Moonshot AI · 国内",
        description="Moonshot 国内开放平台（api.moonshot.cn），长上下文代码友好。",
        base_url="https://api.moonshot.cn/v1",
        models=(
            ModelPreset(
                "kimi-k2.5",
                "kimi-k2.5 · 旗舰",
                262_144,
                16_384,
                reasoning=True,
                input_modalities=("text", "image"),
            ),
            ModelPreset(
                "kimi-k2-turbo-preview", "kimi-k2-turbo · 快速", 262_144, 8_192, reasoning=False
            ),
            ModelPreset(
                "kimi-k2-thinking", "kimi-k2-thinking · 推理", 262_144, 16_384, reasoning=True
            ),
        ),
        default_model="kimi-k2.5",
        docs_url="https://platform.moonshot.cn/docs/",
        compat=ProviderCompat(
            supports_store=False,
            thinking_format="deepseek",
            requires_reasoning_content=True,
        ),
        category="domestic",
        env_keys=("MOONSHOT_API_KEY",),
    ),
    ProviderPreset(
        id="kimi-coding",
        label="Kimi For Coding",
        description="Kimi 编程订阅专属网关（api.kimi.com/coding/v1）。",
        base_url="https://api.kimi.com/coding/v1",
        models=(
            ModelPreset("kimi-for-coding", "kimi-for-coding", 262_144, 32_768, reasoning=True),
            ModelPreset(
                "k2p5",
                "k2p5 · 长上下文",
                262_144,
                32_768,
                reasoning=True,
                input_modalities=("text", "image"),
            ),
        ),
        default_model="kimi-for-coding",
        docs_url="https://www.kimi.com/coding",
        compat=ProviderCompat(
            supports_store=False,
            thinking_format="deepseek",
            requires_reasoning_content=True,
        ),
        category="domestic",
        env_keys=("KIMI_API_KEY",),
    ),
    ProviderPreset(
        id="qwen-token-plan",
        label="Qwen Token Plan · 国际",
        description="阿里云国际版 Qwen Token Plan 网关。",
        base_url="https://token-plan.maas.qwencloudapi.com/compatible-mode/v1",
        models=_QWEN_MODELS,
        default_model="qwen3.7-plus",
        docs_url="https://www.alibabacloud.com/help/en/model-studio/",
        compat=ProviderCompat(supports_store=False, thinking_format="qwen"),
        category="domestic",
        env_keys=("QWEN_TOKEN_PLAN_TEAM_API_KEY", "QWEN_TOKEN_PLAN_API_KEY"),
    ),
    ProviderPreset(
        id="qwen-token-plan-cn",
        label="Qwen Token Plan · 国内",
        description="阿里云国内版 Qwen Token Plan 兼容网关。",
        base_url="https://token-plan.maas.qianwenaiapi.com/compatible-mode/v1",
        models=_QWEN_MODELS,
        default_model="qwen3.7-plus",
        docs_url="https://help.aliyun.com/zh/model-studio/",
        compat=ProviderCompat(supports_store=False, thinking_format="qwen"),
        category="domestic",
        env_keys=("QWEN_TOKEN_PLAN_TEAM_CN_API_KEY", "QWEN_TOKEN_PLAN_CN_API_KEY"),
    ),
    ProviderPreset(
        id="xiaomi",
        label="小米 MiMo",
        description="Xiaomi MiMo 官方开放接口。",
        base_url="https://api.xiaomimimo.com/v1",
        models=(ModelPreset("mimo-v2-flash", "mimo-v2-flash · 推理", 131_072, 16_384),),
        default_model="mimo-v2-flash",
        docs_url="https://platform.xiaomimimo.com/",
        compat=ProviderCompat(
            supports_store=False,
            thinking_format="deepseek",
            requires_reasoning_content=True,
        ),
        category="domestic",
        env_keys=("XIAOMI_API_KEY",),
    ),
    ProviderPreset(
        id="ant-ling",
        label="蚂蚁百灵 Ant Ling",
        description="蚂蚁集团百灵开放平台接口。",
        base_url="https://api.ant-ling.com/v1",
        models=(
            ModelPreset("Ling-3.0-flash", "Ling-3.0-flash", 131_072, 16_384),
            ModelPreset("Ring-2.6-1T", "Ring-2.6-1T · 推理", 131_072, 16_384),
        ),
        default_model="Ling-3.0-flash",
        compat=ProviderCompat(supports_store=False, thinking_format="deepseek"),
        category="domestic",
        env_keys=("ANT_LING_API_KEY",),
    ),
    ProviderPreset(
        id="openai",
        label="OpenAI",
        description="官方接口，需要可访问 api.openai.com 的网络。",
        base_url="https://api.openai.com/v1",
        models=(
            ModelPreset(
                "gpt-4.1",
                "gpt-4.1",
                1_047_576,
                32_768,
                reasoning=False,
                input_modalities=("text", "image"),
                prompt_cache_ttl_short_s=300,
            ),
            ModelPreset(
                "gpt-4.1-mini",
                "gpt-4.1-mini",
                1_047_576,
                32_768,
                reasoning=False,
                input_modalities=("text", "image"),
                prompt_cache_ttl_short_s=300,
            ),
            ModelPreset(
                "o4-mini",
                "o4-mini · 推理",
                200_000,
                100_000,
                reasoning=True,
                thinking_level_map={
                    "off": None,
                    "minimal": None,
                    "low": "low",
                    "medium": "medium",
                    "high": "high",
                    "xhigh": None,
                    "max": None,
                },
                input_modalities=("text", "image"),
                prompt_cache_ttl_short_s=300,
            ),
            ModelPreset(
                "gpt-4o",
                "gpt-4o",
                128_000,
                16_384,
                reasoning=False,
                input_modalities=("text", "image"),
                prompt_cache_ttl_short_s=300,
            ),
            ModelPreset(
                "o3-mini",
                "o3-mini · 推理",
                200_000,
                16_384,
                reasoning=True,
                thinking_level_map={
                    "off": None,
                    "minimal": None,
                    "low": "low",
                    "medium": "medium",
                    "high": "high",
                    "xhigh": None,
                    "max": None,
                },
                input_modalities=("text",),
                prompt_cache_ttl_short_s=300,
            ),
        ),
        default_model="gpt-4.1-mini",
        docs_url="https://platform.openai.com/docs",
        category="primary",
        env_keys=("OPENAI_API_KEY",),
    ),
    ProviderPreset(
        id="anthropic",
        label="Anthropic Claude",
        description="Claude 官方 Messages 协议端点（支持扩展思考与提示词缓存）。",
        base_url="https://api.anthropic.com",
        models=(
            ModelPreset(
                "claude-sonnet-4-5",
                "claude-sonnet-4-5 · 均衡推理",
                200_000,
                64_000,
                reasoning=True,
                input_modalities=("text", "image"),
                prompt_cache_ttl_short_s=300,
                prompt_cache_ttl_long_s=3600,
            ),
            ModelPreset(
                "claude-opus-4-6",
                "claude-opus-4-6 · 旗舰",
                200_000,
                64_000,
                reasoning=True,
                thinking_level_map={
                    "off": "off",
                    "minimal": None,
                    "low": "low",
                    "medium": "medium",
                    "high": "high",
                    "xhigh": None,
                    "max": "max",
                },
                input_modalities=("text", "image"),
                adaptive_thinking=True,
                prompt_cache_ttl_short_s=300,
                prompt_cache_ttl_long_s=3600,
            ),
            ModelPreset(
                "claude-haiku-4-5",
                "claude-haiku-4-5 · 快速",
                200_000,
                64_000,
                reasoning=True,
                input_modalities=("text", "image"),
                prompt_cache_ttl_short_s=300,
                prompt_cache_ttl_long_s=3600,
            ),
        ),
        default_model="claude-sonnet-4-5",
        docs_url="https://docs.anthropic.com/",
        protocol="anthropic",
        compat=ProviderCompat(thinking_format="anthropic", force_adaptive_thinking=False),
        category="primary",
        env_keys=("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_OAUTH_TOKEN"),
    ),
    ProviderPreset(
        id="github-copilot",
        label="GitHub Copilot",
        description="使用 GitHub Copilot 账号的 OAuth 令牌访问 OpenAI 兼容端点。",
        base_url="https://api.githubcopilot.com",
        models=(
            ModelPreset(
                "gpt-4o",
                "gpt-4o",
                128_000,
                16_384,
                input_modalities=("text", "image"),
            ),
            ModelPreset(
                "claude-sonnet-4-5",
                "claude-sonnet-4-5",
                200_000,
                64_000,
                reasoning=True,
                input_modalities=("text", "image"),
            ),
        ),
        default_model="gpt-4o",
        docs_url="https://docs.github.com/copilot",
        category="global",
    ),
    ProviderPreset(
        id="openrouter",
        label="OpenRouter",
        description="多模型统一路由网关，支持 /models 实时同步全量定价与上下文窗口。",
        base_url="https://openrouter.ai/api/v1",
        models=(
            ModelPreset("anthropic/claude-sonnet-4", "anthropic/claude-sonnet-4", 200_000, 64_000),
            ModelPreset("openai/gpt-4.1", "openai/gpt-4.1", 1_047_576, 32_768),
            ModelPreset("deepseek/deepseek-r1", "deepseek/deepseek-r1 · 推理", 163_840, 16_384),
            ModelPreset("google/gemini-2.5-pro", "google/gemini-2.5-pro · 推理", 1_048_576, 65_536),
        ),
        default_model="anthropic/claude-sonnet-4",
        docs_url="https://openrouter.ai/docs",
        compat=ProviderCompat(thinking_format="openrouter"),
        category="gateway",
        env_keys=("OPENROUTER_API_KEY",),
    ),
    ProviderPreset(
        id="vercel-ai-gateway",
        label="Vercel AI Gateway",
        description="Vercel 统一网关，默认通过 Anthropic Messages 协议转发多模型。",
        base_url="https://ai-gateway.vercel.sh",
        models=(
            ModelPreset(
                "anthropic/claude-sonnet-4-5", "anthropic/claude-sonnet-4-5", 200_000, 64_000
            ),
            ModelPreset("alibaba/qwen-3-32b", "alibaba/qwen-3-32b", 131_072, 16_384),
        ),
        default_model="anthropic/claude-sonnet-4-5",
        docs_url="https://vercel.com/docs/ai-gateway",
        protocol="anthropic",
        category="gateway",
        env_keys=("AI_GATEWAY_API_KEY",),
    ),
    ProviderPreset(
        id="opencode",
        label="OpenCode Zen",
        description="OpenCode 推理网关，支持多厂商主流编程模型。",
        base_url="https://opencode.ai/inference/openai/v1",
        models=(
            ModelPreset("big-pickle", "big-pickle", 200_000, 32_000),
            ModelPreset("beam-free", "beam-free", 128_000, 16_384),
        ),
        default_model="big-pickle",
        docs_url="https://opencode.ai/docs",
        compat=ProviderCompat(supports_store=False),
        category="gateway",
        env_keys=("OPENCODE_API_KEY",),
    ),
    ProviderPreset(
        id="opencode-go",
        label="OpenCode Go",
        description="OpenCode Go 编程订阅网关，共用 OPENCODE_API_KEY。",
        base_url="https://opencode.ai/inference/go/openai/v1",
        models=(
            ModelPreset("beam-free", "beam-free", 128_000, 16_384),
            ModelPreset("glm-5.2", "glm-5.2", 204_800, 16_384),
        ),
        default_model="beam-free",
        docs_url="https://opencode.ai/docs",
        compat=ProviderCompat(supports_store=False),
        category="gateway",
        env_keys=("OPENCODE_API_KEY",),
    ),
    ProviderPreset(
        id="xai",
        label="xAI Grok",
        description="xAI 官方接口，默认使用 Responses 线协议。",
        base_url="https://api.x.ai/v1",
        models=(
            ModelPreset("grok-3", "grok-3", 131_072, 16_384),
            ModelPreset("grok-3-mini", "grok-3-mini · 推理", 131_072, 16_384),
        ),
        default_model="grok-3",
        docs_url="https://docs.x.ai/",
        protocol="responses",
        category="global",
        env_keys=("XAI_API_KEY",),
    ),
    ProviderPreset(
        id="groq",
        label="Groq",
        description="Groq LPU 超低延迟推理接口。",
        base_url="https://api.groq.com/openai/v1",
        models=(
            ModelPreset("openai/gpt-oss-120b", "gpt-oss-120b · 推理", 131_072, 16_384),
            ModelPreset("llama-3.3-70b-versatile", "llama-3.3-70b-versatile", 131_072, 32_768),
        ),
        default_model="openai/gpt-oss-120b",
        docs_url="https://console.groq.com/docs",
        category="global",
        env_keys=("GROQ_API_KEY",),
    ),
    ProviderPreset(
        id="cerebras",
        label="Cerebras",
        description="Cerebras WSE 高速推理接口。",
        base_url="https://api.cerebras.ai/v1",
        models=(
            ModelPreset("gpt-oss-120b", "gpt-oss-120b · 推理", 131_072, 16_384),
            ModelPreset("qwen-3-32b", "qwen-3-32b", 131_072, 16_384),
        ),
        default_model="gpt-oss-120b",
        docs_url="https://inference-docs.cerebras.ai/",
        compat=ProviderCompat(supports_store=False, supports_developer_role=False),
        category="global",
        env_keys=("CEREBRAS_API_KEY",),
    ),
    ProviderPreset(
        id="fireworks",
        label="Fireworks AI",
        description="Fireworks AI 推理平台，支持 Anthropic Messages 协议。",
        base_url="https://api.fireworks.ai/inference",
        models=(
            ModelPreset(
                "accounts/fireworks/models/deepseek-r1",
                "Fireworks DeepSeek-R1 · 推理",
                163_840,
                16_384,
            ),
            ModelPreset(
                "accounts/fireworks/models/qwen3-235b-a22b",
                "Fireworks Qwen3-235B",
                131_072,
                16_384,
            ),
        ),
        default_model="accounts/fireworks/models/deepseek-r1",
        docs_url="https://docs.fireworks.ai/",
        protocol="anthropic",
        category="global",
        env_keys=("FIREWORKS_API_KEY",),
    ),
    ProviderPreset(
        id="together",
        label="Together AI",
        description="Together AI 开源模型推理云。",
        base_url="https://api.together.ai/v1",
        models=(
            ModelPreset("deepseek-ai/DeepSeek-R1", "DeepSeek-R1 · 推理", 163_840, 16_384),
            ModelPreset("Qwen/Qwen3-235B-A22B-fp8-tput", "Qwen3-235B", 131_072, 16_384),
        ),
        default_model="deepseek-ai/DeepSeek-R1",
        docs_url="https://docs.together.ai/",
        compat=ProviderCompat(supports_store=False, thinking_format="together"),
        category="global",
        env_keys=("TOGETHER_API_KEY",),
    ),
    ProviderPreset(
        id="baseten",
        label="Baseten",
        description="Baseten Model APIs 高性能推理端点。",
        base_url="https://inference.baseten.co/v1",
        models=(ModelPreset("deepseek-ai/DeepSeek-V3-0324", "DeepSeek-V3", 131_072, 16_384),),
        default_model="deepseek-ai/DeepSeek-V3-0324",
        docs_url="https://docs.baseten.co/",
        compat=ProviderCompat(supports_store=False),
        category="global",
        env_keys=("BASETEN_API_KEY",),
    ),
    ProviderPreset(
        id="huggingface",
        label="Hugging Face Router",
        description="Hugging Face Inference Router（使用 HF_TOKEN）。",
        base_url="https://router.huggingface.co/v1",
        models=(
            ModelPreset("deepseek-ai/DeepSeek-V3-0324", "DeepSeek-V3", 131_072, 16_384),
            ModelPreset("Qwen/Qwen3-32B", "Qwen3-32B", 131_072, 16_384),
        ),
        default_model="deepseek-ai/DeepSeek-V3-0324",
        docs_url="https://huggingface.co/docs/inference-providers/",
        compat=ProviderCompat(supports_developer_role=False),
        category="global",
        env_keys=("HF_TOKEN",),
    ),
    ProviderPreset(
        id="nvidia",
        label="NVIDIA NIM",
        description="NVIDIA NIM API 目录，自动附带 NVCF-POLL-SECONDS 请求头。",
        base_url="https://integrate.api.nvidia.com/v1",
        models=(
            ModelPreset("deepseek-ai/deepseek-r1", "NVIDIA DeepSeek-R1 · 推理", 131_072, 16_384),
            ModelPreset("qwen/qwen3-235b-a22b", "NVIDIA Qwen3-235B", 131_072, 16_384),
        ),
        default_model="deepseek-ai/deepseek-r1",
        docs_url="https://build.nvidia.com/",
        headers={"NVCF-POLL-SECONDS": "3600"},
        compat=ProviderCompat(supports_store=False),
        category="global",
        env_keys=("NVIDIA_API_KEY",),
    ),
    ProviderPreset(
        id="google_gemini",
        label="Google Gemini · 原生协议",
        description="Google AI Studio 原生 generateContent 协议（x-goog-api-key）。",
        base_url="https://generativelanguage.googleapis.com",
        models=(
            ModelPreset(
                "gemini-2.5-pro",
                "gemini-2.5-pro · 旗舰推理",
                1_048_576,
                65_536,
                reasoning=True,
                input_modalities=("text", "image"),
                prompt_cache_ttl_short_s=300,
                pricing={"input_per_1m": 1.25, "output_per_1m": 10.0, "cache_read_per_1m": 0.31},
            ),
            ModelPreset(
                "gemini-2.5-flash",
                "gemini-2.5-flash · 快速",
                1_048_576,
                65_536,
                reasoning=True,
                input_modalities=("text", "image"),
                prompt_cache_ttl_short_s=300,
                pricing={"input_per_1m": 0.3, "output_per_1m": 2.5, "cache_read_per_1m": 0.075},
            ),
        ),
        default_model="gemini-2.5-pro",
        docs_url="https://ai.google.dev/gemini-api/docs",
        protocol="gemini",
        category="global",
        env_keys=("GEMINI_API_KEY", "GOOGLE_API_KEY"),
    ),
    ProviderPreset(
        id="vertex_ai",
        label="Google Vertex AI",
        description="GCP Vertex AI Gemini 原生端点（Bearer OAuth / ADC 令牌）。",
        base_url="",
        models=(
            ModelPreset(
                "gemini-2.5-pro",
                "gemini-2.5-pro · Vertex",
                1_048_576,
                65_536,
                reasoning=True,
                input_modalities=("text", "image"),
                prompt_cache_ttl_short_s=300,
                pricing={"input_per_1m": 1.25, "output_per_1m": 10.0, "cache_read_per_1m": 0.31},
            ),
            ModelPreset(
                "gemini-2.5-flash",
                "gemini-2.5-flash · Vertex",
                1_048_576,
                65_536,
                reasoning=True,
                input_modalities=("text", "image"),
                prompt_cache_ttl_short_s=300,
                pricing={"input_per_1m": 0.3, "output_per_1m": 2.5, "cache_read_per_1m": 0.075},
            ),
        ),
        default_model="gemini-2.5-pro",
        docs_url="https://cloud.google.com/vertex-ai/generative-ai/docs",
        protocol="vertex",
        category="global",
        env_keys=("VERTEX_AI_ACCESS_TOKEN",),
    ),
    ProviderPreset(
        id="aws_bedrock",
        label="AWS Bedrock (Converse)",
        description="Amazon Bedrock 原生 Converse 接口（支持 SigV4 AK:SK[:TOKEN] 或 Bearer Key）。",
        base_url="https://bedrock-runtime.us-east-1.amazonaws.com",
        models=(
            ModelPreset(
                "anthropic.claude-sonnet-4-20250514-v1:0",
                "Claude Sonnet 4 · Bedrock",
                200_000,
                16_384,
                input_modalities=("text", "image"),
                prompt_cache_ttl_short_s=300,
                pricing={"input_per_1m": 3.0, "output_per_1m": 15.0, "cache_read_per_1m": 0.3},
            ),
            ModelPreset(
                "amazon.nova-pro-v1:0",
                "Amazon Nova Pro",
                300_000,
                10_000,
                input_modalities=("text", "image"),
                prompt_cache_ttl_short_s=300,
                pricing={"input_per_1m": 0.8, "output_per_1m": 3.2, "cache_read_per_1m": 0.2},
            ),
        ),
        default_model="anthropic.claude-sonnet-4-20250514-v1:0",
        docs_url="https://docs.aws.amazon.com/bedrock/latest/APIReference/",
        protocol="bedrock",
        category="global",
        env_keys=("AWS_BEARER_TOKEN_BEDROCK", "AWS_ACCESS_KEY_ID"),
    ),
    ProviderPreset(
        id="azure_openai",
        label="Azure OpenAI",
        description="Azure OpenAI Deployment 原生接口（api-key 头与 api-version 查询参数）。",
        base_url="",
        models=(
            ModelPreset(
                "gpt-4o",
                "gpt-4o · Azure Deployment",
                128_000,
                16_384,
                input_modalities=("text", "image"),
                prompt_cache_ttl_short_s=300,
                pricing={"input_per_1m": 2.5, "output_per_1m": 10.0, "cache_read_per_1m": 1.25},
            ),
            ModelPreset(
                "o3-mini",
                "o3-mini · Azure Reasoning",
                200_000,
                100_000,
                reasoning=True,
                input_modalities=("text",),
                prompt_cache_ttl_short_s=300,
                pricing={"input_per_1m": 1.1, "output_per_1m": 4.4, "cache_read_per_1m": 0.55},
            ),
        ),
        default_model="gpt-4o",
        docs_url="https://learn.microsoft.com/azure/ai-services/openai/",
        protocol="azure",
        category="global",
        env_keys=("AZURE_OPENAI_API_KEY",),
    ),
    ProviderPreset(
        id="custom",
        label="自定义网关 / 兼容接口",
        description="任何 OpenAI / Anthropic 兼容网关（如本机代理端口），支持实时拉取远端模型。",
        base_url="",
        models=(ModelPreset("", "手动填写模型 ID"),),
        default_model="",
        requires_key=False,
        custom=True,
        category="gateway",
    ),
)

EMBEDDING_PROVIDERS: tuple[ProviderPreset, ...] = (
    ProviderPreset(
        id="qwen",
        label="通义千问 · 千问 MaaS",
        description="与聊天模型共用同一个网关和 Key，输出 1024 维向量。",
        base_url="https://maas.qianwenaiapi.com/compatible-mode/v1",
        models=(
            ModelPreset("qwen3.7-text-embedding", "qwen3.7-text-embedding · 质量"),
            ModelPreset("qwen3.7-text-embedding-flash", "qwen3.7-text-embedding-flash · 快速"),
        ),
        default_model="qwen3.7-text-embedding",
        supports_dimensions=True,
    ),
    ProviderPreset(
        id="qwen-dashscope",
        label="通义千问 · 阿里云百炼",
        description="DashScope 官方 text-embedding 系列。",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        models=(
            ModelPreset("text-embedding-v4", "text-embedding-v4"),
            ModelPreset("text-embedding-v3", "text-embedding-v3"),
        ),
        default_model="text-embedding-v4",
        supports_dimensions=True,
        docs_url="https://help.aliyun.com/zh/model-studio/",
    ),
    ProviderPreset(
        id="zhipu",
        label="智谱 GLM",
        description="embedding-3 支持自定义维度。",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        models=(
            ModelPreset("embedding-3", "embedding-3"),
            ModelPreset("embedding-2", "embedding-2"),
        ),
        default_model="embedding-3",
        supports_dimensions=True,
        docs_url="https://open.bigmodel.cn/dev/api",
    ),
    ProviderPreset(
        id="siliconflow",
        label="硅基流动 BGE",
        description="国内常用的中文向量模型，BGE-M3 固定 1024 维。",
        base_url="https://api.siliconflow.cn/v1",
        models=(
            ModelPreset("BAAI/bge-m3", "BAAI/bge-m3 · 1024 维"),
            ModelPreset("BAAI/bge-large-zh-v1.5", "BAAI/bge-large-zh-v1.5 · 1024 维"),
        ),
        default_model="BAAI/bge-m3",
    ),
    ProviderPreset(
        id="openai",
        label="OpenAI",
        description="text-embedding-3 系列，通过 dimensions 参数对齐到 1024 维。",
        base_url="https://api.openai.com/v1",
        models=(
            ModelPreset("text-embedding-3-small", "text-embedding-3-small"),
            ModelPreset("text-embedding-3-large", "text-embedding-3-large"),
        ),
        default_model="text-embedding-3-small",
        supports_dimensions=True,
    ),
    ProviderPreset(
        id="ollama",
        label="Ollama 本地",
        description="本机向量模型，不需要 API Key。",
        base_url="http://127.0.0.1:11434/v1",
        models=(
            ModelPreset("bge-m3", "bge-m3 · 1024 维"),
            ModelPreset("nomic-embed-text", "nomic-embed-text · 768 维"),
        ),
        default_model="bge-m3",
        requires_key=False,
    ),
    ProviderPreset(
        id="local",
        label="本地 sentence-transformers",
        description="在本机加载 HuggingFace 向量模型，离线可用，首次运行需要下载权重。",
        base_url="",
        models=(
            ModelPreset("BAAI/bge-m3", "BAAI/bge-m3 · 1024 维"),
            ModelPreset("BAAI/bge-small-zh-v1.5", "BAAI/bge-small-zh-v1.5"),
        ),
        default_model="BAAI/bge-m3",
        requires_key=False,
    ),
    ProviderPreset(
        id="hash",
        label="开发用哈希向量",
        description="确定性的特征哈希，离线可跑、结果稳定，但不具备语义能力，只用于开发和测试。",
        base_url="",
        models=(ModelPreset("hash-1024", "hash-1024"),),
        default_model="hash-1024",
        requires_key=False,
    ),
)


def get_llm_provider(provider_id: str) -> ProviderPreset | None:
    return next((item for item in LLM_PROVIDERS if item.id == provider_id), None)


def get_embedding_provider(provider_id: str) -> ProviderPreset | None:
    return next((item for item in EMBEDDING_PROVIDERS if item.id == provider_id), None)
