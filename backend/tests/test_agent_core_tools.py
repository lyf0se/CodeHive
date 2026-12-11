"""核心 4 工具（read_file / write_file / edit_file / bash）与溢出落盘测试。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.agent.extensions.api import ExtensionContext
from app.agent.tools.base import ToolRegistry, spill_or_truncate_output
from app.agent.tools.core_tools import register_core_tools


@pytest.mark.asyncio
async def test_core_tools_read_write_edit_flow(tmp_path: Path) -> None:
    registry = register_core_tools(ToolRegistry())
    ctx = ExtensionContext(workspace_root=tmp_path)

    # 1. write_file 新建文件
    w_res = await registry.get("write_file").execute(  # type: ignore[union-attr]
        {"path": "src/demo.py", "content": "def add(a, b):\n    return a - b\n"},
        ctx,
    )
    assert not w_res.is_error
    assert json.loads(w_res.content)["created"] is True

    # 2. read_file 读取带行号内容
    r_res = await registry.get("read_file").execute(  # type: ignore[union-attr]
        {"path": "src/demo.py", "start_line": 1, "end_line": 10},
        ctx,
    )
    assert not r_res.is_error
    r_payload = json.loads(r_res.content)
    assert "2:     return a - b" in r_payload["content"]

    # 3. edit_file 四级缩进容错替换
    e_res = await registry.get("edit_file").execute(  # type: ignore[union-attr]
        {
            "path": "src/demo.py",
            "old_string": "return a - b",
            "new_string": "return a + b",
        },
        ctx,
    )
    assert not e_res.is_error
    assert "return a + b" in (tmp_path / "src" / "demo.py").read_text(encoding="utf-8")


@pytest.mark.asyncio
async def test_core_tools_security_guards_and_redaction(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("SECRET_KEY=sk-1234567890abcdef\n", encoding="utf-8")
    registry = register_core_tools(ToolRegistry())
    ctx = ExtensionContext(workspace_root=tmp_path)

    # 路径逃逸拦截
    esc = await registry.get("read_file").execute({"path": "../outside.txt"}, ctx)  # type: ignore[union-attr]
    assert esc.is_error

    # 敏感文件拒绝读取
    sens = await registry.get("read_file").execute({"path": ".env"}, ctx)  # type: ignore[union-attr]
    assert sens.is_error

    # 敏感路径禁止写入
    sens_w = await registry.get("write_file").execute(  # type: ignore[union-attr]
        {"path": ".git/config", "content": "bad"}, ctx
    )
    assert sens_w.is_error


@pytest.mark.asyncio
async def test_core_tools_bash_execution(tmp_path: Path) -> None:
    registry = register_core_tools(ToolRegistry())
    ctx = ExtensionContext(workspace_root=tmp_path)

    b_res = await registry.get("bash").execute(  # type: ignore[union-attr]
        {"command": ["python", "-c", "print('hello-harness')"]},
        ctx,
    )
    assert not b_res.is_error
    payload = json.loads(b_res.content)
    assert payload["ok"] is True
    assert "hello-harness" in payload["output"]


def test_spill_or_truncate_output_writes_spill_file(tmp_path: Path) -> None:
    spill_dir = tmp_path / ".codehive" / "cache" / "tool_outputs"
    big = "A" * 1200 + "MIDDLE" + "Z" * 1200
    out_json, meta = spill_or_truncate_output(big, max_chars=800, spill_dir=spill_dir)
    parsed = json.loads(out_json)
    assert parsed["truncated"] is True
    assert parsed["total_chars"] == len(big)
    assert Path(parsed["spill_path"]).is_file()
    assert meta["spill_path"] == parsed["spill_path"]


def test_runtime_environment_prompt_and_bash_failure_hint(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """验证系统提示中的运行环境事实块与 bash 失败纠偏提示。"""
    from app.agent.tools import core_tools
    from app.core.config import settings
    from app.services.chat.prepare import _render_runtime_environment

    # 1. 未信任工作区 -> Docker 离线容器提示
    monkeypatch.setattr("app.core.sandbox_settings.load_saved_sandbox_mode", lambda: None)
    monkeypatch.setattr(settings, "sandbox_mode", "subprocess")
    monkeypatch.setattr(settings, "workspace_exec_config", "deny")
    docker_env = _render_runtime_environment(
        tmp_path,
        tmp_path,
        require_isolation=False,
        terminal_shell="powershell",
    )
    assert "mode: docker" in docker_env
    assert "shell: sh" in docker_env
    assert "isolation_reason: untrusted_workspace" in docker_env
    assert "信任工作区" in docker_env

    # 2. 受信任工作区 -> 宿主机环境提示
    monkeypatch.setattr(settings, "workspace_exec_config", "allow")
    monkeypatch.setattr(core_tools, "_is_windows", lambda: True)
    host_env = _render_runtime_environment(
        tmp_path,
        tmp_path,
        require_isolation=False,
        terminal_shell="powershell",
    )
    assert "mode: host" in host_env
    assert "shell: powershell" in host_env

    # 3. bash 失败纠偏提示
    docker_hint = core_tools._build_bash_failure_hint(
        sandbox_mode="docker",
        isolation_reason="untrusted_workspace",
        returncode=127,
        output_text="sh: 1: ego-browser: not found",
        container_linux=True,
    )
    assert "信任工作区" in docker_hint

    ps_hint = core_tools._build_bash_failure_hint(
        sandbox_mode="subprocess",
        isolation_reason=None,
        returncode=1,
        output_text="ParserError: unexpected token",
        container_linux=False,
    )
    assert "PowerShell" in ps_hint

    net_hint = core_tools._build_bash_failure_hint(
        sandbox_mode="docker",
        isolation_reason="untrusted_workspace",
        returncode=1,
        output_text="urllib.error.URLError: <urlopen error [Errno -3] Temporary failure in name resolution>",
        container_linux=True,
    )
    assert "断网" in net_hint and "信任工作区" in net_hint

    fallback_hint = core_tools._build_bash_failure_hint(
        sandbox_mode="docker",
        isolation_reason="untrusted_workspace",
        returncode=2,
        output_text="custom failure",
        container_linux=True,
    )
    assert "信任工作区" in fallback_hint


@pytest.mark.asyncio
async def test_edit_file_multiblock_atomic_error_includes_best_effort_hint(tmp_path: Path) -> None:
    """多块原子 edit_file 失配时应提示可传 best_effort=true，单块失败不追加该提示。"""
    target = tmp_path / "sample.py"
    target.write_text("a = 1\nb = 2\n", encoding="utf-8")
    registry = register_core_tools(ToolRegistry())
    ctx = ExtensionContext(workspace_root=tmp_path)

    multi_fail = await registry.get("edit_file").execute(  # type: ignore[union-attr]
        {
            "path": "sample.py",
            "edits": [
                {"old_string": "a = 1", "new_string": "a = 10"},
                {"old_string": "not_exist", "new_string": "b = 20"},
            ],
        },
        ctx,
    )
    assert multi_fail.is_error
    assert "best_effort=true" in multi_fail.content

    single_fail = await registry.get("edit_file").execute(  # type: ignore[union-attr]
        {
            "path": "sample.py",
            "old_string": "not_exist",
            "new_string": "x = 0",
        },
        ctx,
    )
    assert single_fail.is_error
    assert "best_effort=true" not in single_fail.content


@pytest.mark.asyncio
async def test_bash_untrusted_workspace_empty_success_not_marked_blocked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """untrusted_workspace 下命令成功且空输出时，不应误填 blocked_reason/error。"""
    from app.agent.sandbox.execution import CommandRiskLevel, Enforcement, ExecutionResult
    from app.agent.tools import core_tools

    class _FakeSvc:
        def will_use_docker(self, **_kwargs) -> bool:
            return True

        async def execute(self, _req) -> ExecutionResult:
            return ExecutionResult(
                ok=True,
                returncode=0,
                stdout="",
                stderr="",
                duration_s=0.05,
                timed_out=False,
                enforcement=Enforcement.FULL,
                sandbox_mode="docker",
                isolation_reason="untrusted_workspace",
                warning=None,
                risk_level=CommandRiskLevel.READ_ONLY,
            )

    monkeypatch.setattr(core_tools, "get_execution_service", lambda: _FakeSvc())
    registry = register_core_tools(ToolRegistry())
    ctx = ExtensionContext(workspace_root=tmp_path)

    res = await registry.get("bash").execute({"command": "true"}, ctx)  # type: ignore[union-attr]
    assert not res.is_error
    payload = json.loads(res.content)
    assert payload["ok"] is True
    assert payload["isolation_reason"] == "untrusted_workspace"
    assert payload["blocked_reason"] == ""
    assert "error" not in payload
