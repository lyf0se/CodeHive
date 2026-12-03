"""对话多模态图片附件、三协议编码、历史降级与权限拦截测试。"""

from __future__ import annotations

import base64
import json
import uuid

import httpx
import pytest

from app.agent.pipeline import convert_to_llm
from app.ai.stream import (
    _to_anthropic_messages,
    _to_openai_messages,
    _to_responses_input,
    estimate_messages_tokens,
)
from app.ai.types import AgentMessage, ImageBlock, LLMMessage, ToolCallBlock
from app.core.db import get_db
from app.core.errors import AppError, NotFoundError
from app.main import app as fastapi_app
from app.models.workspace import Workspace
from app.schemas.chat import ChatAttachmentIn, ChatRequest
from app.services.chat import attachments as chat_attachments
from app.services.chat.prepare import prepare_chat

# 合法的 1x1 透明 PNG 测试像素。
_PNG_1X1_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNkYAAAAAYAAjCB0C8AAAAASUVORK5CYII="
)
_PNG_DATA_URL = f"data:image/png;base64,{base64.b64encode(_PNG_1X1_BYTES).decode('ascii')}"

pytestmark = pytest.mark.asyncio(loop_scope="session")


def test_attachment_validation_magic_bytes_and_traversal(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(chat_attachments, "_ATTACHMENTS_ROOT", tmp_path / "att")
    ws_id = uuid.uuid4()

    # 1) 正常保存真实 PNG 图片
    saved = chat_attachments.save_attachment(
        ws_id,
        name="screen shot.png",
        mime_type="image/png",
        data_url=_PNG_DATA_URL,
    )
    assert saved["mime_type"] == "image/png"
    assert saved["size_bytes"] == len(_PNG_1X1_BYTES)
    path, mime, _name = chat_attachments.get_attachment_file(ws_id, saved["id"])
    assert path.is_file()
    assert mime == "image/png"

    # 2) 伪造非图片字节必须拒绝
    fake_data = f"data:image/png;base64,{base64.b64encode(b'not-a-real-png').decode('ascii')}"
    with pytest.raises(AppError) as exc:
        chat_attachments.save_attachment(
            ws_id, name="fake.png", mime_type="image/png", data_url=fake_data
        )
    assert exc.value.code == "invalid_image_attachment"

    # 3) 超大尺寸拒绝
    oversized = b"\x89PNG\r\n\x1a\n" + b"0" * (chat_attachments.MAX_ATTACHMENT_BYTES + 8)
    with pytest.raises(AppError) as size_exc:
        chat_attachments.save_attachment(
            ws_id,
            name="big.png",
            mime_type="image/png",
            data_url=base64.b64encode(oversized).decode("ascii"),
        )
    assert size_exc.value.code == "image_too_large"

    # 4) 路径穿越与跨工作区读取拒绝
    with pytest.raises(NotFoundError):
        chat_attachments.get_attachment_file(ws_id, "../../etc/passwd")
    with pytest.raises(NotFoundError):
        chat_attachments.get_attachment_file(uuid.uuid4(), saved["id"])


def test_wire_encoding_three_protocols_and_token_estimation() -> None:
    img = ImageBlock(
        mime_type="image/png",
        data=base64.b64encode(_PNG_1X1_BYTES).decode("ascii"),
        name="ui.png",
        attachment_id="att1",
    )
    msgs = [LLMMessage(role="user", content="看看这张图", images=(img,))]

    # OpenAI Chat Completions
    oa = _to_openai_messages(msgs, system_prompt="SYS")
    assert oa[1] == {
        "role": "user",
        "content": [
            {"type": "text", "text": "看看这张图"},
            {"type": "image_url", "image_url": {"url": _PNG_DATA_URL}},
        ],
    }

    # OpenAI Responses
    resp_in = _to_responses_input(msgs)
    assert resp_in[0] == {
        "role": "user",
        "content": [
            {"type": "input_text", "text": "看看这张图"},
            {"type": "input_image", "image_url": _PNG_DATA_URL},
        ],
    }

    # Anthropic Messages
    ant = _to_anthropic_messages(msgs)
    assert ant[0] == {
        "role": "user",
        "content": [
            {
                "type": "image",
                "source": {
                    "type": "base64",
                    "media_type": "image/png",
                    "data": img.data,
                },
            },
            {"type": "text", "text": "看看这张图"},
        ],
    }

    # 无图纯文本继续输出字符串，保持向后兼容
    plain_oa = _to_openai_messages([LLMMessage(role="user", content="纯文本")], system_prompt="")
    assert plain_oa == [{"role": "user", "content": "纯文本"}]

    # Token 估算应为每张图片计入基础视觉预算
    tokens = estimate_messages_tokens(msgs)
    assert tokens >= 1024


def test_replay_tool_arguments_never_sends_corrupt_raw_json() -> None:
    """P1-3：历史工具参数损坏时回放规范化 JSON，合法原文保持不变。"""
    corrupt = ToolCallBlock(
        id="call_corrupt",
        name="write_file",
        arguments={"path": "a.py"},
        raw_arguments='{"path": "a.py',
        arguments_error="unterminated string",
    )
    # repair_json_text 修复成功但 raw_arguments 仍保留原始损坏串。
    repaired = ToolCallBlock(
        id="call_repaired",
        name="write_file",
        arguments={"path": "b.py"},
        raw_arguments='{"path": "b.py"',
    )
    valid = ToolCallBlock(
        id="call_valid",
        name="read_file",
        arguments={"path": "c.py"},
        raw_arguments='{"path": "c.py"}',
    )
    msgs = [
        LLMMessage(role="user", content="hi"),
        LLMMessage(role="assistant", tool_calls=(corrupt, repaired, valid)),
    ]

    openai_calls = _to_openai_messages(msgs, system_prompt="")[1]["tool_calls"]
    assert [json.loads(call["function"]["arguments"]) for call in openai_calls] == [
        {"path": "a.py"},
        {"path": "b.py"},
        {"path": "c.py"},
    ]
    # 合法 raw_arguments 原样保留，避免无谓改写。
    assert openai_calls[2]["function"]["arguments"] == '{"path": "c.py"}'

    responses_calls = [
        item for item in _to_responses_input(msgs) if item.get("type") == "function_call"
    ]
    assert [json.loads(item["arguments"]) for item in responses_calls] == [
        {"path": "a.py"},
        {"path": "b.py"},
        {"path": "c.py"},
    ]
    assert responses_calls[2]["arguments"] == '{"path": "c.py"}'


def test_convert_to_llm_then_replay_never_sends_corrupt_arguments() -> None:
    """convert_to_llm 会丢弃 arguments_error，编码层仍须用 raw 合法性兜底。"""
    history = [
        AgentMessage.user("写文件"),
        AgentMessage.assistant(
            tool_calls=[
                ToolCallBlock(
                    id="call_bad",
                    name="write_file",
                    arguments={"path": "a.py"},
                    raw_arguments='{"path": "a.py',
                    arguments_error="unterminated string",
                )
            ]
        ),
        AgentMessage.tool_result(
            tool_call_id="call_bad",
            tool_name="write_file",
            content='{"ok": false, "error": "invalid arguments"}',
            is_error=True,
        ),
    ]
    llm_messages = convert_to_llm(history, target_protocol="openai")

    openai_assistant = next(
        m for m in _to_openai_messages(llm_messages, system_prompt="") if m["role"] == "assistant"
    )
    assert json.loads(openai_assistant["tool_calls"][0]["function"]["arguments"]) == {
        "path": "a.py"
    }

    responses_calls = [
        item for item in _to_responses_input(llm_messages) if item.get("type") == "function_call"
    ]
    assert json.loads(responses_calls[0]["arguments"]) == {"path": "a.py"}


def test_convert_to_llm_vision_and_non_vision_fallback() -> None:
    img = ImageBlock(
        mime_type="image/png",
        data=base64.b64encode(_PNG_1X1_BYTES).decode("ascii"),
        name="diagram.png",
        attachment_id="att-diagram",
    )
    history = [AgentMessage.user("分析架构", images=[img])]

    vision_msgs = convert_to_llm(history, supports_vision=True)
    assert len(vision_msgs) == 1
    assert len(vision_msgs[0].images) == 1
    assert vision_msgs[0].content == "分析架构"

    # 切到纯文本模型时自动把历史图片降级为文字占位，避免上游 400
    text_only_msgs = convert_to_llm(history, supports_vision=False)
    assert len(text_only_msgs) == 1
    assert text_only_msgs[0].images == ()
    assert "[历史图片: diagram.png]" in text_only_msgs[0].content


async def test_upload_get_attachment_and_chat_persistence_api(
    db_session, monkeypatch, tmp_path
) -> None:
    monkeypatch.setattr(chat_attachments, "_ATTACHMENTS_ROOT", tmp_path / "ws_att")

    ws = Workspace(
        name=f"ws-vision-{uuid.uuid4().hex[:6]}",
        root_path=str(tmp_path / "repo"),
    )
    (tmp_path / "repo").mkdir(parents=True, exist_ok=True)
    db_session.add(ws)
    await db_session.commit()

    async def _override_db():
        yield db_session

    fastapi_app.dependency_overrides[get_db] = _override_db
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=fastapi_app),
            base_url="http://test",
        ) as client:
            up_resp = await client.post(
                f"/api/workspaces/{ws.id}/chat/attachments",
                json={
                    "name": "snapshot.png",
                    "mime_type": "image/png",
                    "data_url": _PNG_DATA_URL,
                },
            )
            assert up_resp.status_code == 200
            uploaded = up_resp.json()
            assert uploaded["name"] == "snapshot.png"
            assert uploaded["mime_type"] == "image/png"
            assert uploaded["url"].endswith(f"/chat/attachments/{uploaded['id']}")

            dl_resp = await client.get(uploaded["url"])
            assert dl_resp.status_code == 200
            assert dl_resp.content == _PNG_1X1_BYTES

            # 非视觉模型（如 deepseek-chat）发送带图请求应被拒绝
            with pytest.raises(AppError) as deny_exc:
                await prepare_chat(
                    db_session,
                    ws,
                    ChatRequest(
                        message="看图",
                        provider="deepseek",
                        model="deepseek-chat",
                        attachments=[ChatAttachmentIn(**uploaded)],
                    ),
                )
            assert deny_exc.value.code == "model_vision_unsupported"

            # 视觉模型（如 gpt-4o）支持仅传图片不传文字并持久化到会话列表
            prepared = await prepare_chat(
                db_session,
                ws,
                ChatRequest(
                    message="",
                    provider="openai",
                    model="gpt-4o",
                    attachments=[ChatAttachmentIn(**uploaded)],
                ),
            )
            assert prepared.messages[-1]["attachments"][0]["id"] == uploaded["id"]

            msgs_resp = await client.get(
                f"/api/workspaces/{ws.id}/conversations/{prepared.conversation_id}/messages"
            )
            assert msgs_resp.status_code == 200
            items = msgs_resp.json()
            assert len(items) == 1
            assert items[0]["role"] == "user"
            assert len(items[0]["attachments"]) == 1
            assert items[0]["attachments"][0]["id"] == uploaded["id"]
            assert items[0]["steps"] == []
    finally:
        fastapi_app.dependency_overrides.clear()


