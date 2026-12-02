"""M1–M3 工具注册表、安全策略、补丁与流式代理循环测试。"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from app.agent.agent import AgentRuntime
from app.agent.bridge.chat_adapter import stream_chat_events
from app.agent.extensions.api import ExtensionContext
from app.agent.tools.base import ToolRegistry
from app.ai.stream import ModelProvider
from app.ai.types import (
    AgentMessage,
    LLMMessage,
    StreamEnd,
    StreamEvent,
    StreamStart,
    TextDelta,
    ThinkingDelta,
    ToolCallBlock,
    Usage,
)
from app.services.chat.tools import (
    BUILTIN_NAMES,
    BUILTIN_SCHEMAS,
    default_chat_registry,
    tool_message_content,
)
from app.services.chat.types import PreparedChat


async def _run_tool(
    name: str,
    args: dict[str, Any],
    *,
    root: Path,
    human_gate_passed: bool | None = None,
) -> tuple[dict[str, Any], list[Any]]:
    reg: ToolRegistry = default_chat_registry()
    tool = reg.get(name)
    assert tool is not None, f"missing tool: {name}"
    ctx = ExtensionContext(workspace_root=root, conversation_id="conv-chat-tools")
    if human_gate_passed is not None:
        ctx.state["human_gate_passed"] = human_gate_passed
    res = await tool.execute(args, ctx)
    citations = list(res.details.get("citations") or [])
    return json.loads(res.content), citations


@pytest.mark.asyncio
async def test_read_file_accepts_line_aliases(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("a\nb\nc\nd\n", encoding="utf-8")

    result, citations = await _run_tool(
        "read_file",
        {"path": "app.py", "start_line": 2, "end_line": 3},
        root=tmp_path,
    )

    assert result["ok"] is True
    assert (result["start"], result["end"]) == (2, 3)
    assert "b" in result["content"] and "d" not in result["content"]
    assert citations == []


@pytest.mark.asyncio
async def test_read_file_blocks_path_escape(tmp_path: Path) -> None:
    result, _ = await _run_tool(
        "read_file",
        {"path": "../secret.txt"},
        root=tmp_path,
    )
    assert result["ok"] is False


@pytest.mark.asyncio
async def test_read_file_blocks_sensitive_paths(tmp_path: Path) -> None:
    """agent 读工具与文件 API 同策略拦截敏感路径。"""
    (tmp_path / ".env").write_text("API_KEY=x\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("[core]\n", encoding="utf-8")

    env_result, _ = await _run_tool("read_file", {"path": ".env"}, root=tmp_path)
    git_result, _ = await _run_tool("read_file", {"path": ".git/config"}, root=tmp_path)

    assert env_result["ok"] is False
    assert "sensitive" in env_result["error"]
    assert git_result["ok"] is False
    assert "sensitive" in git_result["error"]


@pytest.mark.asyncio
async def test_read_file_blocks_case_and_trailing_dot_variants(tmp_path: Path) -> None:
    """'.GIT/config'、'.env.' 在 Windows/APFS 上同样会被敏感策略拦截。"""
    (tmp_path / ".env").write_text("API_KEY=x\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_text("[core]\n", encoding="utf-8")

    upper, _ = await _run_tool("read_file", {"path": ".GIT/config"}, root=tmp_path)
    trailing, _ = await _run_tool("read_file", {"path": ".env."}, root=tmp_path)

    assert upper["ok"] is False
    assert trailing["ok"] is False


@pytest.mark.asyncio
async def test_grep_single_file_path_skips_sensitive_files(tmp_path: Path) -> None:
    (tmp_path / ".env").write_text("API_KEY=canary-token\n", encoding="utf-8")

    result, _ = await _run_tool("grep", {"pattern": "canary", "path": ".env"}, root=tmp_path)
    assert result["ok"] is True
    assert result["matches"] == []


def test_tool_message_content_redacts_secret_patterns() -> None:
    leaked = tool_message_content(
        "read_file",
        {"content": "aws key AKIAIOSFODNN7EXAMPLE and sk-" + "a" * 24},
    )
    assert "AKIAIOSFODNN7EXAMPLE" not in leaked
    assert "[REDACTED]" in leaked
    assert ("sk-" + "a" * 24) not in leaked


@pytest.mark.asyncio
async def test_todo_write_filters_empty_items(tmp_path: Path) -> None:
    result, _ = await _run_tool(
        "todo_write",
        {"items": [{"content": "a"}, {"content": "b", "status": "completed"}, {"content": "  "}]},
        root=tmp_path,
    )
    assert result["items"] == [
        {"content": "a", "status": "pending"},
        {"content": "b", "status": "completed"},
    ]


@pytest.mark.asyncio
async def test_remember_appends_to_memory(tmp_path: Path) -> None:
    result, _ = await _run_tool("remember", {"text": "用户偏好中文回复"}, root=tmp_path)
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

    result, _ = await _run_tool("grep", {"pattern": r"def load_", "path": "."}, root=tmp_path)
    assert result["ok"] is True
    assert [match["path"] for match in result["matches"]] == ["app/service.py"]
    assert result["matches"][0]["line"] == 1


@pytest.mark.asyncio
async def test_grep_respects_max_results_and_invalid_pattern(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x\nx\nx\n", encoding="utf-8")

    limited, _ = await _run_tool("grep", {"pattern": "x", "max_results": 2}, root=tmp_path)
    assert len(limited["matches"]) == 2
    assert limited["truncated"] is True

    broken, _ = await _run_tool("grep", {"pattern": "("}, root=tmp_path)
    assert broken["ok"] is False


def test_apply_patch_is_declared_in_builtin_schemas() -> None:
    """apply_patch 必须保留在 BUILTIN_SCHEMAS。"""
    assert "apply_patch" in BUILTIN_NAMES
    schema = next(item for item in BUILTIN_SCHEMAS if item["function"]["name"] == "apply_patch")
    function = schema["function"]
    assert function["parameters"]["required"] == ["patch"]
    assert set(function["parameters"]["properties"]) == {"patch"}
    assert function["parameters"]["properties"]["patch"]["type"] == "string"
    description = function["description"]
    assert "Requires human approval before any disk write" in description
    assert "零副作用" in description


@pytest.mark.asyncio
async def test_read_file_directory_gives_actionable_error(tmp_path: Path) -> None:
    (tmp_path / "mydir").mkdir()
    result, _ = await _run_tool("read_file", {"path": "mydir"}, root=tmp_path)
    assert result["ok"] is False
    assert "directory, not a file" in result["error"]
    assert "Use list_dir" in result["error"]


@pytest.mark.asyncio
async def test_list_dir_file_gives_actionable_error_and_depth(tmp_path: Path) -> None:
    (tmp_path / "myfile.txt").write_text("hello", encoding="utf-8")
    (tmp_path / "sub").mkdir()
    (tmp_path / "sub" / "child.txt").write_text("world", encoding="utf-8")

    file_result, _ = await _run_tool("list_dir", {"path": "myfile.txt"}, root=tmp_path)
    assert file_result["ok"] is False
    assert "file, not a directory" in file_result["error"]
    assert "Use read_file" in file_result["error"]

    depth_result, _ = await _run_tool("list_dir", {"path": ".", "depth": 2}, root=tmp_path)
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

    res, _ = await _run_tool("glob", {"pattern": "**/*.ts"}, root=tmp_path)
    assert res["ok"] is True
    assert res["count"] == 2
    assert "src/index.ts" in res["files"]
    assert "src/util.ts" in res["files"]


@pytest.mark.asyncio
async def test_list_skills_returns_registered_skills(tmp_path: Path) -> None:
    res, _ = await _run_tool("list_skills", {}, root=tmp_path)
    assert res["ok"] is True
    assert "skills" in res


@pytest.mark.asyncio
async def test_run_tests_tool_declared_and_executes(tmp_path: Path) -> None:
    assert "run_tests" in BUILTIN_NAMES
    schema = next(s for s in BUILTIN_SCHEMAS if s["function"]["name"] == "run_tests")
    assert schema["function"]["parameters"]["required"] == ["command"]

    res, _ = await _run_tool(
        "run_tests",
        {"command": ["python", "-c", "print('test_sandbox_ok')"]},
        root=tmp_path,
    )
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
    pending_res, _ = await _run_tool(
        "apply_patch", {"patch": patch}, root=tmp_path, human_gate_passed=False
    )
    assert pending_res["ok"] is False
    assert pending_res["pending_approval"] is True
    assert pending_res["paths"] == ["hello.py"]
    assert target_file.read_text(encoding="utf-8") == "print('old')\n"

    approved_res, _ = await _run_tool(
        "apply_patch", {"patch": patch}, root=tmp_path, human_gate_passed=True
    )
    assert approved_res["ok"] is True
    assert approved_res["paths"] == ["hello.py"]
    assert target_file.read_text(encoding="utf-8") == "print('new')\n"


def test_subagent_schema_supports_agent_types() -> None:
    from app.services.chat.tools import SUBAGENT_SCHEMA

    props = SUBAGENT_SCHEMA["function"]["parameters"]["properties"]
    assert "agent_type" in props
    assert set(props["agent_type"]["enum"]) == {"explorer", "locator", "verifier"}


@pytest.mark.asyncio
async def test_tool_loop_streams_reasoning_and_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _FakeStreamingProvider(ModelProvider):
        def __init__(self) -> None:
            self.rounds = 0

        async def stream(
            self,
            messages: Sequence[LLMMessage],
            *,
            system_prompt: str = "",
            tools: Sequence[dict[str, Any]] | None = None,
            tool_choice: str | None = "auto",
            temperature: float | None = 0.0,
            max_tokens: int | None = None,
            role: str | None = "chat",
            abort_event: asyncio.Event | None = None,
        ) -> AsyncIterator[StreamEvent]:
            self.rounds += 1
            yield StreamStart(model="mock")
            if self.rounds == 1:
                yield ThinkingDelta(delta="Thinking step 1... ")
                yield ThinkingDelta(delta="Thinking step 2...")
                msg = AgentMessage.assistant(
                    thinking="Thinking step 1... Thinking step 2...",
                    tool_calls=[ToolCallBlock(id="c1", name="list_dir", arguments={"path": "."})],
                )
                yield StreamEnd(
                    message=msg, usage=Usage(input_tokens=10, output_tokens=5), model="mock"
                )
            else:
                yield ThinkingDelta(delta="Thinking step 3")
                yield TextDelta(delta="Done")
                msg = AgentMessage.assistant(text="Done", thinking="Thinking step 3")
                yield StreamEnd(
                    message=msg, usage=Usage(input_tokens=10, output_tokens=5), model="mock"
                )

    async def _fake_save(*_args: Any, **_kwargs: Any) -> Any:
        class _Msg:
            id = uuid.uuid4()

        return _Msg()

    class _DummySession:
        async def __aenter__(self) -> _DummySession:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

    monkeypatch.setattr("app.agent.bridge.chat_adapter._save_assistant_db", _fake_save)
    monkeypatch.setattr("app.agent.bridge.chat_adapter.SessionLocal", lambda: _DummySession())

    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[{"role": "user", "content": "test"}],
        injection_warnings=[],
        root=str(tmp_path),
    )
    provider = _FakeStreamingProvider()
    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=provider,
        registry=default_chat_registry(),
        conversation_id=str(prepared.conversation_id),
    )

    events = [ev async for ev in stream_chat_events(prepared, runtime=runtime, provider=provider)]
    reasoning_parts = [p for e, p in events if e == "part" and p.get("kind") == "reasoning"]
    assert len(reasoning_parts) == 3
    assert reasoning_parts[0]["text"] == "Thinking step 1... "
    assert reasoning_parts[1]["text"] == "Thinking step 2..."

    steps = [p for e, p in events if e == "step" and p.get("id") == "c1"]
    assert len(steps) >= 1
    assert steps[0]["tool"] == "list_dir"
