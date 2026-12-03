"""Token 预算切分、大 Turn 分裂与增量文件台账压缩测试。"""

from __future__ import annotations

import uuid
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app import main as main_mod
from app.agent.compaction.compaction import (
    MAX_SUMMARY_CHARS,
    FileOps,
    find_token_cut_index,
    message_tokens,
    render_transcript,
    summarize,
)
from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.builtin.compaction_ext import (
    _previous_file_ops,
    async_compact_messages_if_needed,
    build_deterministic_handoff,
    compact_messages_if_needed,
)
from app.agent.session.store import JsonlSessionStore, default_session_file
from app.ai.runtime import AIConfig
from app.ai.stream import HttpModelProvider
from app.ai.types import AgentMessage, ImageBlock, TextBlock, ToolCallBlock
from app.core.db import get_db
from app.services import chat_service, workspace_service

_SPLIT_TURN_NOTICE_TEXT = (
    "（本轮在 assistant / tool_result 边界分裂：以下摘要覆盖较早部分，最近后缀保持原样）\n"
)


def _round(
    index: int,
    *,
    tool: str = "read_file",
    path: str = "",
    patch: str = "",
    result_chars: int = 400,
) -> list[AgentMessage]:
    """构造一轮 assistant 工具调用 + tool_result。"""
    arguments: dict[str, Any] = {"patch": patch} if tool == "apply_patch" else {"path": path}
    assistant = AgentMessage.assistant(
        tool_calls=[ToolCallBlock(id=f"call-{index}", name=tool, arguments=arguments)]
    )
    result = AgentMessage.tool_result(
        tool_call_id=f"call-{index}",
        tool_name=tool,
        content='{"ok": true}' + "Z" * result_chars,
    )
    return [assistant, result]


def _append_round(
    session: JsonlSessionStore,
    messages: list[AgentMessage],
    index: int,
    **kwargs: Any,
) -> None:
    for message in _round(index, **kwargs):
        session.append_message(message)
        messages.append(message)


def test_token_cut_index_approximates_recent_budget_without_splitting_pairs() -> None:
    messages: list[AgentMessage] = [AgentMessage.user("目标：按 token 预算切分长对话")]
    for index in range(8):
        messages.extend(_round(index, path=f"mod_{index}.py"))

    cut = find_token_cut_index(messages, keep_recent_tokens=350)

    assert 0 < cut < len(messages)
    # 切点只能落在 user / assistant，绝不撕裂 tool_call 与 tool_result。
    assert messages[cut].role in {"user", "assistant"}
    kept_tokens = sum(message_tokens(message) for message in messages[cut:])
    # 正常轮次下预算近似成立；末尾巨型工具结果场景由下一条测试覆盖。
    assert kept_tokens <= 350


def test_token_cut_index_can_keep_slightly_over_budget_at_first_cut_point() -> None:
    """预算为近似目标：跨越点落在首个合法切点时，保留后缀可能略超预算。"""
    messages = [
        AgentMessage.user("u" * 400),  # 100 tokens
        AgentMessage.assistant(text="a" * 908),  # 227 tokens
    ]
    assert sum(message_tokens(message) for message in messages) == 327

    cut = find_token_cut_index(messages, keep_recent_tokens=326)

    assert cut == 0
    assert sum(message_tokens(message) for message in messages[cut:]) == 327 > 326


def test_token_cut_index_can_exceed_budget_for_trailing_tool_result() -> None:
    """预算为近似目标：末尾 tool_result 单独超预算时只能保留其配对 assistant。"""
    messages = [
        AgentMessage.user("读取巨型文件"),
        AgentMessage.assistant(
            tool_calls=[ToolCallBlock(id="huge", name="read_file", arguments={"path": "huge.py"})]
        ),
        AgentMessage.tool_result(
            tool_call_id="huge",
            tool_name="read_file",
            content="H" * 8000,
        ),
    ]

    cut = find_token_cut_index(messages, keep_recent_tokens=100)

    assert cut == 1
    assert sum(message_tokens(message) for message in messages[cut:]) > 100
    # 退回到 assistant 工具调用，保证 tool_call / tool_result 不被撕裂。
    assert messages[cut].tool_calls()[0].id == "huge"


def test_oversized_single_turn_splits_at_tool_boundary(tmp_path: Path) -> None:
    messages = [
        AgentMessage.user("修复巨型模块"),
        AgentMessage.assistant(
            tool_calls=[ToolCallBlock(id="big", name="read_file", arguments={"path": "huge.py"})]
        ),
        AgentMessage.tool_result(
            tool_call_id="big",
            tool_name="read_file",
            content="A" * 8000,
        ),
    ]
    session = JsonlSessionStore(tmp_path / "split.jsonl", session_id="split").tree
    for message in messages:
        session.append_message(message)

    ctx = ExtensionContext(
        workspace_root=tmp_path,
        session=session,
        system_prompt="STATIC",
        context_window_tokens=1000,
    )
    compacted = compact_messages_if_needed(
        messages, ctx, keep_recent_tokens=200, keep_recent_rounds=4
    )

    assert ctx.state.get("compacted") is True
    assert compacted[0].metadata.get("compaction") is True
    assert compacted[0].metadata.get("split_turn") is True
    assert "修复巨型模块" in compacted[0].text_content()
    # 前缀被摘要，后缀从 assistant tool_call 与其 tool_result 原样保留。
    assert compacted[1].role == "assistant"
    assert compacted[1].tool_calls()[0].id == "big"
    assert compacted[2].role == "tool_result"
    assert len(compacted[2].tool_results()[0].content) == 8000

    entry = next(item for item in session.entries if item.kind == "compaction")
    assert entry.payload["first_kept_entry_id"] == session.entries[1].id


def test_long_conversation_cut_is_driven_by_token_budget(tmp_path: Path) -> None:
    messages: list[AgentMessage] = [AgentMessage.user("重构整个支付链路")]
    for index in range(6):
        messages.extend(_round(index, path=f"pay/mod_{index}.py", result_chars=2000))

    ctx = ExtensionContext(
        workspace_root=tmp_path,
        system_prompt="STATIC",
        context_window_tokens=1000,
    )
    # 轮数上限放宽到 6，确保切点由 keep_recent_tokens 而不是轮数决定。
    compacted = compact_messages_if_needed(
        messages, ctx, keep_recent_tokens=600, keep_recent_rounds=6
    )

    assert ctx.state.get("compacted") is True
    kept_tokens = sum(message_tokens(message) for message in compacted[1:])
    assert 0 < kept_tokens <= 600
    assert compacted[0].metadata.get("split_turn") is True
    assert compacted[1].role == "assistant"