def test_replay_tool_arguments_prefers_modified_arguments_over_stale_raw() -> None:
    """复审建议 1：raw 合法但与 arguments 不一致时，回放改写后的参数。"""
    modified = ToolCallBlock(
        id="call_modified",
        name="write_file",
        arguments={"path": "approved.py"},
        raw_arguments='{"path": "original.py"}',
    )
    # 语义一致的合法 raw 仍按原字节回放，避免无谓改写。
    identical_raw = '{"path":"compact.py"}'
    equivalent = ToolCallBlock(
        id="call_equivalent",
        name="read_file",
        arguments={"path": "compact.py"},
        raw_arguments=identical_raw,
    )
    msgs = [
        LLMMessage(role="user", content="hi"),
        LLMMessage(role="assistant", tool_calls=(modified, equivalent)),
    ]

    openai_calls = _to_openai_messages(msgs, system_prompt="")[1]["tool_calls"]
    assert json.loads(openai_calls[0]["function"]["arguments"]) == {"path": "approved.py"}
    assert openai_calls[1]["function"]["arguments"] == identical_raw

    responses_calls = [
        item for item in _to_responses_input(msgs) if item.get("type") == "function_call"
    ]
    assert json.loads(responses_calls[0]["arguments"]) == {"path": "approved.py"}
    assert responses_calls[1]["arguments"] == identical_raw
