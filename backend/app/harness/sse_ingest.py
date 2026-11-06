"""H2 写侧收口：v1 SSE 事件 → ledger 事件的**纯函数**翻译（ingest 面）。

docs/25 §6.3：现有 ``POST /chat/stream`` 降级为 SSECompatAdapter，从 ledger
实时事件翻译旧事件名；:mod:`app.harness.sse_compat` 是那条「ledger → v1」的
读侧翻译。本模块是它的**反向**测试面：写侧在产出每个 v1 SSE 事件时，把同一
事件按 v1 语义翻译成 ledger 事件，供 ``app/services/chat/stream.py`` 在事件
边界登记进 ``ledger_events``——**不改变发给客户端的 wire 形状**。

设计约束（与 :mod:`app.harness.sse_compat` 对偶）：

- **映射表与 sse_compat 严格互逆。** :data:`V1_TO_LEDGER` 覆盖 v1 权威清单
  的全部 8 个事件名（``tests/fixtures/harness_v2/sse_v1_events.json``），每个
  ledger ``type`` 经 ``sse_compat.LEDGER_TO_V1`` 必须映射回原 v1 事件名（测试
  反查，防止两表漂移）。``step`` 在 sse_compat 里有三个来源
  （``run/step`` / ``tool/call`` / ``tool/result``），反向不可区分，这里取
  语义最直接的 ``run/step``；``error`` 同理取 ``error`` 而非 ``run/error``。
- **payload 原样透传。** ledger 事件 ``payload`` 就是 v1 事件 payload 本身
  （不增删键），因此任意一条本模块产出的事件再经 ``sse_compat.to_v1_event``
  翻译，得到的事件名与 payload 与输入一致（往返自洽，测试验证）。
- **未知事件不猜。** 不在 v1 权威清单里的事件名（如内部 ``reasoning`` /
  ``persisted``）返回空列表，不编造 ledger 类型。
- **纯函数。** 不碰数据库、不碰网络、不持有状态；落库由调用方
  （``stream.py`` 的 ``_ingest_event`` 包装）用 ``LedgerStore.append`` 完成。

写侧登记范围（:data:`WRITE_SIDE_INGEST_EVENTS`）——哪些 v1 事件真正落库：

- ``step`` / ``todo`` / ``approval`` / ``question`` / ``error``：事件边界上的
  过程事实，由本刀 ingest；
- ``meta`` / ``done``：终态事实**已由** ``record_turn_safely``（docs/40 钩子）
  以 2 条 ``user/message`` / ``assistant/message`` 覆盖；本模块的纯函数仍能
  翻译它们（映射面完整、供测试与后续 SSECompatAdapter 复用），但写侧不再
  登记，避免同一事实双写（docs/25 §9.2「同一字段只有一个 writer」）；
- ``delta``：逐 token 的瞬态片段，docs/25 §6.1 明确「逐 token delta 不入库」，
  H2 不写库（``sse_compat`` 翻译表同口径），纯函数保留映射供上层 transport。

事件字段约定：

- ``event_id`` 默认 ``f"{stream_id}:{seq}"``，与 ``chat_turn_events`` 同一
  方案；同 stream 内 seq 单调（``LedgerStore.append`` 校验），event_id 不会
  与钩子写的终态事件冲突。
- ``stream_kind`` 固定 ``StreamKind.SESSION``（/chat/stream 是会话流）；
  ``snapshot_id`` / ``policy_id`` / ``causation_id`` / ``correlation_id`` 可由
  调用方传入，默认 ``None``（不编造）。
- ``model_visible`` 可由调用方指定（瞬态事件应传 ``False``）；默认 ``True``。
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from app.harness.contracts import Actor, LedgerEvent, StreamKind

#: v1 事件名 → ledger ``type``。与 :data:`sse_compat.LEDGER_TO_V1` 互逆
#: （``step`` / ``error`` 的多来源反向取规范来源，见模块 docstring）。
V1_TO_LEDGER: dict[str, str] = {
    "meta": "user/message",
    "step": "run/step",
    "todo": "todo/updated",
    "approval": "approval/asked",
    "question": "question/asked",
    "delta": "assistant/delta",
    "error": "error",
    "done": "assistant/message",
}

#: v1 事件名 → ledger ``actor``。与 ``tests/test_harness_v2_sse_compat.py``
#: 的 ``_ACTOR_BY_TYPE`` 对同一 ledger type 的取值一致。
V1_ACTOR: dict[str, Actor] = {
    "meta": Actor.USER,
    "step": Actor.AGENT,
    "todo": Actor.AGENT,
    "approval": Actor.HUMAN,
    "question": Actor.HUMAN,
    "delta": Actor.AGENT,
    "error": Actor.SYSTEM,
    "done": Actor.AGENT,
}

#: 写侧（``stream.py``）真正登记进 ledger 的 v1 事件集合。
#: ``meta`` / ``done`` 由 ``record_turn_safely`` 的 2 条终态事件覆盖，
#: ``delta`` 逐 token 瞬态不入库（docs/25 §6.1 / §6.3，见模块 docstring）。
WRITE_SIDE_INGEST_EVENTS: frozenset[str] = frozenset(
    {"step", "todo", "approval", "question", "error"}
)


def v1_event_to_ledger_events(
    event_name: str,
    payload: dict[str, Any],
    *,
    stream_id: str,
    workspace_id: str,
    seq: int,
    event_id: str | None = None,
    created_at: datetime | None = None,
    snapshot_id: str | None = None,
    policy_id: str | None = None,
    causation_id: str | None = None,
    correlation_id: str | None = None,
    model_visible: bool = True,
) -> list[LedgerEvent]:
    """把一个 v1 SSE 事件翻译成 ledger 事件列表；未知事件名返回 ``[]``。

    参数：

    - ``event_name``：v1 SSE 事件名（8 种，见 :data:`V1_TO_LEDGER`）；
    - ``payload``：v1 事件 payload，**原样**成为 ledger 事件 payload；
    - ``stream_id`` / ``workspace_id``：ledger 流与工作区标识（均非空）；
    - ``seq``：事件序号（从 1 起；衔接校验由 ``LedgerStore.append`` 负责）；
    - ``event_id``：缺省 ``f"{stream_id}:{seq}"``；
    - ``created_at``：缺省当前 UTC；
    - ``model_visible``：瞬态事件（如 delta）应传 ``False``。

    返回值要么是恰好 1 条 ``LedgerEvent``，要么是空列表（未知事件名或
    payload 不是 dict——不猜、不编造）。字段合法性由 ``LedgerEvent``
    ``model_validate`` 保证（非法字段直接抛 ``ValidationError``，fail loud）。
    """
    ledger_type = V1_TO_LEDGER.get(event_name)
    actor = V1_ACTOR.get(event_name)
    if ledger_type is None or actor is None or not isinstance(payload, dict):
        return []
    return [
        LedgerEvent.model_validate(
            {
                "event_id": event_id or f"{stream_id}:{seq}",
                "stream_id": stream_id,
                "stream_kind": StreamKind.SESSION,
                "seq": seq,
                "type": ledger_type,
                "actor": actor,
                "workspace_id": workspace_id,
                "snapshot_id": snapshot_id,
                "policy_id": policy_id,
                "model_visible": model_visible,
                "payload": payload,
                "causation_id": causation_id,
                "correlation_id": correlation_id,
                "created_at": created_at or datetime.now(UTC),
            }
        )
    ]
