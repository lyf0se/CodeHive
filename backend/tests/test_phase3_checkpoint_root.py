"""Phase 3 测试：ExecutionRoot 工作目录抽象与 Turn Checkpoint 整轮无损回滚。"""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Generator
from pathlib import Path

import pytest

from app.core.security import PathEscapeError
from app.kb.hot_graph import get_hot_graph
from app.services.checkpoint_service import (
    create_checkpoint,
    list_checkpoints,
    record_turn_file_before_write,
    restore_checkpoint,
    start_turn_checkpoint,
)
from app.services.execution_root import (
    ExecutionRoot,
    bind_execution_root,
    clear_execution_roots,
    get_bound_execution_root,
    resolve_execution_root,
    unbind_execution_root,
)


@pytest.fixture(autouse=True)
def _cleanup_global_state(tmp_path: Path) -> Generator[None, None, None]:
    """每个用例前后清理全局 ExecutionRoot 注册表与热层知识图谱状态。"""
    clear_execution_roots()
    get_hot_graph().clear_workspace(tmp_path)
    yield
    clear_execution_roots()
    get_hot_graph().clear_workspace(tmp_path)


def test_execution_root_resolve_and_escape_rejection(tmp_path: Path) -> None:
    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir()
    (ws_dir / "src").mkdir()
    target_file = ws_dir / "src" / "main.py"
    target_file.write_text("print('ok')\n", encoding="utf-8")

    ws_id = uuid.uuid4()
    conv_id = uuid.uuid4()
    exec_root = ExecutionRoot(
        root_path=ws_dir,
        kind="worktree",
        workspace_id=ws_id,
        conversation_id=conv_id,
        branch="agent/turn-1",
    )

    assert exec_root.exists() is True
    assert exec_root.as_str() == str(ws_dir)
    assert exec_root.resolve("src/main.py") == target_file.resolve()

    serialized = exec_root.to_dict()
    assert serialized["kind"] == "worktree"
    assert serialized["workspace_id"] == str(ws_id)
    assert serialized["conversation_id"] == str(conv_id)
    assert serialized["branch"] == "agent/turn-1"
    assert serialized["exists"] is True
    # 确认序列化字典可直接写入 JSON
    assert json.loads(json.dumps(serialized))["root_path"] == str(ws_dir)

    with pytest.raises(PathEscapeError):
        exec_root.resolve("../outside.py")

    with pytest.raises(PathEscapeError):
        exec_root.resolve("src/../../outside.py")

    with pytest.raises(PathEscapeError):
        exec_root.resolve("src/a\x00b.py")

    missing_root = ExecutionRoot(root_path=tmp_path / "missing")
    assert missing_root.exists() is False


def test_execution_root_registry_binding_and_fallback(tmp_path: Path) -> None:
    workspace_dir = tmp_path / "main_ws"
    worktree_dir = tmp_path / "worktree_conv"
    workspace_dir.mkdir()
    worktree_dir.mkdir()

    ws_id = uuid.uuid4()
    conv_id = uuid.uuid4()

    # 未绑定时回退至主工作区
    resolved_unbound = resolve_execution_root(
        workspace_dir,
        workspace_id=ws_id,
        conversation_id=conv_id,
    )
    assert resolved_unbound.kind == "workspace"
    assert resolved_unbound.root_path == workspace_dir
    assert resolved_unbound.workspace_id == ws_id
    assert resolved_unbound.conversation_id == conv_id

    # 绑定 worktree 后，支持 UUID 与等价大小写/无连字符字符串规范化查找
    bound_root = ExecutionRoot(
        root_path=worktree_dir,
        kind="worktree",
        workspace_id=ws_id,
        conversation_id=conv_id,
        branch="codehive/conv-wt",
    )
    bind_execution_root(conv_id, bound_root)

    assert get_bound_execution_root(str(conv_id).upper()) == bound_root
    assert get_bound_execution_root(conv_id.hex) == bound_root

    resolved_bound = resolve_execution_root(
        workspace_dir,
        workspace_id=ws_id,
        conversation_id=str(conv_id),
    )
    assert resolved_bound == bound_root
    assert resolved_bound.kind == "worktree"

    # 若绑定的 worktree 目录在磁盘上被清理，安全回退至主工作区
    worktree_dir.rmdir()
    fallback_when_missing = resolve_execution_root(
        workspace_dir,
        workspace_id=ws_id,
        conversation_id=conv_id,
    )
    assert fallback_when_missing.kind == "workspace"
    assert fallback_when_missing.root_path == workspace_dir

    # 解绑返回布尔语义
    assert unbind_execution_root(conv_id) is True
    assert unbind_execution_root(conv_id) is False
    assert get_bound_execution_root(conv_id) is None


