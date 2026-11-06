"""H2：Evidence Ledger 的 ``follow`` / ``page`` 只读 HTTP 接口。

docs/25 §6.3 把 Host/Client 边界定成「Host 拥有 PostgreSQL 权威事实与流生产；
Browser 只维护 ``eventWindow + cursor + generation + projectionBaseline``」。
本模块是 Host 侧的两个只读入口：

- ``GET /api/harness/streams/{stream_id}/page?after_seq=&limit=``：分页历史 +
  gap repair，返回 JSON 页帧（docs/25 §6.3「``page(after_seq, limit)`` 用于更早
  历史和 gap repair」）；
- ``GET /api/harness/streams/{stream_id}/follow``：SSE 流，首帧是 docs/25 §6.3
  的 opening baseline（``generation`` / ``header`` / ``cursor`` / ``tail_page`` /
  ``projection_baseline``），随后按 ``cursor`` 轮询追加 ``append`` 帧。

H5 追加（只读，不破坏既有 follow/page）：

- ``GET /api/harness/streams/{stream_id}/projection/{target}``：返回某投影的
  快照（``chat`` / ``trajectory`` / ``session-list``）；行缺失时现场用
  ``window + registry.replay`` 现算返回，但**不落库**；
- ``GET /api/harness/streams/{stream_id}/trajectory``：``projection/trajectory``
  的便捷别名（两路由共享同一实现）；
- 全局 ``GET /api/harness/streams``（跨 stream 聚合 session-list）**未做**：
  ``session-list`` 按事件流重放，没有「全库聚合」的索引支撑，授权面也未定，
  留待后续切片（docs/44 §3）。

边界（严格不做）：

- 只读：不写 ledger、不写投影、不执行 command、不接 ``/chat`` 业务写入路径；
- 不实现 ``SessionClient``（前端）、不删除现有轮询真源（docs/25 §12 H2 的另一半
  在后续切片）；
- 不改 ``app/api/chat.py`` 的 v1 SSE 产出；翻译逻辑在
  ``app/harness/sse_compat.py``，本模块只做「取事件 + 组帧 + 序列化」；
- 不新建表、不新建迁移：generation 语义见
  :func:`app.harness.ledger_store.LedgerStore.generation`（有 ``chat`` 投影行时取
  其 ``schema_version``，否则 ``1``）；``header`` 由首事件与统计量如实构造。

轮询实现说明：``follow`` 用 ``asyncio.sleep`` + ``LedgerStore.page(after_seq=cursor)``
轮询，而不是 PostgreSQL LISTEN/NOTIFY；这满足 H2 的协议形状（cursor/generation
可由客户端校验），但**不是**推送优化，写入频率高时应换成 NOTIFY 或事件总线。
"""

from __future__ import annotations

import asyncio
import time
from collections.abc import AsyncIterator
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_db
from app.harness import sse_compat
from app.harness.contracts import LedgerEvent
from app.harness.ledger import ProjectionRegistry
from app.harness.ledger_store import LedgerStore
from app.harness.projections import register_default_projections

router = APIRouter(prefix="/api/harness", tags=["harness"])

#: 单页最多返回的事件数。超过上限返回 422（见 ``read_page`` docstring）。
MAX_PAGE_LIMIT = 200
#: 缺省页大小，与 ``LedgerStore.page`` 的默认值一致。
DEFAULT_PAGE_LIMIT = 50
#: ``follow`` 轮询间隔（秒）。
FOLLOW_POLL_INTERVAL = 0.5
#: ``follow`` 最大空转时长（秒）：到点后正常结束流，避免测试/孤儿连接常驻。
FOLLOW_IDLE_TIMEOUT = 60.0
#: opening frame 里 ``projection_baseline`` 读取的投影目标名（与 chat 投影一致）。
PROJECTION_TARGET = "chat"
#: 投影端点允许的目标名白名单（docs/25 §6.2 本刀落地的三行）。
ALLOWED_PROJECTION_TARGETS = ("chat", "trajectory", "session-list")

