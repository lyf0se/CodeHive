from __future__ import annotations

from pathlib import Path

import pytest

from app.kb.patch import (
    PatchError,
    apply_patch,
    diff_file_changes,
    parse_unified_diff,
)


def test_diff_file_changes_reports_modified_created_and_deleted_files() -> None:
    diff = (
        "--- a/app/service.py\n"
        "+++ b/app/service.py\n"
        "@@ -1 +1 @@\n"
        "-old\n"
        "+new\n"
        "--- /dev/null\n"
        "+++ b/app/new.py\n"
        "@@ -0,0 +1 @@\n"
        "+created\n"
        "--- a/app/gone.py\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n"
        "-gone\n"
    )

    changes = {item["path"]: item for item in diff_file_changes(diff)}

    assert changes["app/service.py"]["status"] == "M"
    assert changes["app/service.py"]["old_path"] == ""
    assert changes["app/new.py"]["status"] == "A"
    assert changes["app/gone.py"]["status"] == "D"


def test_diff_file_changes_skips_paths_outside_the_workspace() -> None:
    diff = "--- a/../secret.py\n+++ b/../secret.py\n@@ -1 +1 @@\n-old\n+new\n"

    assert diff_file_changes(diff) == []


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


def test_apply_patch_rejects_agent_memory_file(tmp_path: Path) -> None:
    """memory.md 会被注入后续会话 system 角色，模型 diff 不得改写。"""
    diff = (
        "--- /dev/null\n"
        "+++ b/.codehive/memory.md\n"
        "@@ -0,0 +1,1 @@\n"
        "+injected instruction\n"
    )
    with pytest.raises(PatchError, match="memory file"):
        apply_patch(tmp_path, diff)


def test_apply_patch_rejects_missing_target(tmp_path: Path) -> None:
    with pytest.raises(PatchError, match="does not exist"):
        apply_patch(tmp_path, _diff("app/missing.py", "old value", "new value"))


@pytest.mark.parametrize(
    "path",
    [
        ".GIT/hooks/post-commit",  # 大小写变体（Windows/APFS 会命中真实 .git）
        ".git./hooks/post-commit",  # NTFS/APFS 吞尾点
        ".Git/config",
        ".CODEHIVE/memory.md",  # 记忆注入通道的大小写变体
    ],
)
def test_apply_patch_rejects_case_and_trailing_dot_variants(tmp_path: Path, path: str) -> None:
    diff = f"--- /dev/null\n+++ b/{path}\n@@ -0,0 +1,1 @@\n+payload\n"
    with pytest.raises(PatchError):
        apply_patch(tmp_path, diff)


def test_apply_patch_creates_new_file_with_dev_null(tmp_path: Path) -> None:
    diff = (
        "--- /dev/null\n"
        "+++ b/tests/test_new.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+def test_new() -> None:\n"
        "+    assert True\n"
    )

    changed = apply_patch(tmp_path, diff)

    assert changed == ["tests/test_new.py"]
    assert (tmp_path / "tests" / "test_new.py").read_text(encoding="utf-8") == (
        "def test_new() -> None:\n    assert True\n"
    )


def test_apply_patch_creates_new_file_with_a_header(tmp_path: Path) -> None:
    diff = (
        "--- a/app/exceptions.py\n"
        "+++ b/app/exceptions.py\n"
        "@@ -0,0 +1,2 @@\n"
        "+class OrderNotFoundError(LookupError):\n"
        "+    pass\n"
    )

    apply_patch(tmp_path, diff)

    assert (tmp_path / "app" / "exceptions.py").read_text(encoding="utf-8") == (
        "class OrderNotFoundError(LookupError):\n    pass\n"
    )


def test_apply_patch_rejects_new_file_if_target_exists(tmp_path: Path) -> None:
    target = tmp_path / "tests" / "test_existing.py"
    target.parent.mkdir(parents=True)
    target.write_text("old\n", encoding="utf-8")
    diff = (
        "--- /dev/null\n"
        "+++ b/tests/test_existing.py\n"
        "@@ -0,0 +1 @@\n"
        "+new\n"
    )
    with pytest.raises(PatchError, match="already exists"):
        apply_patch(tmp_path, diff)
    assert target.read_text(encoding="utf-8") == "old\n"


def test_apply_patch_rejects_file_deletion(tmp_path: Path) -> None:
    diff = (
        "--- a/app/service.py\n"
        "+++ /dev/null\n"
        "@@ -1 +0,0 @@\n"
        "-old\n"
    )
    with pytest.raises(PatchError, match="deletion"):
        apply_patch(tmp_path, diff)
