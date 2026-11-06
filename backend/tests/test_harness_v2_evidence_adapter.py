"""第 2 刀：EvidencePack 接入检索链路的纯函数 / 桩测试。

全部用例不请求 ``db_session`` / ``workspace``，也不触碰真实 Postgres、LLM、
embedding、网络，保证「无 DB 也真实 pass」。
"""

from __future__ import annotations

import hashlib
import uuid

import pytest

from app.harness.contracts import EvidencePack
from app.harness.knowledge import build_evidence_pack, verify_answer_refs
from app.kb.citations import verify_references
from app.kb.retrieval import (
    RetrievedChunk,
    _row_content_hash,
    _stable_vector_order,
)
from app.services.chat.prepare import (
    _build_chat_evidence_pack,
    _fallback_artifact_hash,
)
from app.services.chat.types import PreparedChat
from test_harness_v2_contracts import SSE_MINIMUM_FIELDS

SNAPSHOT = "11111111-1111-1111-1111-111111111111"


def _hit(
    path: str,
    start_line: int,
    end_line: int,
    *,
    content_hash: str = "sha256:file",
    content: str = "def login(): ...",
    sources: list[str] | None = None,
    score: float = 0.9,
) -> RetrievedChunk:
    """构造真实检索输出类型（不是 SimpleNamespace）。"""
    return RetrievedChunk(
        chunk_id=uuid.uuid4(),
        path=path,
        start_line=start_line,
        end_line=end_line,
        score=score,
        sources=list(sources or ["vector"]),
        content=content,
        content_hash=content_hash,
    )