_default_registry: ProjectionRegistry | None = None


def default_projection_registry() -> ProjectionRegistry:
    """进程级共享的默认 ``ProjectionRegistry``（chat/trajectory/session-list）。

    惰性初始化：``register_default_projections`` 只补注册缺失名，重复调用
    幂等。fold 是纯函数，共享 registry 无并发风险。
    """
    global _default_registry
    if _default_registry is None:
        _default_registry = register_default_projections(ProjectionRegistry())
    return _default_registry

_STREAM_HEADERS = {
    "Cache-Control": "no-cache, no-transform",
    "Connection": "keep-alive",
    "X-Accel-Buffering": "no",
}


async def _tail_page(
    store: LedgerStore, stream_id: str, head_seq: int
) -> list[LedgerEvent]:
    """取「窗口尾部」事件：``head_seq`` 往前最多 ``DEFAULT_PAGE_LIMIT`` 条。

    ``LedgerStore`` 没有 ``before_seq`` 查询，所以用 ``after_seq = head - N``
    再取首页来实现尾部窗口；空 stream（``head_seq == 0``）直接返回空列表，
    不发查询。
    """
    if head_seq <= 0:
        return []
    start = max(0, head_seq - DEFAULT_PAGE_LIMIT)
    return await store.page(stream_id, after_seq=start, limit=DEFAULT_PAGE_LIMIT)


