"""Harness v2 H5 第一刀 · Trajectory / SessionList 投影 fold（docs/25 §6.2 投影表）。

本模块是**纯函数层**：从 ``LedgerEvent`` 流重放出两个投影快照，供 Run Board /
Trace（``trajectory``）与 Sidebar/History（``session-list``）消费。

- :func:`trajectory_fold`：消费 ``run/*`` / ``node/*`` / ``tool/*`` / ``approval/*``
  类型事件（docs/25 §6.2 ``TrajectoryProjection`` 行），重放出 run 状态、节点
  状态与结算信息；
- :func:`session_list_fold`：消费 session lifecycle（``user/message`` /
  ``assistant/message`` / ``message``）与 run lifecycle（``run/started`` /
  ``run/settled`` 等）事件，重放出每个 stream 的最后活动与消息计数；
- :func:`model_messages_fold`：消费 ``model_visible=True`` 的对话与工具事件，
  重放出 provider messages 列表（docs/25 §6.2 ``ModelMessageProjection`` 行，
  I2 的投影侧——对话可见部分可从 ledger 重建）。

确定性要求与 :func:`app.harness.ledger.chat_snapshot_fold` 相同：**任意事件顺序
重放结果一致**。实现口径：

- 计数类字段（``attempts`` / ``message_count``）只做加法，顺序无关；
- 「取最大」类字段（``started_at_seq`` / ``last_seq`` / ``last_activity_*``）
  用 ``max`` 或「更大 seq 才覆盖」保证由最大 seq 的事件决定；
- 状态类字段（node/run 的 ``status`` / ``error`` / ``finished_seq``）用
  **seq 锚定**：只有当当前事件的 seq 不小于已记录的锚点（节点
  ``finished_seq``、run 层 ``settlement`` 是否已出现）时才应用状态迁移——
  按 seq 升序重放时条件恒成立（行为与直觉一致），乱序时旧事件被挡在锚点外，
  最终状态仍由最大 seq 的事件决定。

未知事件类型**忽略**（不猜，docs/25 §6.1「未知 discriminator 不猜测」）；非本
投影关注的事件（如 run 流里的 ``user/message``）同样忽略。不接 FastAPI / DB，
不写 ledger；注册与落库见 :func:`register_default_projections` 与
:class:`app.harness.ledger_store.LedgerStore`。
"""

from __future__ import annotations

from bisect import insort
from typing import Any

from app.harness.contracts import Actor, LedgerEvent, StreamKind
from app.harness.ledger import ProjectionRegistry, chat_snapshot_fold
from app.harness.messages_projection import MESSAGES_TARGET, messages_fold

TRAJECTORY_TARGET = "trajectory"
SESSION_LIST_TARGET = "session-list"
MODEL_MESSAGES_TARGET = "model-messages"

#: run 终态白名单（与 ``RunEngineCore._settle`` 的产出对齐）。
_RUN_TERMINAL_STATUS = frozenset(
    {"completed", "failed", "cancelled", "superseded", "needs_human"}
)

#: trajectory fold 消费的事件前缀；逐一枚举而非通配，避免误吞未定义类型。
_TRAJECTORY_PREFIXES = ("run/", "node/", "tool/", "approval/", "escalation/")

#: session-list fold 里算作「消息」的事件类型（message_count 口径）。
_SESSION_MESSAGE_TYPES = frozenset(
    {"user/message", "assistant/message", "message"}
)


def _is_trajectory_event(event: LedgerEvent) -> bool:
    return event.type.startswith(_TRAJECTORY_PREFIXES)


def _payload_error(payload: dict[str, Any]) -> str | None:
    """从事件 payload 里取错误描述；没有则 ``None``。"""
    error = payload.get("error")
    if isinstance(error, dict):
        message = error.get("message")
        return str(message) if message is not None else None
    if isinstance(error, str):
        return error
    return None


