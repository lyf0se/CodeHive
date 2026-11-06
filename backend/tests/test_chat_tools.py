from __future__ import annotations

from pathlib import Path

import pytest

from app.agents.chat_tools import BUILTIN_NAMES, BUILTIN_SCHEMAS, run_builtin


@pytest.mark.asyncio
async def test_read_file_accepts_line_aliases(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("a\nb\nc\nd\n", encoding="utf-8")

    result, citations = await run_builtin(
        "read_file",
        {"path": "app.py", "start_line": 2, "end_line": 3},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )

    assert result["ok"] is True
    assert (result["start"], result["end"]) == (2, 3)
    assert "b" in result["content"] and "d" not in result["content"]
    assert citations == []


@pytest.mark.asyncio
async def test_read_file_blocks_path_escape(tmp_path: Path) -> None:
    result, _ = await run_builtin(
        "read_file",
        {"path": "../secret.txt"},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )

    assert result["ok"] is False


@pytest.mark.asyncio
async def test_read_file_blocks_sensitive_paths(tmp_path: Path) -> None:
    """审计发现 ReadFile.SensitivePathPolicyBypass：agent 读工具与文件 API 同策略。"""
    (tmp_path / ".env").write_text("API_KEY=x\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("[core]\n", encoding="utf-8")

    env_result, _ = await run_builtin(
        "read_file",
        {"path": ".env"},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    git_result, _ = await run_builtin(
        "read_file",
        {"path": ".git/config"},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )

    assert env_result["ok"] is False
    assert "sensitive" in env_result["error"]
    assert git_result["ok"] is False
    assert "sensitive" in git_result["error"]


@pytest.mark.asyncio
async def test_read_file_blocks_case_and_trailing_dot_variants(tmp_path: Path) -> None:
    """'.GIT/config'、'.env.' 在 Windows/APFS 上会命中真实敏感文件。"""
    (tmp_path / ".env").write_text("API_KEY=x\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("[core]\n", encoding="utf-8")

    upper, _ = await run_builtin(
        "read_file",
        {"path": ".GIT/config"},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    trailing, _ = await run_builtin(
        "read_file",
        {"path": ".env."},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )

    assert upper["ok"] is False
    assert trailing["ok"] is False


@pytest.mark.asyncio
async def test_grep_single_file_path_skips_sensitive_files(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("API_KEY=canary-token\n", encoding="utf-8")

    result, _ = await run_builtin(
        "grep",
        {"pattern": "canary", "path": ".env"},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )

    assert result["ok"] is True
    assert result["matches"] == []


def test_tool_message_content_redacts_secret_patterns() -> None:
    from app.agents.chat_tools import tool_message_content

    leaked = tool_message_content(
        "read_file",
        {"content": "aws key AKIAIOSFODNN7EXAMPLE and sk-" + "a" * 24},
    )
    assert "AKIAIOSFODNN7EXAMPLE" not in leaked
    assert "[REDACTED]" in leaked
    assert ("sk-" + "a" * 24) not in leaked


@pytest.mark.asyncio
async def test_todo_write_filters_empty_items() -> None:
    result, _ = await run_builtin(
        "todo_write",
        {"items": [{"content": "a"}, {"content": "b", "status": "completed"}, {"content": "  "}]},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=Path("."),
    )

    assert result["items"] == [
        {"content": "a", "status": "pending"},
        {"content": "b", "status": "completed"},
    ]


@pytest.mark.asyncio
async def test_remember_appends_to_memory(tmp_path: Path) -> None:
    result, _ = await run_builtin(
        "remember",
        {"text": "用户偏好中文回复"},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )

    assert result["ok"] is True
    memory = (tmp_path / ".codehive" / "memory.md").read_text(encoding="utf-8")
    assert "用户偏好中文回复" in memory


@pytest.mark.asyncio
async def test_grep_finds_matches_and_skips_ignored_dirs(tmp_path: Path) -> None:
    (tmp_path / "app").mkdir()
    (tmp_path / "app" / "service.py").write_text("def load_x():\n    return 1\n", encoding="utf-8")
    (tmp_path / ".venv").mkdir()
    (tmp_path / ".venv" / "ignored.py").write_text("def load_x():\n    return 2\n", encoding="utf-8")

    result, _ = await run_builtin(
        "grep",
        {"pattern": r"def load_", "path": "."},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )

    assert result["ok"] is True
    assert [match["path"] for match in result["matches"]] == ["app/service.py"]
    assert result["matches"][0]["line"] == 1


@pytest.mark.asyncio
async def test_grep_respects_max_results_and_invalid_pattern(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x\nx\nx\n", encoding="utf-8")

    limited, _ = await run_builtin(
        "grep",
        {"pattern": "x", "max_results": 2},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    assert len(limited["matches"]) == 2
    assert limited["truncated"] is True

    broken, _ = await run_builtin(
        "grep",
        {"pattern": "("},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    assert broken["ok"] is False


def test_apply_patch_is_declared_in_builtin_schemas() -> None:
    """H3 终收口防回归：apply_patch 必须保留在 BUILTIN_SCHEMAS（写链闭环的模型入口）。"""
    assert "apply_patch" in BUILTIN_NAMES
    schema = next(
        item
        for item in BUILTIN_SCHEMAS
        if item["function"]["name"] == "apply_patch"
    )
    function = schema["function"]
    # 参数契约：必填且只有一个字符串参数 patch。
    assert function["parameters"]["required"] == ["patch"]
    assert set(function["parameters"]["properties"]) == {"patch"}
    assert function["parameters"]["properties"]["patch"]["type"] == "string"
    # 描述必须向模型声明「需人工批准、未批准前零副作用」。
    description = function["description"]
    assert "Requires human approval before any disk write" in description
    assert "零副作用" in description