def test_execution_root_registry_thread_safety(tmp_path: Path) -> None:
    errors: list[Exception] = []

    def worker(idx: int) -> None:
        try:
            cid = uuid.uuid4()
            wt_dir = tmp_path / f"wt-{idx}"
            wt_dir.mkdir(exist_ok=True)
            er = ExecutionRoot(root_path=wt_dir, kind="worktree", conversation_id=cid)
            bind_execution_root(cid, er)
            assert get_bound_execution_root(cid) == er
            assert resolve_execution_root(tmp_path, conversation_id=cid) == er
            assert unbind_execution_root(cid) is True
        except Exception as exc:  # pragma: no cover - 仅并发失败时捕获
            errors.append(exc)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(16)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert errors == []


def test_turn_checkpoint_preserves_first_snapshot_and_normalizes_paths(tmp_path: Path) -> None:
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    app_file = src_dir / "app.py"
    app_file.write_text("VALUE = 1\n", encoding="utf-8", newline="")

    conv_id = "conv-turn-1"
    cp_id = start_turn_checkpoint(tmp_path, conv_id, turn_id="t-001", label="第 1 轮修改")
    assert cp_id.startswith("cp-turn-")

    # 第一次编辑前记录（包含前导 ./、Windows 反斜杠与同批重复、目录、越界路径）
    recorded = record_turn_file_before_write(
        tmp_path,
        conv_id,
        cp_id,
        [
            "./src/app.py",
            "src\\app.py",
            "src/created.py",
            "../outside.txt",
            "/etc/passwd",
            "src",
            "",
        ],
    )
    assert recorded == ["src/app.py", "src/created.py"]

    # 模拟本轮第 1 次与第 2 次改写，以及新建文件
    app_file.write_text("VALUE = 2\n", encoding="utf-8", newline="")
    created_file = src_dir / "created.py"
    created_file.write_text("NEW = True\n", encoding="utf-8", newline="")

    # 同一文件在后续工具调用中再次记录，不得覆盖第 1 次写前现场；新触碰文件应增量补录
    other_file = src_dir / "helper.py"
    other_file.write_text("HELPER = 'orig'\n", encoding="utf-8", newline="")

    recorded_again = record_turn_file_before_write(
        tmp_path,
        conv_id,
        cp_id,
        ["src/sub/../app.py", "./src/created.py", "./src/helper.py"],
    )
    assert recorded_again == ["src/app.py", "src/created.py", "src/helper.py"]

    cp_json = json.loads(
        (tmp_path / ".codehive" / "checkpoints" / conv_id / f"{cp_id}.json").read_text(
            encoding="utf-8"
        )
    )
    assert cp_json["kind"] == "turn"
    assert cp_json["turn_id"] == "t-001"
    files_map = {item["path"]: item for item in cp_json["files"]}
    assert files_map["src/app.py"] == {
        "path": "src/app.py",
        "existed": True,
        "content": "VALUE = 1\n",
    }
    assert files_map["src/created.py"] == {
        "path": "src/created.py",
        "existed": False,
        "content": "",
    }
    assert files_map["src/helper.py"] == {
        "path": "src/helper.py",
        "existed": True,
        "content": "HELPER = 'orig'\n",
    }

    with pytest.raises(FileNotFoundError):
        record_turn_file_before_write(tmp_path, conv_id, "cp-turn-nonexistent", ["src/app.py"])


