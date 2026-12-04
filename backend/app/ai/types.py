"""模型传输与内部消息核心类型定义。

严格区分内部富消息 ``AgentMessage`` 与发送给模型的纯净载荷 ``LLMMessage``，
避免 UI 元数据、运行时提示或压缩标记污染模型协议与 Prompt Cache。
"""

from __future__ import annotations

import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any, Literal, Union


@dataclass(frozen=True, slots=True)
class TextBlock:
    """纯文本内容块。"""

    text: str
    kind: Literal["text"] = "text"


@dataclass(frozen=True, slots=True)
class ImageBlock:
    """多模态图片内容块（纯 base64 数据与标准 MIME 类型）。"""

    mime_type: str
    data: str
    name: str = ""
    attachment_id: str = ""
    kind: Literal["image"] = "image"


@dataclass(frozen=True, slots=True)
class ThinkingBlock:
    """推理/思维链内容块。

    除可读文本与厂商签名外，还承载两类“不可读但需原样回放”的推理载荷：

    - ``redacted`` + ``redacted_data``：Anthropic ``redacted_thinking`` 块；
    - ``encrypted_content`` + ``reasoning_id``：OpenAI Responses 加密推理项，
      后续请求必须带 ``include=["reasoning.encrypted_content"]`` 取回并回放。

    旧 JSONL 没有这些字段，反序列化时按默认值补齐以保持兼容。
    """

    thinking: str
    signature: str = ""
    redacted: bool = False
    redacted_data: str = ""
    encrypted_content: str = ""
    reasoning_id: str = ""
    kind: Literal["thinking"] = "thinking"


@dataclass(frozen=True, slots=True)
class ToolCallBlock:
    """模型发起的工具调用块。

    ``arguments_error`` 记录最终 JSON 解析失败的可读原因；非空时循环层必须拒绝
    执行该调用，并把错误作为 tool_result 回传模型自纠，而不是静默按 ``{}`` 执行。
    """

    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    raw_arguments: str = ""
    arguments_error: str = ""
    kind: Literal["tool_call"] = "tool_call"


@dataclass(frozen=True, slots=True)
class ToolResultBlock:
    """宿主执行工具后的结构化结果块。

    ``images`` 承载工具产出的多模态图片（如 ``read_file`` 读取工作区图片），
    由模型转换层按协议能力与视觉能力决定直传或降级为文本占位。
    """

    tool_call_id: str
    tool_name: str
    content: str
    is_error: bool = False
    details: dict[str, Any] = field(default_factory=dict)
    images: tuple[ImageBlock, ...] = ()
    kind: Literal["tool_result"] = "tool_result"


ContentBlock = Union[TextBlock, ImageBlock, ThinkingBlock, ToolCallBlock, ToolResultBlock]


@dataclass(frozen=True, slots=True)
class Usage:
    """单次模型响应的 Token 用量与缓存命中统计。

    ``cache_write_1h_tokens`` 是 ``cache_write_tokens`` 中 1 小时缓存写的子集
    （Anthropic ``cache_creation.ephemeral_1h_input_tokens``），用于 2× 计价；
    ``service_tier`` 记录上游返回的服务档位（fast/flex/priority）。
    """

    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0
    cache_write_tokens: int = 0
    cache_write_1h_tokens: int = 0
    service_tier: str = ""

    def __add__(self, other: Usage) -> Usage:
        return Usage(
            input_tokens=self.input_tokens + other.input_tokens,
            output_tokens=self.output_tokens + other.output_tokens,
            cache_read_tokens=self.cache_read_tokens + other.cache_read_tokens,
            cache_write_tokens=self.cache_write_tokens + other.cache_write_tokens,
            cache_write_1h_tokens=self.cache_write_1h_tokens + other.cache_write_1h_tokens,
            service_tier=self.service_tier or other.service_tier,
        )


def _new_msg_id() -> str:
    return f"msg-{uuid.uuid4().hex[:12]}"


