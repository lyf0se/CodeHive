"""审计 #15：分层指令（AGENTS/CLAUDE、SYSTEM/APPEND_SYSTEM）与 settings 分层合并。"""

from __future__ import annotations

import json
import os
import uuid
from pathlib import Path

from app.agent.extensions.instructions import (
    CANDIDATE_NAMES,
    apply_system_prompt_layers,
    load_instructions,
    load_system_prompt_layers,
)
from app.core.project_settings import deep_merge, load_layered_settings


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / ".codehive").mkdir(parents=True, exist_ok=True)
    return home


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _settings(path: Path, payload: object) -> None:
    _write(path, json.dumps(payload, ensure_ascii=False))


# ----------------------------------------------------------------------
# 候选文件优先级与大小写变体
# ----------------------------------------------------------------------
def test_directory_candidate_priority_is_explicit(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: _home(tmp_path))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    files = {
        "AGENTS.override.md": "agents 覆盖",
        "AGENT.override.md": "agent 覆盖",
        "AGENTS.md": "agents 普通",
        "CLAUDE.md": "claude 普通",
        "AGENT.md": "agent 普通",
    }
    for name, text in files.items():
        _write(workspace / name, text)

    expected = [
        ("AGENTS.override.md", "agents 覆盖"),
        ("AGENT.override.md", "agent 覆盖"),
        ("AGENTS.md", "agents 普通"),
        ("CLAUDE.md", "claude 普通"),
        ("AGENT.md", "agent 普通"),
    ]
    for name, text in expected:
        data = load_instructions(workspace)
        assert [item.text for item in data.files] == [text]
        (workspace / name).unlink()

    assert CANDIDATE_NAMES[0] == "agents.override.md"


def test_case_variants_are_discovered(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: _home(tmp_path))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    _write(workspace / "AGENTS.MD", "大写 AGENTS")

    assert [item.text for item in load_instructions(workspace).files] == ["大写 AGENTS"]

    (workspace / "AGENTS.MD").unlink()
    _write(workspace / "CLAUDE.MD", "大写 CLAUDE")
    assert [item.text for item in load_instructions(workspace).files] == ["大写 CLAUDE"]


def test_global_and_subdirectories_support_new_names(tmp_path: Path, monkeypatch) -> None:
    home = _home(tmp_path)
    _write(home / ".codehive" / "AGENTS.md", "全局 AGENTS")
    monkeypatch.setattr(Path, "home", lambda: home)

    workspace = tmp_path / "ws"
    _write(workspace / "AGENTS.md", "根 AGENTS")
    _write(workspace / ".agents" / "CLAUDE.md", ".agents CLAUDE")
    _write(workspace / ".codehive" / "AGENTS.override.md", ".codehive 覆盖")

    texts = [item.text for item in load_instructions(workspace).files]

    assert texts == ["全局 AGENTS", "根 AGENTS", ".agents CLAUDE", ".codehive 覆盖"]


def test_nested_ancestors_use_new_names(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: _home(tmp_path))
    workspace = tmp_path / "ws"
    _write(workspace / "AGENTS.md", "根规则")
    _write(workspace / "src" / "CLAUDE.md", "src 规则")
    _write(workspace / "src" / "api" / "AGENTS.override.md", "api 覆盖")

    texts = [item.text for item in load_instructions(workspace, "src/api/routes.py").files]

    assert texts == ["根规则", "src 规则", "api 覆盖"]


def test_ancestor_directories_are_discovered_when_trusted(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: _home(tmp_path))
    _write(tmp_path / "AGENTS.md", "祖先规则")
    workspace = tmp_path / "repo" / "ws"
    _write(workspace / "CLAUDE.md", "项目规则")

    data = load_instructions(workspace)

    assert [item.text for item in data.files] == ["祖先规则", "项目规则"]
    assert [item.scope for item in data.files] == ["ancestor", "project"]


