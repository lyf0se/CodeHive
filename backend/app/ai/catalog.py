"""Provider presets for LLM and embedding configuration.

Presets only pre-fill the settings form. Every field stays editable, so a
local gateway, a proxy or a model id published tomorrow can be used without
touching code.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ModelPreset:
    """内置目录的一条模型记录（离线元数据，不需要密钥即可列出）。"""

    id: str
    label: str
    # 0 表示未知，交由 model_directory 的 suggest_* 按命名推断。
    context_tokens: int = 0
    max_output_tokens: int = 0
    modality: str = "chat"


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
    # 重排序专用：dashscope 走原生 /services/rerank 请求体，openai 走 /rerank 兼容体。
    api_style: str = "openai"
    # 未在界面填写密钥时依次尝试的环境变量（第一个非空值生效）。
    env_keys: tuple[str, ...] = ()


_QWEN_MODELS = (
    ModelPreset("qwen3.8-max", "qwen3.8-max · 旗舰", 256_000, 32_768),
    ModelPreset("qwen3.7-plus", "qwen3.7-plus · 均衡", 131_072, 16_384),
    ModelPreset("qwen3.8-flash", "qwen3.8-flash · 快速", 131_072, 8_192),
    ModelPreset("qwen3-coder-flash", "qwen3-coder-flash · 代码", 131_072, 16_384),
    ModelPreset("qwen-plus", "qwen-plus · 稳定通用", 131_072, 8_192),
    ModelPreset("deepseek-v3.2", "deepseek-v3.2 · 通用", 131_072, 8_192),
    ModelPreset("kimi-k2", "kimi-k2 · 长上下文", 262_144, 8_192),
    ModelPreset("glm-4.6", "glm-4.6 · 智谱", 200_000, 16_384),
)

LLM_PROVIDERS: tuple[ProviderPreset, ...] = (
    ProviderPreset(
        id="qwen",
        label="通义千问 · 千问 MaaS",
        description="聚合 Qwen、DeepSeek、GLM、Kimi 的兼容网关，默认关闭思考链以保证响应速度。",
        base_url="https://maas.qianwenaiapi.com/compatible-mode/v1",
        models=_QWEN_MODELS,
        default_model="qwen3.7-plus",
        env_keys=("QWEN_API_KEY", "DASHSCOPE_API_KEY"),
        extra_body={"enable_thinking": False},
    ),
    ProviderPreset(
        id="qwen-dashscope",
        label="通义千问 · 阿里云百炼",
        description="阿里云官方 DashScope 兼容模式，模型名以控制台为准。",
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        models=(
            ModelPreset("qwen3-max", "qwen3-max · 旗舰", 262_144, 32_768),
            ModelPreset("qwen3-plus", "qwen3-plus · 均衡", 131_072, 16_384),
            ModelPreset("qwen3-flash", "qwen3-flash · 快速", 131_072, 8_192),
            ModelPreset("qwen3-coder-plus", "qwen3-coder-plus · 代码", 131_072, 16_384),
            ModelPreset("qwen-plus", "qwen-plus", 131_072, 8_192),
            ModelPreset("qwen-turbo", "qwen-turbo", 131_072, 8_192),
            ModelPreset("qwq-plus", "qwq-plus · 推理", 131_072, 16_384),
            ModelPreset("qwen-vl-max", "qwen-vl-max · 多模态", 32_768, 8_192, "vision"),
            ModelPreset("qwen-vl-plus", "qwen-vl-plus · 多模态", 32_768, 8_192, "vision"),
        ),
        default_model="qwen-plus",
        docs_url="https://help.aliyun.com/zh/model-studio/",
        env_keys=("DASHSCOPE_API_KEY", "QWEN_API_KEY"),
        extra_body={"enable_thinking": False},
    ),
    ProviderPreset(
        id="xfyun",
        label="讯飞星火 · 星辰 MaaS",
        description="OpenAI 兼容接口；spark-x2.6 关闭思考链以稳定返回 JSON 与代码。",
        base_url="https://maas-api.cn-huabei-1.xf-yun.com/v1",
        models=(
            ModelPreset("spark-x2.6", "spark-x2.6 · 深度推理", 131_072, 16_384),
            ModelPreset("spark-x1.5", "spark-x1.5 · 通用", 131_072, 8_192),
            ModelPreset("spark-pro", "spark-pro · 快速", 32_768, 8_192),
            ModelPreset("spark-lite", "spark-lite · 轻量", 8_192, 4_096),
            ModelPreset("spark-vision", "spark-vision · 多模态", 32_768, 4_096, "vision"),
        ),
        default_model="spark-x2.6",
        docs_url="https://maas.xfyun.cn/",
        env_keys=("XFYUN_API_KEY", "SPARK_API_KEY"),
        extra_body={"enable_thinking": False},
        tool_extra_body={"enable_thinking": True},
    ),
    ProviderPreset(
        id="xfyun-thinking",
        label="讯飞星火 · 思考模式",
        description="spark-x2.6 开启思考链，适合复杂代码任务，但更慢更贵。",
        base_url="https://maas-api.cn-huabei-1.xf-yun.com/v1",
        models=(
            ModelPreset("spark-x2.6", "spark-x2.6 · 深度推理", 131_072, 16_384),
            ModelPreset("spark-x1.5", "spark-x1.5 · 通用", 131_072, 8_192),
        ),
        default_model="spark-x2.6",
        docs_url="https://maas.xfyun.cn/",
        env_keys=("XFYUN_API_KEY", "SPARK_API_KEY"),
        extra_body={"enable_thinking": True},
        tool_extra_body={"enable_thinking": True},
    ),
    ProviderPreset(
        id="deepseek",
        label="DeepSeek",
        description="OpenAI 兼容接口，deepseek-chat 通用、deepseek-reasoner 推理。",
        base_url="https://api.deepseek.com/v1",
        models=(
            ModelPreset("deepseek-chat", "deepseek-chat · 通用", 131_072, 8_192),
            ModelPreset("deepseek-reasoner", "deepseek-reasoner · 推理", 131_072, 65_536),
        ),
        default_model="deepseek-chat",
        docs_url="https://api-docs.deepseek.com/",
        env_keys=("DEEPSEEK_API_KEY",),
    ),
    ProviderPreset(
        id="moonshot",
        label="月之暗面 Kimi",
        description="Moonshot 开放平台，长上下文场景友好。",
        base_url="https://api.moonshot.cn/v1",
        models=(
            ModelPreset("kimi-latest", "kimi-latest · 最新", 262_144, 8_192),
            ModelPreset("kimi-k2-turbo-preview", "kimi-k2-turbo · 快速", 262_144, 8_192),
            ModelPreset("kimi-k2-0905-preview", "kimi-k2-0905 · 推理", 262_144, 16_384),
            ModelPreset("moonshot-v1-128k", "moonshot-v1-128k", 131_072, 8_192),
            ModelPreset("moonshot-v1-32k", "moonshot-v1-32k", 32_768, 8_192),
            ModelPreset("moonshot-v1-8k", "moonshot-v1-8k", 8_192, 4_096),
        ),
        default_model="kimi-latest",
        docs_url="https://platform.moonshot.cn/docs/",
        env_keys=("MOONSHOT_API_KEY", "KIMI_API_KEY"),
    ),
    ProviderPreset(
        id="zhipu",
        label="智谱 GLM",
        description="BigModel 开放平台，glm-4.6 通用、glm-4-flash 免费额度较多。",
        base_url="https://open.bigmodel.cn/api/paas/v4",
        models=(
            ModelPreset("glm-4.6", "glm-4.6 · 旗舰", 204_800, 16_384),
            ModelPreset("glm-4.5", "glm-4.5 · 通用", 131_072, 16_384),
            ModelPreset("glm-4.5-air", "glm-4.5-air · 轻量", 131_072, 8_192),
            ModelPreset("glm-4-flash", "glm-4-flash · 免费额度", 131_072, 4_096),
            ModelPreset("glm-4v-plus", "glm-4v-plus · 多模态", 8_192, 4_096, "vision"),
        ),
        default_model="glm-4.6",
        docs_url="https://open.bigmodel.cn/dev/api",
        env_keys=("ZHIPU_API_KEY", "GLM_API_KEY"),
    ),
    ProviderPreset(
        id="openai",
        label="OpenAI",
        description="官方接口，需要可访问 api.openai.com 的网络。",
        base_url="https://api.openai.com/v1",
        models=(
            ModelPreset("gpt-4.1", "gpt-4.1"),
            ModelPreset("gpt-4.1-mini", "gpt-4.1-mini"),
            ModelPreset("o4-mini", "o4-mini"),
        ),
        default_model="gpt-4.1-mini",
    ),
    ProviderPreset(
        id="siliconflow",
        label="硅基流动 SiliconFlow",
        description="国内聚合平台，模型 id 形如 Qwen/Qwen3-32B。",
        base_url="https://api.siliconflow.cn/v1",
        models=(
            ModelPreset("Qwen/Qwen3-32B", "Qwen/Qwen3-32B", 131_072, 8_192),
            ModelPreset("Qwen/Qwen2.5-72B-Instruct", "Qwen2.5-72B-Instruct", 32_768, 4_096),
            ModelPreset("deepseek-ai/DeepSeek-V3", "DeepSeek-V3", 131_072, 8_192),
            ModelPreset("deepseek-ai/DeepSeek-R1", "DeepSeek-R1 · 推理", 131_072, 16_384),
            ModelPreset("THUDM/glm-4-9b-chat", "GLM-4-9B", 131_072, 4_096),
        ),
        default_model="Qwen/Qwen3-32B",
        env_keys=("SILICONFLOW_API_KEY",),
    ),
    ProviderPreset(
        id="ollama",
        label="Ollama 本地",
        description="本机 Ollama，OpenAI 兼容端点，不需要 API Key。",
        base_url="http://127.0.0.1:11434/v1",
        models=(
            ModelPreset("qwen2.5-coder:7b", "qwen2.5-coder:7b"),
            ModelPreset("qwen3:8b", "qwen3:8b"),
            ModelPreset("llama3.1:8b", "llama3.1:8b"),
        ),
        default_model="qwen2.5-coder:7b",
        requires_key=False,
    ),
    ProviderPreset(
        id="custom",
        label="自定义兼容接口",
        description="任何 OpenAI 兼容的 /chat/completions 端点。",
        base_url="",
        models=(ModelPreset("", "手动填写模型 ID"),),
        default_model="",
        requires_key=False,
        custom=True,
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


RERANK_PROVIDERS: tuple[ProviderPreset, ...] = (
    ProviderPreset(
        id="dashscope-rerank",
        label="阿里云 DashScope · 原生重排",
        description="DashScope 原生 text-rerank 接口；MaaS 聚合网关没有 /rerank，必须直连百炼。",
        base_url=(
            "https://dashscope.aliyuncs.com/api/v1/services/rerank/"
            "text-rerank/text-rerank"
        ),
        models=(
            ModelPreset("qwen3-rerank", "qwen3-rerank"),
            ModelPreset("gte-rerank-v2", "gte-rerank-v2"),
        ),
        default_model="qwen3-rerank",
        docs_url="https://help.aliyun.com/zh/model-studio/",
        api_style="dashscope",
    ),
    ProviderPreset(
        id="siliconflow-rerank",
        label="硅基流动 · BGE 重排",
        description="OpenAI 兼容 /rerank 端点，BGE-M3 配套的重排模型。",
        base_url="https://api.siliconflow.cn/v1",
        models=(
            ModelPreset("BAAI/bge-reranker-v2-m3", "BAAI/bge-reranker-v2-m3"),
            ModelPreset("BAAI/bge-reranker-v2-gemma", "BAAI/bge-reranker-v2-gemma"),
        ),
        default_model="BAAI/bge-reranker-v2-m3",
        docs_url="https://docs.siliconflow.cn/",
        api_style="openai",
    ),
    ProviderPreset(
        id="custom-rerank",
        label="自定义 /rerank 接口",
        description="任何 OpenAI 兼容的 /rerank 端点，Base URL 填到 /v1 为止。",
        base_url="",
        models=(ModelPreset("", "手动填写模型 ID"),),
        default_model="",
        requires_key=False,
        custom=True,
        api_style="openai",
    ),
)


def get_llm_provider(provider_id: str) -> ProviderPreset | None:
    return next((item for item in LLM_PROVIDERS if item.id == provider_id), None)


def get_embedding_provider(provider_id: str) -> ProviderPreset | None:
    return next((item for item in EMBEDDING_PROVIDERS if item.id == provider_id), None)


def get_rerank_provider(provider_id: str) -> ProviderPreset | None:
    return next((item for item in RERANK_PROVIDERS if item.id == provider_id), None)