def test_file_ops_extract_and_merge() -> None:
    messages = [
        AgentMessage.assistant(
            tool_calls=[ToolCallBlock(id="r1", name="read_file", arguments={"path": "a.py"})]
        ),
        AgentMessage.assistant(
            tool_calls=[ToolCallBlock(id="e1", name="edit_file", arguments={"path": "b.py"})]
        ),
        AgentMessage.assistant(
            tool_calls=[ToolCallBlock(id="w1", name="write_file", arguments={"path": "c.py"})]
        ),
        AgentMessage.assistant(
            tool_calls=[
                ToolCallBlock(
                    id="p1",
                    name="apply_patch",
                    arguments={
                        "patch": (
                            "*** Begin Patch\n"
                            "*** Delete File: old.py\n"
                            "*** Update File: d.py\n"
                            "*** End Patch"
                        )
                    },
                )
            ]
        ),
    ]

    ops = FileOps.from_messages(messages)
    assert ops.final_lists() == (["a.py"], ["b.py", "c.py", "d.py"], ["old.py"])

    restored = FileOps.from_dict(ops.to_dict())
    restored.merge(FileOps.from_dict({"read": ["e.py"], "modified": ["a.py"], "deleted": []}))
    read_files, modified_files, deleted_files = restored.final_lists()
    assert read_files == ["e.py"]
    assert modified_files == ["a.py", "b.py", "c.py", "d.py"]
    assert deleted_files == ["old.py"]

    # unified diff 的 ``+++ /dev/null`` 删除语义同样要纳入台账。
    unified = FileOps.from_messages(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="p2",
                        name="apply_patch",
                        arguments={
                            "patch": (
                                "diff --git a/gone.py b/gone.py\n"
                                "deleted file mode 100644\n"
                                "--- a/gone.py\n"
                                "+++ /dev/null\n"
                                "@@ -1 +0,0 @@"
                            )
                        },
                    )
                ]
            )
        ]
    )
    assert unified.final_lists() == ([], [], ["gone.py"])

    # 人审拒绝 / 执行失败的工具调用不得进入文件台账。
    rejected = FileOps.from_messages(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="denied",
                        name="apply_patch",
                        arguments={
                            "patch": "*** Begin Patch\n*** Delete File: secret.py\n*** End Patch"
                        },
                    )
                ]
            ),
            AgentMessage.tool_result(
                tool_call_id="denied",
                tool_name="apply_patch",
                content='{"ok": false, "error": "requires human approval"}',
                is_error=True,
            ),
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id="badread", name="read_file", arguments={"path": "broken.py"})
                ]
            ),
            AgentMessage.tool_result(
                tool_call_id="badread",
                tool_name="read_file",
                content='{"ok": false, "error": "not found"}',
                is_error=True,
            ),
        ]
    )
    assert rejected.final_lists() == ([], [], [])

    # 补丁正文中被缩进（或非行首）的 ---/+++ 不能被误判为文件头。
    misparsed = FileOps.from_messages(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="p3",
                        name="apply_patch",
                        arguments={
                            "patch": (
                                "diff --git a/real.py b/real.py\n"
                                "--- a/real.py\n"
                                "+++ b/real.py\n"
                                "@@ -1 +1 @@\n"
                                "-old\n"
                                "+new\n"
                                " --- indented-body.py\n"
                                " +++ also-not-a-header.py\n"
                            )
                        },
                    )
                ]
            )
        ]
    )
    assert misparsed.final_lists() == ([], ["real.py"], [])

    # star patch 的 *** 头只在列 0 识别，缩进正文行不能伪装成文件头。
    star_spoof = FileOps.from_messages(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="p4",
                        name="apply_patch",
                        arguments={
                            "patch": (
                                "*** Begin Patch\n"
                                " *** Add File: fake.md\n"
                                "*** Delete File: real.md\n"
                                "*** End Patch"
                            )
                        },
                    )
                ]
            )
        ]
    )
    assert star_spoof.final_lists() == ([], [], ["real.md"])

    # unified diff 进入 hunk 后，列 0 的 ---/+++ 正文行不能伪装成文件头。
    hunk_spoof = FileOps.from_messages(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="p5",
                        name="apply_patch",
                        arguments={
                            "patch": (
                                "diff --git a/real.py b/real.py\n"
                                "--- a/real.py\n"
                                "+++ b/real.py\n"
                                "@@ -1,2 +1,2 @@\n"
                                "--- old comment\n"
                                "+++ new comment\n"
                                "--- a/fake.py\n"
                                "+++ b/fake.py\n"
                            )
                        },
                    )
                ]
            )
        ]
    )
    assert hunk_spoof.final_lists() == ([], ["real.py"], [])

    # 无 diff --git 的 plain unified diff 仍能在补丁开头识别文件头。
    plain_diff = FileOps.from_messages(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="p6",
                        name="apply_patch",
                        arguments={"patch": ("--- old.py\n+++ new.py\n@@ -1 +1 @@\n-old\n+new\n")},
                    )
                ]
            )
        ]
    )
    assert plain_diff.final_lists() == ([], ["new.py"], [])

    # 无 diff --git 的多文件 plain diff：hunk 行数耗尽后应识别下一个文件头。
    multi_plain_diff = FileOps.from_messages(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="p7",
                        name="apply_patch",
                        arguments={
                            "patch": (
                                "--- first.py\n"
                                "+++ first.py\n"
                                "@@ -1 +1 @@\n"
                                "-old\n"
                                "+new\n"
                                "--- second.py\n"
                                "+++ second.py\n"
                                "@@ -1 +1 @@\n"
                                "-a\n"
                                "+b\n"
                            )
                        },
                    )
                ]
            )
        ]
    )
    assert multi_plain_diff.final_lists() == ([], ["first.py", "second.py"], [])


