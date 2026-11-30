# ruff: noqa: E402
"""Phase 3 阶段 B 后端集成测试（主循环、API 与断线恢复，无真实 Postgres 依赖）。"""

from __future__ import annotations

import pytest

pytest.skip('基线验收测试：待 M2-M4 对应扩展迁回后解除跳过', allow_module_level=True)


import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest

from app.agents import chat_tools, interactions
from app.agents.approval_session import get_session_approvals
from app.agents.chat_tools import BUILTIN_SCHEMAS
from app.ai.gateway import ToolCall, ToolLLMResult
from app.core.config import settings
from app.core.db import get_db
from app.harness.contracts import Enforcement
from app.agent.sandbox.execution import CommandRiskLevel
from app.kb.hot_graph import get_hot_graph, get_index_scheduler
from app.main import app
from app.services import ai_settings_service, chat_service, workspace_service
from app.services.chat import prepare as chat_prepare
from app.services.chat import session_runner
from app.services.chat import stream as chat_stream
from app.services.chat import tools as chat_tools_svc
from app.services.chat.types import PreparedChat
from app.services.execution_root import ExecutionRoot, bind_execution_root, clear_execution_roots


class _FakeSession:
    """轻量异步数据库会话替身，使路由与流式测试脱离真实 Postgres 独立运行。"""

    def __init__(
        self,
        *,
        latest_assistant_content: str | None = None,
        conversation: Any = None,
    ) -> None:
        self.latest_assistant_content = latest_assistant_content
        self.conversation = conversation
        self.committed = False

    async def execute(self, _stmt: Any) -> Any:
        content = self.latest_assistant_content

        class _Result:
            def scalar_one_or_none(self_inner) -> Any:
                if content is None:
                    return None
                return SimpleNamespace(content=content)

        return _Result()

    async def scalar(self, _stmt: Any) -> int:
        return 0

    async def get(self, _model: Any, _pk: Any) -> Any:
        return self.conversation

    def add(self, _obj: Any) -> None:
        return None

    async def flush(self) -> None:
        return None

    async def commit(self) -> None:
        self.committed = True

    async def rollback(self) -> None:
        return None

    @asynccontextmanager
    async def begin_nested(self):
        yield self


@asynccontextmanager
async def _noop_session_ctx():
    yield _FakeSession()


def _parse_sse_frames(raw_text: str) -> list[tuple[int | None, str, dict[str, Any]]]:
    """解析标准 SSE 文本帧为 `(seq, event, payload)` 列表。"""
    frames: list[tuple[int | None, str, dict[str, Any]]] = []
    for block in raw_text.strip().split("\n\n"):
        if not block.strip():
            continue
        seq: int | None = None
        event_name = ""
        data_raw = ""
        for line in block.splitlines():
            if line.startswith("id: "):
                val = line[4:].strip()
                if val.isdigit():
                    seq = int(val)
            elif line.startswith("event: "):
                event_name = line[7:].strip()
            elif line.startswith("data: "):
                data_raw = line[6:]
        if event_name:
            frames.append((seq, event_name, json.loads(data_raw or "{}")))
    return frames


