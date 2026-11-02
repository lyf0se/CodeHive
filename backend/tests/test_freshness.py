from __future__ import annotations

import hashlib
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.kb.freshness import check_files


def _indexed(path: str, text: str, *, mtime_ns: int | None = None):
    data = text.encode("utf-8")
    return SimpleNamespace(
        path=path,
        size_bytes=len(data),
        content_hash=hashlib.sha256(data).hexdigest(),
        meta={"mtime_ns": mtime_ns} if mtime_ns is not None else {},
    )


@pytest.mark.asyncio
async def test_fresh_file_is_not_reported(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    target.write_bytes(b"print('hi')\n")
    stat = target.stat()

    report = await check_files(
        tmp_path,
        [_indexed("app.py", "print('hi')\n", mtime_ns=stat.st_mtime_ns)],
    )

    assert report.stale == []
    assert report.unchecked == []
    assert report.checked == 1


@pytest.mark.asyncio
async def test_changed_size_is_stale(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    target.write_bytes(b"print('changed')\n")

    report = await check_files(tmp_path, [_indexed("app.py", "old\n")])

    assert report.stale == ["app.py"]


@pytest.mark.asyncio
async def test_same_size_different_content_is_stale(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    target.write_bytes(b"abcd\n")

    report = await check_files(
        tmp_path,
        [_indexed("app.py", "wxyz\n", mtime_ns=target.stat().st_mtime_ns - 1)],
    )

    assert report.stale == ["app.py"]


@pytest.mark.asyncio
async def test_missing_hash_and_mtime_is_unchecked(tmp_path: Path) -> None:
    target = tmp_path / "app.py"
    target.write_bytes(b"abc\n")
    indexed = SimpleNamespace(
        path="app.py",
        size_bytes=4,
        content_hash=None,
        meta={"mtime_ns": target.stat().st_mtime_ns - 1},
    )

    report = await check_files(tmp_path, [indexed])

    assert report.unchecked == ["app.py"]
    assert report.stale == []


@pytest.mark.asyncio
async def test_missing_file_is_stale(tmp_path: Path) -> None:
    report = await check_files(tmp_path, [_indexed("gone.py", "x\n")])

    assert report.stale == ["gone.py"]
