from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.agent.sandbox.test_runner import stage_workspace


def test_stage_workspace_keeps_symlinks_as_links(tmp_path: Path) -> None:
    """审计发现 5：暂存拷贝不得解引用符号链接，把工作区外的宿主文件带进容器。"""
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.txt").write_text("canary", encoding="utf-8")

    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
    try:
        (ws / "leak").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("symlink creation not permitted on this host")

    workdir = tmp_path / "stage" / "workspace"
    stage_workspace(ws, workdir)

    link = workdir / "leak"
    assert link.is_symlink(), "symlink must be preserved, not dereferenced"
    leaked = [p.name for p in workdir.rglob("secret.txt")]
    assert leaked == [], "symlink target content must not be copied into staging"


def test_stage_workspace_still_copies_regular_files(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "app.py").write_text("x = 1\n", encoding="utf-8")
    (ws / ".git").mkdir()
    (ws / ".git" / "config").write_text("[core]\n", encoding="utf-8")

    workdir = tmp_path / "stage" / "workspace"
    stage_workspace(ws, workdir)

    assert (workdir / "app.py").read_text(encoding="utf-8") == "x = 1\n"
    assert not (workdir / ".git").exists()


def test_stage_workspace_preserves_dangling_links_without_following(
    tmp_path: Path,
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    try:
        (ws / "dangling").symlink_to(tmp_path / "no-such-target")
    except OSError:
        pytest.skip("symlink creation not permitted on this host")

    workdir = tmp_path / "stage" / "workspace"
    stage_workspace(ws, workdir)  # 不得因悬挂链接抛错或递归展开

    assert os.path.islink(workdir / "dangling")