def trajectory_fold(state: dict[str, Any], event: LedgerEvent) -> dict[str, Any]:
    """从 run/node/tool/approval 事件重放出 Run Board / Trace 的轨迹快照。

    产出结构::

        {
            "run_id": str | None,   # 最近一次 run/started 的 run_id（回落 stream_id）
            "status": "running" | "completed" | "failed" | "cancelled"
                      | "superseded" | "needs_human" | None,
            "nodes": {              # 按 node_id 寻址，按事件累计
                node_id: {
                    "status": str,                # pending/running/completed/failed/
                                                  # cancelled/blocked/superseded/needs_human
                    "attempts": int,              # node/started 次数（含失败重试）
                    "started_at_seq": int | None, # 最近一次 node/started 的 seq
                    "finished_seq": int | None,   # 最近一次终态事件的 seq
                    "error": str | None,
                },
            },
            "settlement": dict | None,   # 最近一次 run/settled 的 payload + "_seq"
            "last_seq": int,
        }

    规则（seq 锚定见模块 docstring）：

    - ``run/started`` → ``status="running"``（仅在尚未出现 settlement 时）；
      ``run/settled`` → status 取 ``payload["status"]``（终态白名单内）并记录
      ``settlement``（附 ``_seq`` 锚点；同一 run 多次 settle——interrupt 后
      supersede——只认更大 seq 的那次）；
    - ``node/started`` → ``attempts += 1``、``started_at_seq`` 取 max、状态在
      无 settlement 锚点且晚于节点终态锚点时置 ``running``；
    - ``node/completed|failed|cancelled|blocked|superseded`` / ``escalation/raised``
      → 终态锚点更新（status / finished_seq / error）；
      ``escalation/resolved`` → 回 ``pending`` 并推进锚点（等待下一次
      node/started）；``approval/asked`` 且 ``human_gate=true`` → 节点
      ``needs_human``（gate 零执行，引擎不发 node/started）；
      ``node/retry`` 不改状态（引擎随后会再发 node/started）；
    - 其余 ``approval/*`` / ``tool/*`` / ``run/amended`` / ``run/resumed`` /
      ``run/superseded``：只推进 ``last_seq``（并保证 node 条目存在以供
      Trace 展示），不改节点状态——被删节点由引擎逐个发 ``node/superseded``；
    - 未知事件类型与 session 流消息（如 ``user/message``）**忽略**。
    """
    next_state = dict(state)
    next_state.setdefault("run_id", None)
    next_state.setdefault("status", None)
    next_state.setdefault("nodes", {})
    next_state.setdefault("settlement", None)
    next_state["last_seq"] = max(int(next_state.get("last_seq") or 0), event.seq)

    if not _is_trajectory_event(event):
        return next_state

    payload = event.payload
    event_type = event.type
    nodes = dict(next_state.get("nodes") or {})
    settlement = next_state.get("settlement") or {}
    settlement_seq = int(settlement.get("_seq") or 0)

    if event_type == "run/started":
        # 乱序锚点：settled 已出现时不把终态拉回 running。
        if settlement_seq == 0:
            next_state["status"] = "running"
        next_state["run_id"] = str(payload.get("run_id") or event.stream_id)
        next_state["nodes"] = nodes
        return next_state

    if event_type == "run/settled":
        if event.seq >= settlement_seq:
            status = payload.get("status")
            if isinstance(status, str) and status in _RUN_TERMINAL_STATUS:
                next_state["status"] = status
            next_state["settlement"] = {**dict(payload), "_seq": event.seq}
        next_state["nodes"] = nodes
        return next_state

    if event_type == "run/amended":
        # 被删除的非完成节点由引擎逐个发 node/superseded，这里不猜。
        next_state["nodes"] = nodes
        return next_state

    # ---- 节点级事件：node_id 优先取 payload["node_id"]。----
    node_id_value = payload.get("node_id")
    node_id = str(node_id_value) if node_id_value is not None else None
    if node_id is None:
        next_state["nodes"] = nodes
        return next_state

    node = dict(nodes.get(node_id) or {})
    node.setdefault("status", "pending")
    node.setdefault("attempts", 0)
    node.setdefault("started_at_seq", None)
    node.setdefault("finished_seq", None)
    node.setdefault("error", None)
    terminal_anchor = int(node["finished_seq"] or 0)

    if event_type == "node/started":
        node["attempts"] = int(node["attempts"]) + 1
        node["started_at_seq"] = max(
            int(node["started_at_seq"] or 0), event.seq
        )
        if terminal_anchor <= event.seq and settlement_seq == 0:
            node["status"] = "running"
    elif event.seq >= terminal_anchor:
        if event_type in {"node/completed", "node/failed", "node/cancelled"}:
            node["status"] = event_type.removeprefix("node/")
            node["finished_seq"] = event.seq
            node["error"] = _payload_error(payload)
        elif event_type == "node/blocked":
            node["status"] = "blocked"
            node["finished_seq"] = event.seq
            node["error"] = _payload_error(payload)
        elif event_type == "node/superseded":
            node["status"] = "superseded"
            node["finished_seq"] = event.seq
        elif event_type == "escalation/raised":
            node["status"] = "needs_human"
            node["finished_seq"] = event.seq
            node["error"] = _payload_error(payload)
        elif event_type == "escalation/resolved":
            node["status"] = "pending"
            node["error"] = None
            node["finished_seq"] = event.seq
        elif event_type == "approval/asked" and payload.get("human_gate"):
            # human gate 零执行：没有 node/started，只有 approval/asked。
            node["status"] = "needs_human"
            node["finished_seq"] = event.seq
            node["error"] = _payload_error(payload)
        # 其余（approval/decided、approval/ignored、tool/* 等）：
        # 只保证 node 条目存在（Trace 可见性），不改状态。

    nodes[node_id] = node
    next_state["nodes"] = nodes
    return next_state