@pytest.fixture(autouse=True)
def _isolated_global_registries(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """隔离全部进程内全局状态并关闭非本文件关注的记忆/外置数据库开销。"""
    get_session_approvals().clear()
    clear_execution_roots()
    interactions._PENDING.clear()
    session_runner._RUNS.clear()
    chat_tools._SESSION_READ_RECORDS.clear()
    chat_tools.clear_path_recall_cache()
    get_hot_graph().clear_workspace(tmp_path)
    monkeypatch.setattr(settings, "memory_v2_enabled", False)
    monkeypatch.setattr(settings, "hooks_enabled", False)
    monkeypatch.setattr(settings, "mcp_enabled", False)
    monkeypatch.setattr(chat_tools_svc, "SessionLocal", lambda: _noop_session_ctx())
    yield
    app.dependency_overrides.clear()
    get_session_approvals().clear()
    clear_execution_roots()
    interactions._PENDING.clear()
    session_runner._RUNS.clear()
    chat_tools._SESSION_READ_RECORDS.clear()
    chat_tools.clear_path_recall_cache()
    get_hot_graph().clear_workspace(tmp_path)


def _setup_route_workspace(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    *,
    ws_id: uuid.UUID | None = None,
    fake_db: _FakeSession | None = None,
) -> tuple[uuid.UUID, Any]:
    resolved_ws_id = ws_id or uuid.uuid4()
    workspace = SimpleNamespace(
        id=resolved_ws_id,
        name="phase3-ws",
        root_path=str(root),
        active_index_job_id=uuid.uuid4(),
    )

    async def _fake_ensure_current(_db: Any) -> Any:
        return None

    async def _fake_get_workspace(_db: Any, target_ws_id: uuid.UUID) -> Any:
        assert target_ws_id == resolved_ws_id
        return workspace

    monkeypatch.setattr(ai_settings_service, "ensure_current", _fake_ensure_current)
    monkeypatch.setattr(workspace_service, "get_workspace", _fake_get_workspace)

    session = fake_db or _FakeSession()

    async def _override_get_db() -> AsyncIterator[_FakeSession]:
        yield session

    app.dependency_overrides[get_db] = _override_get_db
    return resolved_ws_id, workspace


# ---------------------------------------------------------------------------
# 1. 会话级同类审批 + 高危命令永远禁止会话放行 + 拒绝纠偏 + 路由持久化透传
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_session_approval_flow_redline_and_reject_feedback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    a_file = src_dir / "a.py"
    a_file.write_text("VALUE = 1\n", encoding="utf-8")

    ws_id, _ = _setup_route_workspace(monkeypatch, tmp_path)
    conv_id = uuid.uuid4()

    persisted_requests: list[dict[str, Any]] = []
    persisted_decisions: list[dict[str, Any]] = []

    async def _fake_persist_req(request_id: str, **kwargs: Any) -> bool:
        persisted_requests.append({"request_id": request_id, **kwargs})
        return True

    async def _fake_persist_dec(request_id: str, **kwargs: Any) -> bool:
        persisted_decisions.append({"request_id": request_id, **kwargs})
        return True

    monkeypatch.setattr(interactions, "persist_approval_request_safely", _fake_persist_req)
    monkeypatch.setattr(interactions, "persist_approval_decision_safely", _fake_persist_dec)

    exec_calls: list[Any] = []

    class FakeExecService:
        async def execute(self, req: Any) -> Any:
            exec_calls.append(req.command)
            return SimpleNamespace(
                ok=True,
                returncode=0,
                stdout="1 passed",
                stderr="",
                timed_out=False,
                enforcement=Enforcement.PARTIAL,
                duration_s=0.05,
                warning=None,
                log_path=None,
                risk_level=CommandRiskLevel.STANDARD,
            )

    monkeypatch.setattr("app.agent.sandbox.execution.get_execution_service", lambda: FakeExecService())

    # 先读取 src/a.py 满足 Read-Before-Edit 守卫
    await chat_tools.run_builtin(
        "read_file",
        {"path": "src/a.py"},
        db=None,  # type: ignore[arg-type]
        index_job_id=None,
        root=tmp_path,
        conversation_id=conv_id,
    )

    class ApprovalScenarioGateway:
        def __init__(self) -> None:
            self.round = 0

        async def complete_with_tools(
            self, messages: Any, tools: Any, **kwargs: Any
        ) -> ToolLLMResult:
            self.round += 1
            if self.round == 1:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="call-cmd-1",
                            name="run_command",
                            arguments=json.dumps({"command": "pytest tests/test_a.py"}),
                        )
                    ],
                )
            if self.round == 2:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="call-cmd-2",
                            name="run_command",
                            arguments=json.dumps({"command": "pytest tests/test_b.py"}),
                        )
                    ],
                )
            if self.round == 3:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="call-edit-reject",
                            name="edit_file",
                            arguments=json.dumps(
                                {
                                    "path": "src/a.py",
                                    "old_string": "VALUE = 1",
                                    "new_string": "VALUE = 999",
                                }
                            ),
                        )
                    ],
                )
            if self.round == 4:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="call-edit-allow",
                            name="edit_file",
                            arguments=json.dumps(
                                {
                                    "path": "src/a.py",
                                    "old_string": "VALUE = 1",
                                    "new_string": "VALUE = 2",
                                }
                            ),
                        )
                    ],
                )
            if self.round == 5:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="call-write-same-dir",
                            name="write_file",
                            arguments=json.dumps(
                                {
                                    "path": "src/b.py",
                                    "content": "B = 2\n",
                                }
                            ),
                        )
                    ],
                )
            if self.round == 6:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="call-danger-1",
                            name="run_command",
                            arguments=json.dumps({"command": "rm -rf /"}),
                        )
                    ],
                )
            if self.round == 7:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="call-danger-2",
                            name="run_command",
                            arguments=json.dumps({"command": "rm -rf tmp_dir"}),
                        )
                    ],
                )
            if self.round == 8:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="call-ask-1",
                            name="ask_user",
                            arguments=json.dumps(
                                {"question": "确认交付？", "options": ["确认", "取消"]}
                            ),
                        )
                    ],
                )
            return ToolLLMResult(content="全部审批流程执行完毕。")

    prepared = PreparedChat(
        conversation_id=conv_id,
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "run"}],
        injection_warnings=[],
        root=str(tmp_path),
        workspace_id=ws_id,
        question="测试会话审批与红线",
        approval_mode="ask",
    )

    approval_events: list[dict[str, Any]] = []
    question_events: list[dict[str, Any]] = []
    messages = list(prepared.messages)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        loop_gen = chat_tools_svc._run_tool_loop(
            ApprovalScenarioGateway(),
            messages,
            BUILTIN_SCHEMAS,
            {},
            prepared,
            [],
        )
        while True:
            try:
                ev_name, ev_payload = await anext(loop_gen)
            except StopAsyncIteration:
                break

            if ev_name == "approval":
                approval_events.append(ev_payload)
                idx = len(approval_events)
                pending = interactions.list_pending(str(conv_id))
                assert len(pending) == 1
                assert pending[0]["id"] == ev_payload["id"]

                if idx == 1:
                    # 首次 pytest：允许本会话同类放行
                    assert ev_payload["can_allow_session"] is True
                    assert ev_payload["risk_level"] == "standard"
                    resp = await client.post(
                        f"/api/workspaces/{ws_id}/chat/interactions/{ev_payload['id']}",
                        json={"approved": True, "scope": "session"},
                    )
                    assert resp.status_code == 200 and resp.json() == {"ok": True}
                elif idx == 2:
                    # 第 1 次 edit_file：拒绝并携带纠偏建议
                    assert ev_payload["can_allow_session"] is True
                    assert ev_payload["risk_level"] == "standard"
                    resp = await client.post(
                        f"/api/workspaces/{ws_id}/chat/interactions/{ev_payload['id']}",
                        json={"approved": False, "answer": "请改为 VALUE = 2"},
                    )
                    assert resp.status_code == 200 and resp.json() == {"ok": True}
                elif idx == 3:
                    # 第 2 次 edit_file：放行 src 目录同目录写操作
                    assert ev_payload["can_allow_session"] is True
                    assert ev_payload["risk_level"] == "standard"
                    resp = await client.post(
                        f"/api/workspaces/{ws_id}/chat/interactions/{ev_payload['id']}",
                        json={"approved": True, "scope": "session"},
                    )
                    assert resp.status_code == 200 and resp.json() == {"ok": True}
                elif idx in (4, 5):
                    # 两次高危 rm -rf：永远 can_allow_session=False、risk_level="dangerous"
                    # 即使请求强行传入 scope="session"，也不得写入白名单，第 2 次必须继续弹窗拦截
                    assert ev_payload["can_allow_session"] is False
                    assert ev_payload["risk_level"] == "dangerous"
                    resp = await client.post(
                        f"/api/workspaces/{ws_id}/chat/interactions/{ev_payload['id']}",
                        json={"approved": idx == 4, "scope": "session"},
                    )
                    assert resp.status_code == 200 and resp.json() == {"ok": True}
            elif ev_name == "question":
                question_events.append(ev_payload)
                pending = interactions.list_pending(str(conv_id))
                assert len(pending) == 1
                assert pending[0]["kind"] == "question"
                assert pending[0]["id"] == ev_payload["id"]
                resp = await client.post(
                    f"/api/workspaces/{ws_id}/chat/interactions/{ev_payload['id']}",
                    json={"answer": "确认"},
                )
                assert resp.status_code == 200 and resp.json() == {"ok": True}

    # 总共只弹出 5 次 approval（call-cmd-2 与 call-write-same-dir 免再弹确认）
    assert len(approval_events) == 5
    assert [ev["tool"] for ev in approval_events] == [
        "run_command",
        "edit_file",
        "edit_file",
        "run_command",
        "run_command",
    ]
    assert len(question_events) == 1

    # 验证拒绝纠偏文案进入 tool message，且第 1 次 edit 未落盘、第 2 次 edit 与同目录 write 成功落盘
    tool_msgs = [m["content"] for m in messages if m.get("role") == "tool"]
    assert any("请改为 VALUE = 2" in msg for msg in tool_msgs)
    assert a_file.read_text(encoding="utf-8") == "VALUE = 2\n"
    assert (src_dir / "b.py").read_text(encoding="utf-8") == "B = 2\n"
    assert len(exec_calls) == 3  # pytest a, pytest b, rm -rf /（最后 rm -rf tmp_dir 被拒绝）
    assert any(d["scope"] == "session" for d in persisted_decisions)
    assert len(persisted_requests) == 5