def test_ancestor_directories_ignored_when_untrusted(tmp_path: Path, monkeypatch) -> None:
    from app.core.config import settings

    monkeypatch.setattr(Path, "home", lambda: _home(tmp_path))
    monkeypatch.setattr(settings, "workspace_exec_config", "deny")
    _write(tmp_path / "AGENTS.md", "注入的祖先规则")
    workspace = tmp_path / "repo" / "ws"
    _write(workspace / "AGENTS.md", "注入的项目规则")

    assert load_instructions(workspace).files == []


def test_repo_files_still_denied_until_trusted(tmp_path: Path, monkeypatch) -> None:
    from app.core.config import settings

    home = _home(tmp_path)
    _write(home / ".codehive" / "AGENTS.md", "全局规则")
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(settings, "workspace_exec_config", "deny")

    workspace = tmp_path / "ws"
    _write(workspace / "AGENTS.md", "注入的项目规则")
    _write(workspace / "CLAUDE.md", "注入的 CLAUDE")

    assert [item.text for item in load_instructions(workspace).files] == ["全局规则"]


# ----------------------------------------------------------------------
# SYSTEM.md / APPEND_SYSTEM.md
# ----------------------------------------------------------------------
def test_project_system_replaces_and_appends(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: _home(tmp_path))
    workspace = tmp_path / "ws"
    _write(workspace / ".codehive" / "SYSTEM.md", "项目系统提示")
    _write(workspace / ".codehive" / "APPEND_SYSTEM.md", "项目追加提示")

    layers = load_system_prompt_layers(workspace)

    assert layers.system is not None and layers.system.text == "项目系统提示"
    assert layers.append is not None and layers.append.text == "项目追加提示"
    assert apply_system_prompt_layers(workspace, "基础提示") == ("项目系统提示\n\n项目追加提示")


def test_untrusted_project_system_falls_back_to_global(tmp_path: Path, monkeypatch) -> None:
    from app.core.config import settings

    home = _home(tmp_path)
    _write(home / ".codehive" / "SYSTEM.md", "全局系统")
    _write(home / ".codehive" / "APPEND_SYSTEM.md", "全局追加")
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(settings, "workspace_exec_config", "deny")

    workspace = tmp_path / "ws"
    _write(workspace / ".codehive" / "SYSTEM.md", "注入的系统")
    _write(workspace / ".codehive" / "APPEND_SYSTEM.md", "注入的追加")

    assert apply_system_prompt_layers(workspace, "基础提示") == "全局系统\n\n全局追加"


