"""会话附加能力：导出渲染 / 参数校验。"""

from __future__ import annotations

import pytest

from app.core.errors import AppError
from app.services.chat.extras import COMPACT_SYSTEM

pytestmark = pytest.mark.asyncio(loop_scope="session")


def test_compact_prompt_keeps_the_important_facts() -> None:
    """压缩提示要保留结论/改动/待办，而不是简单摘要。"""
    for keyword in ("结论", "文件", "待办", "偏好"):
        assert keyword in COMPACT_SYSTEM


async def test_export_rejects_unknown_conversation(db_session, workspace) -> None:
    import uuid

    from app.services.chat.extras import export_conversation

    with pytest.raises(AppError) as error:
        await export_conversation(db_session, workspace.id, uuid.uuid4())
    assert error.value.status_code == 404


async def test_goal_is_stored_and_capped(db_session, workspace) -> None:
    import uuid

    from app.models.chat import Conversation
    from app.services.chat.extras import set_conversation_goal

    conversation = Conversation(workspace_id=workspace.id, title="目标测试")
    db_session.add(conversation)
    await db_session.commit()

    updated = await set_conversation_goal(
        db_session, workspace.id, conversation.id, "  完成向量检索  " + "x" * 5000
    )

    assert updated.goal.startswith("完成向量检索")
    assert len(updated.goal) <= 2000
