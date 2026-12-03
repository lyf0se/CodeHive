from __future__ import annotations

from pathlib import Path

import pytest

from app.core import security
from app.services.chat import prepare
from app.services.chat.prepare import render_skill_index
from app.skills.commands import substitute_arguments
from app.skills.prompts import discover_prompts, find_prompt, render_prompt


def test_substitute_positional_and_all_arguments() -> None:
    body = "$1 / $2 / $@ / $ARGUMENTS / $3"

    assert substitute_arguments(body, "a b") == "a / b / a b / a b / "


def test_substitute_defaults_and_slices() -> None:
    body = "${1:-默认} / ${2:-备用} / ${@:-全部} / ${ARGUMENTS:-无} / $1:0:2 / ${2:1:2}"

    assert substitute_arguments(body, "abcd") == "abcd / 备用 / abcd / abcd / ab / "
    assert substitute_arguments("${1:-abc}", "") == "abc"
    assert substitute_arguments("${@:-0:5}", "abcdef") == "abcdef"
    assert substitute_arguments("${@:-0:5}", "") == ""


def test_substitute_keeps_plain_body_and_appends_arguments() -> None:
    assert substitute_arguments("检查代码", "a.py") == "检查代码\n\n本次参数：a.py"
    assert substitute_arguments("检查代码", "") == "检查代码"


def test_substitute_accepts_json_array_arguments() -> None:
    assert substitute_arguments("$2 + $1", '["left", "right"]') == "right + left"


def test_prompt_templates_precedence_and_render(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    project = tmp_path / ".codehive" / "prompts"
    user = tmp_path / "home" / ".codehive" / "prompts"
    project.mkdir(parents=True)
    user.mkdir(parents=True)
    (project / "review.md").write_text("项目：$1", encoding="utf-8")
    (user / "review.md").write_text("用户：$1", encoding="utf-8")
    (user / "global.md").write_text("全局：$@", encoding="utf-8")
    monkeypatch.setattr(security, "is_repo_exec_config_trusted", lambda root: True)

    templates = discover_prompts(tmp_path)

    assert [t.name for t in templates] == ["global", "review"]
    assert find_prompt(tmp_path, "review") is not None
    assert find_prompt(tmp_path, "review").source == "project"  # type: ignore[union-attr]
    assert render_prompt(tmp_path, "review", "a.py") == "项目：a.py"
    assert render_prompt(tmp_path, "missing") is None


def test_project_prompts_blocked_without_trust(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.setattr(security, "is_repo_exec_config_trusted", lambda root: False)
    project = tmp_path / ".codehive" / "prompts"
    project.mkdir(parents=True)
    (project / "review.md").write_text("项目：$1", encoding="utf-8")

    assert discover_prompts(tmp_path) == []


def test_skill_index_injects_name_description_and_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(security, "is_repo_exec_config_trusted", lambda root: True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "empty-home"))
    folder = tmp_path / ".codehive" / "skills" / "reviewer"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: reviewer\ndescription: 审查代码\n---\n\n正文\n", encoding="utf-8"
    )

    index = render_skill_index(tmp_path)

    assert "<available_skills>" in index
    assert 'name="reviewer"' in index
    assert "审查代码" in index
    assert str(folder / "SKILL.md") in index
    assert "正文" not in index


def test_skill_index_empty_without_skills(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prepare, "discover_skills", lambda root: [])
    assert render_skill_index(tmp_path) == ""
