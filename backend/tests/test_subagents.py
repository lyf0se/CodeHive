# ruff: noqa: E402
from __future__ import annotations

import pytest

pytest.skip('基线验收测试：待 M2-M4 对应扩展迁回后解除跳过', allow_module_level=True)


import json
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from app.ai.gateway import ToolCall, ToolLLMResult
from app.agents.subagents import run_task
from app.core.config import settings
from app.services.chat_service import (
    PreparedChat,
    _allowed_tool_names,
    _chat_tool_set,
    _run_tool_loop,
)


class FakeGateway:
    """第一轮请求 read_file，第二轮给出结论。"""

    def __init__(self, path: str) -> None:
        self.path = path
        self.calls = 0

    async def complete_with_tools(self, messages, tools, **kwargs) -> ToolLLMResult:
        self.calls += 1
        if self.calls == 1:
            return ToolLLMResult(
                content="",
                tool_calls=[
                    ToolCall(
                        id="call-1",
                        name="read_file",
                        arguments=json.dumps({"path": self.path}),
                    )
                ],
            )
        return ToolLLMResult(content="结论：文件只有一行。")

    async def complete(self, messages, **kwargs) -> SimpleNamespace:
        return SimpleNamespace(content="兜底结论")


@pytest.mark.asyncio
async def test_run_task_returns_subagent_conclusion(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("print('hi')\n", encoding="utf-8")

    result = await run_task(
        FakeGateway("app.py"),
        root=tmp_path,
        index_job_id=None,
        prompt="看看 app.py",
        description="读取文件",
    )

    assert result.ok
    assert result.content == "结论：文件只有一行。"
    assert result.rounds == 2
    assert result.steps == [{"tool": "read_file", "summary": "1-1 of 1"}]


@pytest.mark.asyncio
async def test_run_task_rejects_tools_outside_the_readonly_set(tmp_path: Path) -> None:
    class EscapingGateway(FakeGateway):
        async def complete_with_tools(self, messages, tools, **kwargs) -> ToolLLMResult:
            self.calls += 1
            if self.calls == 1:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(id="c1", name="remember", arguments=json.dumps({"text": "x"}))
                    ],
                )
            return ToolLLMResult(content="已忽略")

    result = await run_task(
        EscapingGateway("app.py"),
        root=tmp_path,
        index_job_id=None,
        prompt="记住",
    )

    assert result.ok
    assert result.steps[0]["tool"] == "remember"
    assert "not available" in result.steps[0]["summary"] or result.steps[0]["summary"] == "failed"


def test_allowed_tool_names_maps_claude_names() -> None:
    assert _allowed_tool_names([]) is None
    names = _allowed_tool_names(["Read", "Grep", "Task"])

    assert names == {"read_file", "grep", "run_subagent"}


@pytest.mark.asyncio
async def test_chat_tool_set_filters_by_skill_permissions(monkeypatch, tmp_path) -> None:
    from app.mcp import registry as mcp_registry

    async def no_mcp(root):
        return [], {}

    monkeypatch.setattr(mcp_registry, "chat_tools", no_mcp)

    tools, mapping = await _chat_tool_set(tmp_path, ["Read"])
    names = {schema["function"]["name"] for schema in tools}

    assert names == {"read_file", "ask_user", "todo_write"}
    assert mapping == {}

    full, _ = await _chat_tool_set(tmp_path, [])
    full_names = {schema["function"]["name"] for schema in full}

    assert {"search_code", "read_file", "list_dir", "run_subagent"} <= full_names


@pytest.mark.asyncio
async def test_chat_tool_set_hides_v2_memory_tools_when_disabled(monkeypatch, tmp_path) -> None:
    from app.core.config import settings
    from app.mcp import registry as mcp_registry

    async def no_mcp(root):
        return [], {}

    monkeypatch.setattr(mcp_registry, "chat_tools", no_mcp)
    monkeypatch.setattr(settings, "memory_v2_enabled", False)

    tools, _ = await _chat_tool_set(tmp_path, [])
    names = {schema["function"]["name"] for schema in tools}

    assert "search_memory" not in names
    assert "get_memory" not in names
    assert "remember" in names


def test_tool_summary_reports_content_size() -> None:
    from app.agents.chat_tools import tool_summary

    assert tool_summary({"ok": True, "content": "abc"}) == "3 chars"
    assert tool_summary({"ok": False, "error": "boom"}) == "boom"


