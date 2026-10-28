"""统一 diff 的解析与应用。

只接受工作区内的文本文件；不调用 git，避免工作区是某个大仓库子目录时
`git apply` 相对路径解析到仓库根目录。解析或上下文校验失败时抛
``PatchError``，调用方负责把错误回灌给 Coder。
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from app.core.security import PathEscapeError, resolve_within

_HUNK_RE = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")
_FILE_RE = re.compile(r"^(\+\+\+|---) (?:[ab]/)?(.+?)(?:\t.*)?$")


class PatchError(ValueError):
    """diff 无法解析或无法安全应用。"""


@dataclass(slots=True)
class _Hunk:
    old_start: int
    lines: list[tuple[str, str]]  # (kind, text), kind in {" ", "-", "+"}


@dataclass(slots=True)
class FilePatch:
    path: str
    hunks: list[_Hunk]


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
    if any(part in {"", ".", ".git"} for part in pure.parts):
        raise PatchError(f"unsafe patch path: {raw}")
    if pure.name.startswith(".env"):
        raise PatchError(f"refusing to patch environment file: {value}")
    return pure.as_posix()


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
        if line.startswith("--- "):
            if index + 1 >= len(lines) or not lines[index + 1].startswith("+++ "):
                raise PatchError("diff is missing the +++ header")
            old_match = _FILE_RE.match(line)
            new_match = _FILE_RE.match(lines[index + 1])
            if not old_match or not new_match:
                raise PatchError("cannot parse file header")
            old_path = _clean_path(old_match.group(2))
            new_path = _clean_path(new_match.group(2))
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
            hunk = _Hunk(old_start=int(match.group(1)), lines=[])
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

        # 允许 diff 之间出现空行；其他内容视为格式错误。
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


def _find_start(
    original: list[str], hunk: _Hunk, cursor: int, path: str
) -> int:
    """行号允许小幅漂移，但上下文必须逐字匹配。"""
    expected = [text for kind, text in hunk.lines if kind in {" ", "-"}]
    start = hunk.old_start - 1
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
                    raise PatchError(
                        f"{path}: context mismatch at line {position + 1}"
                    )
                position += 1
            if kind in {" ", "+"}:
                result.append(text)
        cursor = position
    result.extend(original[cursor:])
    return result


def apply_patch(root: Path, diff: str) -> list[str]:
    """把 diff 应用到 root 下，返回改动的相对路径。

    先完成全部 hunk 校验再写文件；任何一处失败都不会留下半成品。
    """
    root = root.expanduser().resolve()
    patches = parse_unified_diff(diff)
    prepared: list[tuple[Path, list[str]]] = []

    for patch in patches:
        try:
            target = resolve_within(root, patch.path)
        except PathEscapeError as exc:
            raise PatchError(str(exc)) from exc
        if not target.is_file():
            raise PatchError(f"patch target does not exist: {patch.path}")
        data = target.read_bytes()
        if b"\x00" in data[:8192]:
            raise PatchError(f"refusing to patch binary file: {patch.path}")
        original = data.decode("utf-8").splitlines()
        updated = _apply_hunks(original, patch.hunks, patch.path)
        prepared.append((target, updated))

    for target, updated in prepared:
        text = "\n".join(updated)
        if text:
            text += "\n"
        target.write_text(text, encoding="utf-8")
    return [patch.path for patch in patches]
