"""降级计数器（CR-12）的测试。

文件名排序在 test_chat_runs.py 之后（db_session 的 session-loop 约束）。
"""

from __future__ import annotations

import uuid

import pytest

from app.core import metrics

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def test_record_and_snapshot() -> None:
    metrics.reset()
    metrics.record("retrieval.vector_fallback")
    metrics.record("retrieval.vector_fallback")
    metrics.record("chat.persist_failed", detail="conv")

    snap = metrics.snapshot()
    assert snap["retrieval.vector_fallback"]["count"] == 2
    assert snap["chat.persist_failed:conv"]["count"] == 1
    assert snap["retrieval.vector_fallback"]["last_seen"] > 0
    metrics.reset()
    assert metrics.snapshot() == {}


async def test_health_exposes_degradations() -> None:
    """health 端点要把降级计数带出来（排查静默降级）。"""
    from app.api.health import health

    metrics.reset()
    metrics.record("chat.stream_fallback")
    payload = await health()
    assert payload.degradations["chat.stream_fallback"]["count"] == 1
    metrics.reset()


async def test_retrieval_fallback_branch_increments(db_session) -> None:
    """真实降级分支：坏 embedder 让向量检索抛错，计数 +1 且返回空结果。"""
    from app.kb import retrieval

    class BoomEmbedder:
        async def embed(self, texts):
            raise RuntimeError("embedder down")

    metrics.reset()
    rows = await retrieval.hybrid_search(
        db_session,
        index_job_id=uuid.uuid4(),
        query="anything",
        mode="vector",
        embedder=BoomEmbedder(),
    )

    assert rows == []
    assert metrics.snapshot()["retrieval.vector_fallback"]["count"] == 1
    metrics.reset()