@router.get("/streams/{stream_id}/page")
async def read_page(
    stream_id: str,
    after_seq: int = Query(0, ge=0, description="只返回 seq 大于该值的事件"),
    limit: int = Query(
        DEFAULT_PAGE_LIMIT,
        ge=1,
        le=MAX_PAGE_LIMIT,
        description=f"页大小，1..{MAX_PAGE_LIMIT}",
    ),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """分页读取某 stream 在 ``after_seq`` 之后的事件（v1 翻译后）。

    返回 ``{"stream_id","cursor","events":[...],"gap":bool}``：

    - ``events``：每条都是 ``sse_compat.to_event_item`` 的形状（``seq`` /
      ``event_id`` / ``type`` / ``supported`` / ``event`` / ``data``），未映射的
      ledger 事件保留为 ``supported=False``，不丢、不猜；
    - ``cursor``：``"<generation>:<本页最后一条 seq>"``，即**下一页的
      ``after_seq`` 起点**；本页为空时回落到请求里的 ``after_seq``。与
      ``app/harness/ledger.py`` 的 ``LedgerWindow.cursor`` 同形，客户端可以把它
      直接当作 follow 的续传位置读；
    - ``gap``：**gap repair 标志**。当客户端 ``after_seq`` 落后于该 stream 现存
      最早事件（即 ``after_seq + 1 < first_seq``）时，说明中间事件已因保留期裁剪
      而不可取，返回 ``True``，客户端应整窗重建而不是静默缺段；正常续读、空 stream
      或未知 stream 一律 ``False``。

    **越界为什么是 422 而不是静默夹取**：gap repair 依赖客户端知道
    ``limit`` 是否被兑现——若请求 500 条却只拿到 200 条，客户端会误判「已到
    head」而漏事件。``limit < 1``、``limit > 200``、``after_seq < 0`` 都是调用方
    的契约错误，交给 FastAPI 的声明式校验显式返回 422（响应体里带字段名），
    比压成 200 + 少数据更安全。取舍已写进 docs/36 §3.2。

    stream 不存在或还没有事件时返回**合法空帧**（``events=[]``），不抛 500。
    """
    store = LedgerStore(db)
    events = await store.page(stream_id, after_seq=after_seq, limit=limit)
    generation = await store.generation(stream_id)
    last_seq = events[-1].seq if events else after_seq
    # gap 检测：after_seq 落后于现存最早事件时，中间事件已不可取（保留期裁剪），
    # 标记 gap=true 让客户端整窗重建，而不是静默缺段。
    first = await store.page(stream_id, after_seq=0, limit=1)
    first_seq = first[0].seq if first else None
    gap = first_seq is not None and after_seq < first_seq - 1
    frame = sse_compat.page_frame(
        events,
        stream_id=stream_id,
        cursor=sse_compat.make_cursor(generation, last_seq),
    )
    frame["gap"] = gap
    return frame


@router.get("/streams/{stream_id}/follow")
async def follow_stream(
    stream_id: str,
    request: Request,
    db: AsyncSession = Depends(get_db),
) -> StreamingResponse:
    """订阅某 stream：首帧 ``baseline``，之后是 ``append`` 帧，直到断开或空转超时。

    首帧 payload 是 ``sse_compat.baseline_frame`` 的返回（``stream_id`` /
    ``generation`` / ``header`` / ``cursor`` / ``tail_page`` /
    ``projection_baseline``）：

    - ``generation``：窗口代次，见 ``LedgerStore.generation``（该 stream 有 ``chat``
      投影行时取其 ``schema_version``，否则 ``1``）；**generation 与客户端 cursor
      前缀不一致时，客户端必须丢弃本地 eventWindow 并用本 opening frame 原子替换**
      （docs/25 §6.3、§10.3）。本端点只如实输出 generation + cursor，不做替换；
    - ``header``：流的头部元信息（``stream_id`` / ``stream_kind`` / ``workspace_id``
      / ``first_seq`` / ``last_seq`` / ``event_count``），由首事件与统计量如实构造；
      stream 为空时 ``header=None``；
    - ``cursor``：``"<generation>:<head_seq>"``，即订阅起点；
    - ``tail_page``：**窗口尾部**最多 50 条事件的 v1 翻译条目（不是「从 0 开始
      的前 50 条」），保证重连的客户端能一次铺满视图；
    - ``projection_baseline``：``LedgerStore.get_projection(stream_id, "chat")``
      的原始返回（``{"last_seq","schema_version","snapshot"}``），无投影时为
      ``None``。

    之后每 ``FOLLOW_POLL_INTERVAL`` 秒用 ``LedgerStore.page(after_seq=cursor)``
    取新事件，有则发一帧 ``append``（payload 是 ``sse_compat.page_frame``，带
    ``cursor``），并把 ``cursor`` 推到该批最后一条的 seq；没有新事件就继续等。
    循环在三种情况下结束：客户端断开（``request.is_disconnected()`` 为真）、连续
    ``FOLLOW_IDLE_TIMEOUT`` 秒没有任何新事件、或者生成器被取消。空转上限是
    **必须的**：否则 ``httpx.ASGITransport`` 这类「等应用跑完才返回」的测试/
    网关会把请求挂死 60s 以上。

    stream 不存在或为空时同样发一帧合法 ``baseline``（``header=None``、
    ``tail_page=[]``、``projection_baseline=None``），不抛 500。

    已知限制：轮询是「定时查库」而非 LISTEN/NOTIFY 推送；``db`` 依赖的 session
    在流结束前一直保持打开（每个连接占一个池位），并发 follow 数受连接池上限
    （``pool_size=5 / max_overflow=10``）约束。``generation`` 在订阅时取一次，
    本次流存续期间保持不变；若期间发生投影升级（新 generation），客户端下次
    重连会拿到新 generation 从而整窗替换。
    """
    store = LedgerStore(db)
    generation = await store.generation(stream_id)
    head_seq = await store.latest_seq(stream_id)
    tail = await _tail_page(store, stream_id, head_seq)
    projection = await store.get_projection(stream_id, PROJECTION_TARGET)
    first = await store.page(stream_id, after_seq=0, limit=1)
    header = sse_compat.stream_header(
        stream_id=stream_id,
        first_event=first[0] if first else None,
        last_seq=head_seq,
        event_count=await store.event_count(stream_id),
    )
    baseline = sse_compat.baseline_frame(
        stream_id=stream_id,
        generation=generation,
        cursor=sse_compat.make_cursor(generation, head_seq),
        tail=tail,
        projection=projection,
        header=header,
    )

    async def frames() -> AsyncIterator[str]:
        cursor_seq = head_seq
        yield sse_compat.format_sse("baseline", baseline)
        last_activity = time.monotonic()
        while True:
            if await request.is_disconnected():
                return
            idle = time.monotonic() - last_activity
            if idle >= FOLLOW_IDLE_TIMEOUT:
                return
            await asyncio.sleep(min(FOLLOW_POLL_INTERVAL, FOLLOW_IDLE_TIMEOUT - idle))
            events = await store.page(
                stream_id, after_seq=cursor_seq, limit=MAX_PAGE_LIMIT
            )
            if not events:
                continue
            cursor_seq = events[-1].seq
            last_activity = time.monotonic()
            yield sse_compat.format_sse(
                "append",
                sse_compat.page_frame(
                    events,
                    stream_id=stream_id,
                    cursor=sse_compat.make_cursor(generation, cursor_seq),
                ),
            )

    return StreamingResponse(
        frames(), media_type="text/event-stream", headers=_STREAM_HEADERS
    )


# ------------------------------------------------------------- H5：投影查询


@router.get("/streams/{stream_id}/projection/{target}")
async def read_projection(
    stream_id: str,
    target: str,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """读取某 stream 的一个投影快照（只读，不写任何行）。

    返回 ``{"stream_id","target","last_seq","schema_version","state"}``：

    - **行存在**：``get_projection`` 的 ``last_seq`` / ``schema_version`` /
      ``snapshot`` 直接映射为 ``last_seq`` / ``schema_version`` / ``state``；
    - **行缺失**（包括 stream 本身不存在、还没有任何事件）：现场用
      ``LedgerStore.window`` + ``registry.replay(target, events)`` 现算并返回。
      这是一次全量重放，O(事件数)；**结果不落库**——写投影是生产者
      （如 ``ChatLedgerService``）的职责，只读端点不产生写副作用，也避免
      并发请求互相覆盖 last_seq。docstring 即本条说明。

    语义约定（与 follow 刀对齐）：

    - ``target`` 仅允许 ``chat`` / ``trajectory`` / ``session-list``，其余
      返回 404（白名单外不重放、不猜测，docs/25 §6.1「未知不猜测」）；
    - stream 不存在 / 无事件 → 200 + 空快照（``state`` 为 fold 对空流的
      初始值、``last_seq=0``），**不是** 500 或 404——与 ``page`` / ``follow``
      「未知流返回合法空帧」的约定一致；
    - 500 只可能来自数据库本身故障（连接失败等），本路由不做额外转换。
    """
    if target not in ALLOWED_PROJECTION_TARGETS:
        raise HTTPException(
            status_code=404,
            detail=f"unknown projection target: {target!r}; "
            f"allowed targets: {', '.join(ALLOWED_PROJECTION_TARGETS)}",
        )
    registry = default_projection_registry()
    store = LedgerStore(db)
    stored = await store.get_projection(stream_id, target)
    if stored is not None:
        return {
            "stream_id": stream_id,
            "target": target,
            "last_seq": stored["last_seq"],
            "schema_version": stored["schema_version"],
            "state": stored["snapshot"],
        }
    # 行缺失：现场全量重放，不落库（见 docstring）。
    events = await store.window(stream_id)
    snapshot = registry.replay(target, events)
    return {
        "stream_id": stream_id,
        "target": target,
        "last_seq": events[-1].seq if events else 0,
        "schema_version": 1,
        "state": snapshot,
    }


@router.get("/streams/{stream_id}/trajectory")
async def read_trajectory(
    stream_id: str,
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    """``projection/trajectory`` 的便捷别名；两路由共享 :func:`read_projection`。"""
    return await read_projection(stream_id, "trajectory", db=db)
