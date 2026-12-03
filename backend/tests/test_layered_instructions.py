"""审计 #15：分层指令（AGENTS/CLAUDE、SYSTEM/APPEND_SYSTEM）与 settings 分层合并。"""

from __future__ import annotations

import json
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
