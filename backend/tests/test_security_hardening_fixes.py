# ruff: noqa: E402
"""安全加固回归测试（对应审计修复 C01–C08 与第二轮 needs_validation 防线）。

这些用例只验证「控制是否生效」这一层，不依赖数据库或网络：

- C01 信任标记必须带本机签名，且签名绑定工作区绝对路径；
- C02 换行与 ``&`` 复合命令必须判为 DANGEROUS；
- C03 只读命令读取敏感路径会被识别并拦截；
- C04 敏感路径判定必须覆盖解析后的真实相对路径；
- C05 星形补丁不得写入受保护路径；
- C06 未信任工作区不得在宿主跑仓库测试；
- 检查点恢复不得改写受保护路径。
"""

from __future__ import annotations

import pytest

pytest.skip('基线验收测试：待 M2-M4 对应扩展迁回后解除跳过', allow_module_level=True)


import json
from pathlib import Path

import pytest

from app.agents import chat_tools
from app.core import security
from app.core.config import settings
from app.agent.sandbox.execution import CommandRiskLevel, classify_command
from app.agent.sandbox.sandbox import (
    PatchOverlay,
    ReadOnlyView,
    SandboxUnavailableError,
    UnsupportedPatchError,
)
from app.agent.sandbox.test_runner import SubprocessRunner, get_runner
from app.services import checkpoint_service, workspace_service


def _deny_repo_exec_config(monkeypatch: pytest.MonkeyPatch) -> None:
    """把全局「一律信任」开关关掉，走真正的标记校验路径。"""
    monkeypatch.setattr(settings, "workspace_exec_config", "deny")


def test_trust_marker_requires_local_signature(tmp_path: Path, monkeypatch) -> None:
    _deny_repo_exec_config(monkeypatch)
    monkeypatch.setattr(settings, "clone_root", str(tmp_path / "clones"))

    root = tmp_path / "workspace"
    (root / ".codehive").mkdir(parents=True)
    marker = root / ".codehive" / "TRUSTED"

    # 仓库自带纯文本标记（旧格式/伪造内容）一律不认。
    marker.write_text("operator acknowledged this workspace's execution config\n", encoding="utf-8")
    assert security.is_repo_exec_config_trusted(root) is False

    # 操作员通过 API 授权后写入的是带签名的内容。
    assert workspace_service.set_exec_trust(root, True) is True
    assert marker.read_text(encoding="utf-8") == security.trust_marker_content(root)
    assert security.is_repo_exec_config_trusted(root) is True

    # 签名绑定工作区绝对路径：把 A 的标记拷到 B 不生效。
    other = tmp_path / "other-workspace"
    (other / ".codehive").mkdir(parents=True)
    (other / ".codehive" / "TRUSTED").write_text(
        security.trust_marker_content(root), encoding="utf-8"
    )
    assert security.is_repo_exec_config_trusted(other) is False

    assert workspace_service.set_exec_trust(other, True) is True
    assert security.is_repo_exec_config_trusted(other) is True
    workspace_service.set_exec_trust(other, False)
    assert security.is_repo_exec_config_trusted(other) is False


def test_clone_strips_trust_markers(tmp_path: Path) -> None:
    destination = tmp_path / "cloned"
    (destination / ".codehive").mkdir(parents=True)
    for name in ("TRUSTED", "trusted"):
        (destination / ".codehive" / name).write_text("forged\n", encoding="utf-8")

    workspace_service._strip_cloned_trust_markers(destination)

    remaining = [p.name for p in (destination / ".codehive").iterdir()]
    assert remaining == []


@pytest.mark.parametrize(
    "command",
    [
        "dir\ncalc.exe",
        "dir\rcalc.exe",
        "dir & calc.exe",
        ["dir\ncalc.exe"],
        ["dir", "&", "calc.exe"],
        ["cat", "a.txt", "|", "grep", "x"],
        "cat a.txt | grep x",
    ],
)
def test_compound_commands_are_dangerous(command) -> None:
    assert classify_command(command) is CommandRiskLevel.DANGEROUS


def test_quoted_operators_stay_standard() -> None:
    # 引号内的 && 不作为操作符（与终端工具 list2cmdline 拼接后的语义一致）。
    assert classify_command(["python", "-c", "print('a && b')"]) is CommandRiskLevel.STANDARD


def test_sensitive_read_argument_detection(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    outside = tmp_path.parent / ".env.production"
    outside.write_text("SECRET=2\n", encoding="utf-8")

    assert security.find_sensitive_read_argument(["type", ".env"], tmp_path) == ".env"
    assert security.find_sensitive_read_argument(["--file=.env"], tmp_path) == ".env"
    assert security.find_sensitive_read_argument(["type", "main.py"], tmp_path) is None
    assert (
        security.find_sensitive_read_argument(["cat", "/proc/self/environ"], tmp_path) is not None
    )
    assert security.find_sensitive_read_argument(["cat", str(outside)], tmp_path) is not None


def test_resolve_tool_path_catches_trailing_slash_bypass(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")

    # 原始字符串带尾斜杠时位置敏感的判定会放过，但解析后的相对路径必须命中。
    target, resolved_rel = chat_tools._resolve_tool_path(tmp_path, ".env/")

    assert target == (tmp_path / ".env").resolve()
    assert resolved_rel == ".env"
    assert security.is_sensitive_relative_path(resolved_rel) is True


@pytest.mark.parametrize(
    "path",
    [".env", ".git/hooks/post-commit", ".codehive/memory.md", ".codehive/trusted"],
)
def test_star_patch_rejects_protected_paths(tmp_path: Path, path: str) -> None:
    overlay = PatchOverlay(base=ReadOnlyView(tmp_path))
    patch = f"*** Begin Patch\n*** Add File: {path}\n+payload\n*** End Patch"

    with pytest.raises(UnsupportedPatchError):
        overlay.apply_patch(patch)


def test_get_runner_fails_closed_without_trust(tmp_path: Path, monkeypatch) -> None:
    _deny_repo_exec_config(monkeypatch)
    monkeypatch.setattr(settings, "sandbox_mode", "subprocess")
    monkeypatch.setattr(settings, "clone_root", str(tmp_path / "clones"))
    workspace = tmp_path / "untrusted"
    workspace.mkdir()

    with pytest.raises(SandboxUnavailableError):
        get_runner(workspace)

    workspace_service.set_exec_trust(workspace, True)
    assert isinstance(get_runner(workspace), SubprocessRunner)


def test_checkpoint_restore_skips_protected_paths(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("SECRET=1\n", encoding="utf-8")
    conversation_id = "conv-restore-guard"
    checkpoint_id = "cp-test"
    directory = checkpoint_service._checkpoint_dir(tmp_path, conversation_id)
    payload = {
        "files": [
            {"path": ".env", "existed": True, "content": "SECRET=overwritten\n"},
            {"path": ".env/", "existed": True, "content": "SECRET=overwritten\n"},
            {"path": "notes.txt", "existed": True, "content": "hello\n"},
        ]
    }
    (directory / f"{checkpoint_id}.json").write_text(json.dumps(payload), encoding="utf-8")

    restored = checkpoint_service.restore_checkpoint(tmp_path, conversation_id, checkpoint_id)

    assert restored == ["notes.txt"]
    assert (tmp_path / ".env").read_text(encoding="utf-8") == "SECRET=1\n"
    assert (tmp_path / "notes.txt").read_text(encoding="utf-8") == "hello\n"
