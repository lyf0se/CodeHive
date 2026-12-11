"""工具结果多模态：read_file 读图、ToolResultBlock 图片通道与三协议转换/降级测试。"""

from __future__ import annotations

import base64
import io
import json

from PIL import Image

import pytest

from app.agent.pipeline import convert_to_llm
from app.agent.session.tree import deserialize_block, serialize_block
from app.agent.tools.core_tools import create_core_tools
from app.agent.tools.image import detect_image_mime, process_image
from app.ai.stream import (
    _to_anthropic_messages,
    _to_openai_messages,
    _to_responses_input,
    estimate_messages_tokens,
)
from app.ai.types import AgentMessage, ImageBlock, LLMMessage, ToolCallBlock, ToolResultBlock


def _png_bytes(size: tuple[int, int] = (4, 4)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, (30, 90, 200)).save(buf, format="PNG")
    return buf.getvalue()


class _Ctx:
    """最小执行上下文：只提供工作区根与视觉能力标记。"""

    def __init__(self, root, *, supports_vision: bool = True):
        self.workspace_root = root
        self.state = {"supports_vision": supports_vision}


def _read_tool():
    return next(tool for tool in create_core_tools() if tool.name == "read_file")


async def test_read_file_image_magic_and_multimodal_result(tmp_path) -> None:
    """read_file 识别真实 PNG 魔数，返回图片块与缩放说明。"""
    (tmp_path / "shot.png").write_bytes(_png_bytes((3000, 1500)))
    result = await _read_tool().execute({"path": "shot.png"}, _Ctx(tmp_path))

    assert result.is_error is False
    assert len(result.images) == 1
    payload = json.loads(result.content)
    assert payload["ok"] is True and payload["image"] is True
    assert payload["mime_type"] == "image/png"
    assert "original 3000x1500" in payload["note"]
    image = Image.open(io.BytesIO(base64.b64decode(result.images[0].data)))
    assert max(image.size) <= 2000
    assert result.images[0].name == "shot.png"


async def test_read_file_image_non_vision_model_gets_explicit_hint(tmp_path) -> None:
    """非视觉模型读取图片时返回明确提示，且不含图片块。"""
    (tmp_path / "shot.png").write_bytes(_png_bytes())
    result = await _read_tool().execute({"path": "shot.png"}, _Ctx(tmp_path, supports_vision=False))

    assert result.is_error is True
    assert result.images == ()
    assert "不支持图片" in result.content


async def test_read_file_rejects_fake_image_and_binary(tmp_path) -> None:
    """伪造图片魔数与真实二进制仍按原安全策略拒绝。"""
    (tmp_path / "fake.png").write_bytes(b"not-a-real-png")
    fake = await _read_tool().execute({"path": "fake.png"}, _Ctx(tmp_path))
    # 伪造 PNG 魔数不匹配，按普通文本读取，不注入图片块。
    assert fake.is_error is False and fake.images == ()

    (tmp_path / "binary.bin").write_bytes(b"\x00\x01\x02\xff")
    binary = await _read_tool().execute({"path": "binary.bin"}, _Ctx(tmp_path))
    assert binary.is_error is True and "binary file cannot be read" in binary.content

    (tmp_path / "real.txt").write_bytes(b"plain text\nsecond line\n")
    text = await _read_tool().execute({"path": "real.txt"}, _Ctx(tmp_path))
    assert text.is_error is False and not text.images
    assert "second line" in text.content


def test_detect_image_mime_and_processing_failure() -> None:
    """魔数识别四种格式，非图片/损坏图片返回明确降级文本。"""
    assert detect_image_mime(_png_bytes()) == "image/png"
    assert detect_image_mime(b"\xff\xd8\xff" + b"\x00" * 16) == "image/jpeg"
    assert detect_image_mime(b"GIF89a" + b"\x00" * 16) == "image/gif"
    assert detect_image_mime(b"RIFF\x00\x00\x00\x00WEBP" + b"\x00" * 16) == "image/webp"
    assert detect_image_mime(b"plain text") is None

    failed = process_image(b"not-an-image", "x.png")
    assert not failed.ok and "图片已省略" in failed.message