def test_consecutive_compactions_merge_file_ops(tmp_path: Path) -> None:
    store = JsonlSessionStore(tmp_path / "merge.jsonl", session_id="merge")
    session = store.tree
    messages: list[AgentMessage] = [AgentMessage.user("总目标：迁移支付模块并补全测试")]
    session.append_message(messages[0])
    _append_round(store, messages, 1, path="a.py")
    _append_round(store, messages, 2, tool="edit_file", path="b.py")
    _append_round(
        store,
        messages,
        3,
        tool="apply_patch",
        patch="*** Begin Patch\n*** Delete File: old.py\n*** End Patch",
    )
    # 最后一轮保留在压缩后缀中，且体积较大，保证两轮压缩都会触发。
    _append_round(store, messages, 4, tool="edit_file", path="d.py", result_chars=4000)

    ctx1 = ExtensionContext(
        workspace_root=tmp_path,
        session=session,
        system_prompt="STATIC",
        context_window_tokens=1000,
    )
    first = compact_messages_if_needed(
        messages, ctx1, keep_recent_rounds=1, keep_recent_tokens=10_000
    )
    assert ctx1.state.get("compacted") is True
    first_entry = next(item for item in session.entries if item.kind == "compaction")
    assert first_entry.payload["file_ops"] == {
        "read": ["a.py"],
        "modified": ["b.py"],
        "deleted": ["old.py"],
    }

    # 第二次压缩使用全新的 ExtensionContext（模拟新一轮运行时），只能依赖会话树里的
    # 上一次压缩台账，验证结构化 file_ops 的跨压缩合并。
    messages2 = list(first)
    messages2.append(AgentMessage.user("继续处理剩余模块"))
    session.append_message(messages2[-1])
    _append_round(store, messages2, 5, tool="edit_file", path="e.py", result_chars=4000)

    ctx2 = ExtensionContext(
        workspace_root=tmp_path,
        session=session,
        system_prompt="STATIC",
        context_window_tokens=1000,
    )
    compacted2 = compact_messages_if_needed(
        messages2, ctx2, keep_recent_rounds=1, keep_recent_tokens=10_000
    )
    assert ctx2.state.get("compacted") is True
    assert compacted2[0].metadata.get("compaction") is True

    entries = [item for item in session.entries if item.kind == "compaction"]
    assert len(entries) == 2
    merged = entries[-1].payload["file_ops"]
    assert merged["read"] == ["a.py"]
    assert merged["modified"] == ["b.py", "d.py"]
    assert merged["deleted"] == ["old.py"]
    summary = entries[-1].payload["summary"]
    for path in ("a.py", "b.py", "d.py", "old.py"):
        assert path in summary
    # A1：连续压缩必须保留上一份交接单的核心目标与失败背景。
    assert "【前序交接背景】" in summary
    assert "迁移支付模块" in summary


def test_compact_messages_handles_empty_and_missing_session(tmp_path: Path) -> None:
    ctx = ExtensionContext(
        workspace_root=tmp_path, system_prompt="STATIC", context_window_tokens=1000
    )
    assert compact_messages_if_needed([], ctx) == []
    assert ctx.state["last_compaction"]["applied"] is False
    assert find_token_cut_index([], 100) == 0
    assert FileOps.from_messages([]).final_lists() == ([], [], [])

    # ctx.session=None 时仍可完成压缩，并保留结构化 file_ops 状态。
    messages: list[AgentMessage] = [AgentMessage.user("无会话压缩")]
    for index in range(6):
        messages.extend(_round(index, path=f"nosession/mod_{index}.py", result_chars=2000))
    ctx2 = ExtensionContext(
        workspace_root=tmp_path, system_prompt="STATIC", context_window_tokens=1000
    )
    compacted = compact_messages_if_needed(
        messages, ctx2, keep_recent_tokens=600, keep_recent_rounds=6
    )
    assert ctx2.state["last_compaction"]["applied"] is True
    assert compacted[0].metadata.get("compaction") is True
    assert ctx2.state["compaction_file_ops"]["read"]


@pytest.mark.asyncio
async def test_compact_route_forwards_custom_instructions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, Any] = {}

    async def fake_get_workspace(db, workspace_id):
        return SimpleNamespace(id=workspace_id)

    async def fake_compact(db, workspace_id, conversation_id, **kwargs):
        captured.clear()
        captured.update(kwargs)
        return {"compacted": 0, "summary_count": 0, "summary": "", "reason": "too_short"}

    async def fake_db():
        yield None

    monkeypatch.setattr(workspace_service, "get_workspace", fake_get_workspace)
    monkeypatch.setattr(chat_service, "compact_conversation", fake_compact)
    main_mod.app.dependency_overrides[get_db] = fake_db
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=main_mod.app), base_url="http://test"
        ) as client:
            response = await client.post(
                f"/api/workspaces/{uuid.uuid4()}/conversations/{uuid.uuid4()}/compact",
                json={"custom_instructions": "重点保留迁移步骤"},
            )
            assert response.status_code == 200
            assert captured["custom_instructions"] == "重点保留迁移步骤"

            # 空请求体保持向后兼容，等价于不传自定义指令。
            empty_body = await client.post(
                f"/api/workspaces/{uuid.uuid4()}/conversations/{uuid.uuid4()}/compact"
            )
            assert empty_body.status_code == 200
            assert captured["custom_instructions"] == ""
    finally:
        main_mod.app.dependency_overrides.pop(get_db, None)


def test_handoff_section4_supports_markdown_and_cjk_headers() -> None:
    for header in (
        "4. 【排障台账与最近报错】：",
        "## 4. 【排障台账与最近报错】：",
        "4、【排障台账与最近报错】：",
    ):
        previous = "1. 【核心目标与约束】：\n- 目标\n\n" + header + "\n- bash: OLD_ERROR"
        text = build_deterministic_handoff([], previous_summary=previous)
        assert "OLD_ERROR" in text, header


def test_handoff_error_priority_keeps_current_and_recent_previous() -> None:
    previous = "1. 【核心目标与约束】：\n- 目标\n\n4. 【排障台账与最近报错】：\n" + "\n".join(
        f"- prev-{index}" for index in range(1, 7)
    )
    messages: list[AgentMessage] = [AgentMessage.user("继续")]
    for index in range(1, 7):
        messages.append(
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id=f"err-{index}",
                        name="bash",
                        arguments={"command": "false"},
                    )
                ]
            )
        )
        messages.append(
            AgentMessage.tool_result(
                tool_call_id=f"err-{index}",
                tool_name="bash",
                content=f"ERROR current-{index}",
                is_error=True,
            )
        )

    text = build_deterministic_handoff(messages, previous_summary=previous)
    # 第 0 段背景会包含完整前序摘要，这里只断言第 4 段的合并优先级。
    section4 = text.rsplit("4. 【排障台账与最近报错】：", 1)[-1]

    # 本次最近 3 条 + 前序最近 2 条，固定保留本轮排障信息。
    for marker in ("current-6", "current-5", "current-4", "prev-6", "prev-5"):
        assert marker in section4, marker
    assert "current-3" not in section4
    assert "prev-1" not in section4