class _FakeResult:
    def __init__(self, rows: list[tuple[str, int]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[str, int]]:
        return self._rows


class _FakeSession:
    """与 tests/test_citations.py:36-53 同构的最小 execute 桩（无 DB）。"""

    def __init__(self, rows: list[tuple[str, int]]) -> None:
        self._rows = rows

    async def execute(self, statement):  # noqa: ANN001 - 测试桩
        return _FakeResult(self._rows)


# ------------------------------------------------- ① RetrievedChunk → 合法 pack


def test_retrieved_chunks_with_hash_build_valid_evidence_pack() -> None:
    hits = [
        _hit("backend/app/service.py", 12, 40, content_hash="sha256:a"),
        _hit("backend/app/repo.py", 5, 20, content_hash="sha256:b", sources=["keyword"]),
    ]

    pack = build_evidence_pack("pack-1", "query-1", SNAPSHOT, hits)

    assert EvidencePack.model_validate_json(pack.model_dump_json()) == pack
    assert [item.rank for item in pack.items] == [1, 2]
    assert [item.citation.artifact_hash for item in pack.items] == ["sha256:a", "sha256:b"]
    assert [item.source_channel for item in pack.items] == ["vector", "keyword"]
    assert all(item.citation.snapshot_id == SNAPSHOT for item in pack.items)
    assert pack.truncated is False


def test_retrieved_chunk_keeps_content_hash_attribute_out_of_to_dict() -> None:
    """Minor-1：属性保留给 build_evidence_pack，但不进 agent-run step payload。"""
    hit = _hit("app/service.py", 1, 10, content_hash="sha256:abc")

    assert hit.content_hash == "sha256:abc"
    assert "content_hash" not in hit.to_dict()


def test_rerank_source_degrades_to_vector_per_r8() -> None:
    """R8：保留基础通道，忽略 sources 里追加的 "rerank"。"""
    pack = build_evidence_pack(
        "pack-rerank",
        "query-1",
        SNAPSHOT,
        [_hit("app/service.py", 1, 10, sources=["vector", "rerank"])],
    )

    assert pack.items[0].source_channel == "vector"


def test_rerank_only_source_falls_back_to_vector_per_r8() -> None:
    """R8：仅当 sources 只剩 rerank 时，才退化为 vector。"""
    pack = build_evidence_pack(
        "pack-rerank-only",
        "query-1",
        SNAPSHOT,
        [_hit("app/service.py", 1, 10, sources=["rerank"])],
    )

    assert pack.items[0].source_channel == "vector"


# ------------------------------------------------- ①b 生产 9 列行布局锁定


def test_nine_column_vector_row_reads_hash_at_index_7_and_sorts_by_index_8() -> None:
    """真实生产行 = 8 基础列 + add_columns(distance)，共 9 列。"""
    far = (uuid.uuid4(), "content-far", 1, 5, "app/x.py", None, None, "HASH-V", 0.12)
    near = (uuid.uuid4(), "content-near", 1, 5, "app/y.py", None, None, "HASH-W", 0.03)

    assert _row_content_hash(far) == "HASH-V"
    assert _stable_vector_order([far, near]) == [near, far]


def test_nine_column_keyword_row_reads_hash_at_index_7_not_last_column() -> None:
    """keyword 行末列是 kw_score（int）；证明读的是 row[7] 而不是 row[-1]。"""
    row = (uuid.uuid4(), "content-kw", 1, 5, "app/x.py", None, None, "HASH-K", 3)

    assert _row_content_hash(row) == "HASH-K"


def test_legacy_seven_and_eight_column_rows_have_no_content_hash() -> None:
    """旧 7 列桩（无 hash）与 8 列桩（末列 float distance）都返回空串。"""
    row7 = (uuid.uuid4(), "content", 1, 5, "app/x.py", None, None)
    row8 = (uuid.uuid4(), "content", 1, 5, "app/x.py", None, None, 0.5)

    assert _row_content_hash(row7) == ""
    assert _row_content_hash(row8) == ""


def test_stable_vector_order_tie_breaks_on_md5_content() -> None:
    """distance 相同、content 不同：按 md5(content) 稳定排序（与输入顺序无关）。"""
    first = (uuid.uuid4(), "aaa", 1, 1, "app/a.py", None, None, "HASH-A", 0.1)
    second = (uuid.uuid4(), "bbb", 1, 1, "app/b.py", None, None, "HASH-B", 0.1)

    expected = sorted(
        [first, second],
        key=lambda row: hashlib.md5(str(row[1]).encode("utf-8")).hexdigest(),
    )
    assert _stable_vector_order([first, second]) == expected
    assert _stable_vector_order([second, first]) == expected


# ------------------------------------------------- ② R7 空 hash / 异常降级


def test_empty_hash_hit_is_covered_by_resolver_and_pack_never_raises() -> None:
    empty_hash_hit = _hit("app/service.py", 1, 10, content_hash="")

    # 裸 build_evidence_pack 会因缺 artifact_hash 抛 ValueError —— 这正是要兜底的原因。
    with pytest.raises(ValueError, match="artifact_hash"):
        build_evidence_pack("pack-bare", "query-1", SNAPSHOT, [empty_hash_hit])

    # prepare 侧的 resolver 兜底：构造成功，artifact_hash 为确定性正文摘要。
    pack = _build_chat_evidence_pack(
        [empty_hash_hit],
        query_id="chat:1",
        pack_id="pack:1",
        snapshot_id=SNAPSHOT,
        query="login",
        top_k=8,
    )
    assert pack is not None
    assert len(pack.items) == 1
    assert pack.items[0].citation.artifact_hash == _fallback_artifact_hash(empty_hash_hit)
    assert pack.items[0].citation.artifact_hash

    # 任何其它异常（此处为空 path）降级为「无 pack」，绝不抛 500。
    bad_hit = _hit("", 1, 10, content_hash="sha256:a")
    assert (
        _build_chat_evidence_pack(
            [bad_hit],
            query_id="chat:2",
            pack_id="pack:2",
            snapshot_id=SNAPSHOT,
            query="login",
            top_k=8,
        )
        is None
    )


def test_chat_pack_binds_active_snapshot_and_query_plan() -> None:
    """R5：snapshot_id 取 str(active_index_job_id)，pack / plan 同代。"""
    pack = _build_chat_evidence_pack(
        [_hit("app/service.py", 1, 10)],
        query_id="chat:bind",
        pack_id="pack:bind",
        snapshot_id=SNAPSHOT,
        query="login flow",
        top_k=8,
    )

    assert pack is not None
    assert pack.snapshot_id == SNAPSHOT
    assert pack.query_id == "chat:bind"
    assert all(item.citation.snapshot_id == SNAPSHOT for item in pack.items)


# ------------------------------------------------- ③ R9 golden 对比


@pytest.mark.asyncio
async def test_verify_answer_refs_matches_verify_references_unverified_set() -> None:
    """固定 hits + 固定 answer：两套校验的 unverified 集合一致。"""
    hits = [
        _hit("app/service.py", 1, 40, content_hash="sha256:a"),
        _hit("app/repo.py", 1, 20, content_hash="sha256:b"),
    ]
    pack = build_evidence_pack("pack-golden", "query-golden", SNAPSHOT, hits)
    answer = (
        "见 app/service.py:10-20、app/service.py:38-41、"
        "app/gone.py:3、app/repo.py:5"
    )

    _, unverified_answer = verify_answer_refs(answer, pack)
    check = await verify_references(
        _FakeSession([("app/service.py", 40), ("app/repo.py", 20)]),
        uuid.uuid4(),
        answer,
    )

    assert check.unverified == ["app/service.py:38-41", "app/gone.py:3"]
    assert unverified_answer == check.unverified
    assert set(unverified_answer) == set(check.unverified)


# ------------------------------------------------- ④ SSE 字段集合


@pytest.mark.asyncio
async def test_prepared_chat_with_pack_keeps_sse_minimum_fields() -> None:
    """带 pack 的 PreparedChat 不挤占 meta / done 的既有字段集合。"""
    from app.agents import interjections
    from app.services.chat import stream as chat_stream

    pack = build_evidence_pack(
        "pack-meta", "query-meta", SNAPSHOT, [_hit("app/service.py", 1, 10)]
    )
    prepared = PreparedChat(
        conversation_id=uuid.uuid4(),
        index_job_id=uuid.UUID(int=0),
        citations=[],
        hits=[],
        messages=[],
        injection_warnings=[],
        direct_answer="回答",
        evidence_pack=pack,
    )
    assert prepared.evidence_pack is pack

    # meta：真实取 _stream_answer 的首个事件（首个 yield 之前不碰 DB / workspace）。
    stream = interjections.register(str(prepared.conversation_id))
    try:
        gen = chat_stream._stream_answer(prepared, stream)
        event, payload = await gen.__anext__()
        await gen.aclose()
    finally:
        interjections.unregister(str(prepared.conversation_id), stream)

    assert event == "meta"
    assert set(SSE_MINIMUM_FIELDS["meta"]).issubset(payload)

    # done：调用生产代码里的纯构造函数，字段集合由真实 payload 保证（不是手写自证）。
    unverified_refs = ["app/service.py:38-41"]
    message_id = uuid.uuid4()
    done = chat_stream._done_payload(
        conversation_id=prepared.conversation_id,
        message_id=message_id,
        citations=prepared.citations,
        unverified_refs=unverified_refs,
        content="回答",
        rewritten_refs=0,
        changed_files=[],
    )
    assert set(SSE_MINIMUM_FIELDS["done"]).issubset(done)
    assert done["unverified_refs"] is unverified_refs
    assert done["message_id"] == str(message_id)
    assert done["conversation_id"] == str(prepared.conversation_id)


# ------------------------------------------------- ⑤ 跨快照拒绝


def test_cross_snapshot_retrieved_chunk_is_rejected() -> None:
    """K1：跨 snapshot 的 hit 被 build_evidence_pack 拒绝（RetrievedChunk 版）。"""

    class _SnapshotChunk(RetrievedChunk):
        """slots 数据类的子类自带 __dict__，可附加 snapshot_id 供跨代校验。"""

    hit = _SnapshotChunk(
        chunk_id=uuid.uuid4(),
        path="app/service.py",
        start_line=12,
        end_line=40,
        score=0.9,
        sources=["vector"],
        content="def login(): ...",
        content_hash="sha256:a",
    )
    hit.snapshot_id = "another-snapshot"  # type: ignore[attr-defined]
    assert isinstance(hit, RetrievedChunk)

    with pytest.raises(ValueError, match="pack snapshot_id"):
        build_evidence_pack("pack-cross", "query-cross", SNAPSHOT, [hit])
