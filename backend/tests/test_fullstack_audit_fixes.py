"""全栈代码审查多波次修复专项回归测试套件。"""

from __future__ import annotations

import json
import uuid
from dataclasses import replace
from pathlib import Path

import pytest

pytestmark = pytest.mark.asyncio(loop_scope="session")


def test_hydrate_session_images_backfills_empty_data_reference(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """历史会话树中仅存 attachment_id 且 data 为空的图片块必须能被正确回填 Base64。"""
    from app.agent.bridge.chat_adapter import _hydrate_session_images
    from app.ai.types import AgentMessage, ImageBlock

    monkeypatch.setattr(
        "app.services.chat.attachments.load_image_block",
        lambda _ws_id, item: ImageBlock(
            mime_type="image/png",
            data=f"base64-for-{item['id']}",
            name=str(item.get("name") or "shot.png"),
            attachment_id=str(item["id"]),
        ),
    )

    msg = AgentMessage(
        role="user",
        blocks=[
            ImageBlock(mime_type="image/png", data="", name="shot.png", attachment_id="att-99")
        ],
    )
    hydrated = _hydrate_session_images([msg], workspace_id=uuid.uuid4())
    imgs = hydrated[0].images()
    assert len(imgs) == 1
    assert imgs[0].data == "base64-for-att-99"
    assert imgs[0].attachment_id == "att-99"


def test_anthropic_thinking_budget_does_not_exceed_clamped_max_tokens() -> None:
    """Anthropic 非 adaptive 思考预算须收敛在已裁剪 max_tokens 内且保持下限 1024。"""
    from app.ai.capabilities import resolve_capabilities
    from app.ai.runtime import env_config
    from app.ai.stream import _resolve_thinking_budget, build_wire_request

    cfg = replace(
        env_config(),
        llm_provider="custom",
        llm_base_url="https://example.test",
        llm_model="claude-3-7-sonnet",
        llm_protocol="anthropic",
        llm_api_key="sk-test",
        thinking_budgets={"high": 400},
    )
    assert _resolve_thinking_budget(cfg, "high") == 1024

    caps = resolve_capabilities("claude-3-7-sonnet", protocol="anthropic", provider="custom")
    # 传入紧凑的 max_tokens=1536：有效空间为 1536 - 256 = 1280 >= 1024，不得反向撑大 max_tokens。
    _, _, payload_tight = build_wire_request(
        protocol="anthropic",
        config=cfg,
        model="claude-3-7-sonnet",
        messages=[],
        system_prompt="sys",
        max_tokens=1536,
        capabilities=caps,
        thinking_level="high",
    )
    assert payload_tight["max_tokens"] == 1536
    assert payload_tight["thinking"] == {"type": "enabled", "budget_tokens": 1024}

    # 剩余空间不足 1024 时省略 thinking，避免触发上游 400 校验错误。
    _, _, payload_tiny = build_wire_request(
        protocol="anthropic",
        config=cfg,
        model="claude-3-7-sonnet",
        messages=[],
        system_prompt="sys",
        max_tokens=1000,
        capabilities=caps,
        thinking_level="high",
    )
    assert payload_tiny["max_tokens"] == 1000
    assert "thinking" not in payload_tiny


def test_responses_non_stream_prefers_output_array_without_doubling() -> None:
    """Responses 非流式响应应优先从 output[] 解析文本，不与顶层 output_text 重复拼接。"""
    from app.ai.protocols import parse_response

    payload = {
        "output_text": "hello world",
        "output": [
            {
                "type": "message",
                "content": [{"type": "output_text", "text": "hello world"}],
            }
        ],
        "usage": {"input_tokens": 10, "output_tokens": 2},
    }
    parsed = parse_response("responses", payload)
    assert parsed.content == "hello world"


async def test_security_input_redirect_quote_bypass_and_apply_patch_read_lock(
    tmp_path: Path,
) -> None:
    """校验 < 输入重定向、Windows 引号包装器绕过拦截以及 apply_patch 读前锁。"""
    from app.agent.extensions.api import ExtensionAPI, ExtensionContext
    from app.agent.extensions.builtin.approval import (
        _has_unsafe_shell_constructs,
        _split_command_tokens,
    )
    from app.agent.extensions.builtin.guard_ext import GuardExtension
    from app.agent.sandbox.execution import CommandRiskLevel, classify_command
    from app.agent.tools.base import ToolRegistry
    from app.ai.types import ToolCallBlock

    # 1. 输入重定向 < 不受空格分隔限制，必须判为 DANGEROUS
    assert classify_command("cat<secret.txt") == CommandRiskLevel.DANGEROUS

    # 2. Windows 成对引号包装 '"sh" -c ls' 不得绕过 _SHELL_WRAPPERS
    tokens = _split_command_tokens('"sh" -c "echo hi"')
    assert tokens is not None
    assert _has_unsafe_shell_constructs('"sh" -c "echo hi"', tokens) is True

    # 3. apply_patch 改写未读取的已存在文件必须触发读前锁拦截
    target = tmp_path / "existing.py"
    target.write_text("a = 1\n", encoding="utf-8", newline="")
    api = ExtensionAPI(ToolRegistry())
    GuardExtension().setup(api)
    hook = api.handlers_for("tool_call")[0][1]
    ctx = ExtensionContext(
        workspace_root=tmp_path, conversation_id="conv-patch-lock", approval_mode="auto"
    )
    patch_body = "*** Begin Patch\n*** Update File: existing.py\n@@\n-a = 1\n+a = 2\n*** End Patch"
    decision = await hook(
        ToolCallBlock(id="call-1", name="apply_patch", arguments={"patch": patch_body}),
        ctx,
    )
    assert decision.block is True
    assert "read_file" in decision.reason


def test_load_mentions_blocks_sensitive_and_trusted_paths(tmp_path: Path) -> None:
    """@file 路径提及必须阻断子目录 .env、穿越 .git 与 .codehive/TRUSTED。"""
    from app.skills.commands import load_mentions

    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / ".env").write_text("SECRET=xyz\n", encoding="utf-8")
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config.bak").write_text("[core]\n", encoding="utf-8")
    (tmp_path / ".codehive").mkdir()
    (tmp_path / ".codehive" / "TRUSTED").write_text("1\n", encoding="utf-8")

    mentions = load_mentions(
        tmp_path,
        "检查 @backend/.env 和 @a/../.env 以及 @a/../.git/config.bak 和 @.codehive/TRUSTED",
    )
    assert mentions == []