@dataclass(slots=True)
class AgentMessage:
    """运行期与会话树内部流转的富消息对象。

    ``role`` 支持：
    - ``user``：用户输入或系统注入给模型的引导提醒
    - ``assistant``：模型生成的思维链、文本与工具调用
    - ``tool_result``：工具执行结果
    - ``custom``：仅用于扩展状态、UI 展示或检查点记录的内部消息，转换阶段会被过滤
    """

    role: Literal["user", "assistant", "tool_result", "custom"]
    blocks: list[ContentBlock] = field(default_factory=list)
    id: str = field(default_factory=_new_msg_id)
    timestamp: float = field(default_factory=time.time)
    custom_type: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)
    model_visible: bool = True

    @classmethod
    def user(
        cls,
        text: str = "",
        *,
        images: Sequence[ImageBlock] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AgentMessage:
        blocks: list[ContentBlock] = []
        if text:
            blocks.append(TextBlock(text=text))
        for img in images or ():
            if img.data:
                blocks.append(img)
        return cls(role="user", blocks=blocks, metadata=dict(metadata or {}))

    @classmethod
    def reminder(cls, text: str, *, source: str = "harness") -> AgentMessage:
        """构造放在尾部 user 消息内的运行时提醒，避免插入 system 破坏缓存。"""
        wrapped = f"<system-reminder>\n{text.strip()}\n</system-reminder>"
        return cls(
            role="user",
            blocks=[TextBlock(text=wrapped)],
            metadata={"is_reminder": True, "source": source},
        )

    @classmethod
    def assistant(
        cls,
        *,
        text: str = "",
        thinking: str = "",
        tool_calls: list[ToolCallBlock] | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> AgentMessage:
        blocks: list[ContentBlock] = []
        if thinking:
            blocks.append(ThinkingBlock(thinking=thinking))
        if text:
            blocks.append(TextBlock(text=text))
        if tool_calls:
            blocks.extend(tool_calls)
        return cls(role="assistant", blocks=blocks, metadata=dict(metadata or {}))

    @classmethod
    def tool_result(
        cls,
        *,
        tool_call_id: str,
        tool_name: str,
        content: str,
        is_error: bool = False,
        details: dict[str, Any] | None = None,
        images: Sequence[ImageBlock] | None = None,
    ) -> AgentMessage:
        return cls(
            role="tool_result",
            blocks=[
                ToolResultBlock(
                    tool_call_id=tool_call_id,
                    tool_name=tool_name,
                    content=content,
                    is_error=is_error,
                    details=dict(details or {}),
                    images=tuple(images or ()),
                )
            ],
        )

    @classmethod
    def custom(
        cls,
        custom_type: str,
        text: str = "",
        *,
        metadata: dict[str, Any] | None = None,
        model_visible: bool = False,
    ) -> AgentMessage:
        blocks: list[ContentBlock] = [TextBlock(text=text)] if text else []
        return cls(
            role="custom",
            blocks=blocks,
            custom_type=custom_type,
            metadata=dict(metadata or {}),
            model_visible=model_visible,
        )

    def text_content(self) -> str:
        return "".join(b.text for b in self.blocks if isinstance(b, TextBlock))

    def images(self) -> list[ImageBlock]:
        return [b for b in self.blocks if isinstance(b, ImageBlock) and b.data]

    def thinking_content(self) -> str:
        return "".join(b.thinking for b in self.blocks if isinstance(b, ThinkingBlock))

    def tool_calls(self) -> list[ToolCallBlock]:
        return [b for b in self.blocks if isinstance(b, ToolCallBlock)]

    def tool_results(self) -> list[ToolResultBlock]:
        return [b for b in self.blocks if isinstance(b, ToolResultBlock)]


@dataclass(frozen=True, slots=True)
class LLMMessage:
    """经 ``convert_to_llm`` 清洗并校验配对后，直接提交给模型传输层的纯净消息。"""

    role: Literal["user", "assistant", "tool"]
    content: str = ""
    tool_calls: tuple[ToolCallBlock, ...] = ()
    tool_call_id: str = ""
    tool_name: str = ""
    is_error: bool = False
    cache_breakpoint: bool = False
    reasoning_content: str = ""
    thinking_signature: str = ""
    thinking_blocks: tuple[ThinkingBlock, ...] = ()
    images: tuple[ImageBlock, ...] = ()
    # 工具结果携带的图片：与 role="user" 的 images 分离，供三协议按工具结果语义编码。
    tool_images: tuple[ImageBlock, ...] = ()


# ---------------------------------------------------------------------------
# 模型传输层流式事件联合体
# ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StreamStart:
    model: str = ""
    kind: Literal["stream_start"] = "stream_start"


@dataclass(frozen=True, slots=True)
class ThinkingDelta:
    delta: str
    kind: Literal["thinking_delta"] = "thinking_delta"


@dataclass(frozen=True, slots=True)
class TextDelta:
    delta: str
    kind: Literal["text_delta"] = "text_delta"


@dataclass(frozen=True, slots=True)
class ToolCallStart:
    id: str
    name: str
    index: int = 0
    kind: Literal["tool_call_start"] = "tool_call_start"


@dataclass(frozen=True, slots=True)
class ToolCallDelta:
    id: str
    arguments_delta: str
    index: int = 0
    kind: Literal["tool_call_delta"] = "tool_call_delta"


@dataclass(frozen=True, slots=True)
class ToolCallEnd:
    call: ToolCallBlock
    index: int = 0
    kind: Literal["tool_call_end"] = "tool_call_end"


@dataclass(frozen=True, slots=True)
class StreamEnd:
    message: AgentMessage
    usage: Usage = field(default_factory=Usage)
    stop_reason: str = "stop"
    model: str = ""
    kind: Literal["stream_end"] = "stream_end"


@dataclass(frozen=True, slots=True)
class StreamError:
    error: str
    retryable: bool = False
    status_code: int | None = None
    # 上游 Retry-After / Retry-After-Ms 提示（秒，已受 60s 上限约束）。
    retry_after_s: float = 0.0
    kind: Literal["stream_error"] = "stream_error"


StreamEvent = Union[
    StreamStart,
    ThinkingDelta,
    TextDelta,
    ToolCallStart,
    ToolCallDelta,
    ToolCallEnd,
    StreamEnd,
    StreamError,
]