def test_restore_turn_checkpoint_rolls_back_files_newlines_and_hot_graph(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    conv_id = "conv-restore-1"
    lf_file = tmp_path / "mod_lf.py"
    crlf_file = tmp_path / "mod_crlf.py"

    # 使用 write_bytes 精确构造 LF 与 CRLF 原文件，验证跨平台写回不损坏换行符
    lf_orig = b"def original_fn():\n    return 1\n"
    crlf_orig = b"def keep_crlf():\r\n    return 'crlf'\r\n"
    lf_file.write_bytes(lf_orig)
    crlf_file.write_bytes(crlf_orig)

    hot_graph = get_hot_graph()
    hot_graph.update_file(tmp_path, "mod_lf.py")
    assert hot_graph.find_symbol_in_file(tmp_path, "mod_lf.py", "mod_lf.original_fn") is not None

    cp_id = start_turn_checkpoint(tmp_path, conv_id, label="整轮重构")
    record_turn_file_before_write(
        tmp_path,
        conv_id,
        cp_id,
        ["mod_lf.py", "mod_crlf.py", "nested/new_module.py"],
    )

    # 模拟本轮内多次修改文件、破坏符号，并新建 nested/new_module.py
    lf_file.write_bytes(b"def broken_step_1():\n    return 2\n")
    lf_file.write_bytes(b"def broken_step_2():\n    return 3\n")
    crlf_file.write_bytes(b"def changed():\n    return 'lf'\n")
    new_module = tmp_path / "nested" / "new_module.py"
    new_module.parent.mkdir(parents=True, exist_ok=True)
    new_module.write_bytes(b"def transient_symbol():\n    return 99\n")

    hot_graph.update_file(tmp_path, "mod_lf.py")
    hot_graph.update_file(tmp_path, "nested/new_module.py")
    assert hot_graph.find_symbol_in_file(tmp_path, "mod_lf.py", "mod_lf.broken_step_2") is not None
    assert hot_graph.lookup_symbols(tmp_path, "transient_symbol", path="nested/new_module.py")

    restored = restore_checkpoint(tmp_path, conv_id, cp_id)
    assert set(restored) == {"mod_lf.py", "mod_crlf.py", "nested/new_module.py"}

    # 验证磁盘内容与原始换行符被精确恢复，且本轮新建文件被删除
    assert lf_file.read_bytes() == lf_orig
    assert crlf_file.read_bytes() == crlf_orig
    assert not new_module.exists()

    # 验证 HotGraphOverlay 同步回到原始状态
    assert hot_graph.find_symbol_in_file(tmp_path, "mod_lf.py", "mod_lf.original_fn") is not None
    assert hot_graph.find_symbol_in_file(tmp_path, "mod_lf.py", "mod_lf.broken_step_2") is None
    assert hot_graph.get_file(tmp_path, "nested/new_module.py") is None
    assert hot_graph.lookup_symbols(tmp_path, "transient_symbol") == []

    # 验证热层异常绝不阻断 restore_checkpoint
    lf_file.write_bytes(b"def dirty_again():\n    return 0\n")

    def _broken_hot_graph() -> object:
        raise RuntimeError("hot graph exploded")

    monkeypatch.setattr("app.kb.hot_graph.get_hot_graph", _broken_hot_graph)
    restored_resilient = restore_checkpoint(tmp_path, conv_id, cp_id)
    assert "mod_lf.py" in restored_resilient
    assert lf_file.read_bytes() == lf_orig


def test_list_checkpoints_filters_by_kind_and_handles_legacy_json(tmp_path: Path) -> None:
    conv_id = "conv-list-1"
    target = tmp_path / "demo.py"
    target.write_text("x = 1\n", encoding="utf-8")

    # 1. 手工写入旧版无 kind / turn_id 的检查点 JSON，时间戳较早
    cp_dir = tmp_path / ".codehive" / "checkpoints" / conv_id
    cp_dir.mkdir(parents=True, exist_ok=True)
    legacy_id = "cp-00000001"
    (cp_dir / f"{legacy_id}.json").write_text(
        json.dumps(
            {
                "id": legacy_id,
                "conversation_id": conv_id,
                "created_at": 100.0,
                "label": "Legacy Snapshot",
                "files": [{"path": "demo.py", "existed": True, "content": "x = 0\n"}],
            }
        ),
        encoding="utf-8",
    )

    # 2. 写入同时间戳的两个检查点以验证文件名降序兜底
    for cid, ckind, tid in [
        ("cp-aaa11111", "step", None),
        ("cp-turn-zzz999", "turn", "turn-same-ts"),
    ]:
        payload: dict[str, object] = {
            "id": cid,
            "conversation_id": conv_id,
            "kind": ckind,
            "created_at": 200.0,
            "label": f"Label {cid}",
            "files": [{"path": "demo.py", "existed": True, "content": "x = 1\n"}],
        }
        if tid is not None:
            payload["turn_id"] = tid
        (cp_dir / f"{cid}.json").write_text(json.dumps(payload), encoding="utf-8")

    # 3. 通过正式 API 创建最新 step 与 turn 检查点
    step_id = create_checkpoint(tmp_path, conv_id, ["demo.py"], label="Latest Step")
    turn_id = start_turn_checkpoint(tmp_path, conv_id, turn_id="turn-latest", label="Latest Turn")
    record_turn_file_before_write(tmp_path, conv_id, turn_id, ["demo.py"])

    # 验证 create_checkpoint 写入了 kind="step"
    step_raw = json.loads((cp_dir / f"{step_id}.json").read_text(encoding="utf-8"))
    assert step_raw["kind"] == "step"

    all_cps = list_checkpoints(tmp_path, conv_id)
    assert len(all_cps) == 5
    # 最新两个按真实 created_at 排最前
    assert all_cps[0]["id"] == turn_id
    assert all_cps[1]["id"] == step_id
    # 同时间戳 200.0 按文件名降序：cp-turn-zzz999.json > cp-aaa11111.json
    assert all_cps[2]["id"] == "cp-turn-zzz999"
    assert all_cps[3]["id"] == "cp-aaa11111"
    # 最早的旧版检查点自动补全默认 kind="step" 与 turn_id=None
    assert all_cps[4]["id"] == legacy_id
    assert all_cps[4]["kind"] == "step"
    assert all_cps[4]["turn_id"] is None

    # 仅过滤 turn
    turn_cps = list_checkpoints(tmp_path, conv_id, kind="turn")
    assert [c["id"] for c in turn_cps] == [turn_id, "cp-turn-zzz999"]
    assert all(c["kind"] == "turn" for c in turn_cps)
    assert turn_cps[0]["turn_id"] == "turn-latest"

    # 仅过滤 step（包含旧版默认视为 step 的快照）
    step_cps = list_checkpoints(tmp_path, conv_id, kind="step")
    assert [c["id"] for c in step_cps] == [step_id, "cp-aaa11111", legacy_id]
    assert all(c["kind"] == "step" for c in step_cps)
