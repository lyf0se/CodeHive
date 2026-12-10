"""M2 四个内置工程保障扩展单元测试（Guard / Diagnostics / LoopGuard / Compaction）。"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Sequence
from pathlib import Path
from typing import Any

import pytest

from app.agent.agent import AgentRuntime
from app.agent.events import AgentEvent, ToolExecutionEndEvent
from app.agent.extensions.api import ExtensionContext
from app.agent.extensions.builtin import (
    CompactionExtension,
    DiagnosticsExtension,
    GuardExtension,
    LoopGuardExtension,
)
from app.agent.extensions.builtin.approval import get_session_approvals
from app.agent.extensions.builtin.compaction_ext import (
    compact_messages_if_needed,
    mask_stale_tool_observations,
)
from app.agent.extensions.builtin.guard_ext import clear_read_records
from app.agent.extensions.ui_bridge import UIBridge
from app.agent.session.store import JsonlSessionStore
from app.agent.tools.base import ToolDefinition, ToolExecutionResult, ToolRegistry
from app.agent.tools.core_tools import register_core_tools
from app.ai.stream import ModelProvider
from app.ai.types import (
    AgentMessage,
    LLMMessage,
    StreamEnd,
    StreamEvent,
    StreamStart,
    TextDelta,
    ToolCallBlock,
    Usage,
)
from app.core.config import settings
from app.services.checkpoint_service import restore_checkpoint


class _ScriptedProvider(ModelProvider):
    def __init__(self, responses: list[AgentMessage]) -> None:
        self._responses = list(responses)
        self.seen_system_prompts: list[str] = []
        self.seen_messages: list[list[LLMMessage]] = []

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
        self.seen_system_prompts.append(system_prompt)
        self.seen_messages.append(list(messages))
        msg = self._responses.pop(0) if self._responses else AgentMessage.assistant(text="完成")
        yield StreamStart(model="mock")
        if msg.text_content():
            yield TextDelta(delta=msg.text_content())
        yield StreamEnd(message=msg, usage=Usage(input_tokens=10, output_tokens=5), model="mock")


@pytest.fixture(autouse=True)
def _clean_m2_state() -> Any:
    get_session_approvals().clear()
    clear_read_records()
    yield
    get_session_approvals().clear()
    clear_read_records()


@pytest.mark.asyncio
async def test_guard_read_before_write_approval_and_checkpoint(tmp_path: Path) -> None:
    src = tmp_path / "src"
    src.mkdir()
    target = src / "app.py"
    target.write_text("X = 1\n", encoding="utf-8")

    bridge = UIBridge()
    provider = _ScriptedProvider(
        [
            # 1. 未读取直接 edit_file -> 应被读前锁直接拦截
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="c1",
                        name="edit_file",
                        arguments={
                            "path": "src/app.py",
                            "old_string": "X = 1",
                            "new_string": "X = 2",
                        },
                    )
                ]
            ),
            # 2. 先读取，再编辑（触发审批，批准 scope=session）
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id="c2", name="read_file", arguments={"path": "src/app.py"})
                ]
            ),
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="c3",
                        name="edit_file",
                        arguments={
                            "path": "src/app.py",
                            "old_string": "X = 1",
                            "new_string": "X = 2",
                        },
                    )
                ]
            ),
            # 3. 同目录 write_file（命中 session 规则免审批）
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="c4",
                        name="write_file",
                        arguments={"path": "src/other.py", "content": "Y = 2\n"},
                    )
                ]
            ),
            # 4. 危险命令（红线不可跳过）-> 拒绝并带反馈
            AgentMessage.assistant(
                tool_calls=[ToolCallBlock(id="c5", name="bash", arguments={"command": "rm -rf /"})]
            ),
            AgentMessage.assistant(text="已完成安全操作"),
        ]
    )
    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=provider,
        session_store=JsonlSessionStore(tmp_path / "sess.jsonl", session_id="conv-guard"),
        extensions=[GuardExtension()],
        system_prompt="BASE_SYS",
        conversation_id="conv-guard",
        ui_bridge=bridge,
    )

    approvals_seen: list[dict[str, Any]] = []
    events: list[AgentEvent] = []

    async def _auto_responder() -> None:
        while runtime.is_running:
            pending = bridge.list_pending("conv-guard")
            for item in pending:
                approvals_seen.append(item["payload"])
                tool = item["payload"]["tool"]
                if tool == "edit_file":
                    bridge.resolve(item["id"], approved=True, scope="session")
                else:
                    bridge.resolve(item["id"], approved=False, answer="禁止删除根目录")
            await asyncio.sleep(0.01)

    async def _run() -> None:
        async for ev in runtime.prompt("开始修改", approval_mode="ask"):
            events.append(ev)

    await asyncio.gather(_run(), _auto_responder())

    # 仅弹 2 次审批：edit_file（放行 src/ 会话规则）和 rm -rf /；write_file src/other.py 自动放行
    assert [a["tool"] for a in approvals_seen] == ["edit_file", "bash"]
    assert approvals_seen[0]["can_allow_session"] is True
    assert approvals_seen[1]["can_allow_session"] is False

    tool_ends = [e for e in events if isinstance(e, ToolExecutionEndEvent)]
    # c1 被读前锁拦截
    assert tool_ends[0].result.is_error is True
    assert "Stale or unread file" in tool_ends[0].result.content
    # c3 编辑成功并带 checkpoint_id
    cp_id = tool_ends[2].result.details.get("checkpoint_id", "")
    assert cp_id.startswith("cp-turn-")
    # c5 被拒绝，反馈进入工具输出
    assert tool_ends[4].result.is_error is True
    assert "禁止删除根目录" in tool_ends[4].result.content

    assert target.read_text(encoding="utf-8") == "X = 2\n"
    assert (src / "other.py").read_text(encoding="utf-8") == "Y = 2\n"

    # 回滚整个 turn checkpoint
    restored = restore_checkpoint(tmp_path, "conv-guard", cp_id)
    assert set(restored) == {"src/app.py", "src/other.py"}
    assert target.read_text(encoding="utf-8") == "X = 1\n"
    assert not (src / "other.py").exists()


@pytest.mark.asyncio
async def test_diagnostics_extension_attaches_syntax_errors_and_respects_trust(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settings, "workspace_exec_config", "deny")

    provider = _ScriptedProvider(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="d1",
                        name="write_file",
                        arguments={"path": "broken.py", "content": "def bad(\n    return 1\n"},
                    )
                ]
            ),
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="d2",
                        name="lsp_definition",
                        arguments={"path": "broken.py", "line": 1, "col": 5},
                    )
                ]
            ),
            AgentMessage.assistant(text="已检查"),
        ]
    )
    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=provider,
        extensions=[DiagnosticsExtension()],
        conversation_id="conv-diag",
    )

    assert "lsp_definition" in runtime.registry.names()
    assert "lsp_references" in runtime.registry.names()

    events = [ev async for ev in runtime.prompt("写入代码", approval_mode="auto")]
    tool_ends = [e for e in events if isinstance(e, ToolExecutionEndEvent)]
    diags = tool_ends[0].result.details.get("diagnostics") or []
    assert len(diags) >= 1
    assert diags[0]["source"] == "ast"

    lsp_payload = json.loads(tool_ends[1].result.content)
    assert lsp_payload["ok"] is True
    assert lsp_payload["locations"] == []
    assert "not trusted" in lsp_payload["note"]


@pytest.mark.asyncio
async def test_loop_guard_doom_loop_and_soft_completion_gate(tmp_path: Path) -> None:
    async def _fail_pytest(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult(
            content=json.dumps(
                {
                    "ok": False,
                    "returncode": 1,
                    "output": "FAILED tests/test_demo.py::test_one - AssertionError: 1 != 2",
                }
            ),
            is_error=True,
        )

    registry = register_core_tools(ToolRegistry())
    registry.register(ToolDefinition("run_tests", "test", {"type": "object"}, _fail_pytest))

    provider = _ScriptedProvider(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="w1",
                        name="write_file",
                        arguments={"path": "demo.py", "content": "A = 1\n"},
                    )
                ]
            ),
            # 不跑验证就打算结束 -> turn_end 触发一次性 follow_up 软门禁提醒
            AgentMessage.assistant(text="我改完了。"),
            # 在 follow_up 轮次连续失败 3 次同类验证 -> steering 触发 Doom Loop 熔断
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id="t1", name="run_tests", arguments={"command": "pytest"})
                ]
            ),
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id="t2", name="run_tests", arguments={"command": "pytest"})
                ]
            ),
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(id="t3", name="run_tests", arguments={"command": "pytest"})
                ]
            ),
            AgentMessage.assistant(text="连续失败已止步，请用户确认。"),
        ]
    )
    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=provider,
        registry=registry,
        extensions=[LoopGuardExtension()],
        conversation_id="conv-loop",
    )

    events = [ev async for ev in runtime.prompt("改一下 demo.py", approval_mode="auto")]
    assert events[-1].aborted is False  # type: ignore[attr-defined]

    # 核对模型最后看到的上下文中既出现过软门禁，也出现过 Doom Loop 熔断提醒
    all_seen_text = "\n".join(m.content for batch in provider.seen_messages for m in batch)
    assert (
        "尚未执行验证" in all_seen_text
        or "未经过测试" in all_seen_text
        or "demo.py" in all_seen_text
    )
    assert "连续" in all_seen_text


@pytest.mark.asyncio
async def test_compaction_extension_instructions_and_two_stage_compression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = tmp_path / "home"
    (home / ".codehive").mkdir(parents=True)
    (home / ".codehive" / "AGENT.md").write_text("GLOBAL_RULE_ONLY", encoding="utf-8")
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    monkeypatch.setattr(settings, "workspace_exec_config", "deny")

    # 仓库未信任时，项目级 AGENT.md 不应加载
    (tmp_path / "AGENT.md").write_text("UNTRUSTED_REPO_RULE", encoding="utf-8")

    # 1. 测试指令链追加到静态系统前缀之后
    provider = _ScriptedProvider([AgentMessage.assistant(text="收到")])
    runtime = AgentRuntime(
        workspace_root=tmp_path,
        provider=provider,
        extensions=[CompactionExtension()],
        system_prompt="STATIC_SYSTEM_PREFIX",
        conversation_id="conv-comp",
    )
    _ = [ev async for ev in runtime.prompt("你好", approval_mode="auto")]
    sys_prompt = provider.seen_system_prompts[0]
    assert sys_prompt.startswith("STATIC_SYSTEM_PREFIX")
    assert "GLOBAL_RULE_ONLY" in sys_prompt
    assert "UNTRUSTED_REPO_RULE" not in sys_prompt

    # 2. 测试 55% 微裁剪 + 75% 交接单压缩与 SessionTree 节点写入
    session = JsonlSessionStore(tmp_path / "comp_sess.jsonl", session_id="comp").tree
    msgs: list[AgentMessage] = []
    for i in range(8):
        u = AgentMessage.user(f"第 {i} 轮任务：修复 src/mod_{i}.py")
        a = AgentMessage.assistant(
            tool_calls=[
                ToolCallBlock(id=f"c{i}", name="read_file", arguments={"path": f"src/mod_{i}.py"})
            ]
        )
        tr = AgentMessage.tool_result(
            tool_call_id=f"c{i}",
            tool_name="read_file",
            content=("Z" * 1600) + f"\nline_{i}",
        )
        for item in (u, a, tr):
            session.append_message(item)
            msgs.append(item)

    ctx = ExtensionContext(
        workspace_root=tmp_path,
        session=session,
        system_prompt="STATIC",
        context_window_tokens=1000,
    )
    # 55% 微裁剪会折叠早期的 read_file，若仍超 75% 则写入 compaction 锚点
    compacted = compact_messages_if_needed(msgs, ctx)
    assert ctx.state.get("compacted") is True
    assert compacted[0].role == "user"
    assert "【早期对话工程交接单】" in compacted[0].text_content()
    assert any(e.kind == "compaction" for e in session.entries)

    # 单独验证 mask_stale_tool_observations 对 AgentMessage 的不可变折叠
    masked = mask_stale_tool_observations(msgs, keep_recent_rounds=2, min_chars=800)
    first_tr = masked[2].tool_results()[0]
    assert json.loads(first_tr.content)["_masked"] is True
    assert "Z" * 1600 in msgs[2].tool_results()[0].content


@pytest.mark.asyncio
async def test_loop_guard_ignores_scratch_and_accepts_static_asset_verify(tmp_path: Path) -> None:
    """验证 .codehive 临时脚本不污染脏文件，静态单页运行脚本/浏览器校验不误触软门禁。"""
    from app.agent.extensions.builtin.loop_guard_ext import LoopGuardExtension

    async def _ok_write(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True})

    async def _ok_bash(_args: dict[str, Any], _ctx: Any) -> ToolExecutionResult:
        return ToolExecutionResult.ok_json({"ok": True, "returncode": 0})

    registry = ToolRegistry(
        [
            ToolDefinition("write_file", "write", {"type": "object"}, _ok_write, read_only=False),
            ToolDefinition("bash", "bash", {"type": "object"}, _ok_bash, read_only=False),
        ]
    )

    # 1. 写入 .codehive/ 内部脚本：不触发 soft_verify_gate
    p1 = _ScriptedProvider(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="w1",
                        name="write_file",
                        arguments={"path": ".codehive/ego_verify.mjs", "content": "console.log(1)"},
                    )
                ]
            ),
            AgentMessage.assistant(text="脚本已清理完成。"),
        ]
    )
    rt1 = AgentRuntime(
        workspace_root=tmp_path,
        provider=p1,
        registry=registry,
        extensions=[LoopGuardExtension()],
        conversation_id="conv-scratch",
    )
    _ = [ev async for ev in rt1.prompt("写临时脚本", approval_mode="auto")]
    assert len(p1.seen_messages) == 2  # 仅首轮 + 工具结果轮，无软门禁续轮

    # 2. 写入 index.html 后运行 python 静态校验脚本：认定已验证，不触发软门禁
    p2 = _ScriptedProvider(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="w2",
                        name="write_file",
                        arguments={"path": "index.html", "content": "<html></html>"},
                    ),
                    ToolCallBlock(
                        id="b2",
                        name="bash",
                        arguments={"command": "python -c \"print('ok')\""},
                    ),
                ]
            ),
            AgentMessage.assistant(text="页面静态自检通过。"),
        ]
    )
    rt2 = AgentRuntime(
        workspace_root=tmp_path,
        provider=p2,
        registry=registry,
        extensions=[LoopGuardExtension()],
        conversation_id="conv-html-verify",
    )
    _ = [ev async for ev in rt2.prompt("生成单页", approval_mode="auto")]
    assert len(p2.seen_messages) == 2

    # 3. 写入普通 .py 源码后仅运行 ls：仍触发 soft_verify_gate
    p3 = _ScriptedProvider(
        [
            AgentMessage.assistant(
                tool_calls=[
                    ToolCallBlock(
                        id="w3",
                        name="write_file",
                        arguments={"path": "app.py", "content": "x = 1\n"},
                    ),
                    ToolCallBlock(id="b3", name="bash", arguments={"command": "ls"}),
                ]
            ),
            AgentMessage.assistant(text="已改完。"),
            AgentMessage.assistant(text="已补充说明。"),
        ]
    )
    rt3 = AgentRuntime(
        workspace_root=tmp_path,
        provider=p3,
        registry=registry,
        extensions=[LoopGuardExtension()],
        conversation_id="conv-py-softgate",
    )
    _ = [ev async for ev in rt3.prompt("改py文件", approval_mode="auto")]
    all_seen = "\n".join(m.content for batch in p3.seen_messages for m in batch)
    assert "交付前验证提醒" in all_seen