@pytest.mark.asyncio
async def test_tool_loop_forces_a_final_answer_after_max_rounds(tmp_path: Path) -> None:
    (tmp_path / "a.py").write_text("x = 1\n", encoding="utf-8")

    class LoopingGateway:
        def __init__(self) -> None:
            self.rounds = 0

        async def complete_with_tools(self, messages, tools, tool_choice="auto", **kwargs):
            if tool_choice == "none":
                return ToolLLMResult(content="最终回答")
            self.rounds += 1
            return ToolLLMResult(
                content="",
                tool_calls=[
                    ToolCall(
                        id=f"c{self.rounds}",
                        name="list_dir",
                        arguments=json.dumps({"path": "."}),
                    )
                ],
            )

    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[{"role": "user", "content": "?"}],
        injection_warnings=[],
        root=str(tmp_path),
    )
    tools = [
        {
            "type": "function",
            "function": {"name": "list_dir", "parameters": {"type": "object"}},
        }
    ]

    events = [
        event
        async for event in _run_tool_loop(
            LoopingGateway(), prepared.messages, tools, {}, prepared, []
        )
    ]

    assert prepared.tool_answer == "最终回答"
    assert [payload["status"] for name, payload in events if name == "step"].count(
        "done"
    ) == settings.agent_max_tool_rounds


@pytest.mark.asyncio
async def test_tool_loop_keeps_content_when_model_answers_without_tools(
    tmp_path: Path,
) -> None:
    class AnsweringGateway:
        async def complete_with_tools(self, messages, tools, **kwargs):
            return ToolLLMResult(content="直接回答")

    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[{"role": "user", "content": "?"}],
        injection_warnings=[],
        root=str(tmp_path),
    )

    _ = [
        event
        async for event in _run_tool_loop(
            AnsweringGateway(), prepared.messages, [], {}, prepared, []
        )
    ]

    assert prepared.tool_answer == "直接回答"


@pytest.mark.asyncio
async def test_tool_loop_dispatches_subagent_calls(tmp_path: Path, monkeypatch) -> None:
    from app.agents import subagents as subagent_module

    async def fake_run_task(gateway, **kwargs):
        return subagent_module.SubagentResult(
            ok=True,
            description=kwargs.get("description", ""),
            content="子代理结论",
            rounds=2,
            steps=[{"tool": "read_file", "summary": "1-1 of 1"}],
        )

    monkeypatch.setattr(subagent_module, "run_task", fake_run_task)

    class SubagentGateway:
        def __init__(self) -> None:
            self.rounds = 0

        async def complete_with_tools(self, messages, tools, tool_choice="auto", **kwargs):
            self.rounds += 1
            if self.rounds == 1:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="sub-1",
                            name="run_subagent",
                            arguments=json.dumps(
                                {"description": "核对模块", "prompt": "各自负责什么"}
                            ),
                        )
                    ],
                )
            return ToolLLMResult(content="汇总完成")

    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[{"role": "user", "content": "?"}],
        injection_warnings=[],
        root=str(tmp_path),
    )

    events = [
        event
        async for event in _run_tool_loop(
            SubagentGateway(),
            prepared.messages,
            [{"type": "function", "function": {"name": "run_subagent"}}],
            {},
            prepared,
            [],
        )
    ]

    statuses = [payload["status"] for name, payload in events if name == "step"]
    assert "error" not in statuses
    assert prepared.tool_answer == "汇总完成"


@pytest.mark.asyncio
async def test_run_task_supports_agent_types_and_metrics(tmp_path: Path) -> None:
    (tmp_path / "app.py").write_text("print('hi')\n", encoding="utf-8")

    result = await run_task(
        FakeGateway("app.py"),
        root=tmp_path,
        index_job_id=None,
        prompt="定位 app.py 中的打印语句",
        description="定位代码",
        agent_type="locator",
    )

    assert result.ok
    assert result.agent_type == "locator"
    output = result.as_tool_output()
    assert output["agent_type"] == "locator"
    assert "metrics" in output
    assert "compression_ratio" in output["metrics"]


