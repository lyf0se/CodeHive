from __future__ import annotations

import pytest

from app.core.errors import AppError
from app.services import console_service


def test_build_argv_uses_windows_and_posix_conventions() -> None:
    assert console_service.build_argv("cmd.exe", "dir", windows=True) == [
        "cmd.exe",
        "/d",
        "/c",
        "chcp 65001>nul & dir",
    ]
    assert console_service.build_argv("pwsh.exe", "dir", windows=True) == [
        "pwsh.exe",
        "-NoLogo",
        "-NoProfile",
        "-Command",
        "dir",
    ]
    assert console_service.build_argv("/bin/sh", "ls", windows=False) == [
        "/bin/sh",
        "-c",
        "ls",
    ]


def test_shell_label_is_friendly_name() -> None:
    assert console_service.shell_label("C:/Program Files/PowerShell/7/pwsh.exe") == "PowerShell"
    assert console_service.shell_label("C:/Windows/System32/cmd.exe") == "cmd"


def test_parse_cd_handles_bare_quoted_and_compound_commands() -> None:
    assert console_service.parse_cd("cd") == ""
    assert console_service.parse_cd("  cd src  ") == "src"
    assert console_service.parse_cd('cd "src dir"') == "src dir"
    assert console_service.parse_cd("cd src && dir") is None
    assert console_service.parse_cd("dir") is None


def test_resolve_cwd_rejects_escape(tmp_path) -> None:
    with pytest.raises(AppError):
        console_service.resolve_cwd(tmp_path, "..")


def test_chunk_decoder_keeps_split_utf8_sequences() -> None:
    decoder = console_service.ChunkDecoder("cp936")
    assert decoder.decode(b"\xe4\xb8") == ""
    assert decoder.decode(b"\xad") == "中"


def test_chunk_decoder_falls_back_to_oem_bytes() -> None:
    decoder = console_service.ChunkDecoder("cp936")
    # 0xB0 0xA1 is invalid UTF-8, so the OEM code page takes over.
    assert decoder.decode("啊".encode("cp936")) == "啊"


@pytest.mark.asyncio
async def test_stream_command_runs_in_the_default_shell(tmp_path) -> None:
    events = [
        event
        async for event in console_service.stream_command(tmp_path, "echo codehive-console")
    ]
    assert events[0][0] == "meta"
    assert events[-1][0] == "done"
    stdout = "".join(data["text"] for kind, data in events if kind == "stdout")
    assert "codehive-console" in stdout
    assert events[-1][1]["exit_code"] == 0
    assert events[-1][1]["timed_out"] is False


@pytest.mark.asyncio
async def test_stream_command_cd_updates_cwd_without_spawning(tmp_path) -> None:
    (tmp_path / "sub").mkdir()
    events = [
        event async for event in console_service.stream_command(tmp_path, "cd sub")
    ]
    assert events[-1][0] == "done"
    assert events[-1][1]["cwd"] == str((tmp_path / "sub").resolve())
    assert not [kind for kind, _ in events if kind == "stdout"]


@pytest.mark.asyncio
async def test_stream_command_rejects_cd_outside_workspace(tmp_path) -> None:
    with pytest.raises(AppError):
        _ = [event async for event in console_service.stream_command(tmp_path, "cd ..")]


def test_console_routes_are_registered() -> None:
    from app.main import app

    paths = app.openapi()["paths"]
    assert "/api/workspaces/{workspace_id}/console" in paths
    assert "/api/workspaces/{workspace_id}/console/stream" in paths
