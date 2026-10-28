from __future__ import annotations

from dataclasses import replace

import pytest

from app.ai.catalog import get_rerank_provider
from app.ai.runtime import AIConfig, env_config
from app.kb.rerank import Reranker
from app.kb.retrieval import RetrievedChunk


def _config(**overrides: object) -> AIConfig:
    base = replace(
        env_config(),
        rerank_provider="dashscope-rerank",
        rerank_base_url=(
            "https://dashscope.aliyuncs.com/api/v1/services/rerank/"
            "text-rerank/text-rerank"
        ),
        rerank_model="qwen3-rerank",
        rerank_api_key="sk-test",
        rerank_enabled=True,
    )
    return replace(base, **overrides)


def test_dashscope_request_body() -> None:
    reranker = Reranker(_config())
    url, body = reranker.build_request("订单总价", ["doc-a", "doc-b"], top_n=2)

    assert url.endswith("/services/rerank/text-rerank/text-rerank")
    assert body["model"] == "qwen3-rerank"
    assert body["input"] == {"query": "订单总价", "documents": ["doc-a", "doc-b"]}
    assert body["parameters"] == {"return_documents": False, "top_n": 2}


def test_openai_request_body() -> None:
    reranker = Reranker(
        _config(
            rerank_provider="siliconflow-rerank",
            rerank_base_url="https://api.siliconflow.cn/v1",
            rerank_model="BAAI/bge-reranker-v2-m3",
        )
    )
    url, body = reranker.build_request("订单总价", ["doc-a", "doc-b"], top_n=2)

    assert url == "https://api.siliconflow.cn/v1"
    assert body == {
        "model": "BAAI/bge-reranker-v2-m3",
        "query": "订单总价",
        "documents": ["doc-a", "doc-b"],
        "top_n": 2,
    }


@pytest.mark.parametrize(
    "payload",
    [
        {"output": {"results": [{"index": 1, "relevance_score": 0.9}]}},
        {"results": [{"index": 1, "score": 0.9}]},
        {"output": {"results": [{"document_index": 1, "relevance_score": 0.9}]}},
    ],
)
def test_parse_response_variants(payload: dict) -> None:
    scores = Reranker.parse_response(payload, size=2)
    assert [(item.index, item.score) for item in scores] == [(1, 0.9)]


def test_parse_response_rejects_garbage() -> None:
    with pytest.raises(ValueError):
        Reranker.parse_response({"output": {}}, size=3)


@pytest.mark.asyncio
async def test_reorder_degrades_to_original_order_on_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    reranker = Reranker(_config())

    async def boom(query: str, documents: list[str], top_n: int):
        raise RuntimeError("network down")

    monkeypatch.setattr(reranker, "rank", boom)

    order, scores, status = await reranker.reorder("q", ["a", "b", "c"], top_k=2)

    assert status == "failed"
    assert order == [0, 1, 2]
    assert scores == []


@pytest.mark.asyncio
async def test_reorder_sorts_by_score(monkeypatch: pytest.MonkeyPatch) -> None:
    reranker = Reranker(_config())

    async def fake_rank(query: str, documents: list[str], top_n: int):
        from app.kb.rerank import RerankScore

        return [RerankScore(index=2, score=0.2), RerankScore(index=0, score=0.9)]

    monkeypatch.setattr(reranker, "rank", fake_rank)

    order, scores, status = await reranker.reorder("q", ["a", "b", "c"], top_k=2)

    assert status == "ok"
    assert order == [0, 2]
    assert scores == [0.9, 0.2]


@pytest.mark.asyncio
async def test_rerank_disabled_keeps_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.kb import retrieval

    hits = [
        RetrievedChunk(
            chunk_id=__import__("uuid").uuid4(),
            path=f"app/f{i}.py",
            start_line=1,
            end_line=2,
            score=1.0 - i / 10,
            sources=["vector"],
            content=f"chunk {i}",
        )
        for i in range(3)
    ]
    called: list[bool] = []

    class Disabled:
        enabled = False
        available = False

        async def reorder(self, query, documents, top_k):
            called.append(True)
            return [], [], "disabled"

    result = await retrieval._rerank_hits("q", hits, 2, Disabled())

    assert result is hits
    assert called == []


@pytest.mark.asyncio
async def test_rerank_reorders_hits(monkeypatch: pytest.MonkeyPatch) -> None:
    import uuid

    from app.kb import retrieval

    hits = [
        RetrievedChunk(
            chunk_id=uuid.uuid4(),
            path=f"app/f{i}.py",
            start_line=1,
            end_line=2,
            score=1.0 - i / 10,
            sources=["vector"],
            content=f"chunk {i}",
        )
        for i in range(3)
    ]

    class Fake:
        enabled = True
        available = True

        async def reorder(self, query, documents, top_k):
            return [2, 0], [0.9, 0.5], "ok"

    result = await retrieval._rerank_hits("q", hits, 2, Fake())

    assert [hit.path for hit in result] == ["app/f2.py", "app/f0.py"]
    assert all("rerank" in hit.sources for hit in result)


def test_rerank_presets_have_expected_styles() -> None:
    assert get_rerank_provider("dashscope-rerank").api_style == "dashscope"
    assert get_rerank_provider("siliconflow-rerank").api_style == "openai"
    assert get_rerank_provider("missing") is None


def test_rerank_configured_requires_url_and_model() -> None:
    assert _config().rerank_configured is True
    assert _config(rerank_base_url="").rerank_configured is False
    assert _config(rerank_model="").rerank_configured is False
    assert _config(rerank_enabled=False).rerank_configured is True