def test_process_image_without_pillow_checks_size_before_encoding(monkeypatch) -> None:
    """无 Pillow 回退路径必须在 Base64 编码前拦截超过 4.5MB 的原图。"""
    import sys

    monkeypatch.setitem(sys.modules, "PIL", None)

    small = b"\x89PNG\r\n\x1a\n" + b"0" * 64
    accepted = process_image(small, "small.png")
    assert accepted.ok and accepted.data
    assert any("未缩放" in hint for hint in accepted.hints)

    # 4MB 原图经 Base64 膨胀约 5.33MB > 4.5MB，编码前即应拒绝，避免上游 400。
    oversized = b"\x89PNG\r\n\x1a\n" + b"0" * (4 * 1024 * 1024)
    rejected = process_image(oversized, "big.png")
    assert not rejected.ok
    assert rejected.data == ""
    assert "超过 4.5 MB" in rejected.message


async def test_read_file_decodes_image_in_worker_thread(tmp_path, monkeypatch) -> None:
    """read_file 的图片解码/缩放必须放到 asyncio.to_thread，避免阻塞事件循环。"""
    import threading

    from app.agent.tools import core_tools

    seen: list[int] = []
    real_process = core_tools.process_image

    def _spy(raw: bytes, name: str = ""):
        seen.append(threading.get_ident())
        return real_process(raw, name=name)

    monkeypatch.setattr(core_tools, "process_image", _spy)
    loop_thread = threading.get_ident()
    (tmp_path / "shot.png").write_bytes(_png_bytes((16, 16)))

    result = await _read_tool().execute({"path": "shot.png"}, _Ctx(tmp_path))

    assert result.is_error is False and len(result.images) == 1
    assert seen and seen[0] != loop_thread


def _tool_result_message(*, is_error: bool = False) -> AgentMessage:
    return AgentMessage.tool_result(
        tool_call_id="call_read",
        tool_name="read_file",
        content='{"ok": true, "image": true}',
        is_error=is_error,
        images=[
            ImageBlock(
                mime_type="image/png",
                data=base64.b64encode(_png_bytes()).decode("ascii"),
                name="shot.png",
            )
        ],
    )


def _with_tool_call(msg: AgentMessage) -> list[AgentMessage]:
    return [
        AgentMessage.assistant(
            tool_calls=[
                ToolCallBlock(id="call_read", name="read_file", arguments={"path": "shot.png"})
            ]
        ),
        msg,
    ]


def test_convert_to_llm_tool_images_and_non_vision_fallback() -> None:
    """convert_to_llm 将工具结果图片写入 tool_images，非视觉模型降级为文本占位。"""
    vision = convert_to_llm(_with_tool_call(_tool_result_message()), supports_vision=True)
    tool_msg = next(m for m in vision if m.role == "tool")
    assert len(tool_msg.tool_images) == 1
    assert tool_msg.tool_images[0].name == "shot.png"
    assert tool_msg.content == '{"ok": true, "image": true}'

    text_only = convert_to_llm(_with_tool_call(_tool_result_message()), supports_vision=False)
    tool_msg = next(m for m in text_only if m.role == "tool")
    assert tool_msg.tool_images == ()
    assert "[工具图片已省略: shot.png]" in tool_msg.content


def test_anthropic_tool_result_image_block_and_error_split() -> None:
    """Anthropic 成功结果内联 image block，错误结果图片合并进同一条 user 消息。"""
    img = ImageBlock(mime_type="image/png", data=base64.b64encode(_png_bytes()).decode("ascii"))
    success = _to_anthropic_messages(
        [
            LLMMessage(
                role="tool",
                tool_call_id="t1",
                tool_name="read_file",
                content="done",
                tool_images=(img,),
            )
        ]
    )
    content = success[0]["content"]
    assert content[0]["type"] == "tool_result"
    assert content[0]["content"][0] == {"type": "text", "text": "done"}
    assert content[0]["content"][1]["type"] == "image"
    assert content[0]["content"][1]["source"]["media_type"] == "image/png"

    error = _to_anthropic_messages(
        [
            LLMMessage(
                role="tool",
                tool_call_id="t2",
                tool_name="read_file",
                content="failed",
                is_error=True,
                tool_images=(img,),
            )
        ]
    )
    # 错误结果的图片不能进 tool_result.content，且不允许紧跟相邻的第二条 user；
    # 统一合并进承载 tool_result 的同一条 user 消息。
    assert len(error) == 1 and error[0]["role"] == "user"
    blocks = error[0]["content"]
    assert blocks[0]["type"] == "tool_result" and blocks[0]["is_error"] is True
    assert all(block.get("type") != "image" for block in blocks[0]["content"])
    assert any(block.get("type") == "image" for block in blocks[1:])


