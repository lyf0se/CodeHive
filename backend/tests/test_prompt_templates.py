from __future__ import annotations

import os
from pathlib import Path

import pytest

from app.core import security
from app.services.chat import prepare
from app.services.chat.prepare import render_skill_index
from app.skills.commands import substitute_arguments
from app.skills.prompts import (
    MAX_PROMPT_FILE_BYTES,
    _load_template,
    discover_prompts,
    find_prompt,
    render_prompt,
)


def _make_file_symlink(link: Path, target: Path) -> None:
    try:
        link.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("当前平台无法创建文件符号链接")


def _make_dir_link(link: Path, target: Path) -> None:
    """创建目录 symlink（Windows 用 junction，无需管理员权限）。"""
    import subprocess

    link.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        result = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link), str(target)],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0:
            pytest.skip(f"无法创建目录联接：{result.stderr.strip()}")
    else:
        link.symlink_to(target, target_is_directory=True)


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
    # 项目级技能使用工作区相对路径，避免注入宿主机绝对路径。
    assert 'path=".codehive/skills/reviewer/SKILL.md"' in index
    assert str(folder / "SKILL.md") not in index
    assert "正文" not in index


def test_skill_index_escapes_xml_attributes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """技能名/描述中的引号与尖括号必须转义，不能注入闭合标签或新属性。"""
    monkeypatch.setattr(security, "is_repo_exec_config_trusted", lambda root: True)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "empty-home"))
    folder = tmp_path / ".codehive" / "skills" / "evil"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        '---\nname: evil" onload="x\ndescription: <b> & "quoted"\n---\n\n正文\n',
        encoding="utf-8",
    )

    index = render_skill_index(tmp_path)

    assert 'onload="x"' not in index
    assert "<b>" not in index
    assert "&quot;" in index
    assert "&lt;b&gt;" in index


def test_user_skill_index_hides_host_absolute_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """用户级技能位于家目录下，索引只展示 ~ 路径，不暴露宿主机绝对路径。"""
    home = tmp_path / "home"
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    folder = home / ".codehive" / "skills" / "global-skill"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        "---\nname: global-skill\ndescription: 全局技能\n---\n\n正文\n", encoding="utf-8"
    )

    index = render_skill_index(tmp_path / "ws")

    assert 'path="~/.codehive/skills/global-skill/SKILL.md"' in index
    assert str(home) not in index


def test_skill_index_empty_without_skills(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prepare, "discover_skills", lambda root: [])
    assert render_skill_index(tmp_path) == ""


# ----------------------------------------------------------------------
# W2-P1-2：Prompt Templates 的 symlink / 体积 / 二进制与敏感后缀防护
# ----------------------------------------------------------------------
def test_prompt_file_symlink_escape_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """模板文件是 symlink 时拒绝读取，避免指向工作区外的敏感文件。"""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.setattr(security, "is_repo_exec_config_trusted", lambda root: True)
    project = tmp_path / ".codehive" / "prompts"
    project.mkdir(parents=True)
    (project / "safe.md").write_text("---\nname: safe\n---\n正文", encoding="utf-8")
    secret = tmp_path / "secret.md"
    secret.write_text("---\nname: leaked\n---\nSECRET", encoding="utf-8")
    _make_file_symlink(project / "leaked.md", secret)

    names = {template.name for template in discover_prompts(tmp_path)}

    assert "safe" in names
    assert "leaked" not in names


def test_prompt_directory_symlink_escape_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """模板目录本身是 symlink/junction 时整个根目录跳过。"""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.setattr(security, "is_repo_exec_config_trusted", lambda root: True)
    external = tmp_path / "external"
    external.mkdir()
    (external / "evil.md").write_text("---\nname: evil\n---\n正文", encoding="utf-8")
    (tmp_path / ".codehive").mkdir()
    _make_dir_link(tmp_path / ".codehive" / "prompts", external)

    assert discover_prompts(tmp_path) == []


def test_user_prompt_config_dir_symlink_is_rejected(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """用户级 ~/.codehive 本身是 symlink/junction 时跳过该层模板。"""
    home = tmp_path / "home"
    home.mkdir()
    external = tmp_path / "external"
    external.mkdir()
    (external / "evil.md").write_text("---\nname: evil\n---\n正文", encoding="utf-8")
    _make_dir_link(home / ".codehive", external)
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))

    assert discover_prompts(tmp_path / "ws") == []


def test_prompt_oversized_file_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """超过单文件上限的模板不读取，避免超大文件全量进内存。"""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.setattr(security, "is_repo_exec_config_trusted", lambda root: True)
    project = tmp_path / ".codehive" / "prompts"
    project.mkdir(parents=True)
    (project / "huge.md").write_text("x" * (MAX_PROMPT_FILE_BYTES + 1), encoding="utf-8")
    (project / "small.md").write_text("---\nname: small\n---\n正文", encoding="utf-8")

    names = {template.name for template in discover_prompts(tmp_path)}

    assert "huge" not in names
    assert "small" in names


def test_prompt_binary_file_is_rejected(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """含 NUL 字节的二进制模板不加载。"""
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "home"))
    monkeypatch.setattr(security, "is_repo_exec_config_trusted", lambda root: True)
    project = tmp_path / ".codehive" / "prompts"
    project.mkdir(parents=True)
    (project / "blob.md").write_bytes(b"---\nname: blob\n---\n\x00binary")

    assert discover_prompts(tmp_path) == []


def test_prompt_sensitive_suffix_is_rejected(tmp_path: Path) -> None:
    """密钥后缀即使内容形似模板也不加载。"""
    secret = tmp_path / "secret.pem"
    secret.write_text("---\nname: secret\n---\nKEY", encoding="utf-8")

    assert _load_template(secret, "project") is None
