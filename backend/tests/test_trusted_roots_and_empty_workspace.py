from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete

from app.core.config import settings
from app.core.errors import AppError
from app.core.trusted_roots import (
    add_trusted_root,
    is_filesystem_root,
    is_path_trusted,
    list_allowed_root_entries,
    load_trusted_roots,
    remove_trusted_root,
)
from app.main import app
from app.models.workspace import Workspace
from app.schemas.workspace import WorkspaceLocalCreate
from app.services import workspace_service


@pytest.fixture
def isolated_roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """隔离信任根目录文件与环境变量配置，避免读写宿主机的真实配置。"""
    monkeypatch.setattr(settings, "clone_root", tmp_path / "clones")
    monkeypatch.setattr(settings, "workspace_roots", "")
    monkeypatch.setattr(settings, "workspace_mode", "local")
    return tmp_path


def test_trusted_roots_crud_dedup_and_readonly_guards(
    isolated_roots: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_dir = isolated_roots / "env_root"
    env_dir.mkdir()
    user_dir = isolated_roots / "user_root"
    user_dir.mkdir()
    monkeypatch.setattr(settings, "workspace_roots", str(env_dir))

    # 添加普通信任根目录并验证大小写/重复路径去重
    added = add_trusted_root(user_dir)
    assert added.source == "trusted"
    assert added.removable is True
    assert added.path == user_dir.resolve()

    # 大小写去重依赖 os.path.normcase，仅在大小写不敏感的系统（Windows）上生效；
    # Linux 区分大小写，转大写后的路径并不存在，不能直接传入。
    if os.path.normcase("A") != "A":
        add_trusted_root(str(user_dir).upper())
    else:
        add_trusted_root(user_dir)
    assert len(load_trusted_roots()) == 1
    assert is_path_trusted(user_dir) is True

    # 环境变量根目录不可重复写入 trusted_roots.json，且不可在界面移除
    env_entry = add_trusted_root(env_dir)
    assert env_entry.source == "env"
    assert env_entry.removable is False
    assert len(load_trusted_roots()) == 1

    with pytest.raises(AppError) as exc_info:
        remove_trusted_root(env_dir)
    assert exc_info.value.code == "readonly_root"

    # 禁止直接将磁盘或文件系统根目录设为信任根
    fs_root = Path(isolated_roots.anchor)
    assert is_filesystem_root(fs_root) is True
    with pytest.raises(AppError) as root_err:
        add_trusted_root(fs_root)
    assert root_err.value.code == "invalid_path"

    # 正常移除用户添加的信任根目录
    remove_trusted_root(user_dir)
    assert load_trusted_roots() == []
    assert is_path_trusted(user_dir) is False


def test_server_mode_locks_roots_and_ignores_trusted_file(
    isolated_roots: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_dir = isolated_roots / "env_only"
    env_dir.mkdir()
    local_dir = isolated_roots / "local_only"
    local_dir.mkdir()

    add_trusted_root(local_dir)
    assert is_path_trusted(local_dir) is True

    monkeypatch.setattr(settings, "workspace_roots", str(env_dir))
    monkeypatch.setattr(settings, "workspace_mode", "server")

    assert load_trusted_roots() == []
    assert is_path_trusted(local_dir) is False
    sources = {entry.path: entry.source for entry in list_allowed_root_entries()}
    assert env_dir.resolve() in sources
    assert local_dir.resolve() not in sources

    with pytest.raises(AppError) as add_err:
        add_trusted_root(local_dir)
    assert add_err.value.status_code == 403

    with pytest.raises(AppError) as del_err:
        remove_trusted_root(local_dir)
    assert del_err.value.status_code == 403


def test_fs_api_roots_and_free_browse_in_local_vs_server_mode(
    isolated_roots: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    allowed = isolated_roots / "allowed"
    allowed.mkdir()
    outside = isolated_roots / "outside"
    child = outside / "empty_proj"
    child.mkdir(parents=True)
    monkeypatch.setattr(settings, "workspace_roots", str(allowed))

    client = TestClient(app)

    # 本地模式：scope=all 可浏览未信任目录，并准确标记 trusted=False 与 is_fs_root
    resp = client.get("/api/fs/list", params={"path": str(outside), "scope": "all"})
    assert resp.status_code == 200
    body = resp.json()
    assert body["trusted"] is False
    assert body["can_browse_all"] is True
    assert body["is_fs_root"] is False
    assert [entry["name"] for entry in body["entries"]] == ["empty_proj"]

    # 添加信任根目录
    post_resp = client.post("/api/fs/roots", json={"path": str(outside)})
    assert post_resp.status_code == 201
    assert post_resp.json()["source"] == "trusted"
    assert post_resp.json()["removable"] is True

    # 子目录现在变为 trusted=True
    child_resp = client.get("/api/fs/list", params={"path": str(child), "scope": "all"})
    assert child_resp.status_code == 200
    assert child_resp.json()["trusted"] is True

    # 列表可见且可删除
    roots_resp = client.get("/api/fs/roots")
    assert roots_resp.status_code == 200
    assert any(item["path"] == str(outside.resolve()) for item in roots_resp.json())

    del_resp = client.delete("/api/fs/roots", params={"path": str(outside)})
    assert del_resp.status_code == 204

    # 服务端模式：scope=all 不越界，禁止浏览未授权目录及增删根目录
    monkeypatch.setattr(settings, "workspace_mode", "server")
    blocked_list = client.get("/api/fs/list", params={"path": str(outside), "scope": "all"})
    assert blocked_list.status_code == 400
    blocked_post = client.post("/api/fs/roots", json={"path": str(outside)})
    assert blocked_post.status_code == 403


@pytest.mark.asyncio(loop_scope="session")
async def test_create_local_allows_empty_and_non_py_java_and_records_trust(
    db_session, isolated_roots: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    parent = isolated_roots / "projects"
    empty_dir = parent / "brand_new_empty"
    ts_dir = parent / "frontend_only"
    empty_dir.mkdir(parents=True)
    ts_dir.mkdir(parents=True)
    (ts_dir / "README.md").write_text("# demo\n", encoding="utf-8")
    (ts_dir / "index.ts").write_text("export const ok = true;\n", encoding="utf-8")

    created_ids: list[uuid.UUID] = []
    try:
        # 1. 未信任目录且未传 trust_root=True 时应拒绝并返回 untrusted_workspace_root
        with pytest.raises(AppError) as exc_info:
            await workspace_service.create_local(
                db_session,
                WorkspaceLocalCreate(path=str(empty_dir)),
            )
        assert exc_info.value.status_code == 403
        assert exc_info.value.code == "untrusted_workspace_root"

        # 2. 传 trust_root=True + trust_parent=True：接入空目录并把父目录写入信任列表
        ws_empty = await workspace_service.create_local(
            db_session,
            WorkspaceLocalCreate(path=str(empty_dir), trust_root=True, trust_parent=True),
        )
        created_ids.append(ws_empty.id)
        assert ws_empty.root_path == str(empty_dir.resolve())
        assert ws_empty.primary_language is None
        assert ws_empty.languages == []
        assert parent.resolve() in load_trusted_roots()

        # 3. 同一父目录下的非 Python/Java 目录无需再次 trust_root 即可接入
        ws_ts = await workspace_service.create_local(
            db_session,
            WorkspaceLocalCreate(path=str(ts_dir)),
        )
        created_ids.append(ws_ts.id)
        assert ws_ts.root_path == str(ts_dir.resolve())
        assert ws_ts.primary_language is None
        assert ws_ts.languages == []

        # 4. 服务端模式即便传 trust_root=True 也不能突破白名单
        outside = isolated_roots / "server_blocked"
        outside.mkdir()
        monkeypatch.setattr(settings, "workspace_mode", "server")
        with pytest.raises(AppError) as server_err:
            await workspace_service.create_local(
                db_session,
                WorkspaceLocalCreate(path=str(outside), trust_root=True),
            )
        assert server_err.value.status_code == 403
        assert server_err.value.code == "untrusted_workspace_root"
    finally:
        if created_ids:
            await db_session.execute(delete(Workspace).where(Workspace.id.in_(created_ids)))
            await db_session.commit()
