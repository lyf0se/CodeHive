"""统一 diff 的解析与应用。

只接受工作区内的文本文件；不调用 git，避免工作区是某个大仓库子目录时
`git apply` 相对路径解析到仓库根目录。解析或上下文校验失败时抛
``PatchError``，调用方负责把错误回灌给 Coder。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from app.core.security import PathEscapeError, resolve_within

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_FILE_RE = re.compile(r"^(\+\+\+|---) (?:[ab]/)?(.+?)(?:\t.*)?$")


class PatchError(ValueError):
    """diff 无法解析或无法安全应用。"""


@dataclass(slots=True)
class _Hunk:
    old_start: int
    lines: list[tuple[str, str]]  # (kind, text), kind in {" ", "-", "+"}
    old_count: int = 1
    new_count: int = 1


@dataclass(slots=True)
class FilePatch:
    path: str
    hunks: list[_Hunk]
    is_new: bool = False


def strip_code_fence(text: str) -> str:
    """去掉 LLM 偶尔包在外面的 ```diff / ```json 围栏。"""
    value = (text or "").strip()
    if not value.startswith("```"):
        return value
    lines = value.splitlines()
    if lines and lines[0].startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _clean_path(raw: str) -> str:
    value = raw.strip().strip('"')
    if value == "/dev/null":
        raise PatchError("file creation/deletion is not supported")
    if value.startswith(("a/", "b/")):
        value = value[2:]
    pure = PurePosixPath(value.replace("\\", "/"))
    if pure.is_absolute() or ".." in pure.parts:
        raise PatchError(f"unsafe patch path: {raw}")
    # Windows/APFS 大小写不敏感，且会吞掉路径段结尾的点与空格——判定前先做
    # 同样的规范化，否则 '.GIT/hooks/...'、'.ENV' 可以绕过黑名单（审计发现 4）。
    normalized = [part.rstrip(". ").lower() for part in pure.parts]
    if any(part in {"", ".", ".git"} for part in normalized):
        raise PatchError(f"unsafe patch path: {raw}")
    if normalized[-1].startswith(".env"):
        raise PatchError(f"refusing to patch environment file: {value}")
    if normalized[-2:] == [".codehive", "memory.md"]:
        # 记忆文件会被 load_memory 以 role=system 注入后续会话；模型 diff
        # 不得改写这条通道（改写请走记忆 API / 让用户编辑）。
        raise PatchError(f"refusing to patch agent memory file: {value}")
    if normalized[-2:] == [".codehive", "trusted"]:
        # 执行配置信任标记：改掉它等于让模型自我授权（审计发现 7/8/9）。
        raise PatchError(f"refusing to patch the execution-config trust marker: {value}")
    return pure.as_posix()


def _diff_header_path(line: str) -> str:
    value = line[4:].strip()
    if "\t" in value:
        value = value.split("\t", 1)[0]
    return value.strip('"')


def _display_path(value: str) -> str:
    if not value or value == "/dev/null":
        return ""
    if value.startswith(("a/", "b/")):
        value = value[2:]
    pure = PurePosixPath(value.replace("\\", "/"))
    if pure.is_absolute() or ".." in pure.parts:
        return ""
    return pure.as_posix()


def diff_file_changes(diff: str) -> list[dict[str, Any]]:
    """从 unified diff 提取文件、状态与增删行数，供运行消息的 changed_files 展示。

    与 ``parse_unified_diff`` 不同，这里允许删除/重命名头，只做展示，
    不参与应用；越界路径直接丢弃。
    """
    changes: dict[str, dict[str, Any]] = {}
    old_path = ""
    old_null = False
    current_entry: dict[str, Any] | None = None
    in_hunk = False
    for line in strip_code_fence(diff).splitlines():
        if line.startswith("diff --git "):
            in_hunk = False
            current_entry = None
            continue
        if line.startswith("--- "):
            in_hunk = False
            current_entry = None
            old_path = _diff_header_path(line)
            old_null = old_path == "/dev/null"
            continue
        if line.startswith("+++ "):
            in_hunk = False
            new_path = _diff_header_path(line)
            if new_path == "/dev/null":
                status, path, previous = "D", old_path, ""
            elif old_null:
                status, path, previous = "A", new_path, ""
            else:
                status, path, previous = "M", new_path, old_path
            path = _display_path(path)
            if not path:
                current_entry = None
                continue
            previous = _display_path(previous)
            entry: dict[str, Any] = {
                "path": path,
                "status": status,
                "old_path": "" if previous == path else previous,
                "additions": 0,
                "deletions": 0,
            }
            changes[path] = entry
            current_entry = entry
            continue
        if line.startswith("@@ ") and current_entry is not None:
            in_hunk = True
            continue
        if in_hunk and current_entry is not None:
            if line.startswith("+"):
                current_entry["additions"] += 1
            elif line.startswith("-"):
                current_entry["deletions"] += 1
            elif not line.startswith((" ", "\\")) and line != "":
                in_hunk = False
    return list(changes.values())


def parse_unified_diff(diff: str) -> list[FilePatch]:
    text = strip_code_fence(diff)
    if not text:
        raise PatchError("empty diff")
    lines = text.splitlines()
    patches: list[FilePatch] = []
    current: FilePatch | None = None
    hunk: _Hunk | None = None
    index = 0

    while index < len(lines):
        line = lines[index]
        if line.startswith("diff --git ") or line.startswith(
            ("index ", "new file mode ", "old mode ", "new mode ")
        ):
            index += 1
            continue
        if line.startswith(
            (
                "deleted file mode ",
                "similarity index ",
                "rename from ",
                "rename to ",
                "Binary files ",
            )
        ):
            raise PatchError("file deletion, rename, or binary patches are not supported")

        if line.startswith("--- "):
            if index + 1 >= len(lines) or not lines[index + 1].startswith("+++ "):
                raise PatchError("diff is missing the +++ header")
            old_match = _FILE_RE.match(line)
            new_match = _FILE_RE.match(lines[index + 1])
            if not old_match or not new_match:
                raise PatchError("cannot parse file header")
            old_raw = old_match.group(2)
            new_raw = new_match.group(2)
            if new_raw == "/dev/null":
                raise PatchError("file deletion is not supported")
            if old_raw == "/dev/null":
                # Creation diffs may use /dev/null on the old side; keep the new
                # path and let apply_patch create the file (with boundary checks).
                new_path = _clean_path(new_raw)
                current = FilePatch(path=new_path, hunks=[], is_new=True)
            else:
                old_path = _clean_path(old_raw)
                new_path = _clean_path(new_raw)
                if old_path != new_path:
                    raise PatchError("rename patches are not supported")
                current = FilePatch(path=new_path, hunks=[])
            patches.append(current)
            hunk = None
            index += 2
            continue

        match = _HUNK_RE.match(line)
        if match:
            if current is None:
                raise PatchError("hunk appears before any file header")
            old_count = int(match.group(2)) if match.group(2) is not None else 1
            new_count = int(match.group(4)) if match.group(4) is not None else 1
            hunk = _Hunk(
                old_start=int(match.group(1)),
                lines=[],
                old_count=old_count,
                new_count=new_count,
            )
            current.hunks.append(hunk)
            index += 1
            continue

        if hunk is not None and line[:1] in {" ", "-", "+", "\\"}:
            if line.startswith("\\"):
                # "\ No newline at end of file" — 忽略，写回时统一补换行。
                index += 1
                continue
            hunk.lines.append((line[0], line[1:]))
            index += 1
            continue

        # 编辑器或模型常会裁掉 hunk 内空上下文行的前导空格：仅当处于当前 hunk 预期计数内且下一行仍属于当前 hunk 内容行时视为 (" ", "")，避免把 hunk 间空分隔行误算作上下文。
        if hunk is not None and line == "" and index + 1 < len(lines):
            old_seen = sum(1 for kind, _ in hunk.lines if kind in {" ", "-"})
            new_seen = sum(1 for kind, _ in hunk.lines if kind in {" ", "+"})
            nxt = lines[index + 1]
            if (
                old_seen < hunk.old_count
                and new_seen < hunk.new_count
                and not nxt.startswith(("diff --git ", "--- ", "+++ "))
                and (nxt == "" or nxt[:1] in {" ", "-", "+", "\\"})
            ):
                hunk.lines.append((" ", ""))
                index += 1
                continue
        # 允许 diff 之间及 hunk 之间出现空行；其他内容视为格式错误。
        if line.strip() == "":
            index += 1
            continue
        raise PatchError(f"unexpected diff line: {line[:80]}")

    if not patches:
        raise PatchError("diff contains no file patches")
    for patch in patches:
        if not patch.hunks:
            raise PatchError(f"file {patch.path} has no hunks")
    return patches


def _matches(original: list[str], start: int, expected: list[str], cursor: int) -> bool:
    if start < cursor or start + len(expected) > len(original):
        return False
    return all(
        original[start + index].rstrip("\r") == text.rstrip("\r")
        for index, text in enumerate(expected)
    )


def _find_start(original: list[str], hunk: _Hunk, cursor: int, path: str) -> int:
    """行号允许小幅漂移，但上下文必须逐字匹配。"""
    expected = [text for kind, text in hunk.lines if kind in {" ", "-"}]
    start = max(0, hunk.old_start - 1)
    if not expected:
        return start
    if _matches(original, start, expected, cursor):
        return start
    for delta in range(1, 21):
        for candidate in (start - delta, start + delta):
            if _matches(original, candidate, expected, cursor):
                return candidate
    raise PatchError(f"{path}: context mismatch near line {hunk.old_start}")


def _apply_hunks(original: list[str], hunks: list[_Hunk], path: str) -> list[str]:
    # old_start 是“原文件”里的 1-based 行号；cursor 始终指向原文件，
    # result 自然承担新增/删除带来的位移。LLM 偶尔算错行号，允许上下文精确匹配时
    # 在 ±20 行内重新定位，但绝不接受上下文不一致。
    result: list[str] = []
    cursor = 0
    for hunk in hunks:
        start = _find_start(original, hunk, cursor, path)
        if start < cursor or start > len(original):
            raise PatchError(f"{path}: hunk starts outside the file")
        result.extend(original[cursor:start])
        position = start
        for kind, text in hunk.lines:
            if kind in {" ", "-"}:
                if position >= len(original):
                    raise PatchError(f"{path}: hunk runs past end of file")
                if original[position].rstrip("\r") != text.rstrip("\r"):
                    raise PatchError(f"{path}: context mismatch at line {position + 1}")
                position += 1
            if kind in {" ", "+"}:
                result.append(text)
        cursor = position
    result.extend(original[cursor:])
    return result


def _looks_like_new_file(patch: FilePatch) -> bool:
    """Accept both /dev/null headers and the common ``@@ -0,0 +1,N @@`` form."""
    if patch.is_new:
        return True
    if not patch.hunks:
        return False
    return patch.hunks[0].old_start == 0 and all(
        kind == "+" for hunk in patch.hunks for kind, _ in hunk.lines
    )


def _apply_new_file(hunks: list[_Hunk], path: str) -> list[str]:
    lines: list[str] = []
    for hunk in hunks:
        if hunk.old_start != 0:
            raise PatchError(f"{path}: new file hunk must start at line 0")
        for kind, text in hunk.lines:
            if kind == "+":
                lines.append(text)
            elif kind in {" ", "-"}:
                raise PatchError(f"{path}: new file diff may only contain added lines")
    return lines


def apply_patch(root: Path, diff: str) -> list[str]:
    """把 diff 应用到 root 下，返回改动的相对路径。

    先完成全部 hunk 校验再写文件；任何一处失败都不会留下半成品。
    新建文本文件需要目标不存在；删除/重命名仍然拒绝。
    """
    root = root.expanduser().resolve()
    patches = parse_unified_diff(diff)
    prepared: list[tuple[Path, list[str], bool, str]] = []

    for patch in patches:
        try:
            target = resolve_within(root, patch.path)
        except PathEscapeError as exc:
            raise PatchError(str(exc)) from exc

        if _looks_like_new_file(patch):
            if target.exists():
                raise PatchError(f"new file target already exists: {patch.path}")
            updated = _apply_new_file(patch.hunks, patch.path)
            prepared.append((target, updated, True, "\n"))
            continue

        if not target.is_file():
            raise PatchError(f"patch target does not exist: {patch.path}")
        data = target.read_bytes()
        if b"\x00" in data[:8192]:
            raise PatchError(f"refusing to patch binary file: {patch.path}")
        eol = "\r\n" if b"\r\n" in data else "\n"
        original = data.decode("utf-8").splitlines()
        updated = _apply_hunks(original, patch.hunks, patch.path)
        prepared.append((target, updated, False, eol))

    for target, updated, is_new, eol in prepared:
        text = "\n".join(updated)
        if text:
            text += "\n"
        if eol != "\n":
            text = text.replace("\n", eol)
        if is_new:
            target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="")
    return [patch.path for patch in patches]
