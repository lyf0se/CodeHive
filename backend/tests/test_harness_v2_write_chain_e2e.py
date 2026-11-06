"""H3 终收口：apply_patch 写链端到端闭环（BUILTIN_SCHEMAS + /api/v2 decide 连通）。

一个用例走完整条链，任何一段断链都会被抓住：

1. 模型调用 ``run_builtin("apply_patch")``（apply_patch 已在 BUILTIN_SCHEMAS）→
   待审批形状（不落盘）→ 编排侧 ``request_apply_approval`` 登记持久 pending 行；
2. ``POST /api/v2/commands``（``kind="approval.decide"``，allowed-once）→ 200、
   ``is_executable=True``、``approval/decided`` 事件进 ledger；
3. ``execute_approved_apply`` → 真实落盘（内容对比）+ ``workspace/applied`` 事件；
4. 幂等重放：同 ``command_id`` 再 POST → ``deduplicated=true``、无第二次落盘
   （文件 mtime / 内容与 ledger 行数均不变）；
5. rejected 对照：decide(rejected) → execute 拒绝、文件未变。

真实 PG + 真实文件系统（``tmp_path``）+ 指向真实 ``app`` 的 ASGI 客户端
（``httpx.ASGITransport``，与 ``test_harness_v2_api_commands.py`` 同风格）。
零副作用断言一律用真实文件内容对比 / mtime 对比证明。所有 PG 行使用唯一
id，``finally`` 中删除 ``approval_requests`` / ``ledger_events`` /
``projection_snapshots`` / ``command_inbox`` 本用例行并 commit，不污染开发库。
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import delete, func, select

from app.agents.chat_tools import run_builtin
from app.harness.approval_store import ApprovalStore
from app.harness.contracts import (
    Actor,
    ApprovalDecision,
    ApprovalOutcome,
)
from app.harness.ledger_store import LedgerStore
from app.harness.sandbox import ApplyRejectedError, PatchOverlay, ReadOnlyView
from app.harness.write_gate_bridge import (
    execute_approved_apply,
    request_apply_approval,
)
from app.main import app
from app.models.approval import ApprovalRequestRecord
from app.models.knowledge import CommandInboxRecord
from app.models.ledger import LedgerEventRecord, ProjectionSnapshotRecord

pytestmark = pytest.mark.asyncio(loop_scope="session")

NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)

#: run_builtin 无决定时的待审批 wire 形状（docs/52 §2.3 锁定，这里复验）。
PENDING_SHAPE_KEYS = {
    "ok",
    "pending_approval",
    "request_id",
    "tool",
    "paths",
    "error",
}

MULTI_PATCH = """\
*** Begin Patch
*** Update File: existing.txt
+replaced entirely
*** Add File: notes/new.txt
+created by apply_patch
*** End Patch
"""

ORIGINAL_CONTENT = "original content\n"
UPDATED_CONTENT = "replaced entirely\n"
NEW_FILE_CONTENT = "created by apply_patch\n"


def _workspace(tmp_path: Path) -> tuple[Path, Path]:
    """真实工作区：existing.txt 带可对比的原始内容。"""
    root = tmp_path / "ws"
    root.mkdir()
    target = root / "existing.txt"
    target.write_text(ORIGINAL_CONTENT, encoding="utf-8")
    return root, target


def _decision(
    request_id: str,
    outcome: ApprovalOutcome,
    *,
    decided_seq: int,
) -> ApprovalDecision:
    return ApprovalDecision(
        request_id=request_id,
        outcome=outcome,
        decided_seq=decided_seq,
        actor=Actor.HUMAN,
        reason="write chain e2e",
        decided_at=NOW,
    )


async def _count_events(db_session: Any, *stream_ids: str) -> int:
    return int(
        await db_session.scalar(
            select(func.count())
            .select_from(LedgerEventRecord)
            .where(LedgerEventRecord.stream_id.in_(stream_ids))
        )
        or 0
    )


class Keys:
    """一个用例的唯一键集合与清理逻辑。"""

    def __init__(self) -> None:
        self.token = uuid.uuid4().hex
        self.command_id = f"cmd-{self.token}"
        self.session_id = f"session-{self.token}"
        self.approval_stream = f"approval-{self.token}"
        self.event_stream = f"applied-{self.token}"
        self.workspace_id = f"ws-{self.token}"
        self.change_id = f"change-{self.token}"


@pytest_asyncio.fixture(loop_scope="session")
async def e2e_keys(db_session):
    value = Keys()
    try:
        yield value
    finally:
        await db_session.execute(
            delete(ApprovalRequestRecord).where(
                ApprovalRequestRecord.stream_id == value.approval_stream
            )
        )
        await db_session.execute(
            delete(LedgerEventRecord).where(
                LedgerEventRecord.stream_id.in_(
                    [value.approval_stream, value.event_stream]
                )
            )
        )
        await db_session.execute(
            delete(ProjectionSnapshotRecord).where(
                ProjectionSnapshotRecord.stream_id.in_(
                    [value.approval_stream, value.event_stream]
                )
            )
        )
        await db_session.execute(
            delete(CommandInboxRecord).where(
                CommandInboxRecord.session_id == value.session_id
            )
        )
        await db_session.commit()


@pytest_asyncio.fixture(loop_scope="session")
async def api_client():
    """指向真实 ``app`` 的 ASGI 客户端（真实 HTTP，不发假请求）。"""
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(
        transport=transport, base_url="http://testserver"
    ) as client:
        yield client


def _decide_body(keys: Keys, request_id: str, outcome: str) -> dict[str, Any]:
    return {
        "command_id": keys.command_id,
        "kind": "approval.decide",
        "session_id": keys.session_id,
        "payload": {
            "request_id": request_id,
            "outcome": outcome,
            "reason": "write chain e2e",
            "workspace_id": keys.workspace_id,
        },
    }


async def _call_apply_patch_pending(
    db_session: Any,
    keys: Keys,
    root: Path,
) -> dict[str, Any]:
    """第 1 段：模型调用 apply_patch → 待审批形状 + 持久 pending 审批行。

    ``request_id`` 由 call_id 确定性派生（``approval-apply_patch-<call_id>``），
    编排侧从 wire 形状还原 call_id 后幂等登记，保证 wire 里的 request_id 与
    持久行严格一致（闭环不打断）。
    """
    output, citations = await run_builtin(
        "apply_patch",
        {"patch": MULTI_PATCH},
        db=db_session,
        index_job_id=None,
        root=root,
    )
    assert citations == []
    assert set(output) == PENDING_SHAPE_KEYS
    assert output["ok"] is False
    assert output["pending_approval"] is True
    assert output["tool"] == "apply_patch"
    assert output["paths"] == ["existing.txt", "notes/new.txt"]
    assert output["request_id"].startswith("approval-apply_patch-tool-call-")

    store = ApprovalStore(db_session)
    call_id = output["request_id"].removeprefix("approval-apply_patch-")
    row = await request_apply_approval(
        store,
        call_id=call_id,
        patch_summary="write chain e2e",
        stream_id=keys.approval_stream,
    )
    await db_session.commit()
    assert row["request_id"] == output["request_id"]
    assert row["status"] == "pending"
    assert row["outcome"] is None
    assert row["kind"] == "tool"
    pending = await store.list_pending(keys.approval_stream)
    assert [item["request_id"] for item in pending] == [output["request_id"]]
    return output


async def test_write_chain_e2e_allowed_once_decide_apply_and_replay(
    db_session, e2e_keys, api_client, tmp_path
) -> None:
    """allowed-once 全链：pending → decide → 落盘 + applied 事件 → 重放不双写。"""
    keys = e2e_keys
    root, target = _workspace(tmp_path)
    store = ApprovalStore(db_session)
    ledger = LedgerStore(db_session)

    # -- 第 1 段：模型调用 → 待审批形状 + pending 行；真实文件系统未变。
    output = await _call_apply_patch_pending(db_session, keys, root)
    request_id = output["request_id"]
    assert target.read_text(encoding="utf-8") == ORIGINAL_CONTENT
    assert not (root / "notes").exists()

    # -- 第 2 段：POST /api/v2/commands (approval.decide, allowed-once)。
    body = _decide_body(keys, request_id, "allowed-once")
    response = await api_client.post("/api/v2/commands", json=body)
    assert response.status_code == 200
    payload = response.json()
    assert payload["deduplicated"] is False
    assert payload["status"] == "completed"
    result = payload["result"]
    assert result["request_id"] == request_id
    assert result["outcome"] == "allowed-once"
    # 审批行已 decided，且 fail-closed 口径下允许执行。
    assert await store.is_executable(request_id) is True
    # approval/decided 事件已进 ledger（审批 stream）。
    decided_events = await ledger.window(keys.approval_stream)
    assert [(event.seq, event.type) for event in decided_events] == [
        (result["seq"], "approval/decided")
    ]
    assert decided_events[0].payload["outcome"] == "allowed-once"
    assert decided_events[0].payload["request_id"] == request_id

    # -- 第 3 段：execute_approved_apply → 真实落盘 + workspace/applied 事件。
    overlay = PatchOverlay(base=ReadOnlyView(root))
    overlay.apply_patch(MULTI_PATCH)
    written = await execute_approved_apply(
        store,
        _decision(request_id, ApprovalOutcome.ALLOWED_ONCE, decided_seq=result["decided_seq"]),
        overlay=overlay,
        workspace_root=root,
        ledger_store=ledger,
        event_stream_id=keys.event_stream,
        workspace_id=keys.workspace_id,
        change_id=keys.change_id,
    )
    await db_session.commit()
    assert written == ["existing.txt", "notes/new.txt"]
    # 内容对比：真实落盘内容逐字正确（含新目录）。
    assert target.read_text(encoding="utf-8") == UPDATED_CONTENT
    assert (root / "notes" / "new.txt").read_text(encoding="utf-8") == NEW_FILE_CONTENT

    applied_events = await ledger.window(keys.event_stream)
    assert [(event.seq, event.type) for event in applied_events] == [
        (1, "workspace/applied")
    ]
    assert applied_events[0].payload["paths"] == written
    assert applied_events[0].payload["change_id"] == keys.change_id
    # 事件不塞文件内容。
    assert NEW_FILE_CONTENT not in str(applied_events[0].payload)

    # 落盘后的真实状态基线（mtime / 内容 / ledger 行数），供幂等重放对照。
    target_mtime = target.stat().st_mtime_ns
    new_file_mtime = (root / "notes" / "new.txt").stat().st_mtime_ns
    events_before_replay = await _count_events(
        db_session, keys.approval_stream, keys.event_stream
    )

    # -- 第 4 段：幂等重放（同 command_id）→ deduplicated、无第二次落盘。
    replay = await api_client.post("/api/v2/commands", json=body)
    assert replay.status_code == 200
    replay_payload = replay.json()
    assert replay_payload["deduplicated"] is True
    assert replay_payload["status"] == "completed"
    assert replay_payload["result"] == result
    # 文件未被第二次写入：mtime 与内容都不变。
    assert target.stat().st_mtime_ns == target_mtime
    assert (root / "notes" / "new.txt").stat().st_mtime_ns == new_file_mtime
    assert target.read_text(encoding="utf-8") == UPDATED_CONTENT
    assert (root / "notes" / "new.txt").read_text(encoding="utf-8") == NEW_FILE_CONTENT
    # ledger 行数不变（重放不产生第二条事件）。
    assert (
        await _count_events(db_session, keys.approval_stream, keys.event_stream)
        == events_before_replay
    )


async def test_write_chain_e2e_rejected_decision_never_writes(
    db_session, e2e_keys, api_client, tmp_path
) -> None:
    """rejected 对照：decide(rejected) → execute 拒绝、文件未变、无 applied 事件。"""
    keys = e2e_keys
    root, target = _workspace(tmp_path)
    store = ApprovalStore(db_session)
    ledger = LedgerStore(db_session)

    output = await _call_apply_patch_pending(db_session, keys, root)
    request_id = output["request_id"]

    body = _decide_body(keys, request_id, "rejected")
    response = await api_client.post("/api/v2/commands", json=body)
    assert response.status_code == 200
    result = response.json()["result"]
    assert result["outcome"] == "rejected"
    # fail-closed：rejected 永不可执行。
    assert await store.is_executable(request_id) is False

    overlay = PatchOverlay(base=ReadOnlyView(root))
    overlay.apply_patch(MULTI_PATCH)
    with pytest.raises(ApplyRejectedError, match="not executable"):
        await execute_approved_apply(
            store,
            _decision(request_id, ApprovalOutcome.REJECTED, decided_seq=result["decided_seq"]),
            overlay=overlay,
            workspace_root=root,
            ledger_store=ledger,
            event_stream_id=keys.event_stream,
            workspace_id=keys.workspace_id,
        )
    await db_session.commit()
    # 内容对比：真实工作区一个字节都没变。
    assert target.read_text(encoding="utf-8") == ORIGINAL_CONTENT
    assert not (root / "notes").exists()
    # 只有 approval/decided 事件；workspace/applied 事件不存在。
    assert await _count_events(db_session, keys.event_stream) == 0
    decided_events = await ledger.window(keys.approval_stream)
    assert [(event.seq, event.type) for event in decided_events] == [
        (result["seq"], "approval/decided")
    ]
    assert decided_events[0].payload["outcome"] == "rejected"
