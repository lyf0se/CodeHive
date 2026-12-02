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
    FileOps,
    find_token_cut_index,
    message_tokens,
    summarize,
)
from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.builtin.compaction_ext import (
    build_deterministic_handoff,
    compact_messages_if_needed,
)
from app.agent.session.store import JsonlSessionStore
from app.ai.types import AgentMessage, ToolCallBlock
from app.core.db import get_db
from app.services import chat_service, workspace_service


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
            tool_calls=[
                ToolCallBlock(id="huge", name="read_file", arguments={"path": "huge.py"})
            ]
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
                        arguments={
                            "patch": (
                                "--- old.py\n"
                                "+++ new.py\n"
                                "@@ -1 +1 @@\n"
                                "-old\n"
                                "+new\n"
                            )
                        },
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
    previous = (
        "1. 【核心目标与约束】：\n- 目标\n\n"
        "4. 【排障台账与最近报错】：\n"
        + "\n".join(f"- prev-{index}" for index in range(1, 7))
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
    result = await summarize(
        FakeGateway(), "", rows, custom_instructions="重点保留数据库迁移步骤"
    )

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