# ---------------------------------------------------------------------------
# 2. 懒创建 Turn Checkpoint + done 携带 turn_checkpoint_id + 路由整轮无损回滚
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_turn_checkpoint_lazy_create_and_route_restore(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    src_dir = tmp_path / "src"
    src_dir.mkdir()
    a_file = src_dir / "a.py"
    b_file = src_dir / "b.py"
    a_file.write_text("A = 1\n", encoding="utf-8", newline="")
    b_file.write_text("B = 1\n", encoding="utf-8", newline="")

    ws_id, _ = _setup_route_workspace(monkeypatch, tmp_path)
    conv_id = uuid.uuid4()

    # 打桩 stream.py 的 DB 辅助调用，使 stream_answer 无 Postgres 运行到底
    monkeypatch.setattr(chat_stream, "SessionLocal", lambda: _noop_session_ctx())

    async def _fake_norm(_s: Any, _job: Any, content: str, _root: Path) -> tuple[str, list[Any]]:
        return content, []

    async def _fake_verify(_s: Any, _job: Any, _content: str, _root: Path) -> Any:
        return SimpleNamespace(unverified=[])

    async def _fake_save(
        _s: Any,
        conversation_id: uuid.UUID,
        content: str,
        citations: Any,
        stats: Any,
        steps: Any,
        todos: Any,
        changed_files: Any,
    ) -> Any:
        return SimpleNamespace(id=uuid.uuid4())

    async def _fake_record_turn(*args: Any, **kwargs: Any) -> bool:
        return True

    async def _fake_collect_changed(_prepared: Any) -> list[dict[str, str]]:
        return []

    monkeypatch.setattr(chat_stream, "normalize_citations", _fake_norm)
    monkeypatch.setattr(chat_stream, "verify_references", _fake_verify)
    monkeypatch.setattr(chat_stream, "_save_assistant", _fake_save)
    monkeypatch.setattr(chat_stream, "record_turn_safely", _fake_record_turn)
    monkeypatch.setattr(chat_stream, "_collect_changed_files", _fake_collect_changed)

    # 2a. 纯只读问答：不产生 cp-turn-* 文件，且 done payload 不含 turn_checkpoint_id 键
    class ReadOnlyGateway:
        configured = True

        def __init__(self) -> None:
            self.round = 0

        async def complete_with_tools(self, *_args: Any, **_kwargs: Any) -> ToolLLMResult:
            self.round += 1
            if self.round == 1:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="ro-1",
                            name="read_file",
                            arguments=json.dumps({"path": "src/a.py"}),
                        )
                    ],
                )
            return ToolLLMResult(content="只读查看完毕。")

    monkeypatch.setattr(chat_stream, "LLMGateway", lambda: ReadOnlyGateway())
    ro_prepared = PreparedChat(
        conversation_id=conv_id,
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "读文件"}],
        injection_warnings=[],
        root=str(tmp_path),
        workspace_id=ws_id,
        question="查看 src/a.py",
        approval_mode="auto",
    )
    ro_events = [ev async for ev in chat_stream.stream_answer(ro_prepared)]
    ro_done = dict(ro_events[-1][1])
    assert ro_events[-1][0] == "done"
    assert "turn_checkpoint_id" not in ro_done
    cp_dir = tmp_path / ".codehive" / "checkpoints" / str(conv_id)
    assert not cp_dir.exists() or not list(cp_dir.glob("cp-turn-*.json"))

    # 2b. 多步写入（多次 edit_file 同一文件 + write_file 新建 + apply_patch）
    class MultiWriteGateway:
        configured = True

        def __init__(self) -> None:
            self.round = 0

        async def complete_with_tools(self, *_args: Any, **_kwargs: Any) -> ToolLLMResult:
            self.round += 1
            if self.round == 1:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="r-a",
                            name="read_file",
                            arguments=json.dumps({"path": "src/a.py"}),
                        ),
                        ToolCall(
                            id="r-b",
                            name="read_file",
                            arguments=json.dumps({"path": "src/b.py"}),
                        ),
                    ],
                )
            if self.round == 2:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="e-a-1",
                            name="edit_file",
                            arguments=json.dumps(
                                {
                                    "path": "src/a.py",
                                    "old_string": "A = 1",
                                    "new_string": "A = 2",
                                }
                            ),
                        )
                    ],
                )
            if self.round == 3:
                return ToolLLMResult(
                    content="",
                    tool_calls=[
                        ToolCall(
                            id="e-a-2",
                            name="edit_file",
                            arguments=json.dumps(
                                {
                                    "path": "src/a.py",
                                    "old_string": "A = 2",
                                    "new_string": "A = 3",
                                }
                            ),
                        ),
                        ToolCall(
                            id="w-c",
                            name="write_file",
                            arguments=json.dumps({"path": "src/c.py", "content": "C = 1\n"}),
                        ),
                        ToolCall(
                            id="p-b",
                            name="apply_patch",
                            arguments=json.dumps(
                                {
                                    "patch": "--- a/src/b.py\n+++ b/src/b.py\n@@ -1,1 +1,1 @@\n-B = 1\n+B = 99\n"
                                }
                            ),
                        ),
                    ],
                )
            return ToolLLMResult(content="已完成多文件重构。")

    monkeypatch.setattr(chat_stream, "LLMGateway", lambda: MultiWriteGateway())
    write_prepared = PreparedChat(
        conversation_id=conv_id,
        index_job_id=uuid.uuid4(),
        citations=[],
        hits=[],
        messages=[{"role": "system", "content": "sys"}, {"role": "user", "content": "改文件"}],
        injection_warnings=[],
        root=str(tmp_path),
        workspace_id=ws_id,
        question="整轮重构 src 下多个文件",
        approval_mode="auto",
    )
    try:
        events = [ev async for ev in chat_stream.stream_answer(write_prepared)]
    finally:
        get_index_scheduler().clear(ws_id)

    done_event_name, done_payload = events[-1]
    assert done_event_name == "done"
    turn_cp_id = done_payload.get("turn_checkpoint_id", "")
    assert turn_cp_id.startswith("cp-turn-")
    assert a_file.read_text(encoding="utf-8") == "A = 3\n"
    assert b_file.read_text(encoding="utf-8") == "B = 99\n"
    assert (src_dir / "c.py").read_text(encoding="utf-8") == "C = 1\n"

    # 通过 API 路由回滚该 Turn Checkpoint
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        cp_list_resp = await client.get(
            f"/api/workspaces/{ws_id}/conversations/{conv_id}/checkpoints"
        )
        assert cp_list_resp.status_code == 200
        assert any(item["id"] == turn_cp_id for item in cp_list_resp.json())

        restore_resp = await client.post(
            f"/api/workspaces/{ws_id}/conversations/{conv_id}/checkpoints/{turn_cp_id}/restore"
        )
        assert restore_resp.status_code == 200
        body = restore_resp.json()
        assert body["ok"] is True
        assert body["checkpoint_id"] == turn_cp_id
        assert body["restored"] == body["restored_files"]
        assert set(body["restored"]) == {"src/a.py", "src/b.py", "src/c.py"}

    assert a_file.read_text(encoding="utf-8") == "A = 1\n"
    assert b_file.read_text(encoding="utf-8") == "B = 1\n"
    assert not (src_dir / "c.py").exists()


