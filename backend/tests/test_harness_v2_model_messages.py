"""Harness v2 H2 收口 3 · ModelMessageProjection（纯函数 fold）测试。

验证 :func:`app.harness.projections.model_messages_fold`（``model-messages``
投影，docs/25 §6.2 投影表 ``ModelMessageProjection`` 行）：

1. 基本重放：``user/message`` + ``assistant/message`` → roles / content / last_seq；
2. ``model_visible=False`` 事件（delta、knowledge/stale 等）被忽略；
3. ``tool/*`` 可见事件 → ``role="tool"``；``error`` 可见事件 → ``assistant``；
4. **乱序确定性**：升序 / 降序 / 固定种子乱序三种重放逐字段相等；
5. ``register_default_projections`` 幂等（重复调用不覆盖、不抛）；
6. 与 ``chat_snapshot_fold`` 一致性 sanity：同一批事件重放，``chat`` 投影的
   messages 数 == ``model-messages`` 的 user+assistant 消息数；
7. 既有 ``tests/test_harness_v2_projections.py`` 全部保持通过（回归，命令见
   docs/57 §4）。

全部为纯函数用例，无 DB 依赖。
"""

from __future__ import annotations

import random
from datetime import UTC, datetime
from typing import Any

from app.harness.contracts import Actor, LedgerEvent, StreamKind
from app.harness.ledger import ProjectionRegistry, chat_snapshot_fold
from app.harness.projections import (
    MODEL_MESSAGES_TARGET,
    model_messages_fold,
    register_default_projections,
)

NOW = datetime(2026, 11, 6, 12, 0, tzinfo=UTC)
STREAM = "h2-mmp-sess"
WORKSPACE = "workspace-h2"


def make_event(
    seq: int,
    event_type: str,
    *,
    actor: Actor = Actor.USER,
    payload: dict[str, Any] | None = None,
    model_visible: bool = True,
    stream_kind: StreamKind = StreamKind.SESSION,
    stream_id: str = STREAM,
) -> LedgerEvent:
    return LedgerEvent.model_validate(
        {
            "event_id": f"{stream_id}:{seq}",
            "stream_id": stream_id,
            "stream_kind": stream_kind,
            "seq": seq,
            "type": event_type,
            "actor": actor,
            "workspace_id": WORKSPACE,
            "model_visible": model_visible,
            "payload": payload if payload is not None else {"text": f"m{seq}"},
            "created_at": NOW,
        }
    )


def replay_all(events: list[LedgerEvent], fold: Any) -> dict[str, Any]:
    state: dict[str, Any] = {}
    for event in events:
        state = fold(state, event)
    return state


def assert_order_independent(
    events: list[LedgerEvent], fold: Any, expected: dict[str, Any]
) -> None:
    """升序 / 降序 / 固定种子乱序三种重放都必须得到 expected（确定性证明）。"""
    assert replay_all(sorted(events, key=lambda item: item.seq), fold) == expected

    reversed_state = replay_all(
        sorted(events, key=lambda item: item.seq, reverse=True), fold
    )
    assert reversed_state == expected, "逆序重放结果不一致"

    shuffled = list(events)
    random.Random(20261106).shuffle(shuffled)
    assert replay_all(shuffled, fold) == expected, "乱序重放结果不一致"


# ============================================================ 1. 基本重放


def test_basic_user_assistant_replay() -> None:
    events = [
        make_event(1, "user/message", payload={"text": "定位登录逻辑"}),
        make_event(
            2,
            "assistant/message",
            actor=Actor.AGENT,
            payload={"text": "在 auth.py:12"},
        ),
    ]

    final = replay_all(events, model_messages_fold)

    assert final["count"] == 2
    assert final["last_seq"] == 2
    assert [message["role"] for message in final["messages"]] == [
        "user",
        "assistant",
    ]
    assert [message["content"] for message in final["messages"]] == [
        "定位登录逻辑",
        "在 auth.py:12",
    ]
    assert [message["seq"] for message in final["messages"]] == [1, 2]
    assert final["messages"][0]["event_id"] == f"{STREAM}:1"
    assert final["messages"][0]["type"] == "user/message"
    assert final["messages"][1]["actor"] == Actor.AGENT.value
    assert_order_independent(events, model_messages_fold, final)


