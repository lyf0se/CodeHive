from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from app.core.errors import AppError
from app.services import file_service


def _workspace(root: Path) -> SimpleNamespace:
    return SimpleNamespace(root_path=str(root))


@pytest.mark.asyncio
async def test_write_file_roundtrip(tmp_path: Path) -> None:
    target = tmp_path / "a.py"
    target.write_text("old\n", encoding="utf-8")

    result = await file_service.write_file(_workspace(tmp_path), "a.py", "new\n")

    assert target.read_text(encoding="utf-8") == "new\n"
    assert result.content == "new\n"
    assert result.line_count == 2


@pytest.mark.asyncio
async def test_write_file_rejects_env_and_missing_files(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("SECRET=1", encoding="utf-8")

    with pytest.raises(AppError):
        await file_service.write_file(_workspace(tmp_path), ".env", "SECRET=2")
    with pytest.raises(AppError):
        await file_service.write_file(_workspace(tmp_path), "missing.py", "x")


@pytest.mark.asyncio
async def test_write_file_rejects_binary(tmp_path: Path) -> None:
    (tmp_path / "a.bin").write_bytes(b"\x00\x01\x02")

    with pytest.raises(AppError):
        await file_service.write_file(_workspace(tmp_path), "a.bin", "text")
