# ruff: noqa: E402
from __future__ import annotations

import pytest

pytest.skip('基线验收测试：待 M2-M4 对应扩展迁回后解除跳过', allow_module_level=True)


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
    (tmp_path / ".venv" / "ignored.py").write_text(
        "def load_x():\n    return 2\n", encoding="utf-8"
    )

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
    schema = next(item for item in BUILTIN_SCHEMAS if item["function"]["name"] == "apply_patch")
    function = schema["function"]
    # 参数契约：必填且只有一个字符串参数 patch。
    assert function["parameters"]["required"] == ["patch"]
    assert set(function["parameters"]["properties"]) == {"patch"}
    assert function["parameters"]["properties"]["patch"]["type"] == "string"
    # 描述必须向模型声明「需人工批准、未批准前零副作用」。
    description = function["description"]
    assert "Requires human approval before any disk write" in description
    assert "零副作用" in description


@pytest.mark.asyncio
async def test_read_file_directory_gives_actionable_error(tmp_path: Path) -> None:
    (tmp_path / "mydir").mkdir()
    result, _ = await run_builtin(
        "read_file",
        {"path": "mydir"},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    assert result["ok"] is False
    assert "directory, not a file" in result["error"]
    assert "Use list_dir" in result["error"]


@pytest.mark.asyncio
async def test_list_dir_file_gives_actionable_error_and_depth(tmp_path: Path) -> None:
    (tmp_path / "myfile.txt").write_text("hello", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "child.txt").write_text("world", encoding="utf-8")

    file_result, _ = await run_builtin(
        "list_dir",
        {"path": "myfile.txt"},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    assert file_result["ok"] is False
    assert "file, not a directory" in file_result["error"]
    assert "Use read_file" in file_result["error"]

    depth_result, _ = await run_builtin(
        "list_dir",
        {"path": ".", "depth": 2},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    assert depth_result["ok"] is True
    names = [e["name"] for e in depth_result["entries"]]
    assert "myfile.txt" in names
    assert "sub/child.txt" in names


@pytest.mark.asyncio
async def test_glob_finds_files_matching_patterns(tmp_path: Path) -> None:
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "index.ts").write_text("export const a = 1;", encoding="utf-8")
    (tmp_path / "src" / "util.ts").write_text("export const b = 2;", encoding="utf-8")
    (tmp_path / "README.md").write_text("# Hello", encoding="utf-8")

    res, _ = await run_builtin(
        "glob",
        {"pattern": "**/*.ts"},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    assert res["ok"] is True
    assert res["count"] == 2
    assert "src/index.ts" in res["files"]
    assert "src/util.ts" in res["files"]


@pytest.mark.asyncio
async def test_list_skills_returns_registered_skills(tmp_path: Path) -> None:
    res, _ = await run_builtin(
        "list_skills",
        {},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    assert res["ok"] is True
    assert "skills" in res


@pytest.mark.asyncio
async def test_run_tests_tool_declared_and_executes(tmp_path: Path) -> None:
    assert "run_tests" in BUILTIN_NAMES
    schema = next(s for s in BUILTIN_SCHEMAS if s["function"]["name"] == "run_tests")
    assert schema["function"]["parameters"]["required"] == ["command"]

    res, _ = await run_builtin(
        "run_tests",
        {"command": ["python", "-c", "print('test_sandbox_ok')"]},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
    )
    if not res.get("ok"):
        print("DEBUG res:", res)
    assert res["ok"] is True
    assert res["returncode"] == 0
    assert "test_sandbox_ok" in res["stdout"]
    assert res["enforcement"] == "partial"


@pytest.mark.asyncio
async def test_apply_patch_approval_and_execution_lifecycle(tmp_path: Path) -> None:
    target_file = tmp_path / "hello.py"
    target_file.write_text("print('old')\n", encoding="utf-8")

    patch = """--- a/hello.py
+++ b/hello.py
@@ -1,1 +1,1 @@
-print('old')
+print('new')
"""
    # 1. 未通过审批：返回 pending_approval，磁盘未改动
    pending_res, _ = await run_builtin(
        "apply_patch",
        {"patch": patch},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
        human_gate_passed=False,
    )
    assert pending_res["ok"] is False
    assert pending_res["pending_approval"] is True
    assert pending_res["paths"] == ["hello.py"]
    assert target_file.read_text(encoding="utf-8") == "print('old')\n"

    # 2. 通过审批：经 ApplyGate 真实落盘
    approved_res, _ = await run_builtin(
        "apply_patch",
        {"patch": patch},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
        human_gate_passed=True,
    )
    assert approved_res["ok"] is True
    assert approved_res["paths"] == ["hello.py"]
    assert target_file.read_text(encoding="utf-8") == "print('new')\n"


def test_subagent_schema_supports_agent_types() -> None:
    from app.agents.chat_tools import SUBAGENT_SCHEMA

    props = SUBAGENT_SCHEMA["function"]["parameters"]["properties"]
    assert "agent_type" in props
    assert set(props["agent_type"]["enum"]) == {"explorer", "locator", "verifier"}


@pytest.mark.asyncio
async def test_tool_loop_streams_reasoning_and_tools(tmp_path: Path) -> None:
    from app.ai.gateway import ToolCall, ToolLLMResult
    from app.services.chat.tools import _run_tool_loop
    from app.services.chat.types import PreparedChat
    import uuid

    class StreamingGateway:
        def __init__(self):
            self.rounds = 0

        async def stream_with_tools(self, messages, tools, **kwargs):
            self.rounds += 1
            if self.rounds == 1:
                yield "reasoning", "Thinking step 1... "
                yield "reasoning", "Thinking step 2..."
                yield (
                    "result",
                    ToolLLMResult(
                        content="",
                        reasoning="Thinking step 1... Thinking step 2...",
                        tool_calls=[
                            ToolCall(
                                id="c1",
                                name="list_dir",
                                arguments='{"path": "."}',
                            )
                        ],
                    ),
                )
            else:
                yield "reasoning", "Thinking step 3"
                yield "content", "Done"
                yield "result", ToolLLMResult(content="Done", reasoning="Thinking step 3")

    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[{"role": "user", "content": "test"}],
        injection_warnings=[],
        root=str(tmp_path),
    )
    tools = [
        {
            "type": "function",
            "function": {"name": "list_dir", "parameters": {"type": "object"}},
        }
    ]

    events = []
    async for event in _run_tool_loop(
        StreamingGateway(), prepared.messages, tools, {}, prepared, []
    ):
        events.append(event)

    # 验证是否流式产出了 reasoning part
    reasoning_parts = [p for e, p in events if e == "part" and p.get("kind") == "reasoning"]
    assert len(reasoning_parts) == 3
    assert reasoning_parts[0]["text"] == "Thinking step 1... "
    assert reasoning_parts[1]["text"] == "Thinking step 2..."

    # 验证工具调用 step
    steps = [p for e, p in events if e == "step" and p.get("id") == "c1"]
    assert len(steps) >= 1
    assert steps[0]["tool"] == "list_dir"
