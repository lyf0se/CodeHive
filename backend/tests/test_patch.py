from __future__ import annotations

from pathlib import Path

import pytest

from app.kb.patch import PatchError, apply_patch, parse_unified_diff


def _diff(path: str, before: str, after: str) -> str:
    return (
        f"--- a/{path}\n"
        f"+++ b/{path}\n"
        "@@ -1,3 +1,3 @@\n"
        " line one\n"
        f"-{before}\n"
        f"+{after}\n"
        " line three\n"
    )


def test_apply_patch_changes_only_target(tmp_path: Path) -> None:
    target = tmp_path / "app" / "service.py"
    target.parent.mkdir(parents=True)
    target.write_text("line one\nold value\nline three\n", encoding="utf-8")
    other = tmp_path / "app" / "other.py"
    other.write_text("untouched\n", encoding="utf-8")

    changed = apply_patch(tmp_path, _diff("app/service.py", "old value", "new value"))

    assert changed == ["app/service.py"]
    assert target.read_text(encoding="utf-8") == "line one\nnew value\nline three\n"
    assert other.read_text(encoding="utf-8") == "untouched\n"


def test_apply_patch_handles_multiple_hunks_after_insert(tmp_path: Path) -> None:
    target = tmp_path / "app" / "service.py"
    target.parent.mkdir(parents=True)
    target.write_text(
        "line one\nline two\nline three\nline four\nline five\nline six\n",
        encoding="utf-8",
    )
    diff = (
        "--- a/app/service.py\n"
        "+++ b/app/service.py\n"
        "@@ -1,2 +1,3 @@\n"
        " line one\n"
        "+inserted\n"
        " line two\n"
        "@@ -4,3 +5,3 @@\n"
        " line four\n"
        "-line five\n"
        "+line FIVE\n"
        " line six\n"
    )

    apply_patch(tmp_path, diff)

    assert target.read_text(encoding="utf-8").splitlines() == [
        "line one",
        "inserted",
        "line two",
        "line three",
        "line four",
        "line FIVE",
        "line six",
    ]


def test_apply_patch_rejects_context_mismatch(tmp_path: Path) -> None:
    target = tmp_path / "app" / "service.py"
    target.parent.mkdir(parents=True)
    target.write_text("line one\nsomething else\nline three\n", encoding="utf-8")

    with pytest.raises(PatchError, match="context mismatch"):
        apply_patch(tmp_path, _diff("app/service.py", "old value", "new value"))
    # 校验失败不能留下半成品
    assert target.read_text(encoding="utf-8").startswith("line one\nsomething else")


def test_apply_patch_rejects_path_escape(tmp_path: Path) -> None:
    diff = (
        "--- a/../../etc/passwd\n"
        "+++ b/../../etc/passwd\n"
        "@@ -1 +1 @@\n"
        "-x\n"
        "+y\n"
    )
    with pytest.raises(PatchError):
        parse_unified_diff(diff)


def test_apply_patch_rejects_env_file(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("A=1\n", encoding="utf-8")
    diff = "--- a/.env\n+++ b/.env\n@@ -1 +1 @@\n-A=1\n+A=2\n"
    with pytest.raises(PatchError):
        parse_unified_diff(diff)


def test_apply_patch_rejects_missing_target(tmp_path: Path) -> None:
    with pytest.raises(PatchError, match="does not exist"):
        apply_patch(tmp_path, _diff("app/missing.py", "old value", "new value"))