def session_list_fold(state: dict[str, Any], event: LedgerEvent) -> dict[str, Any]:
    """从 session lifecycle + run lifecycle 事件重放出会话列表快照。

    产出结构::

        {
            "sessions": {
                stream_id: {
                    "last_seq": int,              # 该 stream 的最大已见 seq
                    "last_activity_type": str | None,
                    "last_activity_at": str | None,  # ISO 时间（事件 created_at）
                    "message_count": int,         # user/assistant/message 类计数
                    "run_status": str | None,     # 仅 run 流：running / run 终态
                },
            },
            "last_seq": int,   # 本投影已见到的最大事件 seq（跨 stream）
        }

    说明：

    - 键 ``stream_id`` 取自 ``event.stream_id``——session 流即会话 id，run 流
      即 run id（消费方按 ``run_status`` 是否出现区分）；
    - ``message_count`` 只统计 ``_SESSION_MESSAGE_TYPES``；
    - ``last_activity_*`` 与 ``run_status`` 只在「更大 seq」时覆盖（确定性
      锚点，见模块 docstring）；``run/started`` → ``running``，
      ``run/settled`` → ``payload["status"]``（终态白名单内）；
    - 未知事件类型只推进 last_seq 记账，不改会话语义字段。
    """
    next_state = dict(state)
    next_state["last_seq"] = max(int(next_state.get("last_seq") or 0), event.seq)

    sessions = dict(next_state.get("sessions") or {})
    stream_id = event.stream_id
    entry = dict(sessions.get(stream_id) or {})
    entry.setdefault("message_count", 0)
    previous_seq = int(entry.get("last_seq") or 0)
    entry["last_seq"] = max(previous_seq, event.seq)

    if event.seq >= previous_seq:
        entry["last_activity_type"] = event.type
        entry["last_activity_at"] = event.created_at.isoformat()
        if event.type == "run/started":
            entry["run_status"] = "running"
        elif event.type == "run/settled":
            status = event.payload.get("status")
            if isinstance(status, str) and status in _RUN_TERMINAL_STATUS:
                entry["run_status"] = status

    if event.type in _SESSION_MESSAGE_TYPES:
        entry["message_count"] = int(entry.get("message_count") or 0) + 1

    sessions[stream_id] = entry
    next_state["sessions"] = sessions
    return next_state


#: model-messages fold 认作对话消息的 ledger ``type``（stream_kind 须为 SESSION）。
_MODEL_MESSAGE_TYPES = frozenset({"user/message", "assistant/message"})

#: 映射为 provider ``user`` role 的 actor（docs/25 §6.1：human 提问同 user）。
_USER_ACTORS = frozenset({Actor.USER, Actor.HUMAN})

#: provider 错误事件的 actor 白名单；其余 SYSTEM/PROVIDER 可见事件不映射 role。
_ERROR_ACTORS = frozenset({Actor.SYSTEM, Actor.PROVIDER})


def _message_role(event: LedgerEvent) -> str | None:
    """按类型 + actor 决定 provider role；不映射的可见事件返回 ``None``（忽略）。

    映射表（docs/57 §2）：

    - ``tool/*`` 类型 → ``tool``（按类型定 role，actor 不参与）；
    - ``Actor.USER`` / ``Actor.HUMAN`` → ``user``；
    - ``Actor.AGENT`` → ``assistant``；
    - ``Actor.SYSTEM`` / ``Actor.PROVIDER`` 且 type 含 ``error`` →
      ``assistant``（provider 可见错误以对话身份进入消息序列）；
    - 其余（如非 error 的 system/provider 可见事件——system prompt 注入
      尚未 ledger 化）→ ``None``，本投影不猜。
    """
    if event.type.startswith("tool/"):
        return "tool"
    if event.actor in _USER_ACTORS:
        return "user"
    if event.actor is Actor.AGENT:
        return "assistant"
    if event.actor in _ERROR_ACTORS and "error" in event.type:
        return "assistant"
    return None


def _is_model_message_event(event: LedgerEvent) -> bool:
    """该事件是否属于 provider messages 的重建输入（先看可见性，再看类型）。"""
    if not event.model_visible:
        return False
    if event.type in _MODEL_MESSAGE_TYPES:
        return event.stream_kind is StreamKind.SESSION
    if event.type.startswith("tool/"):
        return True
    return "error" in event.type


