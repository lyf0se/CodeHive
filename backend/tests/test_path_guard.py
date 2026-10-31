from __future__ import annotations

from pathlib import Path

import pytest

from app.core.security import (
    PathEscapeError,
    resolve_within,
    should_ignore_path,
    validate_workspace_path,
)


def test_resolve_within_allows_nested_path(tmp_path: Path) -> None:
    nested = tmp_path / "src" / "app.py"
    nested.parent.mkdir(parents=True)
    nested.write_text("print('hi')", encoding="utf-8")
    assert resolve_within(tmp_path, "src/app.py") == nested.resolve()


def test_resolve_within_rejects_parent_escape(tmp_path: Path) -> None:
    with pytest.raises(PathEscapeError):
        resolve_within(tmp_path, "../outside.py")


def test_resolve_within_rejects_absolute_escape(tmp_path: Path) -> None:
    # 用当前平台的绝对路径，Windows 的 "C:/..." 在 Linux CI 上只是普通相对路径。
    outside = tmp_path.parent / "outside.py"
    with pytest.raises(PathEscapeError):
        resolve_within(tmp_path, str(outside))


def test_validate_workspace_path_accepts_child(tmp_path: Path) -> None:
    child = tmp_path / "project"
    child.mkdir()
    assert validate_workspace_path(child, [tmp_path]) == child.resolve()


def test_validate_workspace_path_rejects_outside(tmp_path: Path) -> None:
    allowed = tmp_path / "allowed"
    allowed.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    with pytest.raises(PathEscapeError):
        validate_workspace_path(outside, [allowed])


def test_should_ignore_path() -> None:
    assert should_ignore_path("node_modules/react/index.js")
    assert should_ignore_path(".git", is_dir=True)
    assert should_ignore_path("package-lock.json")
    assert should_ignore_path(".env.local")
    assert not should_ignore_path("src/main/java/App.java")