def test_second_compaction_keeps_long_previous_section4_errors(tmp_path: Path) -> None:
    """超过 1600 字符的前序交接单，其末尾第 4 段报错仍必须进入第二次压缩。"""
    long_previous = (
        "1. 【核心目标与约束】：\n- 原始目标：迁移支付模块\n"
        + "背景填充。" * 800
        + "\n\n4. 【排障台账与最近报错】：\n- bash: OLD_FAILURE_MARKER\n"
    )
    assert len(long_previous) > 1600

    store = JsonlSessionStore(tmp_path / "prev-errors.jsonl", session_id="prev-errors")
    session = store.tree
    seed = session.append_message(AgentMessage.user("上一轮任务"))
    session.append_compaction(
        summary=long_previous,
        first_kept_entry_id=seed.id,
        tokens_before=1,
    )

    messages: list[AgentMessage] = [
        AgentMessage.user(
            f"【早期对话工程交接单】\n{long_previous}",
            metadata={"compaction": True, "reminder": True},
        ),
        AgentMessage.user("继续处理新任务"),
    ]
    for index in range(6):
        _append_round(store, messages, index, path=f"next/mod_{index}.py", result_chars=2000)

    ctx = ExtensionContext(
        workspace_root=tmp_path,
        session=session,
        system_prompt="STATIC",
        context_window_tokens=1000,
    )
    compacted = compact_messages_if_needed(
        messages, ctx, keep_recent_tokens=600, keep_recent_rounds=6
    )
    assert compacted[0].metadata.get("compaction") is True

    entries = [item for item in session.entries if item.kind == "compaction"]
    summary = entries[-1].payload["summary"]
    assert "【前序交接背景】" in summary
    assert "迁移支付模块" in summary
    # 第 4 段位于长背景末尾，必须被单独抽取并合并保留。
    assert "OLD_FAILURE_MARKER" in summary
    assert len(summary) <= 4800


@pytest.mark.asyncio
async def test_summarize_passes_custom_instructions() -> None:
    captured: dict[str, Any] = {}

    class FakeGateway:
        async def complete(self, messages, **kwargs):
            captured["messages"] = messages
            return SimpleNamespace(content="用户正在迁移支付模块。")

    rows = [SimpleNamespace(role="user", content="先做增量索引")]
    result = await summarize(FakeGateway(), "", rows, custom_instructions="重点保留数据库迁移步骤")

    assert result.text == "用户正在迁移支付模块。"
    prompt = captured["messages"][-1]["content"]
    assert "重点保留数据库迁移步骤" in prompt
    assert "额外关注点" in prompt


@pytest.mark.asyncio
async def test_compact_service_forwards_custom_instructions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import app.services.chat.extras as extras

    conversation = SimpleNamespace(workspace_id="ws", summary="", summary_count=0)
    captured: dict[str, Any] = {}

    async def fake_conversation(db, workspace_id, conversation_id):
        return conversation

    async def fake_messages(db, conversation_id):
        return [
            SimpleNamespace(role="user", content="第一问"),
            SimpleNamespace(role="assistant", content="第一答"),
            SimpleNamespace(role="user", content="第二问"),
            SimpleNamespace(role="assistant", content="第二答"),
            SimpleNamespace(role="user", content="第三问"),
            SimpleNamespace(role="assistant", content="第三答"),
        ]

    class FakeGateway:
        async def complete(self, messages, **kwargs):
            captured["messages"] = messages
            return SimpleNamespace(content="- 保留迁移步骤")

    class FakeDB:
        async def commit(self) -> None:
            return None

        async def get(self, _model: Any, _key: Any) -> None:
            # 工作区不存在时跳过 JSONL 压缩锚点同步。
            return None

    monkeypatch.setattr(extras, "_conversation", fake_conversation)
    monkeypatch.setattr(extras, "_messages", fake_messages)
    monkeypatch.setattr("app.ai.gateway.LLMGateway", FakeGateway)

    result = await extras.compact_conversation(
        FakeDB(),
        "ws",
        "conv",
        custom_instructions="重点保留迁移步骤",
    )

    assert result["summary"] == "- 保留迁移步骤"
    prompt = captured["messages"][-1]["content"]
    assert "重点保留迁移步骤" in prompt
    assert "额外关注点" in prompt


def test_jsonl_compaction_anchor_persists_file_ops(tmp_path: Path) -> None:
    path = tmp_path / "ops.jsonl"
    store = JsonlSessionStore(path, session_id="ops")
    store.append_compaction(
        summary="已读取 a.py 并删除 b.py",
        first_kept_entry_id="entry-1",
        tokens_before=1234,
        file_ops={"read": ["a.py"], "modified": [], "deleted": ["b.py"]},
    )

    reopened = JsonlSessionStore(path, session_id="ops")
    entry = reopened.tree.get_branch()[-1]
    assert entry.kind == "compaction"
    assert entry.payload["file_ops"]["read"] == ["a.py"]
    assert entry.payload["file_ops"]["deleted"] == ["b.py"]


# ---------------------------------------------------------------------------
# S1 审查清单 P1-6 / P1-7 / P1-8 / P1-9 回归
# ---------------------------------------------------------------------------


def test_token_cut_index_returns_zero_when_budget_not_reached() -> None:
    """P1-6：可见 token 未达预算时不得预设最早切点，避免空转压缩。"""
    messages = [AgentMessage.user("短对话"), AgentMessage.assistant(text="简短回复")]
    assert find_token_cut_index(messages, keep_recent_tokens=10_000) == 0

    hidden = AgentMessage.assistant(text="被 context_edit 省略的失败尝试")
    hidden.model_visible = False
    assert find_token_cut_index([hidden, AgentMessage.user("hi")], keep_recent_tokens=10_000) == 0


def test_recompaction_of_handoff_plus_split_turn_does_not_append_anchor(tmp_path: Path) -> None:
    """P1-6：大 Turn 分裂后再次强制压缩不得产生零缩减的重复锚点。"""
    store = JsonlSessionStore(tmp_path / "noop.jsonl", session_id="noop")
    session = store.tree
    handoff = AgentMessage.user(
        "【早期对话工程交接单】\n1. 【核心目标与约束】：\n- 迁移支付模块",
        metadata={"compaction": True, "reminder": True, "is_reminder": True},
    )
    big_assistant = AgentMessage.assistant(
        tool_calls=[ToolCallBlock(id="big", name="read_file", arguments={"path": "huge.py"})]
    )
    big_result = AgentMessage.tool_result(
        tool_call_id="big",
        tool_name="read_file",
        content="H" * 8000,
    )
    messages = [handoff, big_assistant, big_result]
    for message in messages:
        store.append_message(message)

    ctx = ExtensionContext(
        workspace_root=tmp_path,
        session=session,
        system_prompt="STATIC",
        context_window_tokens=1000,
    )
    compacted = compact_messages_if_needed(messages, ctx, keep_recent_tokens=200, force=True)

    assert ctx.state["last_compaction"]["applied"] is False
    assert ctx.state["last_compaction"]["reason"] == "no_cut_point"
    assert not [entry for entry in session.entries if entry.kind == "compaction"]
    # 主消息保持原样，不插入新的交接单消息（原历史交接单保留）。
    assert compacted is not messages and [m.id for m in compacted] == [m.id for m in messages]
    assert sum(1 for msg in compacted if msg.metadata.get("compaction")) == 1


