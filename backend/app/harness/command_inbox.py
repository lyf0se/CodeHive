"""``command_inbox`` 幂等命令收件箱（H2 切片）。

本模块只做一件事：用调用方注入的 ``AsyncSession`` 读写
``app.models.knowledge.CommandInboxRecord``，保证同一 ``command_id`` 重投递
不会二次执行。不接 FastAPI / Router / Service，不写 SSE，不改变任何业务写入
路径，也不实现 ``follow`` / ``page`` HTTP。

事务约定：所有方法都不 commit，事务边界由调用方控制。``SessionLocal`` 关闭
了 autoflush，因此写方法在内部显式 ``flush``（只 flush、不提交），保证同一
session 内的后续查询能看到刚写入的行。

``payload`` 的落点：``CommandInboxRecord`` 只有 ``result`` 一个 JSON 列
（见 ``app/models/knowledge.py``），没有独立的 ``payload`` 列，本模块**不改
模型**——``submit(payload=...)`` 把整份 payload 暂存为
``result={"payload": {...}}``，``get`` / ``list_pending`` 原样把它放在
``result`` 里返回；等到 ``mark(...)`` 提供新的 ``result`` 时再整体替换。
``result=None`` 的 ``mark`` 只改状态、保留既有 ``result``，避免在命令尚未产出
结果时抹掉 submit 阶段暂存的 payload。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.knowledge import CommandInboxRecord

PENDING = "pending"


class CommandInboxStore:
    """``command_inbox`` 的幂等异步读写门面。

    构造时注入 ``AsyncSession``；不持有引擎、不管理生命周期。所有公开方法
    均为 async，且不 commit（见模块 docstring）。
    """

    def __init__(self, session: AsyncSession) -> None:
        """绑定一个由调用方管理的 ``AsyncSession``（本类不 commit）。"""
        self._session = session

    # --------------------------------------------------------------- commands

    async def submit(
        self,
        command_id: str,
        session_id: str,
        *,
        kind: str = "",
        payload: dict | None = None,
    ) -> str:
        """幂等登记一条命令，返回该 ``command_id`` 当前既有的 ``status``。

        - 已存在：直接返回既有行的 ``status``，不新建、不修改；
        - 不存在：插入一行 ``status="pending"``，返回 ``"pending"``。

        并发重投递由 ``uq_command_inbox_command_id`` 兜底：插入包在保存点内，
        撞唯一约束时回滚保存点（不破坏调用方外层事务）后读出既有行并返回其
        status。``payload`` 的落点见模块 docstring。
        """
        existing = await self._get_record(command_id)
        if existing is not None:
            return existing.status

        record = CommandInboxRecord(
            command_id=command_id,
            session_id=session_id,
            kind=kind,
            status=PENDING,
            result={"payload": payload} if payload is not None else None,
        )
        try:
            async with self._session.begin_nested():
                self._session.add(record)
                await self._session.flush()
        except IntegrityError:
            existing = await self._get_record(command_id)
            if existing is None:
                raise
            return existing.status
        return PENDING

    async def get(self, command_id: str) -> dict | None:
        """按 ``command_id`` 读取命令，返回统一视图；不存在返回 ``None``。"""
        record = await self._get_record(command_id)
        if record is None:
            return None
        return _to_dict(record)

    async def mark(
        self, command_id: str, status: str, *, result: dict | None = None
    ) -> None:
        """更新命令的 ``status`` 与（可选的）``result``；命令不存在抛 ``KeyError``。

        ``result`` 为 ``None`` 时保留既有 result（见模块 docstring）；非 ``None``
        时整体替换。只 flush，不 commit。
        """
        record = await self._get_record(command_id)
        if record is None:
            raise KeyError(f"unknown command_id: {command_id}")
        record.status = status
        if result is not None:
            record.result = result
        await self._session.flush()

    async def list_pending(self, session_id: str, *, limit: int = 50) -> list[dict]:
        """返回该 session 下 ``status="pending"`` 的命令，按 ``created_at`` 升序。

        ``created_at`` 相同时以 ``id`` 兜底排序，保证结果确定；``limit < 1`` 抛
        ``ValueError``（与 ``LedgerStore.page`` 的参数校验一致）。
        """
        if limit < 1:
            raise ValueError("limit must be positive")
        rows = (
            await self._session.scalars(
                select(CommandInboxRecord)
                .where(
                    CommandInboxRecord.session_id == session_id,
                    CommandInboxRecord.status == PENDING,
                )
                .order_by(CommandInboxRecord.created_at, CommandInboxRecord.id)
                .limit(limit)
            )
        ).all()
        return [_to_dict(row) for row in rows]

    # ---------------------------------------------------------------- helpers

    async def _get_record(self, command_id: str) -> CommandInboxRecord | None:
        return await self._session.scalar(
            select(CommandInboxRecord).where(
                CommandInboxRecord.command_id == command_id
            )
        )


def _to_dict(record: CommandInboxRecord) -> dict[str, Any]:
    """把持久行还原成 ``get`` / ``list_pending`` 的统一视图。"""
    return {
        "command_id": record.command_id,
        "session_id": record.session_id,
        "kind": record.kind,
        "status": record.status,
        "result": record.result,
    }
