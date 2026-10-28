from __future__ import annotations

import json
import uuid

from app.kb.retrieval import RetrievedChunk


def test_chunk_payload_is_json_serializable() -> None:
    chunk = RetrievedChunk(
        chunk_id=uuid.uuid4(),
        path="app/service.py",
        start_line=10,
        end_line=24,
        score=0.032,
        sources=["vector", "symbol"],
        symbol_name="OrderService.create_order",
        symbol_id=uuid.uuid4(),
        content="def create_order(...): ...",
    )

    payload = chunk.to_dict()

    assert payload["chunk_id"] == str(chunk.chunk_id)
    assert payload["symbol_id"] == str(chunk.symbol_id)
    json.dumps(payload)
