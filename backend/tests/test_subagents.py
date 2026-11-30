"""只读子代理隔离、工具集白名单、代理循环收尾及 Bash/WebFetch 工具集成测试。"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.agent.bridge import chat_adapter
from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.builtin.approval import (
    builtin_approval_required,
    get_session_approvals,
)
from app.agent.extensions.builtin.subagent_ext import (
    SUBAGENT_READONLY_TOOLS,
    build_readonly_registry,
    run_subagent_task,
)
from app.agent.sandbox.execution import CommandRiskLevel, classify_command
from app.agent.tools.core_tools import _command_to_argv
from app.ai.runtime import current, normalize_web_fetch_url, set_config
from app.ai.stream import ModelProvider
from app.ai.types import AgentMessage, StreamEnd, StreamEvent, TextDelta, ToolCallBlock
from app.core.config import settings
from app.schemas.ai import AIConfigUpdate, WebFetchConfigIn
from app.schemas.chat import ChatRequest
from app.services import ai_settings_service
from app.services.chat.tools import (
    BUILTIN_NAMES,
    BUILTIN_SCHEMAS,
    PLAN_MODE_BLOCKED,
    _chat_tool_set,
    allowed_tool_names,
    default_chat_registry,
    tool_summary,
)
from app.services.chat.types import PreparedChat
from app.services.web_fetch import execute_web_fetch


class _ScriptedProvider(ModelProvider):
    """按轮次脚本化产出 StreamEvent 的轻量模型提供方。"""

    def __init__(self, handler: Any) -> None:
        self._handler = handler
        self.calls = 0

    @property
    def configured(self) -> bool:
        return True

    async def stream(
        self,
        messages: list[dict[str, Any]],
        *,
        system_prompt: str = "",
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str = "auto",
        temperature: float | None = None,
        max_tokens: int | None = None,
        abort_event: Any | None = None,
    ) -> AsyncIterator[StreamEvent]:
        del system_prompt, temperature, max_tokens, abort_event
        self.calls += 1
        msg: AgentMessage = self._handler(self.calls, messages, tools, tool_choice)
        text = msg.text_content()
        if text:
            yield TextDelta(delta=text)
        yield StreamEnd(message=msg)


class _DummySession:
    async def commit(self) -> None:
        return None


@asynccontextmanager
async def _noop_session_ctx() -> AsyncIterator[_DummySession]:
    yield _DummySession()


def _patch_chat_persist(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(chat_adapter, "SessionLocal", lambda: _noop_session_ctx())
    monkeypatch.setattr(settings, "hooks_enabled", False)
    monkeypatch.setattr(settings, "mcp_enabled", False)

    async def _fake_save(*args: Any, **kwargs: Any) -> SimpleNamespace:
        del args, kwargs
        return SimpleNamespace(id=uuid.uuid4())

    monkeypatch.setattr(chat_adapter, "_save_assistant_db", _fake_save)


@pytest.mark.asyncio
async def test_run_task_returns_subagent_conclusion(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("print('hi')\n", encoding="utf-8")

    def _handle(call_idx: int, _msgs: Any, _tools: Any, _tc: str) -> AgentMessage:
        if call_idx == 1:
            return AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id="call-1", name="read_file", arguments={"path": "app.py"})
                ]
            )
        return AgentMessage.assistant(text="结论：文件只有一行。")

    result = await run_subagent_task(
        task="看看 app.py",
        workspace_root=tmp_path,
        provider=_ScriptedProvider(_handle),
    )

    assert result["ok"] is True
    assert result["summary"] == "结论：文件只有一行。"
    assert result["rounds"] == 2
    assert result["steps"] and result["steps"][0]["tool"] == "read_file"


@pytest.mark.asyncio
async def test_run_task_rejects_tools_outside_the_readonly_set(tmp_path: Path) -> None:
    def _handle(call_idx: int, _msgs: Any, _tools: Any, _tc: str) -> AgentMessage:
        if call_idx == 1:
            return AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id="c1", name="remember", arguments={"text": "x"})
                ]
            )
        return AgentMessage.assistant(text="已忽略")

    result = await run_subagent_task(
        task="记住",
        workspace_root=tmp_path,
        provider=_ScriptedProvider(_handle),
    )

    assert result["ok"] is True
    assert result["rejected_tools"] == ["remember"]
    assert result["steps"][0]["tool"] == "remember"


def test_allowed_tool_names_maps_claude_names() -> None:
    assert allowed_tool_names([], ["read_file", "bash"]) == ["read_file", "bash"]
    names = allowed_tool_names(["Read", "Grep", "Task"])

    assert names == ["read_file", "grep", "run_subagent"]


@pytest.mark.asyncio
async def test_chat_tool_set_filters_by_skill_permissions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def _no_mcp(_root: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return [], {}

    monkeypatch.setattr("app.mcp.registry.chat_tools", _no_mcp)

    tools, mapping = await _chat_tool_set(
        tmp_path, skill=SimpleNamespace(allowed_tools=["Read", "TodoWrite", "AskUserQuestion"])
    )
    names = {schema["function"]["name"] for schema in tools}

    assert names == {"read_file", "ask_user", "todo_write"}
    assert mapping == {}

    full, _ = await _chat_tool_set(tmp_path)
    full_names = {schema["function"]["name"] for schema in full}

    assert {"search_code", "read_file", "list_dir", "run_subagent"} <= full_names


@pytest.mark.asyncio
async def test_chat_tool_set_hides_v2_memory_tools_when_disabled(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def _no_mcp(_root: Path) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        return [], {}

    monkeypatch.setattr("app.mcp.registry.chat_tools", _no_mcp)
    monkeypatch.setattr(settings, "memory_v2_enabled", False)

    tools, _ = await _chat_tool_set(tmp_path)
    names = {schema["function"]["name"] for schema in tools}

    assert "search_memory" not in names
    assert "get_memory" not in names
    assert "remember" in names


def test_tool_summary_reports_content_size() -> None:
    assert tool_summary({"ok": True, "content": "abc"}) == "3 chars"
    assert tool_summary({"ok": False, "error": "boom"}) == "boom"


@pytest.mark.asyncio
async def test_tool_loop_forces_a_final_answer_after_max_rounds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")
    _patch_chat_persist(monkeypatch)
    monkeypatch.setattr(settings, "agent_max_tool_rounds", 3)

    def _handle(call_idx: int, _msgs: Any, _tools: Any, tool_choice: str) -> AgentMessage:
        if tool_choice == "none":
            return AgentMessage.assistant(text="最终回答")
        return AgentMessage.assistant(
            tool_calls=[
                ToolCallBlock(
                    id=f"c{call_idx}",
                    name="list_dir",
                    arguments={"path": "."},
                )
            ]
        )

    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=None,
        citations=[],
        hits=[],
        messages=[{"role": "user", "content": "?"}],
        injection_warnings=[],
        root=str(tmp_path),
        approval_mode="full",
    )

    events = [
        event
        async for event in chat_adapter.stream_chat_events(
            prepared, provider=_ScriptedProvider(_handle)
        )
    ]

    done_payloads = [payload for name, payload in events if name == "done"]
    assert done_payloads and done_payloads[-1]["content"] == "最终回答"
    assert [payload["status"] for name, payload in events if name == "step"].count("done") == 3


@pytest.mark.asyncio
async def test_tool_loop_keeps_content_when_model_answers_without_tools(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_chat_persist(monkeypatch)

    def _handle(_idx: int, _msgs: Any, _tools: Any, _tc: str) -> AgentMessage:
        return AgentMessage.assistant(text="直接回答")

    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=None,
        citations=[],
        hits=[],
        messages=[{"role": "user", "content": "?"}],
        injection_warnings=[],
        root=str(tmp_path),
        approval_mode="full",
    )

    events = [
        event
        async for event in chat_adapter.stream_chat_events(
            prepared, provider=_ScriptedProvider(_handle)
        )
    ]
    done_payloads = [payload for name, payload in events if name == "done"]
    assert done_payloads and done_payloads[-1]["content"] == "直接回答"


@pytest.mark.asyncio
async def test_tool_loop_dispatches_subagent_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agent.extensions.builtin import subagent_ext

    _patch_chat_persist(monkeypatch)

    async def fake_run_subagent_task(**kwargs: Any) -> dict[str, Any]:
        return {
            "ok": True,
            "agent_type": kwargs.get("agent_type", "explorer"),
            "summary": "子代理结论",
            "rounds": 2,
            "tool_calls": 1,
            "raw_chars": 10,
            "summary_chars": 5,
            "compression_ratio": 2.0,
            "rejected_tools": [],
            "steps": [{"tool": "read_file", "summary": "ok"}],
        }

    monkeypatch.setattr(subagent_ext, "run_subagent_task", fake_run_subagent_task)

    def _handle(call_idx: int, _msgs: Any, _tools: Any, _tc: str) -> AgentMessage:
        if call_idx == 1:
            return AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="sub-1",
                        name="run_subagent",
                        arguments={"task": "各自负责什么", "agent_type": "explorer"},
                    )
                ]
            )
        return AgentMessage.assistant(text="汇总完成")

    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=None,
        citations=[],
        hits=[],
        messages=[{"role": "user", "content": "?"}],
        injection_warnings=[],
        root=str(tmp_path),
        approval_mode="full",
    )

    events = [
        event
        async for event in chat_adapter.stream_chat_events(
            prepared, provider=_ScriptedProvider(_handle)
        )
    ]

    statuses = [payload["status"] for name, payload in events if name == "step"]
    assert "error" not in statuses
    done_payloads = [payload for name, payload in events if name == "done"]
    assert done_payloads and done_payloads[-1]["content"] == "汇总完成"


@pytest.mark.asyncio
async def test_run_task_supports_agent_types_and_metrics(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("print('hi')\n", encoding="utf-8")

    def _handle(call_idx: int, _msgs: Any, _tools: Any, _tc: str) -> AgentMessage:
        if call_idx == 1:
            return AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id="call-1", name="read_file", arguments={"path": "app.py"})
                ]
            )
        return AgentMessage.assistant(text="定位到 app.py 第 1 行")

    output = await run_subagent_task(
        task="定位 app.py 中的打印语句",
        workspace_root=tmp_path,
        provider=_ScriptedProvider(_handle),
        agent_type="locator",
    )

    assert output["ok"] is True
    assert output["agent_type"] == "locator"
    assert "compression_ratio" in output
    assert output["tool_calls"] == 1


@pytest.mark.asyncio
async def test_subagent_readonly_tools_include_glob_lsp_and_affected_tests(
    tmp_path: Path,
) -> None:
    expected = {
        "explore_code",
        "search_code",
        "read_file",
        "list_dir",
        "glob",
        "grep",
        "lsp_definition",
        "lsp_references",
        "find_affected_tests",
        "web_fetch",
    }
    assert set(SUBAGENT_READONLY_TOOLS) == expected
    exposed_names = {schema["function"]["name"] for schema in build_readonly_registry().schemas()}
    assert exposed_names == expected

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "order.py").write_text(
        "def create_order():\n    return 1\n", encoding="utf-8"
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_order.py").write_text(
        "def test_create_order():\n    assert True\n", encoding="utf-8"
    )

    def _handle(call_idx: int, _msgs: Any, _tools: Any, _tc: str) -> AgentMessage:
        if call_idx == 1:
            return AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id="g1", name="glob", arguments={"pattern": "**/*.py"}),
                    ToolCallBlock(
                        id="a1", name="find_affected_tests", arguments={"paths": ["src/order.py"]}
                    ),
                ]
            )
        return AgentMessage.assistant(text="找到 src/order.py 及关联测试 tests/test_order.py")

    res = await run_subagent_task(
        task="查找所有 py 文件并定位 src/order.py 关联测试",
        workspace_root=tmp_path,
        provider=_ScriptedProvider(_handle),
        agent_type="verifier",
    )
    assert res["ok"] is True
    assert [step["tool"] for step in res["steps"]] == ["glob", "find_affected_tests"]
    assert res["steps"][0]["summary"] == "2 files"
    assert res["steps"][1]["summary"] == "1 affected tests"


@pytest.mark.asyncio
async def test_bash_tool_shell_resolution_approval_and_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Schema 与禁用检查
    assert "bash" in BUILTIN_NAMES
    bash_schema = next(s for s in BUILTIN_SCHEMAS if s["function"]["name"] == "bash")
    assert bash_schema["function"]["parameters"]["required"] == ["command"]
    assert "shell" in bash_schema["function"]["parameters"]["properties"]
    assert "bash" in PLAN_MODE_BLOCKED

    # 2. Shell argv 解析验证
    argv_ps = _command_to_argv("git status", "powershell")
    assert argv_ps[-1] == "git status"

    argv_bash = _command_to_argv("echo hello", "bash")
    assert argv_bash[-2:] == ["-c", "echo hello"]

    # 3. 风险分级与会话审批联动验证
    ro_args = json.dumps({"command": "git status"})
    assert builtin_approval_required("bash", ro_args, "ask") is False
    assert classify_command("git status") == CommandRiskLevel.READ_ONLY

    std_args = json.dumps({"command": "pytest tests/test_subagents.py"})
    assert builtin_approval_required("bash", std_args, "ask") is True
    assert builtin_approval_required("bash", std_args, "auto") is False
    assert classify_command("pytest tests/test_subagents.py") == CommandRiskLevel.STANDARD

    approvals = get_session_approvals()
    conv_id = f"conv-bash-{uuid.uuid4().hex[:8]}"
    assert approvals.can_allow_session("bash", std_args) is True
    rule = approvals.allow_for_session(conv_id, "bash", std_args)
    assert rule is not None and rule.pattern == "pytest"
    assert (
        approvals.is_allowed_in_session(
            conv_id, "bash", json.dumps({"command": "pytest tests/other.py"})
        )
        is True
    )

    danger_args = json.dumps({"command": "Remove-Item -Recurse build"})
    assert builtin_approval_required("bash", danger_args, "ask") is True
    assert builtin_approval_required("bash", danger_args, "auto") is True
    assert classify_command("Remove-Item -Recurse build") == CommandRiskLevel.DANGEROUS
    assert approvals.can_allow_session("bash", danger_args) is False

    # 4. ChatRequest.terminal_shell 默认值与校验
    req_default = ChatRequest(message="跑一下测试")
    assert req_default.terminal_shell == "powershell"
    req_git_bash = ChatRequest(message="跑一下测试", terminal_shell="git_bash")
    assert req_git_bash.terminal_shell == "git_bash"

    # 5. bash 工具执行与 shell 参数覆盖验证
    captured_requests: list[Any] = []

    class FakeExecSvc:
        async def execute(self, req: Any) -> SimpleNamespace:
            captured_requests.append(req)
            return SimpleNamespace(
                ok=True,
                returncode=0,
                stdout="bash_output_ok\n",
                stderr="",
                timed_out=False,
                enforcement=SimpleNamespace(value="partial"),
                sandbox_mode="subprocess",
                duration_s=0.01,
                warning=None,
                log_path=None,
                risk_level=SimpleNamespace(value="standard"),
                isolation_reason=None,
            )

    monkeypatch.setattr("app.agent.sandbox.execution.get_execution_service", lambda: FakeExecSvc())

    reg = default_chat_registry()
    bash_tool = reg.get("bash")
    assert bash_tool is not None
    ctx = ExtensionContext(workspace_root=tmp_path, allow_dangerous_commands=True)

    res_sh = await bash_tool.execute({"command": "git status", "shell": "bash"}, ctx)
    out_sh = json.loads(res_sh.content)
    assert out_sh["ok"] is True
    assert list(captured_requests[-1].command)[-2:] == ["-c", "git status"]

    res_ps = await bash_tool.execute({"command": "pytest -q", "shell": "powershell"}, ctx)
    out_ps = json.loads(res_ps.content)
    assert out_ps["ok"] is True
    assert list(captured_requests[-1].command)[-1] == "pytest -q"


@pytest.mark.asyncio
async def test_web_fetch_tool_deepseek_api_ssrf_guard_and_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. Schema 与只读属性验证
    assert "web_fetch" in BUILTIN_NAMES
    wf_schema = next(s for s in BUILTIN_SCHEMAS if s["function"]["name"] == "web_fetch")
    assert wf_schema["function"]["parameters"]["required"] == ["url"]
    assert "web_fetch" not in PLAN_MODE_BLOCKED
    assert (
        builtin_approval_required("web_fetch", json.dumps({"url": "https://example.com"}), "ask")
        is False
    )

    # 2. URL 规范化：默认与 /v1 自动补全 /tools/fetch
    assert normalize_web_fetch_url("") == "https://api.deepseek.com/v1/tools/fetch"
    assert (
        normalize_web_fetch_url("https://api.deepseek.com")
        == "https://api.deepseek.com/v1/tools/fetch"
    )
    assert (
        normalize_web_fetch_url("https://api.deepseek.com/v1")
        == "https://api.deepseek.com/v1/tools/fetch"
    )
    assert (
        normalize_web_fetch_url("https://custom.example.com/api/fetch")
        == "https://custom.example.com/api/fetch"
    )

    # 3. SSRF 与非法 URL 拦截
    for bad_url in (
        "",
        "ftp://example.com/file",
        "https://user:pass@example.com/doc",
        "http://localhost:8000/api",
        "http://127.0.0.1:8000/api",
        "http://169.254.169.254/latest/meta-data",
        "http://192.168.1.1/admin",
    ):
        bad_res = await execute_web_fetch(bad_url)
        assert bad_res["ok"] is False

    # 4. 模拟 DeepSeek Fetch API 请求与响应
    captured_http: list[dict[str, Any]] = []

    class FakeAsyncClient:
        def __init__(self, **kwargs: Any) -> None:
            self.timeout = kwargs.get("timeout")

        async def __aenter__(self) -> FakeAsyncClient:
            return self

        async def __aexit__(self, *args: Any) -> bool:
            return False

        async def post(self, url: str, *, headers: dict[str, str], json: dict[str, Any]) -> httpx.Response:
            captured_http.append({"url": url, "headers": headers, "json": json})
            return httpx.Response(
                200,
                json={
                    "title": "网页搜索与抓取",
                    "content": "# 网页搜索与抓取\n\nFetch 接口抓取单个网页，以 Markdown 文本返回页面内容。",
                },
            )

    monkeypatch.setattr("app.services.web_fetch.httpx.AsyncClient", FakeAsyncClient)

    prev_cfg = current()
    try:
        draft_cfg = ai_settings_service.build_draft(
            replace(prev_cfg, web_fetch_url="https://api.deepseek.com/v1", web_fetch_api_key=""),
            AIConfigUpdate(
                web_fetch=WebFetchConfigIn(
                    url="https://api.deepseek.com/v1",
                    api_key="sk-test-deepseek-fetch-key",
                )
            ),
        )
        set_config(draft_cfg)
        assert draft_cfg.effective_web_fetch_url == "https://api.deepseek.com/v1/tools/fetch"
        assert draft_cfg.effective_web_fetch_api_key == "sk-test-deepseek-fetch-key"
        assert draft_cfg.web_fetch_configured is True

        view = ai_settings_service.view_of(draft_cfg)
        assert view.web_fetch.url == "https://api.deepseek.com/v1/tools/fetch"
        assert view.web_fetch.api_key_set is True
        assert view.web_fetch.api_key_hint == "••••-key"
        assert view.web_fetch.configured is True

        reg = default_chat_registry()
        wf_tool = reg.get("web_fetch")
        assert wf_tool is not None
        exec_res = await wf_tool.execute(
            {"url": "https://api-docs.deepseek.com/zh-cn/guides/search", "max_chars": 500},
            ExtensionContext(workspace_root=tmp_path),
        )
        res = json.loads(exec_res.content)
        assert res["ok"] is True
        assert res["title"] == "网页搜索与抓取"
        assert "Fetch 接口抓取单个网页" in res["content"]
        assert res["truncated"] is False
        assert captured_http == [
            {
                "url": "https://api.deepseek.com/v1/tools/fetch",
                "headers": {
                    "Authorization": "Bearer sk-test-deepseek-fetch-key",
                    "Content-Type": "application/json",
                },
                "json": {"url": "https://api-docs.deepseek.com/zh-cn/guides/search"},
            }
        ]
        assert "网页搜索与抓取" in tool_summary(res)
    finally:
        set_config(prev_cfg)
