"""H2：v1 SSE 兼容翻译层（纯函数，无 IO）。

本模块把 H0 ``LedgerEvent`` 翻译成 v1（``POST /workspaces/{id}/chat/stream``）
已经在用的 SSE 事件名与最小字段，供 ``follow`` / ``page`` 只读接口与后续
``SSECompatAdapter`` 复用（docs/25 §6.3：「现有 ``POST /chat/stream`` 降级为
SSECompatAdapter，从 ledger 实时事件翻译旧事件名」）。

设计约束（全部为纯函数，无数据库、无网络、无时间/随机依赖）：

- **事件名只从 v1 权威清单推导。** :data:`V1_EVENTS` 与 :data:`V1_MINIMUM_FIELDS`
  逐字对齐 ``tests/fixtures/harness_v2/sse_v1_events.json`` 与
  ``tests/test_harness_v2_contracts.py`` 的 ``SSE_MINIMUM_FIELDS``；本模块不新增
  任何 v1 事件名。测试用夹具反查两处常量，防止漂移。
- **未知事件不猜。** 无法映射的 ledger 事件返回 ``None``；它们在页帧里以
  ``supported=False`` 的条目保留（docs/25 §6.1「只读兼容模式显示为 unsupported，
  不猜测」），既不丢，也不伪装成 ``error``。
- **单向翻译。** 本模块不生成 ledger 事件、不改 ``/chat`` 的现有产出
  （``app/api/chat.py`` 的 ``format_sse`` 原样保留，本模块独立实现同形状函数）。

翻译表（ledger ``type`` → v1 ``event``）：

| ledger type | v1 event | 说明 |
|---|---|---|
| ``user/message`` | ``meta`` | 仅当 payload 带会话信息（``conversation_id`` / ``citations`` / ``injection_warnings`` / ``skill`` / ``compacted``）时产出；否则跳过（``None``），避免把每条用户消息都翻成重复 meta |
| ``assistant/message`` | ``done`` | settlement 语义：ledger 里只有「完整 assistant 消息」（docs/25 §6.1：逐 token delta 不入库），故落到 v1 的终态帧 |
| ``assistant/delta`` | ``delta`` | 瞬态文本片段；H2 不把 delta 写库，此映射供上层 transport 直接复用同一翻译层 |
| ``run/step`` | ``step`` | run 执行步骤卡片 |
| ``tool/call`` | ``step`` | 进行中的工具卡片（``status="running"``） |
| ``tool/result`` | ``step`` | 工具结果卡片（``status="done"`` / ``"error"``） |
| ``todo/updated`` | ``todo`` | 需要 payload 带非空 ``items``，否则 ``None``（不伪造待办） |
| ``approval/asked`` | ``approval`` | 等待人工批准的卡片 |
| ``approval/decided`` | 无对应（``None``） | v1 没有「决定」事件：前端通过 ``POST .../interactions`` 决策后自行清卡，故不翻译、不猜 |
| ``question/asked`` | ``question`` | 需要 payload 带非空 ``question``，否则 ``None`` |
| ``error`` / ``run/error`` | ``error`` | 映射到 v1 错误帧 |
| 其它（``run/settled``、``knowledge/*``、``command/*`` 等） | 无对应（``None``） | 未知 discriminator 不猜 |

帧形状（``follow`` / ``page`` 共用）：

- 游标统一为 ``"<generation>:<seq>"``，与 ``app/harness/ledger.py`` 中
  ``LedgerWindow.cursor`` 的既有格式一致。
- :func:`baseline_frame` 是 docs/25 §6.3 的 opening frame，5 个既有键
  （``stream_id`` / ``generation`` / ``cursor`` / ``tail_page`` /
  ``projection_baseline``）之外，新增可选的 ``header`` 字段（:func:`stream_header`
  构造）。``header`` 只承载**由后端实际查询得到的流的头部元信息**
  （``stream_id`` / ``stream_kind`` / ``workspace_id`` / ``first_seq`` /
  ``last_seq`` / ``event_count``），不编造模型、策略等尚无契约的数据；
  stream 为空时 ``header=None``。为保持既有 5 键 opening frame 的向后兼容，
  ``baseline_frame`` 只有在调用方显式传入 ``header`` 时才输出该键
  （``follow_stream`` 始终传入）。
"""

