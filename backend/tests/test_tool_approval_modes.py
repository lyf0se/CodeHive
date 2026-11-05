"""权限模式对内置工具的拦截差异（请求批准 / 帮我批准 / 完全访问）。"""

from __future__ import annotations

import json

import pytest

from app.services.chat.tools import _builtin_approval_required


def _args(**kwargs) -> str:
    return json.dumps(kwargs)


@pytest.mark.parametrize(
    ("mode", "tool", "arguments", "expected"),
    [
        # 请求批准（ask）：写文件和执行命令都要确认
        ("ask", "write_file", _args(path="a.py"), True),
        ("ask", "apply_patch", _args(), True),
        ("ask", "run_command", _args(command="ls"), True),
        ("ask", "run_tests", _args(), True),
        # 只读工具从不拦截
        ("ask", "read_file", _args(path="a.py"), False),
        ("ask", "search_code", _args(query="x"), False),
        ("ask", "get_memory", _args(), False),
        # 帮我批准（auto）：只有危险命令要确认
        ("auto", "run_command", _args(command="rm -rf /"), True),
        ("auto", "run_command", _args(command="git push --force"), True),
        ("auto", "run_command", _args(command="ls -la"), False),
        ("auto", "write_file", _args(path="a.py"), False),
        # 完全访问（full）：一律不拦截
        ("full", "write_file", _args(path="a.py"), False),
        ("full", "run_command", _args(command="rm -rf /"), False),
    ],
)
def test_builtin_approval_required(mode: str, tool: str, arguments: str, expected: bool) -> None:
    assert _builtin_approval_required(tool, arguments, mode) is expected


def test_malformed_arguments_do_not_crash() -> None:
    assert _builtin_approval_required("run_command", "not-json", "auto") is False