def test_empty_state_defaults() -> None:
    final = replay_all([], model_messages_fold)
    # 空事件流：fold 从未被调用，state 为空 dict（与 registry.replay 口径一致）。
    assert final == {}


def test_first_fold_call_initializes_defaults() -> None:
    single = make_event(1, "user/message", payload={"text": "hi"})
    final = replay_all([single], model_messages_fold)
    assert final == {
        "messages": [
            {
                "role": "user",
                "content": "hi",
                "event_id": f"{STREAM}:1",
                "seq": 1,
                "type": "user/message",
                "actor": Actor.USER.value,
            }
        ],
        "last_seq": 1,
        "count": 1,
    }


# ============================================================ 2. 不可见事件忽略


def test_invisible_events_are_ignored() -> None:
    events = [
        make_event(1, "user/message", payload={"text": "问题"}),
        make_event(
            2,
            "assistant/delta",
            actor=Actor.AGENT,
            payload={"text": "逐 token"},
            model_visible=False,
        ),
        make_event(
            3,
            "knowledge/stale",
            actor=Actor.SYSTEM,
            payload={"snapshot_id": "snap-1"},
            model_visible=False,
        ),
        make_event(
            4,
            "assistant/message",
            actor=Actor.AGENT,
            payload={"text": "回答"},
        ),
        make_event(
            5,
            "run/journal",
            actor=Actor.SYSTEM,
            payload={"node_id": "a"},
            model_visible=False,
            stream_kind=StreamKind.RUN,
            stream_id="h2-mmp-run",
        ),
    ]

    final = replay_all(events, model_messages_fold)

    assert final["count"] == 2
    assert [message["seq"] for message in final["messages"]] == [1, 4]
    # 不可见事件只推进 last_seq 记账，不进消息序列。
    assert final["last_seq"] == 5
    assert_order_independent(events, model_messages_fold, final)


def test_run_stream_user_assistant_messages_are_ignored() -> None:
    """run 流上的 user/assistant/message 不是会话对话，不进 provider messages。"""
    events = [
        make_event(1, "run/started", actor=Actor.SYSTEM, model_visible=False,
                   stream_kind=StreamKind.RUN, stream_id="h2-mmp-run"),
        make_event(
            2,
            "user/message",
            actor=Actor.SYSTEM,
            payload={"text": "ghost"},
            model_visible=True,
            stream_kind=StreamKind.RUN,
            stream_id="h2-mmp-run",
        ),
        make_event(
            3,
            "assistant/message",
            actor=Actor.AGENT,
            payload={"text": "ghost"},
            model_visible=True,
            stream_kind=StreamKind.RUN,
            stream_id="h2-mmp-run",
        ),
    ]

    final = replay_all(events, model_messages_fold)

    assert final["messages"] == []
    assert final["count"] == 0
    assert final["last_seq"] == 3


# ============================================================ 3. tool / error


def test_tool_visible_events_map_to_tool_role() -> None:
    events = [
        make_event(1, "user/message", payload={"text": "读一下 auth.py"}),
        make_event(
            2,
            "tool/call",
            actor=Actor.AGENT,
            payload={"content": "调用 read_file(auth.py)"},
        ),
        make_event(
            3,
            "tool/result",
            actor=Actor.TOOL,
            payload={"content": "def login(): ..."},
        ),
        make_event(
            4,
            "assistant/message",
            actor=Actor.AGENT,
            payload={"text": "login 在第 3 行"},
        ),
    ]

    final = replay_all(events, model_messages_fold)

    assert final["count"] == 4
    assert [message["role"] for message in final["messages"]] == [
        "user",
        "tool",
        "tool",
        "assistant",
    ]
    # content 取值顺序：text → content；tool 事件用 content 键。
    assert final["messages"][2]["content"] == "def login(): ..."
    assert_order_independent(events, model_messages_fold, final)


def test_error_visible_event_maps_to_assistant_role() -> None:
    events = [
        make_event(1, "user/message", payload={"text": "跑测试"}),
        make_event(
            2,
            "error",
            actor=Actor.SYSTEM,
            payload={"message": "provider 超时"},
        ),
    ]

    final = replay_all(events, model_messages_fold)

    assert final["count"] == 2
    assert final["messages"][1]["role"] == "assistant"
    assert final["messages"][1]["content"] == "provider 超时"
    assert_order_independent(events, model_messages_fold, final)