def _message_content(payload: dict[str, Any], event_type: str) -> str:
    """从 payload 取文本：``text`` → ``content`` →（error 类）``message``/error 描述。"""
    text = payload.get("text")
    if isinstance(text, str):
        return text
    content = payload.get("content")
    if isinstance(content, str):
        return content
    if "error" in event_type:
        message = payload.get("message")
        if isinstance(message, str):
            return message
        error = _payload_error(payload)
        if error is not None:
            return error
    return ""


def model_messages_fold(state: dict[str, Any], event: LedgerEvent) -> dict[str, Any]:
    """从 ledger 事件重放出 provider messages 列表（I2 的投影侧）。

    产出结构::

        {
            "messages": [           # 按 seq 升序（插入时二分排序，见下）
                {
                    "role": "user" | "assistant" | "tool",
                    "content": str,     # payload["text"] → ["content"] → error 描述
                    "event_id": str,
                    "seq": int,
                    "type": str,        # ledger 事件类型（溯源用）
                    "actor": str,       # ledger actor（溯源用）
                },
            ],
            "last_seq": int,        # 本投影已见到的最大事件 seq（含被忽略事件）
            "count": int,           # len(messages)，与列表恒等
        }

    输入事件（docs/57 §2，逐一枚举，未知类型不猜）：

    - ``stream_kind=SESSION`` 且 ``model_visible=True`` 的 ``user/message`` /
      ``assistant/message``（chat_turn_events / record_turn_safely 产出的终态）；
    - ``model_visible=True`` 的 ``tool/*``（工具调用/结果若对模型可见，则按
      provider tool 消息进入序列；session 流与 run 流均可）；
    - ``model_visible=True`` 且 type 含 ``error`` 的事件（provider 可见错误以
      assistant 身份进入序列，role 映射见 :func:`_message_role`）。

    忽略（只推进 ``last_seq`` 记账）：

    - ``model_visible=False`` 事件（逐 token delta、knowledge/stale、run journal
      等瞬态/内部事件——docs/25 §6.1「模型可见即已记录」的反面）；
    - 非本流口径事件（run 流上的 ``user/message`` / ``assistant/message``、
      非 error 的 system/provider 可见事件等，:func:`_message_role` 返回
      ``None`` 者一律不进消息序列）。

    已知边界（如实标注，docs/57 §5）：prepare 组装的 ``SYSTEM_PROMPT`` /
    repo map / instructions / memory 等 system 注入**不在 ledger**，因此本投影
    重建的是「对话可见部分」，不含 system 消息——system 注入的 ledger 化属
    后续刀。

    确定性（与 :func:`trajectory_fold` 同要求）：消息按 ``event.seq`` 二分插入
    （:func:`bisect.insort`），任一次 fold 调用后列表都按 seq 升序，因此升序 /
    降序 / 固定种子乱序重放的最终 ``messages`` / ``count`` 逐字段一致；
    ``last_seq`` 用 ``max`` 累进，同样顺序无关。
    """
    next_state = dict(state)
    next_state["last_seq"] = max(int(next_state.get("last_seq") or 0), event.seq)
    messages = list(next_state.get("messages") or [])

    if _is_model_message_event(event):
        role = _message_role(event)
        if role is not None:
            item = {
                "role": role,
                "content": _message_content(event.payload, event.type),
                "event_id": event.event_id,
                "seq": event.seq,
                "type": event.type,
                "actor": event.actor.value,
            }
            insort(messages, item, key=lambda message: message["seq"])

    next_state["messages"] = messages
    next_state["count"] = len(messages)
    return next_state


def register_default_projections(registry: ProjectionRegistry) -> ProjectionRegistry:
    """把本刀的默认投影补注册进 registry（已注册名不覆盖，重复调用幂等）。

    ``chat`` 用 :func:`app.harness.ledger.chat_snapshot_fold`；``trajectory`` /
    ``session-list`` / ``model-messages`` 用本模块的 fold。
    ``ProjectionRegistry.register`` 对重复名是硬失败（``ValueError``），这里先查
    后注册，调用方可以放心重复调用或与自定义 fold 混用。
    """
    defaults: dict[str, Any] = {
        "chat": chat_snapshot_fold,
        TRAJECTORY_TARGET: trajectory_fold,
        SESSION_LIST_TARGET: session_list_fold,
        MODEL_MESSAGES_TARGET: model_messages_fold,
        # 旧 messages 兼容投影（docs/25 §9.2）：从 session 消息事件重放 messages 行。
        MESSAGES_TARGET: messages_fold,
    }
    registered = getattr(registry, "_folds", {})
    for target, fold in defaults.items():
        if target not in registered:
            registry.register(target, fold)
    return registry