def test_parallel_tool_results_with_images_keep_protocol_order() -> None:
    """并行多工具均返回图片：先输出本批全部 tool/tool_result，再统一承载图片。"""
    img1 = ImageBlock(mime_type="image/png", data=base64.b64encode(_png_bytes()).decode("ascii"))
    img2 = ImageBlock(
        mime_type="image/png", data=base64.b64encode(_png_bytes((8, 8))).decode("ascii")
    )
    msgs = [
        LLMMessage(role="user", content="看这两张图"),
        LLMMessage(
            role="assistant",
            tool_calls=(
                ToolCallBlock(id="c1", name="read_file", arguments={"path": "a.png"}),
                ToolCallBlock(id="c2", name="read_file", arguments={"path": "b.png"}),
            ),
        ),
        LLMMessage(
            role="tool",
            tool_call_id="c1",
            tool_name="read_file",
            content="first failed",
            is_error=True,
            tool_images=(img1,),
        ),
        LLMMessage(
            role="tool",
            tool_call_id="c2",
            tool_name="read_file",
            content="second failed",
            is_error=True,
            tool_images=(img2,),
        ),
    ]

    # OpenAI Chat：user -> assistant(c1,c2) -> tool(c1) -> tool(c2) -> 单条 user(两张图)
    oa = _to_openai_messages(msgs, system_prompt="")
    assert [m["role"] for m in oa] == ["user", "assistant", "tool", "tool", "user"]
    assert oa[2]["tool_call_id"] == "c1" and oa[3]["tool_call_id"] == "c2"
    image_parts = [part for part in oa[4]["content"] if part["type"] == "image_url"]
    assert len(image_parts) == 2

    # Anthropic：user -> assistant -> 单条 user（两条 tool_result 在最前，图片统一追加其后）
    ant = _to_anthropic_messages(msgs)
    assert [m["role"] for m in ant] == ["user", "assistant", "user"]
    blocks = ant[2]["content"]
    assert [b["tool_use_id"] for b in blocks[:2]] == ["c1", "c2"]
    assert all(b.get("type") == "tool_result" for b in blocks[:2])
    assert sum(1 for b in blocks if b.get("type") == "image") == 2
    # 不得出现相邻 user 消息
    assert all(
        not (ant[i]["role"] == "user" and ant[i + 1]["role"] == "user") for i in range(len(ant) - 1)
    )


def test_responses_parallel_tool_results_with_images_keep_protocol_order() -> None:
    """Responses 并行多工具 + 图片：function_call 与 function_call_output 保持成对顺序。

    图片内联进各自的 ``function_call_output.output``，不额外插入 user 消息，
    因此不会出现 Chat/Anthropic 那种 tool 结果与图片消息交错的顺序破坏。
    """
    img1 = ImageBlock(mime_type="image/png", data=base64.b64encode(_png_bytes()).decode("ascii"))
    img2 = ImageBlock(
        mime_type="image/png", data=base64.b64encode(_png_bytes((8, 8))).decode("ascii")
    )
    msgs = [
        LLMMessage(role="user", content="看这两张图"),
        LLMMessage(
            role="assistant",
            tool_calls=(
                ToolCallBlock(id="c1", name="read_file", arguments={"path": "a.png"}),
                ToolCallBlock(id="c2", name="read_file", arguments={"path": "b.png"}),
            ),
        ),
        LLMMessage(
            role="tool",
            tool_call_id="c1",
            tool_name="read_file",
            content="first failed",
            is_error=True,
            tool_images=(img1,),
        ),
        LLMMessage(
            role="tool",
            tool_call_id="c2",
            tool_name="read_file",
            content="second done",
            tool_images=(img2,),
        ),
    ]

    out = _to_responses_input(msgs)
    # user -> function_call(c1) -> function_call(c2) -> output(c1) -> output(c2)
    assert [item.get("type", "message") for item in out] == [
        "message",
        "function_call",
        "function_call",
        "function_call_output",
        "function_call_output",
    ]
    assert out[1]["call_id"] == "c1" and out[2]["call_id"] == "c2"
    assert out[3]["call_id"] == "c1" and out[4]["call_id"] == "c2"
    # 图片必须留在各自的 function_call_output 内，且不追加额外的 user 消息。
    assert out[3]["output"][0] == {"type": "input_text", "text": "first failed"}
    assert out[3]["output"][1]["type"] == "input_image"
    assert out[3]["output"][1]["detail"] == "auto"
    assert out[4]["output"][0] == {"type": "input_text", "text": "second done"}
    assert out[4]["output"][1]["type"] == "input_image"
    assert all(item["type"] in {"function_call", "function_call_output"} for item in out[1:])


