"""会话 Header v3 迁移、节点书签与命名节点测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.agent.session.store import (
    HEADER_TYPE,
    HEADER_VERSION,
    JsonlSessionStore,
)
from app.agent.session.tree import (
    LABEL_MAX_CHARS,
    SessionEntry,
    serialize_message,
)
from app.ai.types import AgentMessage


def _message_line(entry_id: str, parent_id: str | None, seq: int, text: str) -> str:
    """构造一行旧版（无 header）消息节点。"""
    entry = SessionEntry(
        id=entry_id,
        parent_id=parent_id,
        seq=seq,
        kind="message",
        payload={"message": serialize_message(AgentMessage.user(text))},
    )
    return json.dumps(entry.to_dict(), ensure_ascii=False)


def _read_lines(path: Path) -> list[dict]:
    return [
        json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()
    ]


def test_v1_file_is_completed_in_memory_and_rewritten_as_v3(tmp_path: Path) -> None:
    """v1（无 header）旧文件：可加载、可续写，下一次追加写回 v3。"""
    path = tmp_path / "v1.jsonl"
    path.write_text(
        "\n".join(
            [
                _message_line("ent-1", None, 1, "第一问"),
                _message_line("ent-2", "ent-1", 2, "第二问"),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    store = JsonlSessionStore(
        path,
        session_id="conv-v1",
        conversation_id="conv-v1",
        workspace_id="ws-v1",
    )
    header = store.current_header()
    assert header["type"] == HEADER_TYPE
    assert header["version"] == HEADER_VERSION
    assert header["conversation_id"] == "conv-v1"
    assert header["workspace_id"] == "ws-v1"
    assert isinstance(header["created_at"], float)
    assert header["created_at"] > 0
    # 旧节点仍可完整回放。
    assert [m.text_content() for m in store.tree.build_messages()] == ["第一问", "第二问"]

    store.append_message(AgentMessage.assistant(text="新回答"))

    lines = _read_lines(path)
    assert lines[0]["type"] == HEADER_TYPE
    assert lines[0]["version"] == HEADER_VERSION
    for key in ("created_at", "conversation_id", "workspace_id"):
        assert key in lines[0]
    assert len(lines) == 4  # 1 header + 2 旧节点 + 1 新节点

    reloaded = JsonlSessionStore(
        path,
        session_id="conv-v1",
        conversation_id="conv-v1",
        workspace_id="ws-v1",
    )
    assert [m.text_content() for m in reloaded.tree.build_messages()] == [
        "第一问",
        "第二问",
        "新回答",
    ]


def test_v2_header_is_upgraded_on_next_append(tmp_path: Path) -> None:
    """v2 header（字段不全）加载时补齐 v3，追加时写回完整 header。"""
    path = tmp_path / "v2.jsonl"
    old_header = {"type": HEADER_TYPE, "version": 2, "session_id": "conv-v2"}
    path.write_text(
        json.dumps(old_header, ensure_ascii=False)
        + "\n"
        + _message_line("ent-1", None, 1, "旧消息")
        + "\n",
        encoding="utf-8",
    )

    store = JsonlSessionStore(
        path,
        session_id="conv-v2",
        conversation_id="conv-v2",
        workspace_id="ws-v2",
    )
    header = store.current_header()
    assert header["version"] == HEADER_VERSION
    assert header["conversation_id"] == "conv-v2"
    assert header["workspace_id"] == "ws-v2"
    assert header["created_at"] > 0

    store.append_message(AgentMessage.assistant(text="续写"))

    lines = _read_lines(path)
    assert lines[0]["version"] == HEADER_VERSION
    assert lines[0]["conversation_id"] == "conv-v2"
    assert lines[0]["workspace_id"] == "ws-v2"
    assert len([line for line in lines if line.get("type") == HEADER_TYPE]) == 1


def test_v3_header_is_idempotent(tmp_path: Path) -> None:
    """v3 文件追加节点时 header 行逐字节不变。"""
    path = tmp_path / "v3.jsonl"
    store = JsonlSessionStore(
        path,
        session_id="conv-v3",
        conversation_id="conv-v3",
        workspace_id="ws-v3",
    )
    store.append_message(AgentMessage.user("第一问"))
    first_header_line = path.read_text(encoding="utf-8").splitlines()[0]

    store.append_message(AgentMessage.assistant(text="回答"))

    lines = path.read_text(encoding="utf-8").splitlines()
    assert lines[0] == first_header_line
    assert len([line for line in lines if json.loads(line).get("type") == HEADER_TYPE]) == 1
    assert store.current_header()["version"] == HEADER_VERSION


def test_node_label_sanitize_persist_and_clear(tmp_path: Path) -> None:
    """label：控制字符清理、100 字截断、跨重启持久化与清除。"""
    path = tmp_path / "labels.jsonl"
    store = JsonlSessionStore(path, session_id="conv-label")
    entry = store.append_message(AgentMessage.user("需要标记的消息"))

    raw_label = "  第一\x00步\n完成  " + "x" * 200
    label = store.set_entry_label(entry.id, raw_label)
    assert "\x00" not in label and "\n" not in label
    assert len(label) <= LABEL_MAX_CHARS
    assert label.startswith("第一 步 完成")
    # 书签记录不进入树节点列表。
    assert [item.id for item in store.tree.entries] == [entry.id]

    reloaded = JsonlSessionStore(path, session_id="conv-label")
    assert reloaded.entry_label(entry.id) == label
    assert reloaded.tree.leaf_id == entry.id

    assert reloaded.set_entry_label(entry.id, "") == ""
    reopened = JsonlSessionStore(path, session_id="conv-label")
    assert reopened.entry_label(entry.id) == ""


def test_session_info_node_persists_without_moving_cursor(tmp_path: Path) -> None:
    """session_info：持久化为独立节点，随树读取返回，且不移动活跃游标。"""
    path = tmp_path / "session-info.jsonl"
    store = JsonlSessionStore(path, session_id="conv-info")
    first = store.append_message(AgentMessage.user("第一问"))
    second = store.append_message(AgentMessage.assistant(text="回答"))
    assert store.tree.leaf_id == second.id

    info = store.append_session_info(
        title="里程碑\x00一",
        description="  完成第一阶段\n进入第二阶段  ",
        parent_id=first.id,
    )
    assert info.kind == "session_info"
    assert store.tree.leaf_id == second.id

    reloaded = JsonlSessionStore(path, session_id="conv-info")
    assert reloaded.tree.leaf_id == second.id
    loaded = reloaded.tree.get_entry(info.id)
    assert loaded is not None
    assert loaded.kind == "session_info"
    assert loaded.payload["title"] == "里程碑 一"
    assert loaded.payload["description"] == "完成第一阶段\n进入第二阶段"
    # 命名节点是注释，不进入当前分支上下文。
    assert info.id not in {item.id for item in reloaded.tree.get_branch()}


def test_concurrent_header_v3_migration_and_rollback_on_write_failure(
    tmp_path: Path, monkeypatch
) -> None:
    """S4-P0-10 & S4-P2-3：进程级路径锁保护并发 v1→v3 迁移不丢节点；写盘失败回滚内存树；代理字符清洗。"""
    import concurrent.futures

    path = tmp_path / "concurrent-v1.jsonl"
    path.write_text(_message_line("ent-0", None, 1, "初始消息") + "\n", encoding="utf-8")

    def worker(idx: int) -> str:
        store = JsonlSessionStore(
            path,
            session_id="conv-conc",
            conversation_id="conv-conc",
            workspace_id="ws-conc",
        )
        entry = store.append_message(AgentMessage.user(f"并发消息-{idx}-\ud800"))
        return entry.id

    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        created_ids = list(pool.map(worker, range(12)))

    lines = _read_lines(path)
    headers = [line for line in lines if line.get("type") == HEADER_TYPE]
    assert len(headers) == 1
    assert headers[0]["version"] == HEADER_VERSION
    assert headers[0]["workspace_id"] == "ws-conc"
    saved_ids = {line["id"] for line in lines if line.get("kind") == "message"}
    assert "ent-0" in saved_ids
    assert set(created_ids) <= saved_ids

    # 写盘失败时必须回滚内存树，绝不产生脏状态
    store = JsonlSessionStore(path, session_id="conv-conc")
    prev_len = len(store.tree.entries)
    prev_leaf = store.tree.leaf_id

    def boom_write(_entry) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(store, "_write_line", boom_write)
    try:
        store.append_message(AgentMessage.user("应当回滚"))
    except OSError:
        pass
    assert len(store.tree.entries) == prev_len
    assert store.tree.leaf_id == prev_leaf


def test_clear_label_tombstone_overrides_legacy_metadata_and_v4_header_preserved(
    tmp_path: Path,
) -> None:
    """S4-P1-8 & S4-P1-9：空串书签墓碑屏蔽旧 metadata.label；空 workspace_id 补写；version>3 未知字段保留。"""
    path = tmp_path / "legacy-label.jsonl"
    legacy_entry = {
        "id": "ent-legacy",
        "parent_id": None,
        "seq": 1,
        "kind": "message",
        "payload": {
            "message": {
                "id": "m-1",
                "role": "user",
                "blocks": [{"type": "text", "text": "旧消息"}],
                "metadata": {"label": "旧标签"},
            }
        },
        "created_at": 1700000000.0,
    }
    bad_header = {
        "type": "wrong_type",
        "version": 3,
        "session_id": "conv-x",
        "conversation_id": "conv-x",
        "workspace_id": "",
        "created_at": 1700000000.0,
    }
    path.write_text(
        json.dumps(bad_header, ensure_ascii=False)
        + "\n"
        + json.dumps(legacy_entry, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )

    store = JsonlSessionStore(
        path,
        session_id="conv-x",
        conversation_id="conv-x",
        workspace_id="ws-backfill",
    )
    assert store.entry_label("ent-legacy") == "旧标签"
    assert store.set_entry_label("ent-legacy", "") == ""

    reloaded = JsonlSessionStore(
        path,
        session_id="conv-x",
        conversation_id="conv-x",
        workspace_id="ws-backfill",
    )
    assert reloaded.entry_label("ent-legacy") == ""
    lines = _read_lines(path)
    assert lines[0]["type"] == HEADER_TYPE
    assert lines[0]["workspace_id"] == "ws-backfill"

    # version > 3 未知字段保留
    v4_path = tmp_path / "v4.jsonl"
    v4_header = {
        "type": HEADER_TYPE,
        "version": 4,
        "session_id": "conv-v4",
        "conversation_id": "conv-v4",
        "workspace_id": "ws-v4",
        "created_at": 1700000000.0,
        "future_flag": "keep-me",
    }
    v4_path.write_text(json.dumps(v4_header) + "\n", encoding="utf-8")
    v4_store = JsonlSessionStore(v4_path, session_id="conv-v4")
    assert v4_store.current_header()["version"] == 4
    assert v4_store.current_header()["future_flag"] == "keep-me"


def test_header_v3_replace_retry_whitespace_normalization_and_first_created_at(
    tmp_path: Path, monkeypatch
) -> None:
    """S4R2 P1：os.replace 遇到 Windows PermissionError 时退避重试，归一化空白字段并保留首节点 created_at。"""
    from app.agent.session import store as store_mod
    from app.ai.types import AgentMessage

    # 1) os.replace 短退避重试
    calls = 0
    real_replace = store_mod.os.replace

    def flaky_replace(src, dst) -> None:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise PermissionError("transient av handle")
        real_replace(src, dst)

    monkeypatch.setattr(store_mod.os, "replace", flaky_replace)
    monkeypatch.setattr(store_mod.time, "sleep", lambda _s: None)
    retry_file = tmp_path / "retry.jsonl"
    retry_file.write_text(
        '{"id":"e1","parent_id":null,"seq":1,"kind":"message","created_at":1234.5,"payload":{"role":"user","content":"hi"}}\n',
        encoding="utf-8",
    )
    retry_store = JsonlSessionStore(
        retry_file,
        session_id="s-retry",
        conversation_id="c-retry",
        workspace_id="ws-retry",
    )
    retry_store.append_message(AgentMessage.assistant(text="ok"))
    assert calls == 3
    # 无头旧文件升级 v3 时应保留首节点原始 created_at
    assert retry_store.current_header()["created_at"] == pytest.approx(1234.5)

    # 2) 纯空白 workspace_id 应归一化而不触发无限重写
    ws_file = tmp_path / "whitespace.jsonl"
    ws_file.write_text(
        json.dumps(
            {
                "type": "session_header",
                "version": 3,
                "session_id": "  ",
                "conversation_id": "\t",
                "workspace_id": "   ",
                "created_at": 1700000000.0,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    ws_store = JsonlSessionStore(
        ws_file,
        session_id="s-ws",
        conversation_id="c-ws",
        workspace_id="ws-clean",
    )
    ws_store.append_message(AgentMessage.user("ping"))
    hdr = ws_store.current_header()
    assert hdr["session_id"] == "s-ws"
    assert hdr["conversation_id"] == "c-ws"
    assert hdr["workspace_id"] == "ws-clean"
    reopened = JsonlSessionStore(
        ws_file,
        session_id="s-ws",
        conversation_id="c-ws",
        workspace_id="ws-clean",
    )
    assert reopened._header_needs_rewrite is False