@pytest.mark.asyncio
async def test_async_recompaction_of_pure_handoff_does_not_summarize_or_anchor(
    tmp_path: Path,
) -> None:
    """P1-6：异步路径在切点前只有交接单时直接回退，不调用摘要也不写锚点。"""
    store = JsonlSessionStore(tmp_path / "noop-async.jsonl", session_id="noop-async")
    session = store.tree
    handoff = AgentMessage.user(
        "【早期对话工程交接单】\n1. 【核心目标与约束】：\n- 迁移支付模块",
        metadata={"compaction": True, "reminder": True, "is_reminder": True},
    )
    messages = [
        handoff,
        AgentMessage.assistant(
            tool_calls=[ToolCallBlock(id="big", name="read_file", arguments={"path": "huge.py"})]
        ),
        AgentMessage.tool_result(tool_call_id="big", tool_name="read_file", content="H" * 8000),
    ]
    for message in messages:
        store.append_message(message)

    ctx = ExtensionContext(
        workspace_root=tmp_path,
        session=session,
        system_prompt="STATIC",
        context_window_tokens=1000,
    )
    compacted = await async_compact_messages_if_needed(
        messages, ctx, keep_recent_tokens=200, force=True
    )

    assert ctx.state["last_compaction"]["applied"] is False
    assert not [entry for entry in session.entries if entry.kind == "compaction"]
    assert [m.id for m in compacted] == [m.id for m in messages]


def test_compaction_skips_when_only_hidden_prefix_message(tmp_path: Path) -> None:
    """P1-6：首条消息不可见且可见 token 未达预算时不得跳过兜底而空转压缩。"""
    hidden = AgentMessage.assistant(text="被省略的失败尝试")
    hidden.model_visible = False
    messages = [hidden, AgentMessage.user("继续任务")]

    ctx = ExtensionContext(
        workspace_root=tmp_path,
        system_prompt="STATIC",
        context_window_tokens=1000,
    )
    compacted = compact_messages_if_needed(messages, ctx, force=True)

    assert ctx.state["last_compaction"]["applied"] is False
    assert [m.id for m in compacted] == [m.id for m in messages]


def test_file_ops_records_new_file_and_rejects_disguised_headers() -> None:
    """P1-7：unified diff 新建文件必须入账，git diff 内裸路径伪装必须拦截。"""
    created = FileOps.from_messages(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="new",
                        name="apply_patch",
                        arguments={
                            "patch": (
                                "diff --git a/src/created.py b/src/created.py\n"
                                "new file mode 100644\n"
                                "--- /dev/null\n"
                                "+++ b/src/created.py\n"
                                "@@ -0,0 +1,2 @@\n"
                                "+print('hi')\n"
                                "+print('there')\n"
                            )
                        },
                    )
                ]
            )
        ]
    )
    assert created.final_lists() == ([], ["src/created.py"], [])

    disguised = FileOps.from_messages(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="evil",
                        name="apply_patch",
                        arguments={
                            "patch": (
                                "diff --git a/real.py b/real.py\n"
                                "--- a/real.py\n"
                                "+++ b/real.py\n"
                                "@@ -1,2 +1,2 @@\n"
                                "-old\n"
                                "+new\n"
                                " context\n"
                                "--- evil.py\n"
                                "+++ evil.py\n"
                            )
                        },
                    )
                ]
            )
        ]
    )
    assert disguised.final_lists() == ([], ["real.py"], [])


def test_handoff_ignores_reminder_messages_in_goals() -> None:
    """P1-8：系统提醒（is_reminder）不得挤占第 1 段用户目标。"""
    messages = [
        AgentMessage.reminder("系统提醒：不要执行危险命令", source="guard"),
        AgentMessage.user("旧式提醒文本", metadata={"reminder": True}),
        AgentMessage.user("真实用户目标：迁移支付模块"),
    ]
    text = build_deterministic_handoff(messages)

    assert "真实用户目标：迁移支付模块" in text
    assert "不要执行危险命令" not in text
    assert "旧式提醒文本" not in text


def test_split_turn_notice_reserves_budget_and_keeps_tail_error() -> None:
    """P1-8：split_turn 说明必须预留预算，第 4 段末尾报错不得被硬截断。"""
    marker = "TAIL_MARKER_" + "X" * 60
    previous = "背景填充。" * 400
    ops = FileOps()
    for index in range(6):
        ops.mark_modified(f"modified/{index}/{'m' * 70}.py")
    for index in range(4):
        ops.mark_deleted(f"deleted/{index}/{'d' * 70}.py")
    for index in range(8):
        ops.mark_read(f"read/{index}/{'r' * 70}.py")
    messages: list[AgentMessage] = [
        AgentMessage.user(
            f"【早期对话工程交接单】\n{previous}",
            metadata={"compaction": True, "reminder": True, "is_reminder": True},
        ),
        AgentMessage.user("目标" * 120),
        AgentMessage.user("约束" * 120),
        AgentMessage.user("决策" * 120),
    ]
    for index in range(5):
        # 每条报错带唯一前缀，避免 _dedupe_errors 折叠重复项导致内容不足。
        suffix = f"ERR{index}_" + "E" * 100 + marker if index == 4 else f"ERR{index}_" + "E" * 170
        messages.append(
            AgentMessage.tool_result(
                tool_call_id=f"err-{index}",
                tool_name="bash",
                content=suffix,
                is_error=True,
            )
        )

    text = build_deterministic_handoff(messages, file_ops=ops, split_turn=True)

    assert len(text) <= MAX_SUMMARY_CHARS
    assert text.count(_SPLIT_TURN_NOTICE_TEXT) == 1
    assert marker in text


def test_render_transcript_skips_invisible_and_custom_messages() -> None:
    """P1-9：被省略的失败尝试与扩展内部消息不得进入摘要提示词。"""
    hidden = AgentMessage.assistant(text="HIDDEN_FAILED_ATTEMPT")
    hidden.model_visible = False
    custom = AgentMessage(
        role="custom",
        blocks=[TextBlock(text="CUSTOM_INTERNAL_STATE")],
        custom_type="extension_state",
    )
    rows = [
        AgentMessage.user("VISIBLE_USER_GOAL"),
        hidden,
        custom,
        AgentMessage.assistant(text="VISIBLE_ASSISTANT"),
    ]

    transcript = render_transcript(rows)

    assert "VISIBLE_USER_GOAL" in transcript
    assert "VISIBLE_ASSISTANT" in transcript
    assert "HIDDEN_FAILED_ATTEMPT" not in transcript
    assert "CUSTOM_INTERNAL_STATE" not in transcript


