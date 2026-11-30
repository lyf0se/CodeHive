# ruff: noqa: E402
"""权限模式对内置工具的拦截差异（请求批准 / 帮我批准 / 完全访问）。"""

from __future__ import annotations

import pytest

pytest.skip('基线验收测试：待 M2-M4 对应扩展迁回后解除跳过', allow_module_level=True)


import json

import pytest

from app.services.chat.tools import _builtin_approval_required


def _args(**kwargs) -> str:
    return json.dumps(kwargs)


@pytest.mark.parametrize(
    ("mode", "tool", "arguments", "expected"),
    [
        # 请求批准（ask）：写文件和常规/危险命令要确认，L1 只读命令免批
        ("ask", "write_file", _args(path="a.py"), True),
        ("ask", "apply_patch", _args(), True),
        ("ask", "run_command", _args(command="ls"), False),
        ("ask", "run_command", _args(command="git status"), False),
        ("ask", "run_command", _args(command="python script.py"), True),
        ("ask", "run_command", _args(command="pytest"), True),
        ("ask", "run_tests", _args(), True),
        ("ask", "run_tests", _args(command="pytest --collect-only"), False),
        # 只读工具从不拦截
        ("ask", "read_file", _args(path="a.py"), False),
        ("ask", "search_code", _args(query="x"), False),
        ("ask", "get_memory", _args(), False),
        # 帮我批准（auto）：只有危险命令要确认，常规写/构建与只读自动放行
        ("auto", "run_command", _args(command="rm -rf /"), True),
        ("auto", "run_command", _args(command="git push --force"), True),
        ("auto", "run_command", _args(command="echo ok | sh"), True),
        ("auto", "run_command", _args(command="git reset --hard"), True),
        ("auto", "run_command", _args(command="ruff check --fix"), False),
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