def test_non_error_system_visible_events_are_not_mapped() -> None:
    """非 error 的 system/provider 可见事件不猜 role（system 注入未 ledger 化）。"""
    events = [
        make_event(
            1,
            "system/injected",
            actor=Actor.SYSTEM,
            payload={"text": "（未来才 ledger 化的 system 注入）"},
        ),
        make_event(
            2,
            "knowledge/pack-attached",
            actor=Actor.SYSTEM,
            payload={"content": "pack"},
        ),
    ]

    final = replay_all(events, model_messages_fold)

    assert final["messages"] == []
    assert final["count"] == 0
    assert final["last_seq"] == 2


# ============================================================ 4. 乱序确定性


def test_out_of_order_replay_is_deterministic() -> None:
    events = [
        make_event(1, "user/message", payload={"text": "q1"}),
        make_event(2, "tool/call", actor=Actor.AGENT, payload={"content": "t1"}),
        make_event(3, "tool/result", actor=Actor.TOOL, payload={"content": "r1"}),
        make_event(
            4, "assistant/message", actor=Actor.AGENT, payload={"text": "a1"}
        ),
        make_event(5, "user/message", payload={"text": "q2"}),
        make_event(
            6, "error", actor=Actor.SYSTEM, payload={"message": "boom"}
        ),
        make_event(
            7, "assistant/delta", actor=Actor.AGENT, model_visible=False
        ),
    ]

    final = replay_all(events, model_messages_fold)
    assert final["count"] == 6
    assert [message["seq"] for message in final["messages"]] == [1, 2, 3, 4, 5, 6]
    assert_order_independent(events, model_messages_fold, final)


def test_registry_replay_matches_manual_fold_replay() -> None:
    """registry.replay（内部按 seq 排序）与手工 fold 重放结果一致。"""
    events = [
        make_event(1, "user/message", payload={"text": "q"}),
        make_event(
            2, "assistant/message", actor=Actor.AGENT, payload={"text": "a"}
        ),
    ]
    registry = register_default_projections(ProjectionRegistry())
    assert registry.replay(MODEL_MESSAGES_TARGET, events) == replay_all(
        events, model_messages_fold
    )


# ============================================================ 5. 注册幂等


def test_register_default_projections_is_idempotent_and_non_overriding() -> None:
    registry = ProjectionRegistry()

    def custom_model_messages(
        state: dict[str, Any], event: LedgerEvent
    ) -> dict[str, Any]:
        return state

    registry.register(MODEL_MESSAGES_TARGET, custom_model_messages)

    first = register_default_projections(registry)
    assert first is registry
    # 已注册的自定义 fold 不被覆盖。
    assert registry._folds[MODEL_MESSAGES_TARGET] is custom_model_messages  # noqa: SLF001 - 白名单测试用途

    # 再次调用：幂等，不抛 ValueError。
    second = register_default_projections(registry)
    assert second is registry
    assert registry._folds[MODEL_MESSAGES_TARGET] is custom_model_messages  # noqa: SLF001

    # 从零注册：四个默认名齐全。
    fresh = register_default_projections(ProjectionRegistry())
    assert fresh._folds[MODEL_MESSAGES_TARGET] is model_messages_fold  # noqa: SLF001
    assert fresh._folds["chat"] is chat_snapshot_fold  # noqa: SLF001


# ============================================================ 6. chat 一致性


def test_chat_projection_message_count_matches_user_assistant_subset() -> None:
    """同一批事件：chat 投影 messages 数 == model-messages 的 user+assistant 数。"""
    events = [
        make_event(1, "user/message", payload={"text": "q1"}),
        make_event(
            2, "assistant/message", actor=Actor.AGENT, payload={"text": "a1"}
        ),
        make_event(
            3, "tool/call", actor=Actor.AGENT, payload={"content": "t1"}
        ),
        make_event(4, "user/message", payload={"text": "q2"}),
        make_event(
            5, "assistant/message", actor=Actor.AGENT, payload={"text": "a2"}
        ),
    ]

    chat_state = replay_all(events, chat_snapshot_fold)
    model_state = replay_all(events, model_messages_fold)

    user_assistant = [
        message
        for message in model_state["messages"]
        if message["role"] in {"user", "assistant"}
    ]
    assert len(chat_state["messages"]) == len(user_assistant)
    assert model_state["count"] == len(user_assistant) + 1  # +1 条 tool 消息
    assert model_state["last_seq"] == chat_state["last_seq"] == 5