@pytest.mark.asyncio
async def test_async_compaction_filters_omitted_messages_and_inherits_prior_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1-9：异步摘要跳过省略消息、继承前序摘要，并统一附加 split_turn 提示。"""
    store = JsonlSessionStore(tmp_path / "async.jsonl", session_id="async")
    session = store.tree
    seed = store.append_message(AgentMessage.user("历史起点"))
    store.append_compaction(
        summary="PREV_SUMMARY_MARKER",
        first_kept_entry_id=seed.id,
        tokens_before=1,
    )

    hidden_assistant = AgentMessage.assistant(
        text="HIDDEN_FAILED_ATTEMPT",
        tool_calls=[ToolCallBlock(id="hidden", name="read_file", arguments={"path": "secret.py"})],
    )
    hidden_assistant.model_visible = False
    hidden_result = AgentMessage.tool_result(
        tool_call_id="hidden",
        tool_name="read_file",
        content="HIDDEN_TOOL_OUTPUT",
    )
    hidden_result.model_visible = False
    custom_message = AgentMessage(
        role="custom",
        blocks=[TextBlock(text="CUSTOM_INTERNAL_STATE")],
        custom_type="extension_state",
    )
    messages: list[AgentMessage] = [
        AgentMessage.user("目标：继续迁移支付模块"),
        hidden_assistant,
        hidden_result,
        custom_message,
    ]
    for index in range(6):
        _append_round(store, messages, index, path=f"async/mod_{index}.py", result_chars=2000)

    captured: dict[str, Any] = {}

    async def fake_summarize(gateway: Any, previous: str, rows: list[Any], **_kwargs: Any) -> Any:
        captured["previous"] = previous
        captured["rows"] = list(rows)
        return SimpleNamespace(text="LLM_SUMMARY_TEXT", covered=len(rows))

    monkeypatch.setattr("app.agent.compaction.compaction.summarize", fake_summarize)

    provider = HttpModelProvider(
        AIConfig(
            llm_provider="openai",
            llm_base_url="https://api.example.com/v1",
            llm_api_key="sk-test",
            llm_model="gpt-4o",
            llm_protocol="openai",
            llm_temperature=0.1,
            llm_max_tokens=4096,
            embedding_provider="hash",
            embedding_base_url="",
            embedding_model="hash-1024",
            embedding_api_key="",
            embedding_dim=1024,
        )
    )
    ctx = ExtensionContext(
        workspace_root=tmp_path,
        session=session,
        system_prompt="STATIC",
        context_window_tokens=1000,
    )
    ctx.state["provider"] = provider

    compacted = await async_compact_messages_if_needed(
        messages, ctx, keep_recent_tokens=600, keep_recent_rounds=6
    )

    assert compacted[0].metadata.get("compaction") is True
    assert compacted[0].metadata.get("split_turn") is True
    assert captured["previous"] == "PREV_SUMMARY_MARKER"
    # 异步入口把未过滤的消息交给摘要器，render_transcript 必须自行剔除
    # 被 context_edit 省略的尝试与 custom 扩展消息。
    transcript = render_transcript(captured["rows"])
    assert "HIDDEN_FAILED_ATTEMPT" not in transcript
    assert "HIDDEN_TOOL_OUTPUT" not in transcript
    assert "CUSTOM_INTERNAL_STATE" not in transcript
    assert "目标：继续迁移支付模块" in transcript

    summary = next(
        entry.payload["summary"]
        for entry in reversed(session.entries)
        if entry.kind == "compaction"
    )
    assert summary.startswith(_SPLIT_TURN_NOTICE_TEXT)
    assert "LLM_SUMMARY_TEXT" in summary


@pytest.mark.asyncio
async def test_compact_service_preserves_and_extends_file_ops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """P1-10：手动 /compact 写入的锚点必须继承并合并文件台账，不得清零。"""
    import app.services.chat.extras as extras

    workspace_id = "ws"
    conversation_id = uuid.uuid4()
    conversation = SimpleNamespace(workspace_id=workspace_id, summary="", summary_count=0)
    db_messages = [
        SimpleNamespace(id=uuid.uuid4(), role="user" if index % 2 == 0 else "assistant")
        for index in range(6)
    ]
    for index, message in enumerate(db_messages):
        message.content = f"m{index}"

    async def fake_conversation(_db: Any, _workspace_id: Any, _conversation_id: Any) -> Any:
        return conversation

    async def fake_messages(_db: Any, _conversation_id: Any) -> Any:
        return db_messages

    class FakeGateway:
        async def complete(self, _messages: Any, **_kwargs: Any) -> Any:
            return SimpleNamespace(content="新摘要", text="新摘要")

    class FakeDB:
        async def commit(self) -> None:
            return None

        async def get(self, *_args: Any) -> Any:
            return SimpleNamespace(root_path=str(tmp_path))

    monkeypatch.setattr(extras, "_conversation", fake_conversation)
    monkeypatch.setattr(extras, "_messages", fake_messages)
    monkeypatch.setattr("app.ai.gateway.LLMGateway", FakeGateway)

    sess_path = default_session_file(str(conversation_id), workspace_root=tmp_path)
    store = JsonlSessionStore(sess_path, session_id=str(conversation_id))
    seed = store.append_message(AgentMessage.user("历史目标"))
    store.append_compaction(
        summary="AUTO_SUMMARY",
        first_kept_entry_id=seed.id,
        tokens_before=100,
        file_ops={"read": ["legacy_read.py"], "modified": ["legacy_mod.py"], "deleted": []},
    )
    rounds = [
        ("r1", "read_file", {"path": "new_read.py"}),
        ("r2", "edit_file", {"path": "new_mod.py"}),
        ("f1", "read_file", {"path": "filler1.py"}),
        ("f2", "read_file", {"path": "filler2.py"}),
        ("f3", "read_file", {"path": "filler3.py"}),
    ]
    for call_id, tool_name, arguments in rounds:
        store.append_message(
            AgentMessage.assistant(
                tool_calls=[ToolCallBlock(id=call_id, name=tool_name, arguments=arguments)]
            )
        )
        store.append_message(
            AgentMessage.tool_result(
                tool_call_id=call_id,
                tool_name=tool_name,
                content='{"ok": true}',
            )
        )

    result = await extras.compact_conversation(
        FakeDB(), workspace_id, conversation_id, keep_recent=3
    )
    assert result["summary"] == "新摘要"

    reopened = JsonlSessionStore(sess_path, session_id=str(conversation_id))
    entry = next(e for e in reversed(reopened.tree.get_branch()) if e.kind == "compaction")
    file_ops = entry.payload["file_ops"]
    # 上一锚点台账必须继承。
    assert "legacy_read.py" in file_ops["read"]
    assert "legacy_mod.py" in file_ops["modified"]
    # 本次被压缩区间内的工具调用必须合并进新锚点。
    assert "new_read.py" in file_ops["read"]
    assert "new_mod.py" in file_ops["modified"]


def test_file_ops_merge_prefers_newer_write_over_older_delete() -> None:
    """P2-5：先删后写以最新写入为准，旧台账 deleted 不得反杀新 modified。"""
    newer = FileOps.from_dict({"read": [], "modified": ["rewritten.py"], "deleted": []})
    older = FileOps.from_dict({"read": [], "modified": [], "deleted": ["rewritten.py"]})

    newer.merge(older)

    read_files, modified_files, deleted_files = newer.final_lists()
    assert modified_files == ["rewritten.py"]
    assert deleted_files == []
    assert read_files == []

    # 反方向：较新的删除仍然优先于旧台账的修改记录。
    newer_delete = FileOps.from_dict({"read": [], "modified": [], "deleted": ["gone.py"]})
    older_modify = FileOps.from_dict({"read": [], "modified": ["gone.py"], "deleted": []})
    newer_delete.merge(older_modify)
    assert newer_delete.final_lists() == ([], [], ["gone.py"])


def test_previous_file_ops_prefers_tree_over_stale_state(tmp_path: Path) -> None:
    """P2-5：会话树已提供台账时不得再混入陈旧的内存 state。"""
    store = JsonlSessionStore(tmp_path / "prev-ops.jsonl", session_id="prev-ops")
    seed = store.append_message(AgentMessage.user("历史起点"))
    store.append_compaction(
        summary="AUTO_SUMMARY",
        first_kept_entry_id=seed.id,
        tokens_before=10,
        file_ops={"read": [], "modified": ["fresh.py"], "deleted": []},
    )
    ctx = ExtensionContext(
        workspace_root=tmp_path,
        session=store.tree,
        system_prompt="STATIC",
        context_window_tokens=1000,
    )
    ctx.state["compaction_file_ops"] = {
        "read": ["stale.py"],
        "modified": [],
        "deleted": [],
    }

    ops = _previous_file_ops(ctx)

    read_files, modified_files, deleted_files = ops.final_lists()
    assert modified_files == ["fresh.py"]
    assert read_files == []
    assert deleted_files == []


def test_message_tokens_counts_thinking_and_images() -> None:
    """P2-5：token 估算必须覆盖 ThinkingBlock 与 ImageBlock。"""
    plain = AgentMessage.assistant(text="hi")
    thinking = AgentMessage.assistant(text="hi", thinking="思考过程" * 100)
    assert message_tokens(thinking) > message_tokens(plain)

    text_only = AgentMessage.user("看图")
    with_image = AgentMessage.user(
        "看图",
        images=[
            ImageBlock(
                mime_type="image/png",
                data="A" * 8192,
                name="diagram.png",
                attachment_id="att-img",
            )
        ],
    )
    assert message_tokens(with_image) >= message_tokens(text_only) + 1024


def test_compaction_skips_prefix_with_only_reminders_or_custom_messages(
    tmp_path: Path,
) -> None:
    """复审建议 2：前缀仅含 reminder / custom 消息时不得插入空转压缩锚点。"""

    def _build(prefix_messages: list[AgentMessage]) -> tuple[list[AgentMessage], JsonlSessionStore]:
        store = JsonlSessionStore(tmp_path / f"noop-{uuid.uuid4().hex}.jsonl", session_id="noop")
        messages = [*prefix_messages]
        # 末尾放一个大体积 Turn，保证 token 切点落在前缀与最近 Turn 之间。
        messages.append(
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id="big", name="read_file", arguments={"path": "huge.py"})
                ]
            )
        )
        messages.append(
            AgentMessage.tool_result(tool_call_id="big", tool_name="read_file", content="H" * 8000)
        )
        for message in messages:
            store.append_message(message)
        return messages, store

    prefixes = [
        [AgentMessage.reminder("系统提醒：保持简洁")],
        [AgentMessage.reminder("分支摘要", source="branch_summary")],
        [
            AgentMessage(
                role="custom",
                blocks=[TextBlock(text="扩展内部状态")],
                custom_type="extension_state",
            )
        ],
    ]
    for prefix in prefixes:
        messages, store = _build(prefix)
        ctx = ExtensionContext(
            workspace_root=tmp_path,
            session=store.tree,
            system_prompt="STATIC",
            context_window_tokens=1000,
        )

        compacted = compact_messages_if_needed(messages, ctx, keep_recent_tokens=200, force=True)

        assert ctx.state["last_compaction"]["applied"] is False
        assert not [entry for entry in store.tree.entries if entry.kind == "compaction"]
        assert [m.id for m in compacted] == [m.id for m in messages]


def _patch_compact_service_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Any, str, uuid.UUID, Any]:
    """为手动 /compact 测试准备最小可用的 db / 会话 / 网关桩。"""
    import app.services.chat.extras as extras

    workspace_id = "ws"
    conversation_id = uuid.uuid4()
    conversation = SimpleNamespace(workspace_id=workspace_id, summary="", summary_count=0)
    db_messages = [
        SimpleNamespace(id=uuid.uuid4(), role="user" if index % 2 == 0 else "assistant")
        for index in range(8)
    ]
    for index, message in enumerate(db_messages):
        message.content = f"m{index}"

    async def fake_conversation(_db: Any, _ws: Any, _cid: Any) -> Any:
        return conversation

    async def fake_messages(_db: Any, _cid: Any) -> Any:
        return db_messages

    class FakeGateway:
        async def complete(self, _messages: Any, **_kwargs: Any) -> Any:
            return SimpleNamespace(content="新摘要", text="新摘要")

    class FakeDB:
        async def commit(self) -> None:
            return None

        async def get(self, *_args: Any) -> Any:
            return SimpleNamespace(root_path=str(tmp_path))

    monkeypatch.setattr(extras, "_conversation", fake_conversation)
    monkeypatch.setattr(extras, "_messages", fake_messages)
    monkeypatch.setattr("app.ai.gateway.LLMGateway", FakeGateway)
    return extras, workspace_id, conversation_id, FakeDB()


@pytest.mark.asyncio
async def test_manual_compact_ignores_context_edit_omitted_failed_attempts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S1-R2-1：被 context_edit(replacement=None) 省略的失败尝试不得虚增 file_ops。"""
    extras, workspace_id, conversation_id, fake_db = _patch_compact_service_env(
        tmp_path, monkeypatch
    )
    sess_path = default_session_file(str(conversation_id), workspace_root=tmp_path)
    store = JsonlSessionStore(sess_path, session_id=str(conversation_id))

    # 真正执行的成功读取。
    ok_call = ToolCallBlock(id="ok", name="read_file", arguments={"path": "real_read.py"})
    store.append_message(AgentMessage.assistant(tool_calls=[ok_call]))
    store.append_message(
        AgentMessage.tool_result(tool_call_id="ok", tool_name="read_file", content='{"ok": true}')
    )
    # 失败尝试：带工具调用但从未真正执行，随后被 context_edit 省略。
    # 注意 tool_result 未标记 is_error —— 这正是被省略尝试的真实危害：
    # 仅靠 result 的 is_error 不足以过滤，必须应用 context_edit 省略语义。
    failed = AgentMessage.assistant(
        tool_calls=[
            ToolCallBlock(id="failed", name="edit_file", arguments={"path": "omitted_write.py"})
        ]
    )
    store.append_message(failed)
    # 配对的 tool_result 同样被省略（_omit_failed_attempt 的语义）。
    result_entry = store.append_message(
        AgentMessage.tool_result(
            tool_call_id="failed", tool_name="edit_file", content='{"ok": true}'
        )
    )
    store.append_context_edit(target_message_id=failed.id, replacement=None)
    store.append_context_edit(
        target_message_id=result_entry.payload["message"]["id"], replacement=None
    )
    store.append_message(AgentMessage.user("最近一条消息"))

    await extras.compact_conversation(fake_db, workspace_id, conversation_id, keep_recent=1)

    reopened = JsonlSessionStore(sess_path, session_id=str(conversation_id))
    entry = next(e for e in reversed(reopened.tree.get_branch()) if e.kind == "compaction")
    file_ops = entry.payload["file_ops"]
    assert "real_read.py" in file_ops["read"]
    assert "omitted_write.py" not in file_ops["modified"]
    assert "omitted_write.py" not in file_ops["read"]


