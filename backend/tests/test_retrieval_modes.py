from __future__ import annotations

import uuid
from typing import Any

import pytest

from app.kb import retrieval
from app.kb.retrieval import hybrid_search


def _row(path: str, symbol: str) -> tuple[Any, ...]:
    return (
        uuid.uuid4(),
        f"# file: {path}\nclass {symbol}: ...",
        1,
        5,
        path,
        symbol,
        uuid.uuid4(),
    )


class StubEmbedder:
    def __init__(self) -> None:
        self.calls = 0

    async def embed(self, texts: list[str]) -> list[list[float]]:
        self.calls += 1
        return [[0.0, 0.0, 0.0]]


class ExplodingEmbedder:
    async def embed(self, texts: list[str]) -> list[list[float]]:
        raise AssertionError("embedding must not be called in keyword mode")


def _patch_fetch(monkeypatch: pytest.MonkeyPatch, responses: list[list[Any]]) -> list[Any]:
    calls: list[Any] = []

    async def fake_fetch(db: Any, statement: Any) -> list[Any]:
        calls.append(statement)
        if not responses:
            raise AssertionError("unexpected extra query")
        return responses.pop(0)

    monkeypatch.setattr(retrieval, "_fetch_all", fake_fetch)
    return calls


def _order_by_sql(statement: Any) -> str:
    sql = str(statement)
    return sql.split("ORDER BY", 1)[1] if "ORDER BY" in sql else ""


@pytest.mark.asyncio
async def test_vector_mode_only_runs_vector_branch(monkeypatch: pytest.MonkeyPatch) -> None:
    row = _row("app/service.py", "create_order")
    calls = _patch_fetch(monkeypatch, [[row]])
    embedder = StubEmbedder()

    hits = await hybrid_search(
        None,  # type: ignore[arg-type]
        uuid.uuid4(),
        "订单创建流程",
        top_k=10,
        embedder=embedder,
        mode="vector",
    )

    assert len(calls) == 1
    assert embedder.calls == 1
    assert [hit.sources for hit in hits] == [["vector"]]


@pytest.mark.asyncio
async def test_keyword_mode_skips_embedding_and_graph(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    keyword = _row("app/discount.py", "best_discount")
    symbol = _row("app/discount.py", "best_discount")
    calls = _patch_fetch(monkeypatch, [[keyword], [symbol]])

    def forbidden_embedder() -> Any:
        raise AssertionError("get_embedder must not be called in keyword mode")

    monkeypatch.setattr(retrieval, "get_embedder", forbidden_embedder)

    hits = await hybrid_search(
        None,  # type: ignore[arg-type]
        uuid.uuid4(),
        "best_discount BulkDiscount 阈值",
        top_k=10,
        embedder=ExplodingEmbedder(),
        mode="keyword",
    )

    assert len(calls) == 2
    assert {source for hit in hits for source in hit.sources} == {"keyword", "symbol"}
    assert all("vector" not in hit.sources for hit in hits)


@pytest.mark.asyncio
async def test_hybrid_mode_includes_all_sources(monkeypatch: pytest.MonkeyPatch) -> None:
    vector_row = _row("app/service.py", "create_order")
    keyword_row = _row("app/service.py", "create_order")
    symbol_row = _row("app/service.py", "create_order")
    graph_row = _row("app/models.py", "Order")
    relation = (symbol_row[6], graph_row[6])
    calls = _patch_fetch(
        monkeypatch, [[vector_row], [keyword_row], [symbol_row], [relation], [graph_row]]
    )

    hits = await hybrid_search(
        None,  # type: ignore[arg-type]
        uuid.uuid4(),
        "create_order inventory 补偿",
        top_k=10,
        embedder=StubEmbedder(),
        mode="hybrid",
    )

    assert len(calls) == 5
    sources = {source for hit in hits for source in hit.sources}
    assert sources == {"vector", "keyword", "symbol", "graph"}
    assert sum(hit.score for hit in hits) > 0


@pytest.mark.asyncio
async def test_tie_break_does_not_use_file_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vector_row = _row("app/service.py", "create_order")
    keyword_row = _row("tests/test_order_service.py", "test_create_order")
    symbol_row = _row("app/repository.py", "next_id")
    graph_row = _row("app/models.py", "Order")
    relation = (symbol_row[6], graph_row[6])
    calls = _patch_fetch(
        monkeypatch, [[vector_row], [keyword_row], [symbol_row], [relation], [graph_row]]
    )

    await hybrid_search(
        None,  # type: ignore[arg-type]
        uuid.uuid4(),
        "create_order 流程",
        top_k=10,
        embedder=StubEmbedder(),
        mode="hybrid",
    )

    order_bys = [_order_by_sql(statement) for statement in calls]
    assert all("files.path" not in clause for clause in order_bys)
    assert sum("md5(chunks.content)" in clause for clause in order_bys) == 4


@pytest.mark.asyncio
async def test_default_mode_is_vector_and_skips_lexical_branches(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    vector_row = _row("app/service.py", "create_order")
    calls = _patch_fetch(monkeypatch, [[vector_row]])

    hits = await hybrid_search(
        None,  # type: ignore[arg-type]
        uuid.uuid4(),
        "create_order 流程",
        top_k=10,
        embedder=StubEmbedder(),
    )

    # 默认 vector：只跑向量分支，不触发关键词 / 符号 / 图扩展查询。
    assert len(calls) == 1
    assert {source for hit in hits for source in hit.sources} == {"vector"}


@pytest.mark.asyncio
async def test_unknown_mode_is_rejected() -> None:
    with pytest.raises(ValueError):
        await hybrid_search(
            None,  # type: ignore[arg-type]
            uuid.uuid4(),
            "anything",
            mode="semantic",  # type: ignore[arg-type]
        )
