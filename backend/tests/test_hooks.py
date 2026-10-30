from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from app.agents import hooks


def _write_hooks(root: Path, payload: dict) -> None:
    folder = root / ".codehive"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "hooks.json").write_text(json.dumps(payload), encoding="utf-8")


def _script(root: Path, name: str, body: str) -> str:
    path = root / name
    path.write_text(body, encoding="utf-8")
    return f'"{sys.executable}" "{path}"'


def test_disabled_hooks_are_ignored(tmp_path: Path) -> None:
    _write_hooks(
        tmp_path,
        {
            "hooks": {
                "pre_tool": [
                    {"matcher": "*", "command": "echo nope", "enabled": False}
                ]
            }
        },
    )

    assert hooks.load_hooks(tmp_path, "pre_tool") == []
    assert hooks.has_hooks(tmp_path) is False


def test_matcher_matches_names_and_wildcards(tmp_path: Path) -> None:
    _write_hooks(
        tmp_path,
        {
            "hooks": {
                "post_tool": [
                    {"matcher": "read_file, search_*", "command": "echo x", "enabled": True},
                    {"matcher": "*", "command": "echo y", "enabled": True},
                ]
            }
        },
    )

    specs = hooks.load_hooks(tmp_path, "post_tool")

    assert len(specs) == 2
    assert specs[0].matches("search_code")
    assert specs[0].matches("read_file")
    assert not specs[0].matches("list_dir")
    assert specs[1].matches("anything")


@pytest.mark.asyncio
async def test_pre_tool_hook_can_block(tmp_path: Path) -> None:
    command = _script(
        tmp_path,
        "block.py",
        "import json, sys\n"
        "data = json.load(sys.stdin)\n"
        "print(json.dumps({'decision': 'block', 'reason': 'no ' + data['tool']}))\n",
    )
    _write_hooks(
        tmp_path, {"hooks": {"pre_tool": [{"matcher": "read_file", "command": command, "enabled": True}]}}
    )

    outcome = await hooks.pre_tool(tmp_path, "read_file", '{"path": "a.py"}')

    assert outcome.allowed is False
    assert "no read_file" in outcome.reason


@pytest.mark.asyncio
async def test_pre_tool_hook_exit_code_two_blocks(tmp_path: Path) -> None:
    command = _script(
        tmp_path, "exit2.py", "import sys\nsys.stderr.write('blocked by policy')\nsys.exit(2)\n"
    )
    _write_hooks(
        tmp_path, {"hooks": {"pre_tool": [{"matcher": "*", "command": command, "enabled": True}]}}
    )

    outcome = await hooks.pre_tool(tmp_path, "list_dir", "{}")

    assert outcome.allowed is False
    assert "blocked by policy" in outcome.reason


@pytest.mark.asyncio
async def test_post_tool_hook_adds_notes(tmp_path: Path) -> None:
    command = _script(tmp_path, "note.py", "print('审计：已记录')\n")
    _write_hooks(
        tmp_path, {"hooks": {"post_tool": [{"matcher": "*", "command": command, "enabled": True}]}}
    )

    outcome = await hooks.post_tool(tmp_path, "read_file", "{}", {"ok": True})

    assert outcome.allowed is True
    assert outcome.notes == ["审计：已记录"]


@pytest.mark.asyncio
async def test_post_tool_hook_reads_output_from_stdin(tmp_path: Path) -> None:
    command = _script(
        tmp_path,
        "echo_tool.py",
        "import json, sys\n"
        "data = json.load(sys.stdin)\n"
        "print(json.dumps({'note': 'tool=' + data['tool'] + ', hits=' + str(len(data['output'].get('hits', [])))}))\n",
    )
    _write_hooks(
        tmp_path, {"hooks": {"post_tool": [{"matcher": "*", "command": command, "enabled": True}]}}
    )

    outcome = await hooks.post_tool(
        tmp_path, "search_code", "{}", {"ok": True, "hits": [1, 2, 3]}
    )

    assert outcome.notes == ["tool=search_code, hits=3"]


@pytest.mark.asyncio
async def test_dangerous_hook_commands_are_skipped(tmp_path: Path) -> None:
    _write_hooks(
        tmp_path,
        {"hooks": {"pre_tool": [{"matcher": "*", "command": "rm -rf build", "enabled": True}]}},
    )

    outcome = await hooks.pre_tool(tmp_path, "read_file", "{}")

    assert outcome.allowed is True
    assert any("危险命令" in note for note in outcome.notes)