from __future__ import annotations

import json
from typing import Any

from app.harness.contracts import LedgerEvent

# --------------------------------------------------------------------- v1 常量

#: v1 SSE 事件名权威集合（来源：tests/fixtures/harness_v2/sse_v1_events.json）。
V1_EVENTS: frozenset[str] = frozenset(
    {"meta", "step", "todo", "approval", "question", "delta", "error", "done"}
)

#: v1 每个事件的最小字段（来源：tests/test_harness_v2_contracts.py）。
V1_MINIMUM_FIELDS: dict[str, tuple[str, ...]] = {
    "meta": ("conversation_id", "citations", "injection_warnings", "skill", "compacted"),
    "step": ("id", "tool", "status"),
    "todo": ("items",),
    "approval": ("id", "tool", "args"),
    "question": ("id", "question", "options", "allow_free_text"),
    "delta": ("text",),
    "error": ("message",),
    "done": ("conversation_id", "message_id", "citations", "content"),
}

#: ledger ``type`` → v1 ``event``。``None`` 表示「明确无对应」，不猜。
LEDGER_TO_V1: dict[str, str | None] = {
    "user/message": "meta",
    "assistant/message": "done",
    "assistant/delta": "delta",
    "run/step": "step",
    "tool/call": "step",
    "tool/result": "step",
    "todo/updated": "todo",
    "approval/asked": "approval",
    "approval/decided": None,
    "question/asked": "question",
    "error": "error",
    "run/error": "error",
}

_META_HINTS: tuple[str, ...] = (
    "conversation_id",
    "citations",
    "injection_warnings",
    "skill",
    "compacted",
)
_STEP_STATUSES: frozenset[str] = frozenset({"running", "done", "error"})


# --------------------------------------------------------------- 小工具（纯）


def _first_text(*values: Any) -> str:
    """返回第一个非空字符串值；没有则返回空串（不把 None 变 ``"None"``）。"""
    for value in values:
        if isinstance(value, str) and value:
            return value
    return ""


def _text(value: Any) -> str:
    """把 JSON 值压成单行文本：字符串原样，其它类型走 JSON 编码。"""
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False, sort_keys=True, default=str)


def _json_list(value: Any) -> list[Any]:
    """只接受 JSON 数组；其它类型回落到空列表（不猜结构）。"""
    return list(value) if isinstance(value, list) else []


def _text_list(value: Any) -> list[str]:
    """把 JSON 数组压成字符串数组；非数组回落到空列表。"""
    if not isinstance(value, list):
        return []
    return [_text(item) for item in value]


def _int_or(value: Any, default: int) -> int:
    """接受真正的整数（排除 bool）；其它类型用默认值。"""
    if isinstance(value, bool) or not isinstance(value, int):
        return default
    return value


# --------------------------------------------------------- payload 构造器（纯）


def _meta_payload(event: LedgerEvent) -> dict[str, Any] | None:
    """``user/message`` → v1 ``meta``；不带会话信息时返回 ``None``（跳过）。"""
    payload = event.payload
    if not any(key in payload for key in _META_HINTS):
        return None
    return {
        "conversation_id": _first_text(
            payload.get("conversation_id"), event.stream_id
        ),
        "citations": _json_list(payload.get("citations")),
        "injection_warnings": _text_list(payload.get("injection_warnings")),
        "skill": payload.get("skill") if isinstance(payload.get("skill"), str) else None,
        "compacted": bool(payload.get("compacted", False)),
    }


def _done_payload(event: LedgerEvent) -> dict[str, Any] | None:
    """``assistant/message`` → v1 ``done``（settlement 终态帧）。"""
    payload = event.payload
    return {
        "conversation_id": _first_text(
            payload.get("conversation_id"), event.stream_id
        ),
        "message_id": _first_text(
            payload.get("message_id"), payload.get("id"), event.event_id
        ),
        "citations": _json_list(payload.get("citations")),
        "unverified_refs": _text_list(payload.get("unverified_refs")),
        "content": _first_text(payload.get("content"), payload.get("text")),
        "rewritten_refs": _int_or(payload.get("rewritten_refs"), 0),
        "changed_files": _json_list(payload.get("changed_files")),
    }


