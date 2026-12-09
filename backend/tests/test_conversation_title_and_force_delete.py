"""LLM 自动生成会话标题与强制删除未归档会话回归测试。"""

from __future__ import annotations

import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import delete

from app.agent.bridge.chat_adapter import (
    _generate_conversation_title,
    _maybe_update_conversation_title,
    _sanitize_generated_title,
)
from app.ai.stream import ModelProvider
from app.ai.types import TextDelta
from app.core.errors import ConflictError
from app.models.chat import Conversation
from app.services.chat import persist as chat_persist
from app.services.chat.persist import delete_conversation

async_mark = pytest.mark.asyncio(loop_scope="session")


class _StubTitleProvider(ModelProvider):
    """返回可控流式输出或抛错的测试模型提供方。"""

    def __init__(self, output: str = "", *, fail: bool = False, configured: bool = True) -> None:
        self._output = output
        self._fail = fail
        self._configured = configured

    @property
    def configured(self) -> bool:
        return self._configured

    async def stream(self, messages, **_kwargs):
        if self._fail:
            raise RuntimeError("upstream unavailable")
        if self._output:
            yield TextDelta(delta=self._output)


def test_sanitize_generated_title_strips_prefixes_quotes_and_truncates() -> None:
    assert (
        _sanitize_generated_title("  标题：《绘制鹈鹕骑车 SVG》。\n其它说明") == "绘制鹈鹕骑车 SVG"
    )
    assert _sanitize_generated_title('Title: "Fix login timeout bug"!') == "Fix login timeout bug"
    assert (
        _sanitize_generated_title("##   - 排查   数据库连接池   问题；") == "排查 数据库连接池 问题"
    )
    assert _sanitize_generated_title("   ") == ""
    long_title = _sanitize_generated_title(
        "这是一个非常长的测试标题用来验证超过三十二个字符以后会自动被截断处理"
    )
    assert len(long_title) <= 32


@async_mark
async def test_generate_conversation_title_and_graceful_fallback() -> None:
    provider = _StubTitleProvider("「绘制鹈鹕骑行 SVG」\n")
    title = await _generate_conversation_title(
        provider,
        "用 SVG 画一个游戏手柄骑着自行车，自行车骑着一只在天上飞的鹈鹕，尽可能画得细致。",
        session_id="conv-1",
    )
    assert title == "绘制鹈鹕骑行 SVG"

    failing = _StubTitleProvider(fail=True)
    assert await _generate_conversation_title(failing, "任意输入") == ""

    unconfigured = _StubTitleProvider("标题", configured=False)
    assert await _generate_conversation_title(unconfigured, "任意输入") == ""


@async_mark
async def test_maybe_update_conversation_title_respects_cas_guard(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conv_id = uuid.uuid4()
    conv = SimpleNamespace(id=conv_id, title="旧的原始长输入文本前缀")
    commits = 0

    class _FakeSession:
        async def get(self, _model, target_id):
            return conv if target_id == conv_id else None

        async def commit(self) -> None:
            nonlocal commits
            commits += 1

    @asynccontextmanager
    async def _fake_session_local():
        yield _FakeSession()

    monkeypatch.setattr("app.agent.bridge.chat_adapter.SessionLocal", _fake_session_local)

    prepared = SimpleNamespace(
        is_new_conversation=True,
        conversation_id=conv_id,
        question="用 SVG 画一个游戏手柄骑着自行车...",
        initial_title="旧的原始长输入文本前缀",
    )
    provider = _StubTitleProvider("绘制鹈鹕骑行 SVG")

    # 1. 数据库标题仍等于 initial_title 时允许 CAS 刷新
    updated = await _maybe_update_conversation_title(prepared, provider)  # type: ignore[arg-type]
    assert updated == "绘制鹈鹕骑行 SVG"
    assert conv.title == "绘制鹈鹕骑行 SVG"
    assert commits == 1

    # 2. 若用户已手动重命名为其他名称，CAS 检查失败并保留用户标题
    conv.title = "用户自定义标题"
    skipped = await _maybe_update_conversation_title(prepared, provider)  # type: ignore[arg-type]
    assert skipped is None
    assert conv.title == "用户自定义标题"
    assert commits == 1


@async_mark
async def test_delete_conversation_requires_archive_unless_forced(
    db_session,
    workspace,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    aborted: list[str] = []
    cleaned: list[str] = []

    async def _fake_abort(conv_id: str) -> None:
        aborted.append(conv_id)

    async def _fake_cleanup(conv_id: str, _ws_root) -> None:
        cleaned.append(conv_id)

    monkeypatch.setattr(chat_persist, "_abort_conversation_runtime", _fake_abort)
    monkeypatch.setattr(chat_persist, "_cleanup_conversation_artifacts", _fake_cleanup)

    conv = Conversation(workspace_id=workspace.id, title="待强制删除会话")
    db_session.add(conv)
    await db_session.commit()
    await db_session.refresh(conv)

    try:
        with pytest.raises(ConflictError):
            await delete_conversation(db_session, workspace.id, conv.id, force=False)

        await delete_conversation(db_session, workspace.id, conv.id, force=True)
        assert await db_session.get(Conversation, conv.id) is None
        assert aborted == [str(conv.id)]
        assert cleaned == [str(conv.id)]
    finally:
        await db_session.execute(delete(Conversation).where(Conversation.id == conv.id))
        await db_session.commit()