def test_missing_system_files_keep_base_prompt(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(Path, "home", lambda: _home(tmp_path))
    workspace = tmp_path / "ws"
    workspace.mkdir()

    assert apply_system_prompt_layers(workspace, "基础提示") == "基础提示"


def test_long_base_prompt_not_truncated_without_system_files(tmp_path: Path, monkeypatch) -> None:
    """R3-3：无 SYSTEM/APPEND 时原样返回 base_prompt，不做 32 KiB 静默截断。"""
    from app.agent.extensions.instructions import MAX_TOTAL_CHARS

    monkeypatch.setattr(Path, "home", lambda: _home(tmp_path))
    workspace = tmp_path / "ws"
    workspace.mkdir()
    base_prompt = "B" * (MAX_TOTAL_CHARS + 500)

    assert apply_system_prompt_layers(workspace, base_prompt) == base_prompt


def test_long_base_prompt_truncated_when_append_exists(tmp_path: Path, monkeypatch) -> None:
    """R3-3：存在 APPEND_SYSTEM.md 时才启用总长上限。"""
    from app.agent.extensions.instructions import MAX_TOTAL_CHARS

    home = _home(tmp_path)
    _write(home / ".codehive" / "APPEND_SYSTEM.md", "追加提示")
    monkeypatch.setattr(Path, "home", lambda: home)
    workspace = tmp_path / "ws"
    workspace.mkdir()
    base_prompt = "B" * (MAX_TOTAL_CHARS + 500)

    assert len(apply_system_prompt_layers(workspace, base_prompt)) == MAX_TOTAL_CHARS


# ----------------------------------------------------------------------
# settings.json 分层合并
# ----------------------------------------------------------------------
def test_deep_merge_objects_and_replace_arrays() -> None:
    merged = deep_merge(
        {"a": {"b": 1, "c": 2}, "x": [1, 2], "keep": True},
        {"a": {"b": 9, "d": 3}, "x": [3]},
    )

    assert merged == {"a": {"b": 9, "c": 2, "d": 3}, "x": [3], "keep": True}


def test_layered_settings_project_overrides_global(tmp_path: Path, monkeypatch) -> None:
    home = _home(tmp_path)
    _settings(
        home / ".codehive" / "settings.json",
        {"model": "global-model", "instructions": {"files": ["GLOBAL.md"]}},
    )
    monkeypatch.setattr(Path, "home", lambda: home)
    workspace = tmp_path / "ws"
    _settings(
        workspace / ".codehive" / "settings.json",
        {"model": "project-model", "instructions": {"files": ["PROJECT.md"]}},
    )

    layered = load_layered_settings(workspace)

    assert layered.project_trusted is True
    assert layered.data["model"] == "project-model"
    # 数组整体替换：项目层的 files 覆盖全局层。
    assert layered.data["instructions"]["files"] == ["PROJECT.md"]
    assert all(source.loaded for source in layered.sources)


def test_untrusted_project_settings_are_not_read(tmp_path: Path, monkeypatch) -> None:
    from app.core.config import settings

    home = _home(tmp_path)
    _settings(home / ".codehive" / "settings.json", {"model": "global-model"})
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(settings, "workspace_exec_config", "deny")

    workspace = tmp_path / "ws"
    _settings(workspace / ".codehive" / "settings.json", {"model": "project-model"})

    layered = load_layered_settings(workspace)

    assert layered.project_trusted is False
    assert layered.data["model"] == "global-model"
    project_source = next(item for item in layered.sources if item.scope == "project")
    assert project_source.loaded is False


def test_malformed_project_settings_are_skipped_with_diagnostic(
    tmp_path: Path, monkeypatch
) -> None:
    home = _home(tmp_path)
    _settings(home / ".codehive" / "settings.json", {"model": "global-model"})
    monkeypatch.setattr(Path, "home", lambda: home)
    workspace = tmp_path / "ws"
    _write(workspace / ".codehive" / "settings.json", "{ not valid json")

    layered = load_layered_settings(workspace)

    assert layered.data["model"] == "global-model"
    assert layered.errors and "JSONDecodeError" in layered.errors[0]


def test_settings_instruction_files_are_appended_and_sanitized(tmp_path: Path, monkeypatch) -> None:
    home = _home(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: home)
    workspace = tmp_path / "ws"
    _write(workspace / "AGENTS.md", "根规则")
    _write(workspace / "CONTRIBUTING.md", "贡献指南")
    _write(workspace / ".env", "SECRET=1")
    outside = tmp_path / "outside.md"
    _write(outside, "外部文件")
    _settings(
        workspace / ".codehive" / "settings.json",
        {"instructions": {"files": ["CONTRIBUTING.md", ".env", "../outside.md", "missing.md"]}},
    )

    data = load_instructions(workspace)

    assert [item.text for item in data.files] == ["根规则", "贡献指南"]
    assert data.files[-1].scope == "settings"


def test_untrusted_workspace_ignores_settings_instruction_files(
    tmp_path: Path, monkeypatch
) -> None:
    from app.core.config import settings

    home = _home(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setattr(settings, "workspace_exec_config", "deny")
    workspace = tmp_path / "ws"
    _write(workspace / "CONTRIBUTING.md", "贡献指南")
    _settings(
        workspace / ".codehive" / "settings.json",
        {"instructions": {"files": ["CONTRIBUTING.md"]}},
    )

    assert load_instructions(workspace).files == []


# ----------------------------------------------------------------------
# S2-P1-7 / P1-8：symlink 逃逸、敏感文件拦截与体积上限
# ----------------------------------------------------------------------
def _make_dir_link(link: Path, target: Path) -> None:
    import os
    import subprocess

    if os.name == "nt":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            import pytest

            pytest.skip(f"无法创建目录联接：{result.stderr.strip()}")
    else:
        link.symlink_to(target, target_is_directory=True)


def test_global_system_symlink_is_rejected(tmp_path: Path, monkeypatch) -> None:
    """全局 SYSTEM.md 是符号链接时拒绝读取，防止敏感文件被明文注入。"""
    home = _home(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: home)
    secret = tmp_path / "secret.md"
    _write(secret, "SUPER_SECRET_CONTENT")
    link = home / ".codehive" / "SYSTEM.md"
    if hasattr(os, "symlink") and os.name != "nt":
        link.symlink_to(secret)
    else:
        # Windows 文件 symlink 同样需要权限，退而验证 _read 对链接的判定逻辑。
        import pytest

        pytest.skip("当前平台无法创建文件 symlink")

    layers = load_system_prompt_layers(tmp_path / "ws")

    assert layers.system is None
    assert "SUPER_SECRET_CONTENT" not in str(layers)


def test_global_config_dir_symlink_is_rejected(tmp_path: Path, monkeypatch) -> None:
    """R3-4：~/.codehive 目录本身是 symlink/junction 时跳过全局指令与系统层。"""
    home = tmp_path / "home"
    home.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    _write(external / "AGENTS.md", "GLOBAL_SECRET_RULE")
    _write(external / "SYSTEM.md", "GLOBAL_SYSTEM_SECRET")
    _make_dir_link(home / ".codehive", external)
    monkeypatch.setattr(Path, "home", lambda: home)
    workspace = tmp_path / "ws"
    workspace.mkdir()

    assert load_instructions(workspace).files == []
    assert load_system_prompt_layers(workspace).system is None


def test_global_settings_dir_symlink_is_rejected(tmp_path: Path, monkeypatch) -> None:
    """R3-4：~/.codehive 目录本身是 symlink/junction 时忽略全局 settings。"""
    home = tmp_path / "home"
    home.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    _settings(external / "settings.json", {"instructions": {"files": ["secret.md"]}})
    _make_dir_link(home / ".codehive", external)
    monkeypatch.setattr(Path, "home", lambda: home)
    workspace = tmp_path / "ws"
    workspace.mkdir()

    result = load_layered_settings(workspace)

    assert result.data == {}
    assert any("符号链接" in error for error in result.errors)


def test_settings_instruction_files_block_key_suffixes_and_redact(
    tmp_path: Path, monkeypatch
) -> None:
    """settings.files 拦截私钥后缀、二进制文件，并对密钥串脱敏。"""
    home = _home(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: home)
    workspace = tmp_path / "ws"
    _write(
        workspace / "notes.md",
        "api_key = sk-AAAAAAAAAAAAAAAAAAAAAAAA keep this",
    )
    _write(workspace / "server.pem", "-----BEGIN PRIVATE KEY-----")
    _write(workspace / "cert.key", "private key")
    _write(workspace / "store.p12", "binary-ish")
    _write(workspace / "trust.jks", "binary-ish")
    binary = workspace / "blob.bin"
    binary.write_bytes(b"abc\x00def")
    _settings(
        workspace / ".codehive" / "settings.json",
        {
            "instructions": {
                "files": [
                    "notes.md",
                    "server.pem",
                    "cert.key",
                    "store.p12",
                    "trust.jks",
                    "blob.bin",
                ]
            }
        },
    )

    texts = [item.text for item in load_instructions(workspace).files]

    assert len(texts) == 1
    assert "[REDACTED]" in texts[0]
    assert "keep this" in texts[0]
    assert "PRIVATE KEY" not in "".join(texts)


def test_read_rejects_oversized_file(tmp_path: Path, monkeypatch) -> None:
    """单文件超过 256 KiB 上限时跳过，避免全量读入内存。"""
    from app.agent.extensions import instructions

    home = _home(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: home)
    workspace = tmp_path / "ws"
    _write(workspace / "AGENTS.md", "X" * (instructions.MAX_INSTRUCTION_FILE_BYTES + 1))

    assert load_instructions(workspace).files == []


def test_system_prompt_layers_respect_total_32k_limit(tmp_path: Path, monkeypatch) -> None:
    """SYSTEM.md + APPEND_SYSTEM.md 合计遵守 32 KiB 上限。"""
    from app.agent.extensions.instructions import MAX_TOTAL_CHARS

    home = _home(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: home)
    workspace = tmp_path / "ws"
    project_dir = workspace / ".codehive"
    _write(project_dir / "SYSTEM.md", "S" * (MAX_TOTAL_CHARS + 1000))
    _write(project_dir / "APPEND_SYSTEM.md", "A" * 1000)

    layers = load_system_prompt_layers(workspace)

    assert len(layers.system.text) <= MAX_TOTAL_CHARS
    # R3-3：追加层被系统层占满后裁为空，应归一化为 None。
    assert layers.append is None


# ----------------------------------------------------------------------
# 聊天运行时接线
# ----------------------------------------------------------------------
def test_build_chat_runtime_applies_system_prompt_layers(tmp_path: Path, monkeypatch) -> None:
    from app.agent.bridge import chat_adapter
    from app.ai.runtime import env_config
    from app.services.chat.types import PreparedChat

    home = _home(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: home)
    workspace = tmp_path / "ws"
    _write(workspace / ".codehive" / "SYSTEM.md", "项目系统提示")
    _write(workspace / ".codehive" / "APPEND_SYSTEM.md", "项目追加提示")
    monkeypatch.setattr(chat_adapter, "current_ai_config", env_config)

    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=None,  # type: ignore[arg-type]
        citations=[],
        hits=[],
        messages=[
            {"role": "system", "content": "基础系统提示"},
            {"role": "user", "content": "hi"},
        ],
        injection_warnings=[],
        root=str(workspace),
        workspace_id=uuid.uuid4(),
        question="hi",
    )
    runtime = chat_adapter.build_chat_runtime(prepared)

    assert runtime.system_prompt.startswith("项目系统提示")
    assert "项目追加提示" in runtime.system_prompt
    from app.agent.cache import close_cache_manager

    close_cache_manager(str(prepared.conversation_id))


# ----------------------------------------------------------------------
# S2-P2 复审条件：Worktree 信任根（祖先扫描 / settings / SYSTEM / 扩展接线）
# ----------------------------------------------------------------------
def test_worktree_ancestor_scan_starts_from_trust_root(tmp_path: Path, monkeypatch) -> None:
    """Worktree 会话按主仓 trust_root 计算祖先层，不注入 worktree 父目录规则。"""
    from app.core.config import settings
    from app.services import workspace_service

    monkeypatch.setattr(Path, "home", lambda: _home(tmp_path))
    monkeypatch.setattr(settings, "workspace_exec_config", "deny")

    main_repo = tmp_path / "main-repo"
    main_repo.mkdir()
    # Worktree 位于独立的临时目录下：该父目录只与 worktree 有关，和主仓无关。
    temp_parent = tmp_path / "temp-space"
    worktree = temp_parent / "worktree"
    worktree.mkdir(parents=True)
    _write(temp_parent / "AGENTS.md", "临时目录注入规则")
    _write(tmp_path / "AGENTS.md", "主仓共同祖先规则")
    _write(worktree / "AGENTS.md", "Worktree 项目规则")
    workspace_service.set_exec_trust(main_repo, True)

    texts = [item.text for item in load_instructions(worktree, trust_root=main_repo).files]

    # 主仓祖先层仍生效。
    assert "主仓共同祖先规则" in texts
    # worktree 自身的临时父目录规则绝不注入。
    assert "临时目录注入规则" not in texts
    assert "Worktree 项目规则" in texts


def test_worktree_settings_instruction_files_use_trust_root(tmp_path: Path, monkeypatch) -> None:
    """Worktree 下项目级 settings.json 的 instructions.files 按主仓信任根加载。"""
    from app.core.config import settings
    from app.services import workspace_service

    monkeypatch.setattr(Path, "home", lambda: _home(tmp_path))
    monkeypatch.setattr(settings, "workspace_exec_config", "deny")

    main_repo = tmp_path / "main-repo"
    main_repo.mkdir()
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    _write(worktree / "CONTRIBUTING.md", "Worktree 贡献指南")
    _settings(
        worktree / ".codehive" / "settings.json",
        {"instructions": {"files": ["CONTRIBUTING.md"]}},
    )
    workspace_service.set_exec_trust(main_repo, True)

    # 不传 trust_root：worktree 未受信任，settings 指令文件不加载。
    assert load_instructions(worktree).files == []
    # 传主仓 trust_root：worktree 内的 settings.json 生效，路径仍相对 worktree 解析。
    data = load_instructions(worktree, trust_root=main_repo)
    assert [item.text for item in data.files] == ["Worktree 贡献指南"]
    assert data.files[0].scope == "settings"


def test_system_prompt_layers_use_trust_root_for_worktree(tmp_path: Path, monkeypatch) -> None:
    """Worktree 的 SYSTEM/APPEND_SYSTEM 按主仓信任根加载。"""
    from app.core.config import settings
    from app.services import workspace_service

    monkeypatch.setattr(Path, "home", lambda: _home(tmp_path))
    monkeypatch.setattr(settings, "workspace_exec_config", "deny")

    main_repo = tmp_path / "main-repo"
    main_repo.mkdir()
    worktree = tmp_path / "worktree"
    _write(worktree / ".codehive" / "SYSTEM.md", "Worktree 系统提示")
    _write(worktree / ".codehive" / "APPEND_SYSTEM.md", "Worktree 追加提示")
    workspace_service.set_exec_trust(main_repo, True)

    assert apply_system_prompt_layers(worktree, "基础提示") == "基础提示"
    assert (
        apply_system_prompt_layers(worktree, "基础提示", trust_root=main_repo)
        == "Worktree 系统提示\n\nWorktree 追加提示"
    )


async def test_compaction_extension_uses_trust_root_for_worktree(
    tmp_path: Path, monkeypatch
) -> None:
    """compaction 扩展的 after-start 指令注入按 ctx.trust_root 判定信任。"""
    from app.agent.extensions.api import ExtensionContext
    from app.agent.extensions.builtin.compaction_ext import CompactionExtension
    from app.agent.extensions.runner import ExtensionRunner
    from app.agent.tools.base import ToolRegistry
    from app.core.config import settings
    from app.services import workspace_service

    monkeypatch.setattr(Path, "home", lambda: _home(tmp_path))
    monkeypatch.setattr(settings, "workspace_exec_config", "deny")

    main_repo = tmp_path / "main-repo"
    main_repo.mkdir()
    worktree = tmp_path / "worktree"
    worktree.mkdir()
    _write(worktree / "AGENTS.md", "Worktree 指令")
    workspace_service.set_exec_trust(main_repo, True)

    runner = ExtensionRunner(ToolRegistry(), [CompactionExtension()])
    ctx = ExtensionContext(
        workspace_root=worktree,
        workspace_root_origin=main_repo,
        system_prompt="基础系统",
    )
    await runner.emit_before_agent_start([], ctx)

    assert "Worktree 指令" in ctx.system_prompt
    assert ctx.state.get("instructions_injected") is True