def _delta_payload(event: LedgerEvent) -> dict[str, Any] | None:
    """``assistant/delta`` → v1 ``delta``（瞬态片段，不写库）。"""
    return {"text": _text(event.payload.get("text"))}


def _step_payload(event: LedgerEvent) -> dict[str, Any] | None:
    """``run/step`` → v1 ``step``；未知 status 归一为 ``running``。

    v1 的 step 卡片只有 ``running|done|error`` 三态，是瞬时 UI 状态而非审计
    事实，因此不认识的 status 不编造新状态，统一落到 ``running`` 并在文档说明。
    """
    payload = event.payload
    status = payload.get("status")
    if not isinstance(status, str) or status not in _STEP_STATUSES:
        status = "running"
    step = {
        "id": _first_text(payload.get("id"), payload.get("step_id"), event.event_id),
        "tool": _first_text(payload.get("tool"), payload.get("name")),
        "status": status,
        "args": _text(payload.get("args")),
    }
    summary = payload.get("summary")
    if isinstance(summary, str) and summary:
        step["summary"] = summary
    return step


def _tool_call_payload(event: LedgerEvent) -> dict[str, Any] | None:
    """``tool/call`` → v1 ``step``，状态固定 ``running``（调用刚开始）。"""
    payload = event.payload
    return {
        "id": _first_text(
            payload.get("call_id"), payload.get("id"), event.event_id
        ),
        "tool": _first_text(payload.get("tool"), payload.get("name")),
        "status": "running",
        "args": _text(payload.get("args")),
    }


def _tool_result_payload(event: LedgerEvent) -> dict[str, Any] | None:
    """``tool/result`` → v1 ``step``；失败/取消/超时归一为 ``error``。"""
    payload = event.payload
    raw_status = payload.get("status")
    failed = (
        isinstance(raw_status, str)
        and raw_status in {"failed", "error", "cancelled", "timeout", "rejected"}
    ) or bool(payload.get("error"))
    step = {
        "id": _first_text(
            payload.get("call_id"), payload.get("id"), event.event_id
        ),
        "tool": _first_text(payload.get("tool"), payload.get("name")),
        "status": "error" if failed else "done",
        "args": _text(payload.get("args")),
    }
    summary = payload.get("summary")
    if isinstance(summary, str) and summary:
        step["summary"] = summary
    return step


def _todo_payload(event: LedgerEvent) -> dict[str, Any] | None:
    """``todo/updated`` → v1 ``todo``；payload 没有非空 ``items`` 时返回 ``None``。"""
    items = event.payload.get("items")
    if not isinstance(items, list) or not items:
        return None
    return {"items": items}


def _approval_payload(event: LedgerEvent) -> dict[str, Any] | None:
    """``approval/asked`` → v1 ``approval`` 卡片。"""
    payload = event.payload
    return {
        "id": _first_text(
            payload.get("id"), payload.get("request_id"), event.event_id
        ),
        "tool": _first_text(payload.get("tool"), payload.get("kind")),
        "args": _text(payload.get("args")),
        "server": _first_text(payload.get("server")) or None,
    }


def _question_payload(event: LedgerEvent) -> dict[str, Any] | None:
    """``question/asked`` → v1 ``question``；没有题干时返回 ``None``（不伪造）。"""
    payload = event.payload
    question = _first_text(payload.get("question"), payload.get("text"))
    if not question:
        return None
    return {
        "id": _first_text(
            payload.get("id"), payload.get("request_id"), event.event_id
        ),
        "question": question,
        "options": _text_list(payload.get("options")),
        "allow_free_text": bool(payload.get("allow_free_text", True)),
    }


def _error_payload(event: LedgerEvent) -> dict[str, Any] | None:
    """``error`` / ``run/error`` → v1 ``error``；无 message 时用事件类型兜底。"""
    payload = event.payload
    message = _first_text(
        payload.get("message"), payload.get("error"), payload.get("detail")
    )
    return {"message": message or event.type}