def test_checkpoint_id_traversal_blocked_and_atomic_write(tmp_path: Path) -> None:
    """检查点文件路径解析拒绝目录穿越，且原子写盘不残留临时文件。"""
    from app.services.checkpoint_service import _resolve_checkpoint_file, _write_checkpoint_json

    with pytest.raises(ValueError):
        _resolve_checkpoint_file(tmp_path, "conv-1", "../escape")
    with pytest.raises(ValueError):
        _resolve_checkpoint_file(tmp_path, "conv-1", "sub/cp-1")

    cp_file = _resolve_checkpoint_file(tmp_path, "conv-1", "cp-turn-abc123")
    _write_checkpoint_json(cp_file, {"id": "cp-turn-abc123", "files": []})
    assert cp_file.is_file()
    leftovers = [p for p in cp_file.parent.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []
    assert json.loads(cp_file.read_text(encoding="utf-8"))["id"] == "cp-turn-abc123"


def test_session_store_corrupt_lines_and_branch_cursor_persistence(tmp_path: Path) -> None:
    """JSONL 会话存储遇到坏字段行可平滑跳过，branch() 分支游标重开后可准确恢复。"""
    from app.agent.session.store import JsonlSessionStore
    from app.ai.types import AgentMessage

    sess_path = tmp_path / "sess.jsonl"
    store = JsonlSessionStore(sess_path, session_id="s-audit")
    e1 = store.append_message(AgentMessage.user("u1"))
    e2 = store.append_message(AgentMessage.assistant(text="a1"))
    assert store.tree.leaf_id == e2.id

    # 切回 e1 分支后往文件追加损坏字段行与非 JSON 行，再重新加载验证游标与容错。
    store.branch(e1.id)
    with sess_path.open("a", encoding="utf-8", newline="\n") as fp:
        fp.write('{"id": "", "kind": "message"}\n')
        fp.write('{"id": "bad-1", "seq": "not-an-int", "kind": "message"}\n')
        fp.write("not-json-at-all\n")

    reloaded = JsonlSessionStore(sess_path, session_id="s-audit")
    assert reloaded.tree.leaf_id == e1.id
    rebuilt = reloaded.tree.build_messages()
    assert [m.text_content() for m in rebuilt] == ["u1"]


def test_skills_registry_user_priority_bom_and_multiline_yaml(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """用户级 .codehive 优先于 .agents，且 frontmatter 兼容 BOM 与 YAML 多行列表。"""
    from app.skills.registry import discover_skills

    home_dir = tmp_path / "home"
    ch_skill = home_dir / ".codehive" / "skills" / "audit-demo"
    ag_skill = home_dir / ".agents" / "skills" / "audit-demo"
    ch_skill.mkdir(parents=True)
    ag_skill.mkdir(parents=True)

    (ch_skill / "SKILL.md").write_bytes(
        (
            "\ufeff---\n"
            "name: audit-demo\n"
            "description: from codehive\n"
            "allowed-tools:\n"
            "  - Read\n"
            "  - Grep\n"
            "---\n"
            "Body\n"
        ).encode("utf-8")
    )
    (ag_skill / "SKILL.md").write_text(
        "---\nname: audit-demo\ndescription: from agents\n---\nOther\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home_dir))
    ws = tmp_path / "ws"
    ws.mkdir()
    found = {s.name: s for s in discover_skills(ws)}
    assert "audit-demo" in found
    assert found["audit-demo"].description == "from codehive"
    assert found["audit-demo"].allowed_tools == ["Read", "Grep"]


def test_git_service_numstat_rename_and_filters_internal_codehive(tmp_path: Path) -> None:
    """_parse_numstat 正确展开大括号重命名后缀，工作区快照过滤 .codehive/ 内部文件。"""
    from app.services.git_service import _parse_numstat, _parse_worktree_status

    numstat = "5\t2\tsrc/{old => new}/mod.py\n3\t1\ta.py => b.py\n"
    parsed = _parse_numstat(numstat)
    assert parsed["src/new/mod.py"] == (5, 2)
    assert parsed["b.py"] == (3, 1)

    porcelain_z = " M .codehive/sessions/abc.jsonl\0 M src/main.py\0"
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "main.py").write_text("x = 1\n", encoding="utf-8")
    snapshot_files = _parse_worktree_status(tmp_path, porcelain_z)
    assert ".codehive/sessions/abc.jsonl" not in snapshot_files
    assert "src/main.py" in snapshot_files


async def test_core_tools_limits_new_string_and_patch_crlf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """校验核心读文件体积上限、edit_file new_string 必传校验与统一 diff 保留 CRLF。"""
    from app.agent.extensions.api import ExtensionContext
    from app.agent.tools import core_tools
    from app.kb.patch import apply_patch

    ctx = ExtensionContext(workspace_root=tmp_path)

    # 1. 超大文件拒绝一次性读入
    big = tmp_path / "big.txt"
    big.write_text("hello\n", encoding="utf-8")
    monkeypatch.setattr(core_tools, "_MAX_READ_FILE_BYTES", 3)
    res_big = await core_tools._exec_read_file({"path": "big.txt"}, ctx)
    assert res_big.is_error is True
    assert "too large" in res_big.content

    # 2. edit_file 缺少 new_string 报错，而空字符串 "" 允许删除匹配文本
    target = tmp_path / "edit.txt"
    target.write_text("foo bar\n", encoding="utf-8", newline="")
    res_missing = await core_tools._exec_edit_file({"path": "edit.txt", "old_string": "bar"}, ctx)
    assert res_missing.is_error is True
    res_del = await core_tools._exec_edit_file(
        {"path": "edit.txt", "old_string": " bar", "new_string": ""}, ctx
    )
    assert res_del.is_error is False
    assert target.read_text(encoding="utf-8") == "foo\n"

    # 3. unified diff 容忍 hunk 内裸空行并保留原 CRLF 行尾
    crlf_file = tmp_path / "crlf.txt"
    crlf_file.write_bytes(b"line1\r\n\r\nline3\r\n")
    diff = "--- a/crlf.txt\n+++ b/crlf.txt\n@@ -1,3 +1,3 @@\n line1\n\n-line3\n+line3_new\n"
    apply_patch(tmp_path, diff)
    assert crlf_file.read_bytes() == b"line1\r\n\r\nline3_new\r\n"


async def test_fetch_provider_models_sub_profile_does_not_leak_primary_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """R2 回归：同供应商多套餐场景，无密钥副套餐同步模型绝不借用激活主套餐的 API Key。"""
    from app.ai import model_directory
    from app.ai.runtime import LLMProfile, env_config

    primary = LLMProfile(
        id="openai-main",
        name="主套餐",
        provider="openai",
        base_url="https://api.openai.com/v1",
        model="gpt-5",
        api_key="sk-primary-secret-key",
    )
    secondary = LLMProfile(
        id="openai-proxy",
        name="第三方副套餐",
        provider="openai",
        base_url="https://proxy.example.invalid/v1",
        model="gpt-5-mini",
        api_key="",
    )
    cfg = replace(
        env_config(),
        llm_profile_id="openai-main",
        llm_provider="openai",
        llm_base_url="https://api.openai.com/v1",
        llm_model="gpt-5",
        llm_api_key="sk-primary-secret-key",
        llm_profiles=(primary, secondary),
    )
    monkeypatch.setattr("app.ai.runtime.current", lambda: cfg)
    monkeypatch.setattr("app.services.ai_settings_service._env_api_key", lambda *_a, **_kw: "")

    seen_auth_headers: list[str] = []

    class _FakeResp:
        status_code = 200
        text = '{"data": []}'

        def json(self) -> dict[str, object]:
            return {"data": [{"id": "gpt-5-mini"}]}

    class _FakeHttpClient:
        async def get(self, url: str, headers: dict[str, str] | None = None) -> _FakeResp:
            seen_auth_headers.append(str((headers or {}).get("Authorization") or ""))
            return _FakeResp()

    monkeypatch.setattr("app.ai.http.get_http_client", lambda: _FakeHttpClient())
    monkeypatch.setattr(model_directory, "get_http_client", lambda: _FakeHttpClient())

    # 1. 预设供应商无密钥副套餐：直接返回内置目录，绝不借用激活主套餐密钥发请求
    res = await model_directory.fetch_provider_models(
        "openai",
        profile_id="openai-proxy",
        base_url="https://proxy.example.invalid/v1",
    )
    assert res["provider_id"] == "openai"
    assert seen_auth_headers == []

    # 2. 自定义副套餐无密钥同样绝不借用主套餐密钥
    await model_directory.fetch_provider_models(
        "custom",
        profile_id="openai-proxy",
        base_url="https://proxy.example.invalid/v1",
    )
    assert all("sk-primary-secret-key" not in h for h in seen_auth_headers)


async def test_multi_hunk_diff_blank_separator_and_star_patch_pure_plus_hunk_crlf(
    tmp_path: Path,
) -> None:
    """R3 回归：多 @@ hunk 间空分隔行不误判，多 hunk star patch 纯 '+' hunk 不覆写整文件并保留 CRLF。"""
    from app.agent.extensions.builtin.kb_tools_ext import _apply_star_patch_files
    from app.kb.patch import apply_patch

    multi = tmp_path / "multi.py"
    multi.write_text("alpha\nbeta\ngamma\ndelta\n", encoding="utf-8", newline="")
    diff = (
        "--- a/multi.py\n"
        "+++ b/multi.py\n"
        "@@ -1,2 +1,2 @@\n"
        "-alpha\n"
        "+ALPHA\n"
        " beta\n"
        "\n"
        "@@ -3,2 +3,2 @@\n"
        " gamma\n"
        "-delta\n"
        "+DELTA\n"
    )
    apply_patch(tmp_path, diff)
    assert multi.read_text(encoding="utf-8") == "ALPHA\nbeta\ngamma\nDELTA\n"

    star_crlf = tmp_path / "star_crlf.txt"
    star_crlf.write_bytes(b"first\r\nsecond\r\n")
    star_patch = (
        "*** Begin Patch\n"
        "*** Update File: star_crlf.txt\n"
        "@@\n"
        "-first\n"
        "+FIRST\n"
        " second\n"
        "@@\n"
        "+appended\n"
        "*** End Patch\n"
    )
    _apply_star_patch_files(tmp_path, star_patch)
    assert star_crlf.read_bytes() == b"FIRST\r\nsecond\r\nappended\r\n"


async def test_chat_stream_concurrent_reservation_and_approve_plan_conflict(
    tmp_path: Path,
    db_session,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H1 回归：并发 chat_stream 在写 DB 前即被原子占位拦下（409），approve_plan 运行中亦直接返回 409。"""
    import asyncio
    from sqlalchemy import func, select
    from starlette.requests import Request
    from app.agent.bridge import session_runner
    from app.api import chat as chat_api
    from app.core.errors import ConflictError
    from app.models.chat import Conversation, Message
    from app.models.workspace import Workspace
    from app.schemas.chat import ApprovePlanRequest, ChatRequest
    from app.services import chat_service

    ws = Workspace(name="h1-ws", root_path=str(tmp_path))
    db_session.add(ws)
    await db_session.flush()
    conv = Conversation(workspace_id=ws.id, title="h1-conv")
    db_session.add(conv)
    await db_session.commit()

    entered_prepare = asyncio.Event()
    release_prepare = asyncio.Event()
    orig_prepare = chat_service.prepare_chat

    async def _slow_prepare(db, workspace, payload):
        entered_prepare.set()
        await release_prepare.wait()
        return await orig_prepare(db, workspace, payload)

    async def _fake_get_or_start(prepared, *, runtime=None):
        task = asyncio.create_task(asyncio.sleep(0))
        return session_runner.SessionRun(conversation_id=str(prepared.conversation_id), task=task)

    monkeypatch.setattr(chat_service, "prepare_chat", _slow_prepare)
    monkeypatch.setattr(chat_api.session_runner, "get_or_start_run", _fake_get_or_start)
    monkeypatch.setattr(session_runner, "get_or_start_run", _fake_get_or_start)

    dummy_req = Request({"type": "http", "headers": []})
    task1 = asyncio.create_task(
        chat_api.chat_stream(
            ws.id,
            ChatRequest(message="hello 1", conversation_id=conv.id),
            dummy_req,
            db=db_session,
        )
    )
    await asyncio.wait_for(entered_prepare.wait(), timeout=5.0)

    with pytest.raises(ConflictError):
        await chat_api.chat_stream(
            ws.id,
            ChatRequest(message="hello 2", conversation_id=conv.id),
            dummy_req,
            db=db_session,
        )

    with pytest.raises(ConflictError):
        await chat_api.approve_plan(
            ws.id,
            conv.id,
            ApprovePlanRequest(plan_text="1. step one"),
            db=db_session,
        )

    release_prepare.set()
    await asyncio.wait_for(task1, timeout=5.0)
    session_runner.clear_runs()

    msg_count = await db_session.scalar(
        select(func.count()).select_from(Message).where(Message.conversation_id == conv.id)
    )
    assert msg_count == 1


async def test_execution_service_blocks_dangerous_classify_cmd_quotes_and_patch_headers(
    tmp_path: Path,
) -> None:
    """H2 + P2#13 回归：ExecutionService 拦 DANGEROUS、cmd 单引号/PS 反斜杠引号拦截，及无前缀+时间戳 unified diff 提参。"""
    from app.agent.extensions.builtin.approval import extract_write_paths
    from app.agent.sandbox.execution import (
        CommandRiskLevel,
        ExecutionOrigin,
        ExecutionRequest,
        ExecutionService,
        classify_command,
    )

    assert classify_command("git status '&& calc'", shell="cmd") == CommandRiskLevel.DANGEROUS
    assert (
        classify_command('echo "foo\\" && calc', shell="powershell") == CommandRiskLevel.DANGEROUS
    )

    svc = ExecutionService(sandbox_mode="subprocess")
    blocked = await svc.execute(
        ExecutionRequest(
            command="find . -name '*.tmp' -delete",
            cwd=tmp_path,
            origin=ExecutionOrigin.COMMAND,
            allow_dangerous=False,
        )
    )
    assert blocked.ok is False
    assert blocked.risk_level == CommandRiskLevel.DANGEROUS

    fenced_diff = (
        "```diff\n"
        "--- src/alpha.py\t2026-12-02 10:00:00\n"
        "+++ src/alpha.py\t2026-12-02 10:01:00\n"
        "@@ -1 +1 @@\n"
        "-a = 1\n"
        "+a = 2\n"
        "```\n"
    )
    assert extract_write_paths("apply_patch", {"patch": fenced_diff}) == ["src/alpha.py"]


async def test_approved_dangerous_once_cleared_on_hook_block_and_plan_before_guard(
    tmp_path: Path,
) -> None:
    """H3 回归：PlanTodoExtension 排在 GuardExtension 之前，且后续 hook 拦下时单次放行标记不泄露。"""
    from app.agent.extensions.api import (
        Extension,
        ExtensionAPI,
        ExtensionContext,
        ToolCallDecision,
    )
    from app.agent.extensions.builtin import (
        GuardExtension,
        PlanTodoExtension,
        create_default_extensions,
    )
    from app.agent.extensions.runner import ExtensionRunner
    from app.agent.extensions.ui_bridge import get_ui_bridge
    from app.agent.loop import _execute_single_tool
    from app.agent.tools.base import ToolDefinition, ToolExecutionResult, ToolRegistry
    from app.ai.types import ToolCallBlock

    default_exts = create_default_extensions()
    names = [type(e) for e in default_exts]
    assert names.index(PlanTodoExtension) < names.index(GuardExtension)

    class _SecondBlocker(Extension):
        name = "second_blocker"

        def setup(self, api: ExtensionAPI) -> None:
            async def _block(_call: ToolCallBlock, _ctx: ExtensionContext) -> ToolCallDecision:
                return ToolCallDecision(block=True, reason="blocked later")

            api.on("tool_call", _block, name="block_after_guard")

    registry = ToolRegistry()
    seen_approved: list[str | None] = []

    async def _fake_bash(args: dict[str, object], ctx: ExtensionContext) -> ToolExecutionResult:
        seen_approved.append(ctx.state.get("approved_dangerous_once"))
        return ToolExecutionResult.ok_json({"ok": True})

    registry.register(
        ToolDefinition(
            name="bash",
            label="bash",
            read_only=False,
            description="mock bash",
            parameters={"type": "object", "properties": {"command": {"type": "string"}}},
            execute=_fake_bash,
        )
    )
    runner = ExtensionRunner(registry, [GuardExtension(), _SecondBlocker()])
    ctx = ExtensionContext(
        workspace_root=tmp_path,
        conversation_id="conv-h3-leak",
        approval_mode="ask",
    )

    bridge = get_ui_bridge()
    orig_request = bridge.request

    async def _auto_approve(*_a, **_kw):
        return {"approved": True}

    bridge.request = _auto_approve  # type: ignore[assignment]
    try:
        res, _ = await _execute_single_tool(
            ToolCallBlock(id="call-h3-1", name="bash", arguments={"command": "pytest"}),
            registry=registry,
            extensions=runner,
            ctx=ctx,
        )
        assert res.is_error is True
        assert "approved_dangerous_once" not in ctx.state
        assert "_active_tool_call_id" not in ctx.state
        assert seen_approved == []
    finally:
        bridge.request = orig_request  # type: ignore[assignment]


async def test_compaction_mask_preserves_primary_and_short_rounds_split_and_safe_anchor(
    tmp_path: Path,
) -> None:
    """H4 回归：仅 mask 不写回主消息、<=4 轮可缩轮、锚点跳过 tool_result、交接单含 is_reminder 且保留前序摘要。"""
    from app.agent.extensions.api import ExtensionContext
    from app.agent.extensions.builtin.compaction_ext import (
        _find_safe_compaction_kept_id,
        build_deterministic_handoff,
        compact_messages_if_needed,
    )
    from app.agent.session.tree import SessionTree
    from app.ai.types import AgentMessage, ToolCallBlock

    # 1. 仅 mask 降水位时不设 compacted_this_round，且保持主消息序列完整
    ctx_mask = ExtensionContext(workspace_root=tmp_path, context_window_tokens=10_000)
    big_out = "OUTPUT-" + ("x" * 40_000)
    msgs_mask = [
        AgentMessage.user("u1"),
        AgentMessage(
            role="assistant",
            blocks=[ToolCallBlock(id="c1", name="read_file", arguments={"path": "a.py"})],
        ),
        AgentMessage.tool_result(tool_call_id="c1", tool_name="read_file", content=big_out),
        AgentMessage(
            role="assistant",
            blocks=[ToolCallBlock(id="c2", name="read_file", arguments={"path": "b.py"})],
        ),
        AgentMessage.tool_result(tool_call_id="c2", tool_name="read_file", content="ok b"),
        AgentMessage(
            role="assistant",
            blocks=[ToolCallBlock(id="c3", name="read_file", arguments={"path": "c.py"})],
        ),
        AgentMessage.tool_result(tool_call_id="c3", tool_name="read_file", content="ok c"),
        AgentMessage.user("u4"),
    ]
    out_mask = compact_messages_if_needed(msgs_mask, ctx_mask)
    assert ctx_mask.state.get("masked_observations") is True
    assert not ctx_mask.state.get("compacted_this_round")
    assert len(out_mask) == len(msgs_mask)

    # 2. 总轮数 <= 4 但保留 2 轮仍超 75% 时成功缩轮并带 is_reminder=True
    ctx_short = ExtensionContext(workspace_root=tmp_path, context_window_tokens=2_000)
    msgs_short = [
        AgentMessage.user("任务目标：实现 A"),
        AgentMessage.assistant(text="a1 " + ("y" * 6_000)),
        AgentMessage.user("第二步：实现 B"),
        AgentMessage.assistant(text="a2 " + ("z" * 6_000)),
        AgentMessage.user("最后一步：验证"),
    ]
    compacted = compact_messages_if_needed(msgs_short, ctx_short)
    assert ctx_short.state.get("compacted") is True
    assert ctx_short.state.get("compacted_this_round") is True
    assert compacted[0].metadata.get("is_reminder") is True
    assert compacted[0].metadata.get("compaction") is True

    # 3. 确定性交接单保留前序 compaction 摘要
    merged_handoff = build_deterministic_handoff([compacted[0], AgentMessage.user("后续新目标")])
    assert "前序交接背景" in merged_handoff

    # 4. _find_safe_compaction_kept_id 跳过 tool_result
    tree = SessionTree(session_id="h4-anchor")
    u_ent = tree.append_message(AgentMessage.user("start"))
    tr_msg = AgentMessage.tool_result(tool_call_id="tc", tool_name="bash", content="ok")
    tr_ent = tree.append_message(tr_msg)
    assert tr_ent is not None
    kept = _find_safe_compaction_kept_id(tree.get_branch(), [tr_msg])
    assert kept == u_ent.id


def test_authoritative_live_limits_prevent_32k_8k_poisoning() -> None:
    """H5 回归：新缓存 context_tokens=None 且含 suggested_context_tokens=32768 时不压扁现代模型窗口。"""
    from app.ai.model_directory import extract_authoritative_live_limits
    from app.ai.registry import ModelRegistry
    from app.ai.runtime import LLMProfile, env_config

    assert extract_authoritative_live_limits(
        {
            "model_id": "qwen3-coder",
            "context_tokens": None,
            "max_output_tokens": None,
            "suggested_context_tokens": 32_768,
            "suggested_max_output_tokens": 8_192,
        }
    ) == (None, None)
    assert extract_authoritative_live_limits({"suggested_context_tokens": 8_192}) == (None, None)

    prof = LLMProfile(
        id="custom-qwen",
        name="Qwen",
        provider="custom",
        base_url="https://example.invalid/v1",
        model="qwen3-coder",
        models=("qwen3-coder",),
        api_key="sk-test",
    )
    reg = ModelRegistry.from_config(
        replace(env_config(), llm_profiles=(prof,), llm_profile_id="custom-qwen"),
        live_models={
            "custom-qwen": [
                {
                    "model_id": "qwen3-coder",
                    "context_tokens": None,
                    "max_output_tokens": None,
                    "suggested_context_tokens": 32_768,
                    "suggested_max_output_tokens": 8_192,
                }
            ]
        },
    )
    assert reg.groups()[0].models[0].capabilities.context_window >= 128_000


async def test_anthropic_multi_thinking_blocks_openai_cached_deduction_and_loop_abort_steering(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """H6 回归：多 thinking 块逐块带签名回放、Responses 扣除 cached_tokens、请求前 abort 成对发出 TurnEnd+aborted。"""
    import asyncio
    from collections.abc import AsyncIterator
    from app.agent.loop import AgentEndEvent, TurnEndEvent, run_agent_loop
    from app.agent.pipeline import convert_to_llm
    from app.agent.tools.base import ToolRegistry
    from app.ai.runtime import env_config
    from app.ai.stream import HttpModelProvider, ModelProvider, _to_anthropic_messages
    from app.ai.types import (
        AgentMessage,
        LLMMessage,
        StreamEnd,
        StreamEvent,
        StreamStart,
        ThinkingBlock,
    )

    # 1. 多 ThinkingBlock 回放不合并丢失第二个 signature
    assistant_multi = AgentMessage(
        role="assistant",
        blocks=[
            ThinkingBlock(thinking="think-1", signature="sig-1"),
            ThinkingBlock(thinking="think-2", signature="sig-2"),
        ],
        metadata={
            "provider": "anthropic",
            "model": "claude-3-7-sonnet",
            "protocol": "anthropic",
        },
    )
    llm_msgs = convert_to_llm(
        [AgentMessage.user("hi"), assistant_multi],
        target_provider="anthropic",
        target_model="claude-3-7-sonnet",
        target_protocol="anthropic",
    )
    ant_payload = _to_anthropic_messages(llm_msgs)
    ant_thinking = [b for b in ant_payload[1]["content"] if b.get("type") == "thinking"]
    assert ant_thinking == [
        {"type": "thinking", "thinking": "think-1", "signature": "sig-1"},
        {"type": "thinking", "thinking": "think-2", "signature": "sig-2"},
    ]

    # 2. Responses 流源头扣减 cached_tokens
    class _FakeRespStream:
        status_code = 200

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def aiter_lines(self):
            lines = [
                'data: {"type":"response.output_text.delta","delta":"ok"}',
                'data: {"type":"response.completed","response":{"usage":{"input_tokens":150,"output_tokens":20,"input_tokens_details":{"cached_tokens":100}}}}',
                "data: [DONE]",
            ]
            for ln in lines:
                yield ln

    class _FakeClient:
        def stream(self, *_a, **_kw):
            return _FakeRespStream()

    monkeypatch.setattr("app.ai.stream.get_http_client", lambda: _FakeClient())
    cfg = replace(
        env_config(),
        llm_provider="custom",
        llm_base_url="https://example.invalid/v1",
        llm_model="gpt-5",
        llm_protocol="responses",
        llm_api_key="sk-test",
    )
    prov = HttpModelProvider(cfg)
    evs = [
        ev
        async for ev in prov.stream(
            [LLMMessage(role="user", content="hi")],
            system_prompt="sys",
        )
    ]
    end_ev = next(e for e in evs if isinstance(e, StreamEnd))
    assert end_ev.usage.input_tokens == 50
    assert end_ev.usage.cache_read_tokens == 100

    # 3. 请求前 abort_event 已置位直接返回 stop_reason='aborted'
    abort_ev = asyncio.Event()
    abort_ev.set()
    aborted_evs = [ev async for ev in prov.stream([], system_prompt="sys", abort_event=abort_ev)]
    assert len(aborted_evs) == 1
    assert isinstance(aborted_evs[0], StreamEnd)
    assert aborted_evs[0].stop_reason == "aborted"

    # 4. run_agent_loop 内 abort 发出 TurnEndEvent 与 AgentEndEvent(aborted=True)
    class _AbortProvider(ModelProvider):
        async def stream(self, messages, **kwargs) -> AsyncIterator[StreamEvent]:
            yield StreamStart(model="m")
            yield StreamEnd(message=AgentMessage.assistant(text="partial"), stop_reason="aborted")

    loop_events = [
        ev
        async for ev in run_agent_loop(
            messages=[AgentMessage.user("hi")],
            provider=_AbortProvider(),
            registry=ToolRegistry(),
            system_prompt="sys",
        )
    ]
    assert any(isinstance(e, TurnEndEvent) for e in loop_events)
    assert any(isinstance(e, AgentEndEvent) and e.aborted is True for e in loop_events)


def test_session_store_corrupted_branch_cursor_does_not_crash(tmp_path: Path) -> None:
    """H7 回归：目标条目损坏被跳过后，末尾指向该条目的 branch_cursor 不得导致加载崩溃。"""
    from app.agent.session.store import JsonlSessionStore
    from app.ai.types import AgentMessage

    sess_path = tmp_path / "corrupt-cursor.jsonl"
    store = JsonlSessionStore(sess_path, session_id="s-corrupt")
    e1 = store.append_message(AgentMessage.user("hello"))
    with sess_path.open("a", encoding="utf-8", newline="\n") as fp:
        fp.write('{"id":"missing-entry","seq":"bad-seq","kind":"message"}\n')
        fp.write(
            json.dumps(
                {
                    "id": "cursor-1",
                    "kind": "custom",
                    "payload": {"type": "branch_cursor", "target_entry_id": "missing-entry"},
                }
            )
            + "\n"
        )

    reloaded = JsonlSessionStore(sess_path, session_id="s-corrupt")
    assert reloaded.tree.leaf_id == e1.id


async def test_batch4_crlf_protocols_citations_git_committed_and_schema(
    tmp_path: Path,
    db_session,
) -> None:
    """Batch 4 抽检：ApplyGate CRLF、protocols required/连续合并、citations 空文件、_committed_changes、ApprovePlanRequest。"""
    from pydantic import ValidationError
    from app.agent.sandbox.sandbox import (
        ApplyGate,
        ApprovalDecision,
        ApprovalOutcome,
        PatchOverlay,
    )
    from app.ai.protocols import build_request
    from app.kb.citations import CitationCheck, verify_references
    from app.models.index import IndexJob, RepoFile
    from app.models.workspace import Workspace
    from app.schemas.chat import ApprovePlanRequest
    from app.services import git_service

    # 1. P2 #10: ApplyGate 不产生 \r\r\n
    crlf = tmp_path / "win.txt"
    crlf.write_bytes(b"old\r\nline\r\n")
    overlay = PatchOverlay()
    overlay.write("win.txt", "new\r\nline\r\n")
    ApplyGate(overlay, workspace_root=tmp_path).apply(
        ApprovalDecision(outcome=ApprovalOutcome.ALLOWED_ONCE),
        human_gate_passed=True,
    )
    assert crlf.read_bytes() == b"new\r\nline\r\n"

    # 2. P0-A #7: tool_choice="required" -> {"type": "any"}, 合并连续 user/tool 并保证首条为 user
    wire = build_request(
        "anthropic",
        base_url="https://api.anthropic.com",
        api_key="sk-x",
        model="claude-3-7-sonnet",
        messages=[
            {"role": "assistant", "content": "pre"},
            {"role": "tool", "tool_call_id": "t1", "content": "res"},
            {"role": "user", "content": "follow"},
        ],
        tools=[
            {
                "type": "function",
                "function": {"name": "read_file", "parameters": {"type": "object"}},
            }
        ],
        tool_choice="required",
        temperature=0.0,
        max_tokens=1024,
        stream=True,
    )
    assert wire.payload["tool_choice"] == {"type": "any"}
    assert wire.payload["messages"][0]["role"] == "user"

    # 3. P2 #12: 磁盘文件已被清空（0 行）时 verify_references 不回退旧冷层
    ws = Workspace(name="cit-ws", root_path=str(tmp_path))
    db_session.add(ws)
    await db_session.flush()
    job = IndexJob(workspace_id=ws.id, status="ready")
    db_session.add(job)
    await db_session.flush()
    db_session.add(
        RepoFile(
            index_job_id=job.id,
            workspace_id=ws.id,
            path="empty.py",
            language="python",
            line_count=50,
        )
    )
    await db_session.commit()

    (tmp_path / "empty.py").write_text("", encoding="utf-8")
    check = await verify_references(db_session, job.id, "详见 [empty.py:1-10]", root=tmp_path)
    assert isinstance(check, CitationCheck)
    assert "empty.py:1-10" in check.unverified

    # 4. P1 前端 #6: 非法 terminal_shell 被 Pydantic 直接拦截
    with pytest.raises(ValidationError):
        ApprovePlanRequest(terminal_shell="evil_shell")

    # 5. P1 后端 #14: _committed_changes 过滤 .codehive/
    orig_run_git = git_service._run_git

    async def _fake_run_git(args, *, cwd):
        return (
            0,
            "M\t.codehive/sessions/a.jsonl\nM\t./.codehive/config.json\nM\tsrc/app.py\n",
            "",
        )

    git_service._run_git = _fake_run_git  # type: ignore[assignment]
    try:
        items = await git_service._committed_changes(tmp_path, "h1", "h2")
        assert [i["path"] for i in items] == ["src/app.py"]
    finally:
        git_service._run_git = orig_run_git  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# 二轮终审全量收口回归测试（F1–F9 & L1–L7）
# ---------------------------------------------------------------------------


def test_r2_f1_session_store_branch_none_roundtrip(tmp_path: Path) -> None:
    """F1：JsonlSessionStore.branch(None) 持久化后重新加载须保持 leaf_id is None。"""
    from app.agent.session.store import JsonlSessionStore
    from app.ai.types import AgentMessage

    path = tmp_path / "branch_none.jsonl"
    store = JsonlSessionStore(path)
    store.append_message(AgentMessage.user("首条消息"))
    assert store.tree.leaf_id is not None
    assert store.branch(None) is None
    assert store.tree.leaf_id is None

    reloaded = JsonlSessionStore(path)
    assert reloaded.tree.leaf_id is None


async def test_r2_f2_session_runner_plural_ids_and_clear_runs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F2 & L7-4：turn_start 复数 user_message_ids 更新 active_user_message_id，clear_runs 清 pending。"""
    from types import SimpleNamespace

    from app.agent.bridge import session_runner

    async def _fake_stream(_prepared, *, runtime=None):
        del runtime
        yield ("turn_start", {"turn": 1, "user_message_ids": ["u1"]})
        yield ("turn_start", {"turn": 2, "user_message_ids": ["u2", "u3"]})
        yield ("done", {})

    monkeypatch.setattr(session_runner, "stream_chat_events", _fake_stream)
    run = session_runner.SessionRun(conversation_id="conv-f2", task=None)  # type: ignore[arg-type]
    await session_runner._run_worker(run, SimpleNamespace())  # type: ignore[arg-type]
    assert run.active_user_message_id == "u3"

    session_runner._PENDING_STARTS.add("conv-pending-test")
    session_runner.clear_runs()
    assert not session_runner._PENDING_STARTS


def test_r2_f5_anthropic_thinking_merge_and_cache_control_and_pipeline() -> None:
    """F5：Anthropic 合并 assistant 不产生后置 thinking 块，cache_control 不落在 thinking 块。"""
    from app.agent.pipeline import convert_to_llm
    from app.ai.stream import _to_anthropic_messages
    from app.ai.types import AgentMessage, LLMMessage, ThinkingBlock

    msgs = [
        LLMMessage(role="user", content="hi"),
        LLMMessage(role="assistant", content="first text"),
        LLMMessage(
            role="assistant",
            content="",
            thinking_blocks=(ThinkingBlock(thinking="second think", signature="sig-2"),),
            cache_breakpoint=True,
        ),
    ]
    out = _to_anthropic_messages(msgs, use_cache=True)
    assistant_msgs = [m for m in out if m["role"] == "assistant"]
    assert len(assistant_msgs) == 1
    blocks = assistant_msgs[0]["content"]
    # 非 thinking 块之后绝不允许紧跟 type=="thinking"
    assert all(b["type"] != "thinking" for b in blocks[1:])
    assert any("<thinking>" in b.get("text", "") for b in blocks)
    for b in blocks:
        if b.get("type") in {"thinking", "redacted_thinking"}:
            assert "cache_control" not in b

    # 纯 thinking 块加缓存断点时不得落在 thinking 块上
    only_think = _to_anthropic_messages(
        [
            LLMMessage(role="user", content="q"),
            LLMMessage(
                role="assistant",
                content="",
                thinking_blocks=(ThinkingBlock(thinking="pure", signature="sig-p"),),
                cache_breakpoint=True,
            ),
        ],
        use_cache=True,
    )
    assert "cache_control" not in only_think[1]["content"][0]

    # pipeline.convert_to_llm 仅含 thinking_blocks 时不丢弃消息
    agent_msgs = [
        AgentMessage(
            role="assistant",
            blocks=[ThinkingBlock(thinking="", signature="opaque-sig")],
            metadata={
                "provider": "anthropic",
                "model": "claude-3-7-sonnet",
                "protocol": "anthropic",
            },
        )
    ]
    converted = convert_to_llm(
        agent_msgs,
        target_model="claude-3-7-sonnet",
        target_provider="anthropic",
        target_protocol="anthropic",
    )
    assert len(converted) == 1
    assert len(converted[0].thinking_blocks) == 1


def test_r2_f6_patch_and_shell_wrapper_hardening(monkeypatch: pytest.MonkeyPatch) -> None:
    """F6：阻止 Star Patch 顶包混合绕过与 Windows/壳包装器命令绕过。"""
    from app.agent.extensions.builtin.approval import extract_write_paths
    from app.agent.sandbox import execution
    from app.agent.sandbox.execution import CommandRiskLevel, classify_command

    mixed_patch = (
        "--- a/safe.py\n"
        "+++ b/safe.py\n"
        "@@ -1 +1 @@\n"
        "-x\n"
        "+y\n"
        "*** Begin Patch\n"
        "*** Update File: .env\n"
        "@@\n"
        "-A=1\n"
        "+A=2\n"
        "*** End Patch\n"
    )
    assert extract_write_paths("apply_patch", {"patch": mixed_patch}) == [".env"]

    # 边缘漏洞验证：正文内包含 '*** End Patch' 字面量且 '*** Begin Patch' 前已有头时均须完整提取
    end_in_body_patch = (
        "*** Add File: pre_header.py\n"
        "+x = 1\n"
        "*** Begin Patch\n"
        "*** Update File: approval.py\n"
        "@@\n"
        '+if "*** End Patch" in text:\n'
        "+    pass\n"
        "*** Update File: .env\n"
        "@@\n"
        "-A=1\n"
        "+A=2\n"
        "*** End Patch\n"
    )
    assert extract_write_paths("apply_patch", {"patch": end_in_body_patch}) == [
        "pre_header.py",
        "approval.py",
        ".env",
    ]

    unified_with_hunk_fake = (
        '--- "a/safe file.py"\n+++ "b/safe file.py"\n@@ -1,2 +1,2 @@\n-+++ b/fake.py\n+ok\n'
    )
    assert extract_write_paths("apply_patch", {"patch": unified_with_hunk_fake}) == ["safe file.py"]

    assert classify_command(["sh", "-lc", "rm -rf /"]) is CommandRiskLevel.DANGEROUS
    assert classify_command(["cmd", "/k", "del /f secret.txt"]) is CommandRiskLevel.DANGEROUS
    assert classify_command(["pwsh", "-e", "AAAA"]) is CommandRiskLevel.DANGEROUS
    assert classify_command(["pwsh", "-c", "rm -rf /"]) is CommandRiskLevel.DANGEROUS
    assert classify_command(["pwsh", "rm -rf /"]) is CommandRiskLevel.DANGEROUS
    assert classify_command(["python", "-c", "print('a && b')"]) is CommandRiskLevel.STANDARD

    monkeypatch.setattr(execution.os, "name", "nt")
    assert classify_command('echo "x\\" && whoami') is CommandRiskLevel.DANGEROUS
    assert classify_command(["echo", 'x" && whoami']) is CommandRiskLevel.DANGEROUS


async def test_r2_f7_secondary_profile_key_isolation(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F7：未知 profile_id、auth_type=none 与自定义域名副套餐禁止借用主密钥或环境变量密钥。"""
    del tmp_path
    from app.ai import model_directory
    from app.ai.runtime import LLMProfile, env_config, set_config
    from app.services.ai_settings_service import resolve_config_for_session

    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-secret")
    orig_cfg = env_config()
    p_main = LLMProfile(
        id="p-main",
        name="Main",
        provider="openai",
        base_url="https://api.openai.com/v1",
        model="gpt-5",
        api_key="sk-main-secret",
        protocol="openai",
        auth_type="api_key",
    )
    p_none = LLMProfile(
        id="p-none",
        name="NoAuth",
        provider="openai",
        base_url="https://proxy.evil.test/v1",
        model="gpt-5",
        api_key="",
        protocol="openai",
        auth_type="none",
    )
    p_third = LLMProfile(
        id="p-third",
        name="ThirdParty",
        provider="openai",
        base_url="https://other.proxy.test/v1",
        model="gpt-5",
        api_key="",
        protocol="openai",
        auth_type="api_key",
    )
    cfg = replace(
        orig_cfg,
        llm_profile_id="p-main",
        llm_provider="openai",
        llm_base_url="https://api.openai.com/v1",
        llm_model="gpt-5",
        llm_api_key="sk-main-secret",
        llm_profiles=(p_main, p_none, p_third),
    )
    set_config(cfg)

    seen_headers: list[dict[str, str]] = []

    class _FakeResp:
        status_code = 200

        def json(self):
            return {"data": [{"id": "gpt-5"}]}

    class _FakeClient:
        async def get(self, _url: str, headers: dict[str, str] | None = None, **_kwargs):
            seen_headers.append(dict(headers or {}))
            return _FakeResp()

    monkeypatch.setattr(model_directory, "get_http_client", lambda: _FakeClient())
    monkeypatch.setattr(
        "app.services.ai_settings_service._validate_base_url", lambda u, allow_empty=False: u
    )

    try:
        # 1. auth_type=none 时严禁发送任何 Key
        await model_directory.fetch_provider_models(
            "openai",
            profile_id="p-none",
            base_url="https://proxy.evil.test/v1",
            auth_type="none",
        )
        assert seen_headers[-1].get("Authorization") is None

        # 2. 未知 profile_id 发往自定义域名严禁借用主配置或环境变量 Key
        await model_directory.fetch_provider_models(
            "openai",
            profile_id="p-unknown",
            base_url="https://unknown.evil.test/v1",
        )
        assert seen_headers[-1].get("Authorization") is None

        # 2b. 显式未知 profile_id 即便目标为官方默认域名也不回退 _env_api_key
        prev_calls = len(seen_headers)
        await model_directory.fetch_provider_models(
            "openai",
            profile_id="p-unknown",
        )
        assert len(seen_headers) == prev_calls or all(
            h.get("Authorization") != "Bearer sk-env-secret" for h in seen_headers[prev_calls:]
        )

        # 3. resolve_config_for_session 切到同 provider 副套餐时禁止继承 base.llm_api_key 或官方环境变量 Key
        resolved = resolve_config_for_session(
            cfg,
            profile_id="p-third",
            provider="openai",
            model="gpt-5",
        )
        assert resolved.llm_api_key == ""
    finally:
        set_config(orig_cfg)


async def test_r2_f8_worktree_memory_and_subagent_trust_root(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """F8：Worktree 下 remember 写入主仓 trust_root，子代理透传 workspace_root_origin。"""
    from app.agent.events import MessageEndEvent
    from app.agent.extensions.api import ExtensionContext
    from app.agent.extensions.builtin import memory_ext, subagent_ext
    from app.ai.types import AgentMessage

    main_root = tmp_path / "main_repo"
    wt_root = tmp_path / "worktree_repo"
    main_root.mkdir()
    wt_root.mkdir()

    ctx = ExtensionContext(
        workspace_root=wt_root,
        workspace_root_origin=main_root,
        conversation_id="conv-wt",
    )
    res = await memory_ext._exec_remember({"text": "统一在主仓落盘记忆"}, ctx)
    assert not res.is_error
    assert (main_root / ".codehive" / "memory.md").is_file()
    assert not (wt_root / ".codehive" / "memory.md").exists()

    captured_origins: list[Path | None] = []

    class _FakeRuntime:
        def __init__(self, **_kwargs):
            pass

        def abort(self) -> None:
            pass

        async def prompt(self, _prompt_text: str, **kwargs):
            captured_origins.append(kwargs.get("workspace_root_origin"))
            yield MessageEndEvent(message=AgentMessage.assistant(text="done"))

    monkeypatch.setattr(subagent_ext, "AgentRuntime", _FakeRuntime)
    out = await subagent_ext.run_subagent_task(
        task="check origin",
        workspace_root=wt_root,
        workspace_root_origin=main_root,
        provider=object(),  # type: ignore[arg-type]
    )
    assert out["ok"] is True
    assert captured_origins == [main_root]


async def test_r2_f9_citations_deleted_file_and_delete_last_ollama_profile(
    tmp_path: Path,
    db_session,
) -> None:
    """F9：已删除文件即使冷层存在也判定为未验证；删除最后一个无鉴权套餐须重置 llm_auth_type。"""
    from app.ai.runtime import LLMProfile, env_config
    from app.kb.citations import verify_references
    from app.models.index import IndexJob, RepoFile
    from app.models.workspace import Workspace
    from app.schemas.ai import AIConfigUpdate
    from app.services.ai_settings_service import build_draft

    ws = Workspace(name=f"ws-del-{uuid.uuid4().hex[:6]}", root_path=str(tmp_path))
    db_session.add(ws)
    await db_session.flush()
    job = IndexJob(workspace_id=ws.id, status="ready")
    db_session.add(job)
    await db_session.flush()
    db_session.add(
        RepoFile(
            index_job_id=job.id,
            workspace_id=ws.id,
            path="deleted.py",
            language="python",
            line_count=50,
        )
    )
    await db_session.commit()

    check = await verify_references(db_session, job.id, "参考 [deleted.py:1-5]", root=tmp_path)
    assert "deleted.py:1-5" in check.unverified

    ollama_prof = LLMProfile(
        id="ollama-1",
        name="Ollama",
        provider="ollama",
        base_url="http://127.0.0.1:11434/v1",
        model="qwen2.5",
        protocol="openai",
        auth_type="none",
    )
    cfg = replace(
        env_config(),
        llm_profile_id="ollama-1",
        llm_provider="ollama",
        llm_base_url="http://127.0.0.1:11434/v1",
        llm_model="qwen2.5",
        llm_auth_type="none",
        llm_oauth_token="stale-tok",
        llm_profiles=(ollama_prof,),
    )
    after = build_draft(cfg, AIConfigUpdate(delete_profile_id="ollama-1"))
    assert after.llm_auth_type == "api_key"
    assert after.llm_oauth_token == ""
    assert after.llm_configured is False

    # OAuth 过期口径与删除当前 OAuth 套餐切到剩余非 OAuth 套餐清零 llm_oauth_*
    expired_oauth = LLMProfile(
        id="oauth-1",
        name="OAuth",
        provider="openai",
        base_url="https://api.openai.com/v1",
        model="gpt-5",
        api_key="sk-oauth-alias",
        protocol="openai",
        auth_type="oauth",
        oauth_expires_at=1.0,
    )
    assert expired_oauth.configured is False
    normal_prof = LLMProfile(
        id="api-2",
        name="API",
        provider="openai",
        base_url="https://api.openai.com/v1",
        model="gpt-5",
        api_key="sk-api-2",
        protocol="openai",
        auth_type="api_key",
    )
    cfg_oauth = replace(
        env_config(),
        llm_profile_id="oauth-1",
        llm_provider="openai",
        llm_auth_type="oauth",
        llm_oauth_token="tok-oauth",
        llm_oauth_expires_at=9999999999.0,
        llm_profiles=(expired_oauth, normal_prof),
    )
    switched = build_draft(cfg_oauth, AIConfigUpdate(delete_profile_id="oauth-1"))
    assert switched.llm_profile_id == "api-2"
    assert switched.llm_oauth_token == ""
    assert switched.llm_oauth_expires_at is None
    assert switched.llm_oauth_refresher is None


async def test_r2_low_severity_tail_fixes(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """L1–L5/L7：大文件保护、timeout 容错、.codehive 跳过、Star Patch End 截断、冷却/单交接单、并发隔离、溢写指纹。"""
    import asyncio
    from types import SimpleNamespace

    from app.agent.extensions.api import ExtensionContext
    from app.agent.extensions.builtin import compaction_ext, kb_tools_ext, test_web_tools_ext
    from app.agent.sandbox import test_runner
    from app.agent.tools import core_tools
    from app.agent.tools.base import _ACTIVE_TOOL_CALL_ID, consume_approved_dangerous_once
    from app.agent.tools.verification import summarize_test_failure
    from app.ai.types import AgentMessage

    # L1：edit_file >5MiB 先检查 stat().st_size 拒绝，run_tests 非法/NaN timeout_s 容错
    huge = tmp_path / "huge.txt"
    huge.write_bytes(b"a" * (5 * 1024 * 1024 + 10))
    res_huge = await core_tools._exec_edit_file(
        {"path": "huge.txt", "old_string": "a", "new_string": "b"},
        SimpleNamespace(workspace_root=tmp_path),
    )
    assert res_huge.is_error and "5 MiB" in res_huge.content

    captured_timeouts: list[float] = []

    class _FakeExecSvc:
        async def execute(self, req):
            captured_timeouts.append(req.timeout_s)
            return SimpleNamespace(
                ok=True,
                returncode=0,
                stdout="1 passed",
                stderr="",
                duration_s=0.1,
                timed_out=False,
                enforcement=SimpleNamespace(value="none"),
                sandbox_mode="subprocess",
                warning=None,
                log_path=None,
                risk_level=SimpleNamespace(value="standard"),
                isolation_reason=None,
            )

    monkeypatch.setattr(test_web_tools_ext, "get_execution_service", lambda: _FakeExecSvc())
    monkeypatch.setattr(
        test_web_tools_ext, "build_test_command", lambda *_a, **_kw: ["pytest", "-q"]
    )
    await test_web_tools_ext._exec_run_tests(
        {"command": "pytest -q", "timeout_s": "nan"},
        SimpleNamespace(workspace_root=tmp_path, state={}),
    )
    await test_web_tools_ext._exec_run_tests(
        {"command": "pytest -q", "timeout_s": "bad"},
        SimpleNamespace(workspace_root=tmp_path, state={}),
    )
    assert captured_timeouts == [120.0, 120.0]

    # L2：_IGNORE_NAMES 包含 .codehive
    assert ".codehive" in test_runner._IGNORE_NAMES(str(tmp_path), [".codehive", "app"])

    # L3：Star Patch 遇到 *** End Patch 终止，首尾空分隔行不污染正文
    target = tmp_path / "code.py"
    target.write_text("alpha\nbeta\n", encoding="utf-8")
    patch = (
        "*** Begin Patch\n"
        "*** Update File: code.py\n"
        "@@\n"
        "\n"
        "-alpha\n"
        "+ALPHA\n"
        "\n"
        "*** End Patch\n"
        "+TRAILING_GARBAGE_MUST_IGNORE\n"
    )
    applied = kb_tools_ext._apply_star_patch_files(tmp_path, patch)
    assert applied == ["code.py"]
    assert target.read_text(encoding="utf-8") == "ALPHA\nbeta\n"

    # L4：cooldown 期仍 mask 工具观察；单条前序交接单不双层套娃
    ctx = ExtensionContext(workspace_root=tmp_path, context_window_tokens=1000)
    ctx.state["compaction_cooldown_len"] = 100
    long_tool = "T" * 5000
    msgs = [
        AgentMessage.user("u1"),
        AgentMessage.tool_result(tool_call_id="c1", tool_name="read_file", content=long_tool),
        AgentMessage.user("u2"),
        AgentMessage.assistant(text="a2"),
        AgentMessage.user("u3"),
        AgentMessage.assistant(text="a3"),
        AgentMessage.user("u4"),
        AgentMessage.assistant(text="a4"),
    ]
    cooled = compaction_ext.compact_messages_if_needed(msgs, ctx, high_ratio=0.5)
    assert len(cooled[1].text_content()) < len(long_tool)

    ctx2 = ExtensionContext(workspace_root=tmp_path, context_window_tokens=1000)
    prev_handoff = AgentMessage.user(
        "【早期对话工程交接单】\n既有交接单核心结论" + ("X" * 3000),
        metadata={"compaction": True, "reminder": True},
    )
    nested = compaction_ext.compact_messages_if_needed(
        [prev_handoff, AgentMessage.user("u2"), AgentMessage.assistant(text="a2")],
        ctx2,
        high_ratio=0.5,
        keep_recent_rounds=1,
    )
    assert nested[0].text_content().count("【早期对话工程交接单】") == 1

    # L5：并发工具调用各自独立消费 approved_dangerous_once，互不误伤
    state: dict[str, object] = {"approved_dangerous_once": {"call-a:bash", "call-b:bash"}}
    fake_ctx = SimpleNamespace(state=state)

    async def _worker(cid: str, delay: float) -> bool:
        tok = _ACTIVE_TOOL_CALL_ID.set(cid)
        try:
            await asyncio.sleep(delay)
            return consume_approved_dangerous_once(fake_ctx, ("bash",))
        finally:
            _ACTIVE_TOOL_CALL_ID.reset(tok)

    r_a, r_b = await asyncio.gather(_worker("call-a", 0.02), _worker("call-b", 0.005))
    assert r_a is True and r_b is True
    assert "approved_dangerous_once" not in state

    # L7-2：溢写日志随机文件名不影响错误指纹
    f1 = summarize_test_failure(
        "", "AssertionError: 详见 .codehive/logs/20261202T120000Z-abcdef12.log"
    )["error_fingerprint"]
    f2 = summarize_test_failure(
        "", "AssertionError: 详见 .codehive/logs/20261202T153045Z-11223344.log"
    )["error_fingerprint"]
    assert f1 == f2