@pytest.mark.asyncio
async def test_subagent_readonly_tools_include_glob_lsp_and_affected_tests(tmp_path: Path) -> None:
    from app.agents.subagents import READONLY_TOOLS, _tools

    expected = {
        "explore_code",
        "search_code",
        "read_file",
        "list_dir",
        "grep",
        "glob",
        "lsp_definition",
        "lsp_references",
        "find_affected_tests",
        "web_fetch",
    }
    assert set(READONLY_TOOLS) == expected
    exposed_names = {schema["function"]["name"] for schema in _tools()}
    assert exposed_names == expected

    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "order.py").write_text(
        "def create_order():\n    return 1\n", encoding="utf-8"
    )
    (tmp_path / "tests").mkdir()
    (tmp_path / "tests" / "test_order.py").write_text(
        "def test_create_order():\n    assert True\n", encoding="utf-8"
    )

    class MultiReadonlyGateway:
        def __init__(self) -> None:
            self.calls = 0

        async def complete_with_tools(self, messages, tools, **kwargs) -> ToolLLMResult:
            self.calls += 1
            if self.calls == 1:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="g1",
                            name="glob",
                            arguments=json.dumps({"pattern": "**/*.py"}),
                        ),
                        ToolCall(
                            id="a1",
                            name="find_affected_tests",
                            arguments=json.dumps({"paths": ["src/order.py"]}),
                        ),
                    ],
                )
            return ToolLLMResult(content="找到 src/order.py 及关联测试 tests/test_order.py")

    res = await run_task(
        MultiReadonlyGateway(),  # type: ignore[arg-type]
        root=tmp_path,
        index_job_id=None,
        prompt="查找所有 py 文件并定位 src/order.py 关联测试",
        description="只读工具补齐验证",
        agent_type="verifier",
    )
    assert res.ok is True
    assert [step["tool"] for step in res.steps] == ["glob", "find_affected_tests"]
    assert res.steps[0]["summary"] == "2 files"
    assert res.steps[1]["summary"] == "1 affected tests"


