from __future__ import annotations

import uuid

import pytest

from app.api.agents import apply_run_diff
from app.core.errors import ConflictError
from app.models.agent import AgentRun
from app.models.enums import RunStatus

pytestmark = pytest.mark.asyncio(loop_scope="session")

_REJECTED_DIFF = "--- a/app.py\n+++ b/app.py\n@@ -1 +1 @@\n-old\n+new\n"


async def _make_run(db_session, workspace_id: uuid.UUID, **result_extra) -> AgentRun:
    run = AgentRun(
        workspace_id=workspace_id,
        status=RunStatus.CANCELLED.value,
        goal="demo",
        result={
            "patch": {"diff": _REJECTED_DIFF, "files": ["app.py"]},
            **result_extra,
        },
    )
    db_session.add(run)
    await db_session.commit()
    return run


async def test_apply_rejects_user_rejected_diff(db_session, workspace) -> None:
    """审计发现 4：被拒绝的补丁不允许经 POST /agent-runs/{id}/apply 重放。"""
    run = await _make_run(
        db_session, workspace.id, approvals={"diff": {"approved": False}}
    )

    with pytest.raises(ConflictError) as excinfo:
        await apply_run_diff(run.id, db_session)
    assert excinfo.value.code == "diff_rejected"


async def test_apply_rejects_cancelled_run_without_approval_record(
    db_session, workspace
) -> None:
    run = await _make_run(db_session, workspace.id)

    with pytest.raises(ConflictError) as excinfo:
        await apply_run_diff(run.id, db_session)
    assert excinfo.value.code == "diff_rejected"
