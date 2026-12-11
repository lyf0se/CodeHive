"""检查点本轮 Diff 审查、按文件部分回滚与 Redo 重做单元测试。"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.core.db import get_db
from app.main import app
from app.services import checkpoint_service, workspace_service
from app.services.execution_root import clear_execution_roots


def _setup_workspace(monkeypatch: pytest.MonkeyPatch, root: Path) -> uuid.UUID:
    ws_id = uuid.uuid4()
    workspace = SimpleNamespace(
        id=ws_id,
        name="checkpoint-review-ws",
        root_path=str(root),
    )

    async def _fake_get_workspace(_db: Any, target_ws_id: uuid.UUID) -> Any:
        assert target_ws_id == ws_id
        return workspace

    async def _fake_get_db() -> AsyncIterator[Any]:
        yield SimpleNamespace()

    monkeypatch.setattr(workspace_service, "get_workspace", _fake_get_workspace)
    app.dependency_overrides[get_db] = _fake_get_db
    return ws_id


@pytest.fixture(autouse=True)
def _cleanup_overrides() -> Any:
    clear_execution_roots()
    yield
    app.dependency_overrides.clear()
    clear_execution_roots()


def test_checkpoint_diff_non_git_and_partial_restore_with_redo(tmp_path: Path) -> None:
    """非 Git 目录下准确计算本轮 added/modified/deleted/unchanged，且单文件撤回支持 Redo。"""
    conv_id = "conv-diff-1"
    (tmp_path / "app.py").write_text("line1\nline2\n", encoding="utf-8", newline="\n")
    (tmp_path / "old.txt").write_text("keep\n", encoding="utf-8", newline="\n")
    (tmp_path / "same.py").write_text("x = 1\n", encoding="utf-8", newline="\n")

    cp_id = checkpoint_service.start_turn_checkpoint(tmp_path, conv_id, label="edit app")
    checkpoint_service.record_turn_file_before_write(
        tmp_path, conv_id, cp_id, ["app.py", "old.txt", "new.py", "same.py"]
    )

    # 模拟本轮改动：修改 app.py、删除 old.txt、新建 new.py，same.py 未实质变化
    (tmp_path / "app.py").write_text("line1\nline2_edited\nline3\n", encoding="utf-8", newline="\n")
    (tmp_path / "old.txt").unlink()
    (tmp_path / "new.py").write_text("created = True\n", encoding="utf-8", newline="\n")

    diff = checkpoint_service.get_checkpoint_diff(tmp_path, conv_id, cp_id)
    assert diff["checkpoint_id"] == cp_id
    assert diff["changed_count"] == 3
    assert diff["total_additions"] == 3
    assert diff["total_deletions"] == 2

    by_path = {item["path"]: item for item in diff["files"]}
    assert by_path["app.py"]["status"] == "modified"
    assert by_path["app.py"]["additions"] == 2
    assert by_path["app.py"]["deletions"] == 1
    assert by_path["old.txt"]["status"] == "deleted"
    assert by_path["old.txt"]["original"] == "keep\n"
    assert by_path["old.txt"]["modified"] == ""
    assert by_path["new.py"]["status"] == "added"
    assert by_path["new.py"]["original"] == ""
    assert by_path["new.py"]["modified"] == "created = True\n"
    assert by_path["same.py"]["status"] == "unchanged"

    # 仅撤回 new.py（新建文件应被删除），app.py 与 old.txt 保持现状，同时生成 redo 快照
    restored_single, redo_single = checkpoint_service.restore_checkpoint_with_redo(
        tmp_path, conv_id, cp_id, paths=["new.py"]
    )
    assert restored_single == ["new.py"]
    assert redo_single and redo_single.startswith("cp-redo-")
    assert not (tmp_path / "new.py").exists()
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "line1\nline2_edited\nline3\n"

    # 恢复 redo 快照：new.py 应无损重新写回
    reapplied = checkpoint_service.restore_checkpoint(tmp_path, conv_id, redo_single)
    assert reapplied == ["new.py"]
    assert (tmp_path / "new.py").read_text(encoding="utf-8") == "created = True\n"

    # 整轮撤回 + Redo 闭环
    restored_all, redo_all = checkpoint_service.restore_checkpoint_with_redo(
        tmp_path, conv_id, cp_id
    )
    assert "app.py" in restored_all and "old.txt" in restored_all and "new.py" in restored_all
    assert redo_all and redo_all.startswith("cp-redo-")
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "line1\nline2\n"
    assert (tmp_path / "old.txt").read_text(encoding="utf-8") == "keep\n"
    assert not (tmp_path / "new.py").exists()

    checkpoint_service.restore_checkpoint(tmp_path, conv_id, redo_all)
    assert (tmp_path / "app.py").read_text(encoding="utf-8") == "line1\nline2_edited\nline3\n"
    assert not (tmp_path / "old.txt").exists()
    assert (tmp_path / "new.py").read_text(encoding="utf-8") == "created = True\n"


def test_checkpoint_diff_skips_protected_paths_and_marks_binary(tmp_path: Path) -> None:
    """检查点 Diff 跳过受保护路径并正确标识二进制文件。"""
    conv_id = "conv-diff-sec"
    cp_id = "cp-turn-sec123"
    (tmp_path / "logo.bin").write_bytes(b"\x00\x01\x02\x03")
    cp_dir = tmp_path / ".codehive" / "checkpoints" / conv_id
    cp_dir.mkdir(parents=True, exist_ok=True)
    (cp_dir / f"{cp_id}.json").write_text(
        json.dumps(
            {
                "id": cp_id,
                "conversation_id": conv_id,
                "kind": "turn",
                "files": [
                    {"path": ".env", "existed": True, "content": "SECRET=old"},
                    {"path": "logo.bin", "existed": False, "content": ""},
                ],
            }
        ),
        encoding="utf-8",
    )

    diff = checkpoint_service.get_checkpoint_diff(tmp_path, conv_id, cp_id)
    paths = [item["path"] for item in diff["files"]]
    assert ".env" not in paths
    assert paths == ["logo.bin"]
    assert diff["files"][0]["binary"] is True
    assert diff["files"][0]["status"] == "added"
    assert diff["files"][0]["additions"] == 0


@pytest.mark.asyncio
async def test_checkpoint_diff_and_partial_restore_routes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证 /diff 与 /restore 路由（含空 body 兼容、单文件恢复、redo 与错误码）。"""
    ws_id = _setup_workspace(monkeypatch, tmp_path)
    conv_id = uuid.uuid4()
    conv_str = str(conv_id)

    (tmp_path / "a.py").write_text("A = 1\n", encoding="utf-8", newline="\n")
    (tmp_path / "b.py").write_text("B = 1\n", encoding="utf-8", newline="\n")
    cp_id = checkpoint_service.start_turn_checkpoint(tmp_path, conv_str, label="route test")
    checkpoint_service.record_turn_file_before_write(tmp_path, conv_str, cp_id, ["a.py", "b.py"])

    (tmp_path / "a.py").write_text("A = 2\n", encoding="utf-8", newline="\n")
    (tmp_path / "b.py").write_text("B = 2\n", encoding="utf-8", newline="\n")

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        diff_resp = await client.get(
            f"/api/workspaces/{ws_id}/conversations/{conv_id}/checkpoints/{cp_id}/diff"
        )
        assert diff_resp.status_code == 200
        diff_body = diff_resp.json()
        assert diff_body["changed_count"] == 2
        assert diff_body["total_additions"] == 2
        assert diff_body["total_deletions"] == 2

        bad_resp = await client.get(
            f"/api/workspaces/{ws_id}/conversations/{conv_id}/checkpoints/bad..id/diff"
        )
        assert bad_resp.status_code == 400

        missing_resp = await client.get(
            f"/api/workspaces/{ws_id}/conversations/{conv_id}/checkpoints/cp-turn-notfound/diff"
        )
        assert missing_resp.status_code == 404

        # 单文件恢复
        partial_resp = await client.post(
            f"/api/workspaces/{ws_id}/conversations/{conv_id}/checkpoints/{cp_id}/restore",
            json={"paths": ["a.py"]},
        )
        assert partial_resp.status_code == 200
        partial_body = partial_resp.json()
        assert partial_body["restored"] == ["a.py"]
        redo_id = partial_body["redo_checkpoint_id"]
        assert redo_id and redo_id.startswith("cp-redo-")
        assert (tmp_path / "a.py").read_text(encoding="utf-8") == "A = 1\n"
        assert (tmp_path / "b.py").read_text(encoding="utf-8") == "B = 2\n"

        # 无请求体整轮恢复（兼容既有客户端）
        full_resp = await client.post(
            f"/api/workspaces/{ws_id}/conversations/{conv_id}/checkpoints/{cp_id}/restore"
        )
        assert full_resp.status_code == 200
        full_body = full_resp.json()
        assert set(full_body["restored"]) == {"a.py", "b.py"}
        assert full_body["redo_checkpoint_id"].startswith("cp-redo-")
        assert (tmp_path / "b.py").read_text(encoding="utf-8") == "B = 1\n"