_BUILDERS = {
    "user/message": _meta_payload,
    "assistant/message": _done_payload,
    "assistant/delta": _delta_payload,
    "run/step": _step_payload,
    "tool/call": _tool_call_payload,
    "tool/result": _tool_result_payload,
    "todo/updated": _todo_payload,
    "approval/asked": _approval_payload,
    "question/asked": _question_payload,
    "error": _error_payload,
    "run/error": _error_payload,
}


# ------------------------------------------------------------------- 翻译入口


def to_v1_event(event: LedgerEvent) -> tuple[str, dict[str, Any]] | None:
    """把一条 ledger 事件翻译成 ``(v1 事件名, payload)``；无对应时返回 ``None``。

    返回的 v1 事件名一定在 :data:`V1_EVENTS` 内（内部断言，防止实现漂移）。
    ``None`` 有明确语义：该 ledger 事件（``approval/decided``、``run/settled``、
    未知 discriminator 等）在 v1 协议里**没有对应帧**——既不猜事件名，也不
    伪装成 ``error``。
    """
    name = LEDGER_TO_V1.get(event.type)
    builder = _BUILDERS.get(event.type)
    if name is None or builder is None:
        return None
    payload = builder(event)
    if payload is None:
        return None
    if name not in V1_EVENTS:  # pragma: no cover - 实现自检，正常路径不会触发
        raise ValueError(f"translator produced a non-v1 event name: {name}")
    return name, payload


def to_event_item(event: LedgerEvent) -> dict[str, Any]:
    """把 ledger 事件翻译成页帧条目（未映射事件保留为 ``supported=False``）。

    条目字段：``seq`` / ``event_id`` / ``type``（ledger 侧定位信息）、
    ``supported``（是否有 v1 对应）、``event`` / ``data``（v1 事件名与 payload，
    无对应时为 ``None``）。这样 ``page`` 可以「不丢、不猜」地把未知事件交给
    客户端显示为 unsupported（docs/25 §6.1）。
    """
    translated = to_v1_event(event)
    item: dict[str, Any] = {
        "seq": event.seq,
        "event_id": event.event_id,
        "type": event.type,
    }
    if translated is None:
        item.update({"supported": False, "event": None, "data": None})
    else:
        name, payload = translated
        item.update({"supported": True, "event": name, "data": payload})
    return item


# ----------------------------------------------------------------- 帧与游标


def make_cursor(generation: int, seq: int) -> str:
    """拼出 ``"<generation>:<seq>"`` 游标，与 ``LedgerWindow.cursor`` 同形。"""
    return f"{generation}:{seq}"


def stream_generation() -> int:
    """返回「无投影 / 无 store 上下文」时的默认 generation（常量 ``1``）。

    运行时（``follow_stream`` / ``read_page``）已不再调用本函数，而是用
    ``LedgerStore.generation(stream_id)`` 读取真实代次（见其 docstring）；本纯
    函数保留为无 IO 的兜底常量，供纯函数单测与不接数据库的调用方使用。

    **语义**：generation 一旦变化，客户端（SessionClient）必须丢弃本地
    ``eventWindow`` 并用新的 opening frame 原子替换（docs/25 §6.3、§10.3）。

    **为什么固定 1（读 ``LedgerStore`` 能力后的决定）**：

    - ``LedgerStore`` 没有 generation 列，也没有 `replace` 能力；唯一的
      ``projection_snapshots.schema_version`` 表示「投影快照 payload 的 schema
      版本」，与「事件窗口第几代」是两个语义，重用会让客户端在投影升级时误判
      需要整窗替换。
    - ``len(window)`` 只是 ``head_seq``（事件条数），任何 append 都会变——用它
      当 generation 会导致客户端每收到一条消息就整窗替换，等于关掉增量 append。

    因此本纯函数返回常量 ``1``；真实代次由 :meth:`LedgerStore.generation` 负责：
    它把 ``projection_snapshots`` 中该 stream 的 ``chat`` 行 ``schema_version`` 当作
    代次（投影升级意味着窗口内容被重新物化），无该行时为 ``1``。TODO(H2-follow)：
    未来接 replace/compact 时应在 ``ledger_events`` 增加显式 generation 维度（或新增
    ``stream_generations`` 表），并补「新 generation 原子替换窗口」测试。
    """
    return 1