def test_openai_tool_result_image_degrades_to_followup_user_message() -> None:
    """OpenAI Chat Completions 工具结果图片拆到后续 user 消息。"""
    img = ImageBlock(mime_type="image/png", data=base64.b64encode(_png_bytes()).decode("ascii"))
    out = _to_openai_messages(
        [
            LLMMessage(
                role="tool",
                tool_call_id="t1",
                tool_name="read_file",
                content="",
                tool_images=(img,),
            )
        ],
        system_prompt="",
    )
    assert out[0] == {"role": "tool", "tool_call_id": "t1", "content": "(see attached image)"}
    assert out[1]["role"] == "user"
    assert out[1]["content"][1]["type"] == "image_url"


def test_responses_tool_result_inline_image() -> None:
    """Responses function_call_output.output 内联 input_image。"""
    img = ImageBlock(mime_type="image/png", data=base64.b64encode(_png_bytes()).decode("ascii"))
    out = _to_responses_input(
        [
            LLMMessage(
                role="tool",
                tool_call_id="t1",
                tool_name="read_file",
                content="done",
                tool_images=(img,),
            )
        ]
    )
    assert out[0]["type"] == "function_call_output"
    assert out[0]["output"][0] == {"type": "input_text", "text": "done"}
    assert out[0]["output"][1]["type"] == "input_image"
    assert out[0]["output"][1]["detail"] == "auto"


def test_token_estimation_counts_tool_images() -> None:
    """Token 估算把工具结果图片计入视觉预算。"""
    img = ImageBlock(mime_type="image/png", data=base64.b64encode(_png_bytes()).decode("ascii"))
    base = estimate_messages_tokens([LLMMessage(role="tool", content="done")])
    with_image = estimate_messages_tokens(
        [LLMMessage(role="tool", content="done", tool_images=(img,))]
    )
    assert with_image >= base + 1024


def test_tool_result_block_session_tree_roundtrip() -> None:
    """会话树序列化保留工具结果图片元信息，不落 base64 数据。"""
    img = ImageBlock(
        mime_type="image/png",
        data=base64.b64encode(_png_bytes()).decode("ascii"),
        name="shot.png",
    )
    block = ToolResultBlock(tool_call_id="t1", tool_name="read_file", content="done", images=(img,))
    raw = serialize_block(block)
    assert raw["images"] == [{"mime_type": "image/png", "name": "shot.png", "attachment_id": ""}]
    assert "data" not in str(raw)

    restored = deserialize_block(raw)
    assert isinstance(restored, ToolResultBlock)
    assert len(restored.images) == 1
    assert restored.images[0].mime_type == "image/png"
    assert restored.images[0].data == ""


@pytest.mark.asyncio
async def test_run_agent_loop_write_back_tool_images_reaches_provider() -> None:
    """W2-P0-1：run_agent_loop 写回 tool_result 必须保留图片，端到端到达 Provider。"""
    from app.agent.events import ToolExecutionEndEvent
    from app.agent.loop import run_agent_loop
    from app.agent.tools.base import ToolDefinition, ToolExecutionResult, ToolRegistry
    from app.ai.stream import ModelProvider, StreamEnd
    from app.ai.types import Usage

    image = ImageBlock(
        mime_type="image/png",
        data=base64.b64encode(_png_bytes()).decode("ascii"),
        name="shot.png",
    )

    async def _read_pic(_args, _ctx) -> ToolExecutionResult:
        return ToolExecutionResult(content='{"ok": true, "image": true}', images=(image,))

    registry = ToolRegistry(
        [ToolDefinition("read_pic", "read", {"type": "object"}, _read_pic, read_only=True)]
    )

    class _TwoTurnProvider(ModelProvider):
        def __init__(self) -> None:
            self.calls: list[list[LLMMessage]] = []

        async def stream(self, messages, **kwargs):
            self.calls.append(list(messages))
            if len(self.calls) == 1:
                msg = AgentMessage.assistant(
                    tool_calls=[ToolCallBlock(id="call_pic", name="read_pic", arguments={})]
                )
            else:
                msg = AgentMessage.assistant(text="图片已收到")
            yield StreamEnd(message=msg, usage=Usage(), stop_reason="stop")

    provider = _TwoTurnProvider()
    recorded: list[AgentMessage] = []
    events = [
        ev
        async for ev in run_agent_loop(
            messages=[AgentMessage.user("看一下图片")],
            provider=provider,
            registry=registry,
            on_append_message=recorded.append,
        )
    ]

    # 写回会话的 tool_result 必须带图（此前漏传 images 导致 SessionTree 与模型双丢）。
    tr_msg = next(m for m in recorded if m.role == "tool_result")
    assert tr_msg.tool_results()[0].images[0].name == "shot.png"

    # 第二轮发往 Provider 的 tool 消息必须携带图片。
    tool_msgs = [m for m in provider.calls[1] if m.role == "tool"]
    assert len(tool_msgs) == 1
    assert tool_msgs[0].tool_images[0].name == "shot.png"
    assert any(isinstance(e, ToolExecutionEndEvent) for e in events)