# ---------------------------------------------------------------------------
# 3. GET /status + GET /stream?after_seq=... 增量续连 + 无任务空流
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_status_and_incremental_stream_reconnect(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws_id, _ = _setup_route_workspace(monkeypatch, tmp_path)
    conv_id = uuid.uuid4()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        # 3a. 无活跃任务：status 返回全闲置；GET /stream 立即返回 200 空流且不建任务
        status_idle = await client.get(f"/api/workspaces/{ws_id}/conversations/{conv_id}/status")
        assert status_idle.status_code == 200
        idle_data = status_idle.json()
        assert {
            "running": idle_data["running"],
            "finished": idle_data["finished"],
            "last_seq": idle_data["last_seq"],
            "pending_interactions": idle_data["pending_interactions"],
            "session_approval_rules": idle_data["session_approval_rules"],
        } == {
            "running": False,
            "finished": False,
            "last_seq": 0,
            "pending_interactions": [],
            "session_approval_rules": [],
        }
        assert idle_data["execution_root"]["kind"] == "workspace"
        assert idle_data["execution_root"]["root_path"] == str(tmp_path)
        assert idle_data["execution_root"]["conversation_id"] == str(conv_id)

        empty_stream = await client.get(f"/api/workspaces/{ws_id}/conversations/{conv_id}/stream")
        assert empty_stream.status_code == 200
        assert empty_stream.headers["content-type"].startswith("text/event-stream")
        assert empty_stream.text == ""
        assert session_runner.get_run(str(conv_id)) is None

        # 3b. 启动后台 SessionRun：预置 1 条会话规则，运行中挂起 1 个审批交互
        get_session_approvals().allow_for_session(
            str(conv_id), "run_command", json.dumps({"command": "pytest"})
        )
        gate_ready = asyncio.Event()

        async def _mock_stream_answer(
            prepared: PreparedChat,
        ) -> AsyncIterator[tuple[str, dict[str, Any]]]:
            yield (
                "meta",
                {
                    "conversation_id": str(prepared.conversation_id),
                    "citations": [],
                    "injection_warnings": [],
                    "skill": None,
                    "compacted": False,
                },
            )
            item = interactions.create(
                "approval",
                {
                    "tool": "edit_file",
                    "args": "src/a.py",
                    "can_allow_session": True,
                    "risk_level": "standard",
                },
                conversation_id=str(prepared.conversation_id),
                workspace_id=str(prepared.workspace_id or ""),
            )
            yield (
                "approval",
                {
                    "id": item.id,
                    "tool": "edit_file",
                    "args": "src/a.py",
                    "can_allow_session": True,
                    "risk_level": "standard",
                },
            )
            gate_ready.set()
            decision = await interactions.wait(item, timeout=5)
            yield "delta", {"text": f"approved={bool(decision and decision.get('approved'))}"}
            yield (
                "done",
                {
                    "conversation_id": str(prepared.conversation_id),
                    "message_id": str(uuid.uuid4()),
                    "citations": [],
                    "content": "完成",
                },
            )

        monkeypatch.setattr(session_runner, "stream_answer", _mock_stream_answer)

        prepared = PreparedChat(
            conversation_id=conv_id,
            index_job_id=uuid.uuid4(),
            citations=[],
            hits=[],
            messages=[],
            injection_warnings=[],
            root=str(tmp_path),
            workspace_id=ws_id,
        )
        await session_runner.get_or_start_run(prepared)
        await asyncio.wait_for(gate_ready.wait(), timeout=2)

        # 检查 running 状态的 /status
        status_running = await client.get(f"/api/workspaces/{ws_id}/conversations/{conv_id}/status")
        assert status_running.status_code == 200
        data = status_running.json()
        assert data["running"] is True
        assert data["finished"] is False
        assert data["last_seq"] == 2
        assert len(data["pending_interactions"]) == 1
        assert data["pending_interactions"][0]["kind"] == "approval"
        assert len(data["session_approval_rules"]) == 1
        assert data["session_approval_rules"][0]["pattern"] == "pytest"

        pending_id = data["pending_interactions"][0]["id"]

        async def _approve_soon() -> None:
            await asyncio.sleep(0.05)
            res = await client.post(
                f"/api/workspaces/{ws_id}/chat/interactions/{pending_id}",
                json={"approved": True},
            )
            assert res.status_code == 200

        approver = asyncio.create_task(_approve_soon())
        # 通过 after_seq=1 增量续连（应跳过 seq=1 的 meta，仅收到 seq=2,3,4）
        reconnect_resp = await client.get(
            f"/api/workspaces/{ws_id}/conversations/{conv_id}/stream?after_seq=1"
        )
        await approver

        assert reconnect_resp.status_code == 200
        frames = _parse_sse_frames(reconnect_resp.text)
        assert [seq for seq, _, _ in frames] == [2, 3, 4]
        assert [name for _, name, _ in frames] == ["approval", "delta", "done"]
        assert frames[1][2]["text"] == "approved=True"

        # 任务已完成后若仍有未追平事件（Last-Event-ID: 2），依然只回放 seq=3,4 后立即结束
        catchup_resp = await client.get(
            f"/api/workspaces/{ws_id}/conversations/{conv_id}/stream",
            headers={"Last-Event-ID": "2"},
        )
        assert catchup_resp.status_code == 200
        catchup_frames = _parse_sse_frames(catchup_resp.text)
        assert [seq for seq, _, _ in catchup_frames] == [3, 4]

        # 已完全追平（after_seq=4）则返回空流
        caught_up = await client.get(
            f"/api/workspaces/{ws_id}/conversations/{conv_id}/stream?after_seq=4"
        )
        assert caught_up.status_code == 200
        assert caught_up.text == ""


# ---------------------------------------------------------------------------
# 4. POST /approve-plan 同会话提取 Todo、发出 todo 事件并转入执行模式 + ExecutionRoot
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_approve_plan_emits_todos_and_executes_with_plan_mode_false(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    conv_id = uuid.uuid4()
    plan_md = "# 改造计划\n1. 更新 `prepare.py` 接入执行根目录\n2. 运行集成测试验证回归\n"
    fake_conv = SimpleNamespace(id=conv_id, workspace_id=None)
    fake_db = _FakeSession(latest_assistant_content=plan_md, conversation=fake_conv)
    ws_id, workspace = _setup_route_workspace(monkeypatch, tmp_path, fake_db=fake_db)
    fake_conv.workspace_id = ws_id

    captured_calls: list[dict[str, Any]] = []

    async def _fake_prepare_chat(db: Any, ws: Any, payload: Any) -> PreparedChat:
        captured_calls.append(
            {
                "workspace_id": ws.id,
                "conversation_id": payload.conversation_id,
                "plan_mode": payload.plan_mode,
                "approval_mode": payload.approval_mode,
                "message": payload.message,
            }
        )
        return PreparedChat(
            conversation_id=conv_id,
            index_job_id=workspace.active_index_job_id,
            citations=[],
            hits=[],
            messages=[],
            injection_warnings=[],
            root=str(tmp_path),
            workspace_id=ws.id,
            question=payload.message,
            approval_mode=payload.approval_mode,
            plan_mode=payload.plan_mode,
        )

    monkeypatch.setattr(chat_service, "prepare_chat", _fake_prepare_chat)

    # 打桩 stream_answer 依赖：使用真实 _stream_answer 来校验 todo 事件与 done
    monkeypatch.setattr(chat_stream, "SessionLocal", lambda: _noop_session_ctx())
    monkeypatch.setattr(
        chat_stream,
        "LLMGateway",
        lambda: SimpleNamespace(configured=False),
    )

    async def _fake_norm(_s: Any, _job: Any, content: str, _root: Path) -> tuple[str, list[Any]]:
        return content, []

    async def _fake_verify(_s: Any, _job: Any, _content: str, _root: Path) -> Any:
        return SimpleNamespace(unverified=[])

    async def _fake_save(
        _s: Any,
        conversation_id: uuid.UUID,
        content: str,
        citations: Any,
        stats: Any,
        steps: Any,
        todos: Any,
        changed_files: Any,
    ) -> Any:
        # 校验 initial_todos 在执行流结束后同样落库
        assert len(todos) == 2
        return SimpleNamespace(id=uuid.uuid4())

    async def _fake_record_turn(*args: Any, **kwargs: Any) -> bool:
        return True

    async def _fake_collect_changed(_prepared: Any) -> list[dict[str, str]]:
        return []

    monkeypatch.setattr(chat_stream, "normalize_citations", _fake_norm)
    monkeypatch.setattr(chat_stream, "verify_references", _fake_verify)
    monkeypatch.setattr(chat_stream, "_save_assistant", _fake_save)
    monkeypatch.setattr(chat_stream, "record_turn_safely", _fake_record_turn)
    monkeypatch.setattr(chat_stream, "_collect_changed_files", _fake_collect_changed)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        # 4a. plan_text 为空时回退取最新 assistant 消息，提取 Todo 并发出 todo 事件
        resp = await client.post(
            f"/api/workspaces/{ws_id}/conversations/{conv_id}/approve-plan",
            json={
                "plan_text": "",
                "feedback": "请优先保证向后兼容",
                "approval_mode": "auto",
            },
        )
        assert resp.status_code == 200
        frames = _parse_sse_frames(resp.text)
        names = [name for _, name, _ in frames]
        assert names[0] == "meta"
        assert "todo" in names
        assert names[-1] == "done"

        todo_payload = next(payload for _, name, payload in frames if name == "todo")
        assert todo_payload == {
            "items": [
                {"content": "更新 prepare.py 接入执行根目录", "status": "pending"},
                {"content": "运行集成测试验证回归", "status": "pending"},
            ]
        }

        assert len(captured_calls) == 1
        call = captured_calls[0]
        assert call["conversation_id"] == conv_id
        assert call["plan_mode"] is False
        assert call["approval_mode"] == "auto"
        assert "更新 prepare.py 接入执行根目录" in call["message"]
        assert "请优先保证向后兼容" in call["message"]

        # 4b. 若既无传入 plan_text、会话中也没有 assistant 消息，返回 400
        fake_db.latest_assistant_content = None
        missing_resp = await client.post(
            f"/api/workspaces/{ws_id}/conversations/{conv_id}/approve-plan",
            json={"plan_text": "   "},
        )
        assert missing_resp.status_code == 400
        assert missing_resp.json()["error"]["code"] == "plan_not_found"


@pytest.mark.asyncio
async def test_prepare_chat_resolves_bound_execution_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    main_ws = tmp_path / "main"
    wt_dir = tmp_path / "worktree"
    main_ws.mkdir()
    wt_dir.mkdir()

    ws_id = uuid.uuid4()
    conv_id = uuid.uuid4()
    workspace = SimpleNamespace(
        id=ws_id,
        root_path=str(main_ws),
        active_index_job_id=uuid.uuid4(),
    )
    conversation = SimpleNamespace(
        id=conv_id,
        workspace_id=ws_id,
        summary="",
        summary_count=0,
        context_stats={},
    )
    bind_execution_root(
        conv_id,
        ExecutionRoot(
            root_path=wt_dir,
            kind="worktree",
            workspace_id=ws_id,
            conversation_id=conv_id,
            branch="codehive/phase3",
        ),
    )

    async def _fake_conv_for(_db: Any, _ws: Any, _payload: Any) -> Any:
        return conversation

    async def _fake_load_history(_db: Any, _conv: Any, _msg_id: Any) -> list[Any]:
        return []

    monkeypatch.setattr(chat_prepare, "_conversation_for", _fake_conv_for)
    monkeypatch.setattr(chat_prepare, "_load_history", _fake_load_history)

    from app.schemas.chat import ChatRequest

    prepared = await chat_prepare.prepare_chat(
        _FakeSession(conversation=None),  # type: ignore[arg-type]
        workspace,  # type: ignore[arg-type]
        ChatRequest(message="检查工作根目录", conversation_id=conv_id, auto_retrieve=False),
    )
    assert prepared.root == str(wt_dir)