#: 哨兵：区分「调用方没有传 ``header``」（保持既有 5 键形状）与「显式传 ``None``」
#: （空 stream：opening frame 里带 ``header=None``）。
_MISSING: Any = object()


def stream_header(
    *,
    stream_id: str,
    first_event: LedgerEvent | None,
    last_seq: int,
    event_count: int,
) -> dict[str, Any] | None:
    """由流的首事件 + 统计量构造 opening frame 的 ``header``（纯函数）。

    返回的头部元信息**全部来自调用方实际查询到的事实**，不编造：

    - ``stream_id``：流标识；
    - ``stream_kind``：``"session"`` / ``"run"``，取首事件的 ``stream_kind``；
    - ``workspace_id``：首事件的 ``workspace_id``；
    - ``first_seq`` / ``last_seq``：窗口内首、末事件 seq；
    - ``event_count``：该 stream 的事件总条数。

    ``first_event`` 为 ``None``（空 stream / 不存在的 stream）时返回 ``None``——
    docstring 即本切片的「空 stream 无 header」约定。
    """
    if first_event is None:
        return None
    return {
        "stream_id": stream_id,
        "stream_kind": first_event.stream_kind.value,
        "workspace_id": first_event.workspace_id,
        "first_seq": first_event.seq,
        "last_seq": last_seq,
        "event_count": event_count,
    }


def baseline_frame(
    *,
    stream_id: str,
    generation: int,
    cursor: str,
    tail: list[LedgerEvent],
    projection: dict[str, Any] | None,
    header: Any = _MISSING,
) -> dict[str, Any]:
    """构造 docs/25 §6.3 的 opening frame。

    返回键（与 §6.3 对齐）：

    - ``stream_id``：流标识（session_id 或 run_id）；
    - ``generation``：窗口代次（运行时由 ``LedgerStore.generation`` 读取）；
    - ``cursor``：``"<generation>:<head_seq>"``，客户端据此续传；
    - ``tail_page``：当前窗口尾部事件的 v1 翻译条目（形状同 :func:`to_event_item`），
      供客户端一次性铺满视图；
    - ``projection_baseline``：``LedgerStore.get_projection`` 的原始返回
      （``{"last_seq","schema_version","snapshot"}``），没有投影时为 ``None``，
      本函数不解释、不裁剪；
    - ``header``：**可选**头部元信息（:func:`stream_header` 的返回）。仅当调用方
      显式传入 ``header`` 关键字时输出该键，以保持既有 5 键调用的向后兼容；
      ``follow_stream`` 始终传入——空 stream 时显式传 ``None``。
    """
    frame: dict[str, Any] = {
        "stream_id": stream_id,
        "generation": generation,
        "cursor": cursor,
        "tail_page": [to_event_item(event) for event in tail],
        "projection_baseline": projection,
    }
    if header is not _MISSING:
        frame["header"] = header
    return frame


def page_frame(
    events: list[LedgerEvent], *, stream_id: str, cursor: str
) -> dict[str, Any]:
    """构造分页帧：``{"stream_id","cursor","events":[...]}``。

    ``events`` 每项都是 :func:`to_event_item` 的形状（v1 翻译后的条目），
    未映射事件以 ``supported=False`` 保留。
    """
    return {
        "stream_id": stream_id,
        "cursor": cursor,
        "events": [to_event_item(event) for event in events],
    }


def format_sse(event_name: str, payload: dict[str, Any]) -> str:
    """序列化单帧 SSE：``event: <name>\\ndata: <json>\\n\\n``。

    形状与 ``app/api/chat.py`` 的既有 ``format_sse`` 一致（单行 JSON、不转义
    非 ASCII），但本模块独立实现，不改动 chat.py。``event_name`` 不允许为空或
    含换行，否则会产出非法帧，直接抛 ``ValueError``（fail loud）。
    """
    if not event_name or "\n" in event_name or "\r" in event_name:
        raise ValueError(f"invalid SSE event name: {event_name!r}")
    data = json.dumps(payload, ensure_ascii=False)
    return f"event: {event_name}\ndata: {data}\n\n"
