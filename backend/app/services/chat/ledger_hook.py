"""Chat 写入路径与 Evidence Ledger 之间的安全接线（H2 切片）。

本模块只做一件事：在 ``/chat`` 的回答已经落库之后，把这一轮问答追加成
2 条 session 事件并刷新 ``chat`` 投影——内部完全复用已验收的
``ChatLedgerService`` / ``LedgerStore`` / ``chat_snapshot_fold``，不重复实现
事件构造或投影逻辑。

设计约束（docs/25 §6.1 / §12 H2、docs/34）：

- **绝不影响 /chat**：任何异常都在本模块内消化，记 ``warning`` + 进程内降级
  计数（``chat.ledger_record_failed``）后返回 ``False``，绝不向上抛。
- **默认独立提交**：写完事件与投影后由本模块 ``commit``（side-channel 独立
  提交），调用点无需再补 commit。使用前提见 ``record_turn_safely`` docstring：
  调用时助手消息已落库，会话内唯一未提交内容是本法写入的事件与投影行。
  需要由调用方统一提交时传 ``commit=False``（保持旧行为）。
- **SAVEPOINT 隔离**：写事件与投影都包在一层 SAVEPOINT 里，失败时回滚到该
  SAVEPOINT——既不留下「半轮」事件，也不让调用方后续语句落进已中止的事务；
  提交失败时再尝试整事务 ``rollback``，两级兜底都不会向上抛。
- **幂等视为已记录**：``LedgerSequenceError``（``event_id`` 重复 / ``seq`` 断档）
  说明这一轮已经被写过，或被并发写入占了序号，直接返回 ``False``，不重试、
  不报错。

本刀只覆盖 docs/25 §12 H2 主链路「command → **event → projection** → SSE」的
中间一段：旧 ``messages`` 仍由现有落库路径写、SSE 仍走旧 transport、前端
``SessionClient`` 未接。事件 ``payload`` 只放 ``{"text": ...}``，消息主键暂不
进入事件形状（``question_message_id`` / ``answer_message_id`` 目前只用于日志，
后续刀接 messages 兼容投影 / 去重时再收敛）。
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

from app.core import metrics
from app.core.config import settings
from app.harness.chat_ledger import ChatLedgerService, chat_projection_target
from app.harness.ledger import (
    LedgerSequenceError,
    ProjectionRegistry,
    chat_snapshot_fold,
)
from app.harness.ledger_store import LedgerStore

logger = logging.getLogger(__name__)

# 降级计数名（app/core/metrics.py 的 ``域.动作`` 约定），由 /api/health 暴露。
FAILURE_METRIC = "chat.ledger_record_failed"


def enabled() -> bool:
    """是否允许把这一轮问答写进 ledger。

    当前恒为 ``True``：本刀**不新增配置项**、不改 ``settings``。后续需要灰度
    开关时，在这个函数里读既有 settings 字段即可，调用方（``answer.py`` /
    ``stream.py``）与测试都无需改动。
    """
    return True


async def record_turn_safely(
    session: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    workspace_id: uuid.UUID | None,
    question: str,
    answer: str,
    question_message_id: uuid.UUID | None = None,
    answer_message_id: uuid.UUID | None = None,
    snapshot_id: str | None = None,
    commit: bool = True,
) -> bool:
    """把一轮问答记成 2 条 session 事件并刷新 ``chat`` 投影；失败只返回 False。

    使用前提（重要）：调用点必须位于**助手消息已经落库（commit）之后**，此时
    当前会话里唯一未提交的内容就是本函数写入的事件与投影行。``commit=True``
    会提交整个会话的事务，若将来移动到仍有其它未提交改动的位置（例如
    ``_save_assistant`` 不再自己提交、由调用方统一提交），**必须**传
    ``commit=False``，把事务边界交还调用方；否则会把那些无关改动一起提交。

    参数：

    - ``session``：调用方的 ``AsyncSession``；
    - ``commit``：默认 ``True``，成功写完事件与投影后由本函数 ``commit``
      （side-channel 独立提交）。传 ``False`` 时保持旧行为：本函数只
      ``flush`` / 释放 SAVEPOINT，不提交，由调用方统一决定事务边界；
    - ``conversation_id``：会话主键，作为 ledger 的 ``stream_id``；
    - ``workspace_id``：会话所属工作区；事件合同的 ``workspace_id`` 是非空
      标识，缺失时跳过记录（不伪造字段）并返回 ``False``；
    - ``question`` / ``answer``：本轮的用户问题与最终回答文本，写进事件
      ``payload={"text": ...}``（与 docs/34 的事件形状一致，不塞大对象）；
    - ``snapshot_id``：本轮绑定的知识快照（调用方传索引任务 id），可为空；
    - ``question_message_id`` / ``answer_message_id``：``messages`` 表主键，
      当前只用于成功日志，不改变事件形状。

    行为：

    - 先构造空 ``ProjectionRegistry`` 并注册公共 ``chat_snapshot_fold``，再用
      ``LedgerStore(session)`` 组出 ``ChatLedgerService``，调用 ``record_turn``
      续写事件（序号从 ``latest_seq + 1`` 起）；
    - 整个写入包在一层 SAVEPOINT 里：任何写入失败都回滚到保存点，调用方事务
      仍可继续使用；
    - 成功退出 SAVEPOINT 后，``commit=True`` 时 ``await session.commit()``；
      提交失败会尝试 ``rollback``（失败也吞掉），记 ``warning`` + 降级计数并
      返回 ``False``，调用方 session 不会被留在 ``PendingRollbackError`` 状态；
    - ``LedgerSequenceError`` → 视为「已记录过」，``debug`` 后返回 ``False``
      （不记降级计数）；
    - 其它任何异常 → ``warning`` + ``metrics.record("chat.ledger_record_failed")``
      + 返回 ``False``，绝不向上抛；
    - 成功返回 ``True``。
    """
    # H2 收口 6（docs/65）：True 模式下事件写入职责收敛到
    # ``persist._save_assistant``（它以 ``commit=False`` 在持久化事务内先写事件、
    # 再由 projector 投影）。调用点的侧通道调用（``commit=True``）在此让位，
    # 否则同一轮会被写第二遍（seq 前移 → 双写）。默认 False 不进入本分支，
    # 既有行为逐行不变。
    if settings.chat_ledger_projection_writer and commit:
        logger.debug(
            "chat ledger turn deferred to projection writer: conversation=%s",
            conversation_id,
        )
        return False
    try:
        if not enabled():
            logger.debug(
                "chat ledger recording disabled: conversation=%s", conversation_id
            )
            return False
        if workspace_id is None:
            # workspace_id 是事件合同里的非空标识；没有就不写，不编造。
            logger.debug(
                "chat ledger skipped without workspace_id: conversation=%s",
                conversation_id,
            )
            return False

        registry = ProjectionRegistry()
        registry.register(chat_projection_target(), chat_snapshot_fold)
        service = ChatLedgerService(LedgerStore(session), registry)
        # 保存点：失败时不留下半轮事件，也不污染调用方后续语句。
        async with session.begin_nested():
            await service.record_turn(
                str(conversation_id),
                str(workspace_id),
                question=question,
                answer=answer,
                snapshot_id=snapshot_id,
            )
    except LedgerSequenceError:
        # 已记录过（event_id 重复）或写入顺序被并发占用：不重试、不报错。
        logger.debug(
            "chat ledger turn already recorded: conversation=%s",
            conversation_id,
            exc_info=True,
        )
        return False
    except Exception:
        metrics.record(FAILURE_METRIC)
        logger.warning(
            "could not record chat turn to ledger: conversation=%s",
            conversation_id,
            exc_info=True,
        )
        return False

    if commit:
        # 使用前提见 docstring：此刻会话里未提交的只有本法写入的事件与投影。
        # 提交失败时不把异常抛给调用方，并尽量回滚，避免 session 卡在
        # PendingRollbackError 状态。
        try:
            await session.commit()
        except Exception:
            try:
                await session.rollback()
            except Exception:
                # 回滚也失败时只能吞掉；不掩盖上面的原始异常日志。
                logger.debug(
                    "could not rollback after ledger commit failure: "
                    "conversation=%s",
                    conversation_id,
                    exc_info=True,
                )
            metrics.record(FAILURE_METRIC)
            logger.warning(
                "could not commit chat ledger turn: conversation=%s",
                conversation_id,
                exc_info=True,
            )
            return False

    logger.debug(
        "chat ledger recorded: conversation=%s user_message=%s answer_message=%s",
        conversation_id,
        question_message_id,
        answer_message_id,
    )
    return True
