"""Append-Only 树状会话与 JSONL 持久化测试。"""

from __future__ import annotations

from pathlib import Path

from app.ai.types import AgentMessage, ToolCallBlock
from app.agent.session.store import JsonlSessionStore
from app.agent.session.tree import SessionTree


def test_session_tree_branch_and_rewind() -> None:
    tree = SessionTree("sess-1")
    e1 = tree.append_message(AgentMessage.user("问题 A"))
    e2 = tree.append_message(AgentMessage.assistant(text="回答 A1"))
    tree.append_message(AgentMessage.user("追问 A2"))

    # 回溯到 e1，开辟另一条探索分支
    tree.rewind(e1.id)
    b1 = tree.append_message(AgentMessage.assistant(text="回答 B1"))

    branch_msgs = tree.build_messages()
    assert [m.text_content() for m in branch_msgs] == ["问题 A", "回答 B1"]
    assert tree.leaf_id == b1.id
    # 旧分支仍完整保留在树中，可切回
    tree.branch(e2.id)
    assert [m.text_content() for m in tree.build_messages()] == ["问题 A", "回答 A1"]


def test_session_tree_compaction_anchor_rebuilds_context() -> None:
    tree = SessionTree("sess-comp")
    tree.append_message(AgentMessage.user("很早的问题 1"))
    tree.append_message(AgentMessage.assistant(text="很早的回答 1"))
    kept_start = tree.append_message(AgentMessage.user("最近关键问题"))
    tree.append_message(
        AgentMessage.assistant(
            tool_calls=[ToolCallBlock(id="t1", name="read_file", arguments={"path": "x.py"})]
        )
    )
    tree.append_message(
        AgentMessage.tool_result(tool_call_id="t1", tool_name="read_file", content="ok")
    )

    tree.append_compaction(
        summary="已完成基础结构调研，下一步修改 x.py",
        first_kept_entry_id=kept_start.id,
        tokens_before=95000,
    )
    tree.append_message(AgentMessage.assistant(text="继续推进"))

    rebuilt = tree.build_messages()
    assert "<system-reminder>" in rebuilt[0].text_content()
    assert "已完成基础结构调研" in rebuilt[0].text_content()
    assert rebuilt[1].text_content() == "最近关键问题"
    assert rebuilt[-1].text_content() == "继续推进"


def test_jsonl_session_store_persists_and_recovers(tmp_path: Path) -> None:
    jsonl_path = tmp_path / ".codehive" / "sessions" / "conv-1.jsonl"
    store1 = JsonlSessionStore(jsonl_path, session_id="conv-1")
    e1 = store1.append_message(AgentMessage.user("中文问题测试"))
    store1.append_message(AgentMessage.assistant(thinking="思考过程", text="最终答案"))

    # 重新打开文件模拟服务重启恢复
    store2 = JsonlSessionStore(jsonl_path, session_id="conv-1")
    assert len(store2.tree) == 2
    assert store2.tree.leaf_id != e1.id
    msgs = store2.tree.build_messages()
    assert msgs[0].text_content() == "中文问题测试"
    assert msgs[1].thinking_content() == "思考过程"
    assert msgs[1].text_content() == "最终答案"