@pytest.mark.asyncio
async def test_pwsh_tool_shell_resolution_approval_and_execution(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from app.agents.approval_session import get_session_approvals
    from app.agents.chat_tools import (
        BUILTIN_NAMES,
        BUILTIN_SCHEMAS,
        normalize_terminal_shell,
        resolve_terminal_shell_argv,
        run_builtin,
    )
    from app.schemas.chat import ChatRequest
    from app.services.chat.tools import (
        PLAN_MODE_BLOCKED,
        TOOL_ALIASES,
        _builtin_approval_required,
        _resolve_approval_risk_level,
    )

    # 1. Schema 与别名注册验证
    assert "pwsh" in BUILTIN_NAMES
    pwsh_schema = next(s for s in BUILTIN_SCHEMAS if s["function"]["name"] == "pwsh")
    assert pwsh_schema["function"]["parameters"]["required"] == ["command"]
    assert "shell" in pwsh_schema["function"]["parameters"]["properties"]
    assert TOOL_ALIASES["pwsh"] == "pwsh"
    assert TOOL_ALIASES["powershell"] == "pwsh"
    assert TOOL_ALIASES["git_bash"] == "pwsh"
    assert TOOL_ALIASES["cmd"] == "pwsh"
    assert "pwsh" in PLAN_MODE_BLOCKED

    # 2. Shell 归一化与 argv 解析验证
    assert normalize_terminal_shell(None) == "powershell"
    assert normalize_terminal_shell("PowerShell") == "powershell"
    assert normalize_terminal_shell("pwsh") == "pwsh"
    assert normalize_terminal_shell("git-bash") == "git_bash"
    assert normalize_terminal_shell("cmd.exe") == "cmd"
    with pytest.raises(ValueError, match="unsupported shell"):
        normalize_terminal_shell("fish_unknown")

    argv_ps, shell_ps = resolve_terminal_shell_argv("git status", "powershell")
    assert shell_ps == "powershell"
    assert argv_ps[-1] == "git status"

    argv_bash, shell_bash = resolve_terminal_shell_argv("echo hello", "bash")
    assert shell_bash == "bash"
    assert argv_bash[-2:] == ["-c", "echo hello"]

    argv_git_bash, shell_git_bash = resolve_terminal_shell_argv("echo git_bash_ok", "git_bash")
    assert shell_git_bash == "git_bash"
    assert argv_git_bash[-2:] == ["-c", "echo git_bash_ok"]

    # 3. 风险分级与会话审批联动验证
    # 只读命令在 ask/auto 下均免批
    assert _builtin_approval_required("pwsh", json.dumps({"command": "git status"}), "ask") is False
    assert (
        _resolve_approval_risk_level("pwsh", json.dumps({"command": "git status"})) == "read_only"
    )
    # 常规命令在 ask 下需审批、auto 下免批，且支持会话级命令前缀白名单
    std_args = json.dumps({"command": "pytest tests/test_subagents.py"})
    assert _builtin_approval_required("pwsh", std_args, "ask") is True
    assert _builtin_approval_required("pwsh", std_args, "auto") is False
    assert _resolve_approval_risk_level("pwsh", std_args) == "standard"

    approvals = get_session_approvals()
    conv_id = f"conv-pwsh-{uuid.uuid4().hex[:8]}"
    assert approvals.can_allow_session("pwsh", std_args) is True
    rule = approvals.allow_for_session(conv_id, "pwsh", std_args)
    assert rule is not None and rule.pattern == "pytest"
    assert (
        approvals.is_allowed_in_session(
            conv_id, "pwsh", json.dumps({"command": "pytest tests/other.py"})
        )
        is True
    )

    # 危险命令在 ask/auto 下均强制审批且绝不可加入会话白名单
    danger_args = json.dumps({"command": "Remove-Item -Recurse build"})
    assert _builtin_approval_required("pwsh", danger_args, "ask") is True
    assert _builtin_approval_required("pwsh", danger_args, "auto") is True
    assert _resolve_approval_risk_level("pwsh", danger_args) == "dangerous"
    assert approvals.can_allow_session("pwsh", danger_args) is False

    # 4. ChatRequest.terminal_shell 默认值与校验
    req_default = ChatRequest(message="跑一下测试")
    assert req_default.terminal_shell == "powershell"
    req_git_bash = ChatRequest(message="跑一下测试", terminal_shell="git_bash")
    assert req_git_bash.terminal_shell == "git_bash"

    # 5. run_builtin("pwsh") 透传默认 terminal_shell 及参数显式覆盖验证
    captured_requests = []

    class FakeExecSvc:
        async def execute(self, req):
            captured_requests.append(req)
            return SimpleNamespace(
                ok=True,
                returncode=0,
                stdout="pwsh_output_ok\n",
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

    # 使用会话传入的 terminal_shell="bash" 执行只读 git status
    out_ro, _ = await run_builtin(
        "pwsh",
        {"command": "git status"},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
        terminal_shell="bash",
    )
    assert out_ro["ok"] is True
    assert out_ro["shell"] == "bash"
    assert out_ro["risk_level"] == "read_only"
    assert list(captured_requests[-1].command)[-2:] == ["-c", "git status"]

    # 参数显式传 shell="powershell" 覆盖会话默认 terminal_shell="bash"
    out_override, _ = await run_builtin(
        "pwsh",
        {"command": "pytest -q", "shell": "powershell"},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
        terminal_shell="bash",
    )
    assert out_override["ok"] is True
    assert out_override["shell"] == "powershell"
    assert out_override["risk_level"] == "standard"
    assert list(captured_requests[-1].command)[-1] == "pytest -q"


@pytest.mark.asyncio
async def test_web_fetch_tool_deepseek_api_ssrf_guard_and_settings(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    import httpx

    from app.agents.chat_tools import (
        BUILTIN_NAMES,
        BUILTIN_SCHEMAS,
        execute_web_fetch,
        run_builtin,
        tool_summary,
    )
    from app.ai.runtime import current, normalize_web_fetch_url, set_config
    from app.schemas.ai import AIConfigUpdate, WebFetchConfigIn
    from app.services import ai_settings_service
    from app.services.chat.tools import (
        PLAN_MODE_BLOCKED,
        TOOL_ALIASES,
        _builtin_approval_required,
    )

    # 1. Schema 与只读属性验证
    assert "web_fetch" in BUILTIN_NAMES
    wf_schema = next(s for s in BUILTIN_SCHEMAS if s["function"]["name"] == "web_fetch")
    assert wf_schema["function"]["parameters"]["required"] == ["url"]
    assert TOOL_ALIASES["web_fetch"] == "web_fetch"
    assert TOOL_ALIASES["webfetch"] == "web_fetch"
    assert TOOL_ALIASES["fetch_url"] == "web_fetch"
    assert TOOL_ALIASES["read_url"] == "web_fetch"
    assert "web_fetch" not in PLAN_MODE_BLOCKED
    assert (
        _builtin_approval_required("web_fetch", json.dumps({"url": "https://example.com"}), "ask")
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

    # 4. 模拟 DeepSeek Fetch API（POST https://api.deepseek.com/v1/tools/fetch）请求与响应
    captured_http: list[dict] = []

    class FakeAsyncClient:
        def __init__(self, **kwargs) -> None:
            self.timeout = kwargs.get("timeout")

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url: str, *, headers: dict, json: dict):
            captured_http.append({"url": url, "headers": headers, "json": json})
            return httpx.Response(
                200,
                json={
                    "title": "网页搜索与抓取",
                    "content": "# 网页搜索与抓取\n\nFetch 接口抓取单个网页，以 Markdown 文本返回页面内容。",
                },
            )

    monkeypatch.setattr("app.agents.chat_tools.httpx.AsyncClient", FakeAsyncClient)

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

        res, cits = await run_builtin(
            "web_fetch",
            {"url": "https://api-docs.deepseek.com/zh-cn/guides/search", "max_chars": 500},
            db=None,  # type: ignore[arg-type]
            index_job_id=None,
            root=tmp_path,
        )
        assert cits == []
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