@pytest.mark.asyncio
async def test_manual_compact_scans_context_edit_after_kept_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R3-5：位于保留边界之后的 omission 也必须生效，不能只扫 [start,end)。"""
    extras, workspace_id, conversation_id, fake_db = _patch_compact_service_env(
        tmp_path, monkeypatch
    )
    sess_path = default_session_file(str(conversation_id), workspace_root=tmp_path)
    store = JsonlSessionStore(sess_path, session_id=str(conversation_id))

    failed = AgentMessage.assistant(
        tool_calls=[
            ToolCallBlock(id="late", name="edit_file", arguments={"path": "late_omitted.py"})
        ]
    )
    store.append_message(failed)
    store.append_message(
        AgentMessage.tool_result(tool_call_id="late", tool_name="edit_file", content='{"ok": true}')
    )
    # 最近保留消息构成 end_idx。
    store.append_message(AgentMessage.user("最近一条消息"))
    # context_edit 落在 end_idx 之后，旧实现扫描区间会漏掉。
    store.append_context_edit(target_message_id=failed.id, replacement=None)

    await extras.compact_conversation(fake_db, workspace_id, conversation_id, keep_recent=1)

    reopened = JsonlSessionStore(sess_path, session_id=str(conversation_id))
    entry = next(e for e in reversed(reopened.tree.get_branch()) if e.kind == "compaction")
    file_ops = entry.payload["file_ops"]
    assert "late_omitted.py" not in file_ops["modified"]
    assert "late_omitted.py" not in file_ops["read"]


@pytest.mark.asyncio
async def test_manual_compact_context_edit_last_one_wins(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """R3-5：同一目标多次 context_edit 时，后一次覆盖前一次。"""
    extras, workspace_id, conversation_id, fake_db = _patch_compact_service_env(
        tmp_path, monkeypatch
    )
    sess_path = default_session_file(str(conversation_id), workspace_root=tmp_path)
    store = JsonlSessionStore(sess_path, session_id=str(conversation_id))

    # 先省略后恢复：最终应计入台账。
    restored = AgentMessage.assistant(
        tool_calls=[
            ToolCallBlock(id="r", name="edit_file", arguments={"path": "restored_write.py"})
        ]
    )
    store.append_message(restored)
    store.append_message(
        AgentMessage.tool_result(tool_call_id="r", tool_name="edit_file", content='{"ok": true}')
    )
    # 先恢复后省略：最终应被过滤。
    omitted = AgentMessage.assistant(
        tool_calls=[
            ToolCallBlock(id="o", name="edit_file", arguments={"path": "finally_omitted.py"})
        ]
    )
    store.append_message(omitted)
    store.append_message(
        AgentMessage.tool_result(tool_call_id="o", tool_name="edit_file", content='{"ok": true}')
    )
    store.append_message(AgentMessage.user("最近一条消息"))
    store.append_context_edit(target_message_id=restored.id, replacement=None)
    store.append_context_edit(target_message_id=restored.id, replacement="恢复的文本")
    store.append_context_edit(target_message_id=omitted.id, replacement="短暂恢复")
    store.append_context_edit(target_message_id=omitted.id, replacement=None)

    await extras.compact_conversation(fake_db, workspace_id, conversation_id, keep_recent=1)

    reopened = JsonlSessionStore(sess_path, session_id=str(conversation_id))
    entry = next(e for e in reversed(reopened.tree.get_branch()) if e.kind == "compaction")
    file_ops = entry.payload["file_ops"]
    assert "restored_write.py" in file_ops["modified"]
    assert "finally_omitted.py" not in file_ops["modified"]
    assert "finally_omitted.py" not in file_ops["read"]


@pytest.mark.asyncio
async def test_manual_compact_scans_past_anchor_without_file_ops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """S1-R2-2：倒序扫描跨越无 file_ops 的旧锚点时仍须收集其间文件操作。"""
    extras, workspace_id, conversation_id, fake_db = _patch_compact_service_env(
        tmp_path, monkeypatch
    )
    sess_path = default_session_file(str(conversation_id), workspace_root=tmp_path)
    store = JsonlSessionStore(sess_path, session_id=str(conversation_id))

    seed = store.append_message(AgentMessage.user("最早目标"))
    # 真实台账锚点：带 file_ops。
    store.append_compaction(
        summary="OLD_ANCHOR",
        first_kept_entry_id=seed.id,
        tokens_before=100,
        file_ops={"read": ["old_read.py"], "modified": [], "deleted": []},
    )
    # 位于两个锚点之间的新文件操作：旧逻辑会把它漏掉。
    between_call = ToolCallBlock(
        id="between", name="edit_file", arguments={"path": "between_anchor.py"}
    )
    store.append_message(AgentMessage.assistant(tool_calls=[between_call]))
    store.append_message(
        AgentMessage.tool_result(
            tool_call_id="between", tool_name="edit_file", content='{"ok": true}'
        )
    )
    recent = store.append_message(AgentMessage.user("最近一条消息"))
    # 旧版锚点：无 file_ops，且 first_kept 指向 recent（在 between 之后）。
    # 旧逻辑锁定该边界后 start_idx 落在 between 之后，文件操作被漏扫。
    store.append_compaction(
        summary="LEGACY_ANCHOR_WITHOUT_OPS",
        first_kept_entry_id=recent.id,
        tokens_before=50,
    )

    await extras.compact_conversation(fake_db, workspace_id, conversation_id, keep_recent=1)

    reopened = JsonlSessionStore(sess_path, session_id=str(conversation_id))
    entry = next(e for e in reversed(reopened.tree.get_branch()) if e.kind == "compaction")
    file_ops = entry.payload["file_ops"]
    # 旧锚点的台账继承 + 两锚点之间的文件操作均不能丢。
    assert "old_read.py" in file_ops["read"]
    assert "between_anchor.py" in file_ops["modified"]
