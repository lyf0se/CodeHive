from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.memory.memory_extract import (
    ExtractionInput,
    extract_observations,
    parse_observations,
    redact_secrets,
    should_extract,
    strip_private,
)


def test_should_extract_for_explicit_memory_request() -> None:
    assert (
        should_extract(
            user_message="以后接口都用 SSE，记住这个约定",
            assistant_message="好的，已记录。",
            steps=[],
            changed_files=[],
        )
        is True
    )


def test_should_extract_for_non_search_tool_call() -> None:
    assert (
        should_extract(
            user_message="看一下这个文件",
            assistant_message="文件里定义了 ...",
            steps=[{"tool": "run_subagent", "status": "completed"}],
            changed_files=[],
        )
        is True
    )


def test_should_extract_skips_short_read_file_turn() -> None:
    assert (
        should_extract(
            user_message="看一下这个文件",
            assistant_message="文件里定义了 ...",
            steps=[{"tool": "read_file", "status": "completed"}],
            changed_files=[],
        )
        is False
    )


def test_should_extract_for_substantial_read_file_turn() -> None:
    assert (
        should_extract(
            user_message="看一下这个文件",
            assistant_message="结论" * 120,
            steps=[{"tool": "read_file", "status": "completed"}],
            changed_files=[],
        )
        is True
    )


def test_should_extract_skips_search_only_turn() -> None:
    assert (
        should_extract(
            user_message="这个函数在哪",
            assistant_message="在 app/service.py:10。",
            steps=[
                {"tool": "search_code", "status": "completed"},
                {"tool": "grep", "status": "completed"},
            ],
            changed_files=[],
        )
        is False
    )


def test_should_extract_for_changed_files() -> None:
    assert (
        should_extract(
            user_message="改一下这个函数",
            assistant_message="已修改。",
            steps=[],
            changed_files=["app/service.py"],
        )
        is True
    )


def test_should_extract_skips_private_or_empty_turn() -> None:
    assert (
        should_extract(
            user_message="<private>我的 token 是 sk-xxx</private>",
            assistant_message="好的。",
            steps=[],
            changed_files=[],
        )
        is False
    )
    assert (
        should_extract(
            user_message="你好",
            assistant_message="",
            steps=[],
            changed_files=[],
        )
        is False
    )


def test_strip_private_removes_private_blocks() -> None:
    assert strip_private("前<private>秘密</private>后") == "前后"
    assert strip_private("a<private>b</private>c<private>d</private>e") == "ace"


def test_redact_secrets_replaces_common_tokens() -> None:
    text = "sk-abc123 ghp_xyz password=hunter2 Bearer abc.def"
    redacted = redact_secrets(text)

    assert "sk-abc123" not in redacted
    assert "ghp_xyz" not in redacted
    assert "hunter2" not in redacted
    assert "abc.def" not in redacted
    assert redacted.count("[REDACTED]") >= 4


def test_parse_observations_accepts_fenced_json() -> None:
    text = """```json
    {"observations": [{"kind": "decision", "title": "接口统一使用 SSE", "content": "聊天接口使用 SSE，不引入 WebSocket。", "files": ["backend/app/api/chat.py"], "tags": ["api"], "confidence": 0.9, "importance": 4}]}
    ```"""

    drafts = parse_observations(text)

    assert len(drafts) == 1
    draft = drafts[0]
    assert draft.kind == "decision"
    assert draft.title == "接口统一使用 SSE"
    assert draft.files == ["backend/app/api/chat.py"]
    assert draft.tags == ["api"]
    assert draft.importance == 4
    assert draft.confidence == 0.9


def test_parse_observations_skips_invalid_or_empty_items() -> None:
    text = """{"observations": [
      {"kind": "unknown", "title": "x", "content": "y"},
      {"kind": "fact", "title": "", "content": "y"},
      {"kind": "fact", "title": "x", "content": ""},
      "not-an-object"
    ]}"""

    assert parse_observations(text) == []


def test_parse_observations_clamps_numbers_and_truncates() -> None:
    long_title = "题" * 100
    long_content = "内" * 500
    text = (
        '{"observations": [{"kind": "fact", "title": "%s", "content": "%s", '
        '"importance": 9, "confidence": 3}]}'
    ) % (long_title, long_content)

    draft = parse_observations(text)[0]

    assert len(draft.title) == 40
    assert len(draft.content) == 300
    assert draft.importance == 5
    assert draft.confidence == 1.0


def test_parse_observations_skips_existing_titles() -> None:
    text = '{"observations": [{"kind": "fact", "title": "已有", "content": "x"}]}'

    assert parse_observations(text, existing_titles=["已有"]) == []


def test_parse_observations_returns_empty_for_broken_json() -> None:
    assert parse_observations("not json") == []


@pytest.mark.asyncio
async def test_extract_observations_uses_json_mode() -> None:
    class FakeGateway:
        configured = True

        def __init__(self) -> None:
            self.kwargs: dict[str, object] = {}

        async def complete(self, messages, **kwargs):
            self.kwargs = kwargs
            return SimpleNamespace(
                content=(
                    '{"observations": [{"kind": "preference", '
                    '"title": "中文回复", "content": "用户偏好中文。"}]}'
                )
            )

    gateway = FakeGateway()
    drafts = await extract_observations(
        gateway,
        ExtractionInput(user_message="以后都用中文", assistant_message="好的。"),
    )

    assert len(drafts) == 1
    assert gateway.kwargs["json_mode"] is True


@pytest.mark.asyncio
async def test_extract_observations_returns_empty_when_gateway_fails() -> None:
    class BrokenGateway:
        configured = True

        async def complete(self, messages, **kwargs):
            raise RuntimeError("boom")

    drafts = await extract_observations(
        BrokenGateway(),
        ExtractionInput(user_message="以后都用中文", assistant_message="好的。"),
    )

    assert drafts == []