def test_convert_to_llm_tool_images_sliding_window() -> None:
    """tool_images 分批阶梯折叠既保留最新截图，又在批内增长时保持 Prompt Cache 前缀稳定，同时不折叠用户图。"""
    b64_a = base64.b64encode(_png_bytes((4, 4))).decode("ascii")
    user_img = ImageBlock(mime_type="image/png", data=b64_a, name="user_ref.png")

    def _build_seq(count: int) -> list[AgentMessage]:
        seq: list[AgentMessage] = [AgentMessage.user("参考图", images=[user_img])]
        for idx in range(count):
            call_id = f"call_shot_{idx}"
            seq.append(
                AgentMessage.assistant(
                    tool_calls=[ToolCallBlock(id=call_id, name="browser_open", arguments={})]
                )
            )
            seq.append(
                AgentMessage.tool_result(
                    tool_call_id=call_id,
                    tool_name="browser_open",
                    content=f'{{"step": {idx}}}',
                    images=[ImageBlock(mime_type="image/png", data=b64_a, name=f"shot_{idx}.png")],
                )
            )
        return seq

    # 1. 累计 5 张 (< 2*3=6)：零折叠，全部保留，用户图也保留
    trimmed_5 = convert_to_llm(_build_seq(5), supports_vision=True, max_tool_images=3)
    user_msg = next(m for m in trimmed_5 if m.role == "user")
    assert len(user_msg.images) == 1
    assert user_msg.images[0].name == "user_ref.png"
    tools_5 = [m for m in trimmed_5 if m.role == "tool"]
    assert all(len(m.tool_images) == 1 and "历史工具截图已折叠" not in m.content for m in tools_5)

    # 2. 累计 6 张：触发首批折叠，折叠最早 3 张 (0,1,2)，保留 (3,4,5)
    trimmed_6 = convert_to_llm(_build_seq(6), supports_vision=True, max_tool_images=3)
    tools_6 = [m for m in trimmed_6 if m.role == "tool"]
    for old_idx in (0, 1, 2):
        assert tools_6[old_idx].tool_images == ()
        assert "历史工具截图已折叠" in tools_6[old_idx].content
        assert f"shot_{old_idx}.png" in tools_6[old_idx].content
    for recent_idx in (3, 4, 5):
        assert len(tools_6[recent_idx].tool_images) == 1
        assert tools_6[recent_idx].tool_images[0].name == f"shot_{recent_idx}.png"
        assert "历史工具截图已折叠" not in tools_6[recent_idx].content

    # 3. 累计 7 张：仍仅折叠 (0,1,2)，且前 6 条工具消息与 6 张时完全一致（Prompt Cache 前缀稳定）
    trimmed_7 = convert_to_llm(_build_seq(7), supports_vision=True, max_tool_images=3)
    tools_7 = [m for m in trimmed_7 if m.role == "tool"]
    assert len(tools_7) == 7
    for idx in range(6):
        assert tools_7[idx].content == tools_6[idx].content
        assert tools_7[idx].tool_images == tools_6[idx].tool_images
    assert len(tools_7[6].tool_images) == 1
    assert tools_7[6].tool_images[0].name == "shot_6.png"

    # 4. 累计 9 张：折叠最早两批 6 张 (0..5)，保留最新 3 张 (6,7,8)
    trimmed_9 = convert_to_llm(_build_seq(9), supports_vision=True, max_tool_images=3)
    tools_9 = [m for m in trimmed_9 if m.role == "tool"]
    for old_idx in range(6):
        assert tools_9[old_idx].tool_images == ()
        assert "历史工具截图已折叠" in tools_9[old_idx].content
    for recent_idx in (6, 7, 8):
        assert len(tools_9[recent_idx].tool_images) == 1
        assert tools_9[recent_idx].tool_images[0].name == f"shot_{recent_idx}.png"

    # 5. max_tool_images=0 表示不限制，全部 9 张原图均保留
    unbounded = convert_to_llm(_build_seq(9), supports_vision=True, max_tool_images=0)
    unbounded_tools = [m for m in unbounded if m.role == "tool"]
    assert all(len(m.tool_images) == 1 for m in unbounded_tools)
