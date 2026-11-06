from __future__ import annotations

import hashlib
import re
from collections.abc import Callable, Sequence
from datetime import UTC, datetime
from typing import Any

from app.harness.contracts import (
    CitationRef,
    EvidenceItem,
    EvidencePack,
    QueryIntent,
    QueryPlan,
)
from app.kb.citations import CodeRef

DEFAULT_CHANNELS: tuple[str, ...] = ("vector", "keyword", "symbol")
MAX_TERMS = 8

_TERM_SPLIT_RE = re.compile(r"[^\w./-]+", re.UNICODE)
_REF_RE = re.compile(
    r"(?<![\w/.\-])"
    r"(?:\./)?"
    r"([A-Za-z0-9_][A-Za-z0-9_./\-]*"
    r"\.(?:py|java|kt|kts|scala|ts|tsx|js|jsx|go|rs|rb|php|cs|cpp|cc|c|h|hpp|"
    r"sql|sh|bash|yml|yaml|json|toml|ini|md|html|css|vue|svelte|xml))"
    r"\s*:\s*(\d+)(?:\s*[-–—]\s*(\d+))?"
)


def _extract_terms(query: str, limit: int = MAX_TERMS) -> list[str]:
    terms: list[str] = []
    seen: set[str] = set()
    for raw in _TERM_SPLIT_RE.split(query.strip()):
        token = raw.strip().strip("._-/")
        if len(token) < 2 or token in seen:
            continue
        seen.add(token)
        terms.append(token)
        if len(terms) >= limit:
            break
    return terms


def build_query_plan(
    query_id: str,
    intent: QueryIntent | str,
    snapshot_id: str,
    query: str,
    *,
    channels: Sequence[str] | None = None,
    top_k: int = 8,
    token_budget: int = 8000,
    graph_depth: int = 1,
    freshness: str = "strict",
) -> QueryPlan:
    return QueryPlan.model_validate(
        {
            "query_id": query_id,
            "intent": intent,
            "snapshot_id": snapshot_id,
            "terms": _extract_terms(query),
            "channels": list(DEFAULT_CHANNELS if channels is None else channels),
            "graph_depth": graph_depth,
            "top_k": top_k,
            "token_budget": token_budget,
            "freshness": freshness,
        }
    )


def approximate_tokens(text: str) -> int:
    return max(1, (len(text.encode("utf-8")) + 3) // 4) if text else 0


def _field(hit: Any, name: str) -> Any:
    if isinstance(hit, dict):
        return hit.get(name)
    return getattr(hit, name, None)


def _string_field(hit: Any, name: str) -> str:
    value = _field(hit, name)
    if value is None:
        return ""
    return str(value)


def _artifact_hash(hit: Any, resolver: Callable[[Any], str | None] | None) -> str:
    value = _field(hit, "content_hash") or _field(hit, "artifact_hash")
    if not value and resolver is not None:
        value = resolver(hit)
    return str(value or "").strip()


def _source_channel(hit: Any) -> str:
    sources = _field(hit, "sources") or []
    if isinstance(sources, (list, tuple, set)):
        for source in sources:
            candidate = str(source)
            if candidate in {"vector", "keyword", "symbol", "graph", "diff"}:
                return candidate
    return "vector"


def build_evidence_pack(
    pack_id: str,
    query_id: str,
    snapshot_id: str,
    hits: Sequence[Any],
    *,
    artifact_hash_resolver: Callable[[Any], str | None] | None = None,
    created_at: datetime | None = None,
    token_budget: int = 8000,
) -> EvidencePack:
    if token_budget < 1:
        raise ValueError("token_budget must be positive")

    items: list[EvidenceItem] = []
    token_estimate = 0
    truncated = False
    for index, hit in enumerate(hits, start=1):
        path = _string_field(hit, "path").strip()
        start_line = _field(hit, "start_line")
        end_line = _field(hit, "end_line")
        artifact_hash = _artifact_hash(hit, artifact_hash_resolver)
        hit_snapshot_id = _string_field(hit, "snapshot_id").strip()
        if hit_snapshot_id and hit_snapshot_id != snapshot_id:
            raise ValueError("all citations must reference the pack snapshot_id")
        if not path or not artifact_hash:
            raise ValueError("evidence hit requires path and artifact_hash")
        if not isinstance(start_line, int) or not isinstance(end_line, int):
            raise ValueError("evidence hit requires integer start_line and end_line")

        text = _string_field(hit, "content") or _string_field(hit, "preview")
        item_tokens = approximate_tokens(text)
        if token_estimate + item_tokens > token_budget:
            truncated = True
            break

        score_value = _field(hit, "score")
        try:
            score = float(score_value or 0.0)
        except (TypeError, ValueError) as exc:
            raise ValueError("evidence hit score must be numeric") from exc

        chunk_id = _string_field(hit, "chunk_id").strip() or None
        symbol_id = _string_field(hit, "symbol_id").strip() or None
        item_hash = hashlib.sha256(text.encode("utf-8")).hexdigest()
        item = EvidenceItem.model_validate(
            {
                "evidence_id": f"{pack_id}:{index}",
                "citation": {
                    "path": path,
                    "start_line": start_line,
                    "end_line": end_line,
                    "snapshot_id": snapshot_id,
                    "artifact_hash": artifact_hash,
                    "symbol_id": symbol_id,
                    "chunk_id": chunk_id,
                },
                "text": text,
                "content_hash": item_hash,
                "source_channel": _source_channel(hit),
                "rank": index,
                "score": score,
                "provenance": {
                    "path": path,
                    "channel": _source_channel(hit),
                },
                "freshness": "fresh",
                "warnings": [],
            }
        )
        items.append(item)
        token_estimate += item_tokens

    return EvidencePack.model_validate(
        {
            "pack_id": pack_id,
            "query_id": query_id,
            "snapshot_id": snapshot_id,
            "items": [item.model_dump(mode="json") for item in items],
            "truncated": truncated,
            "token_estimate": token_estimate,
            "created_at": (created_at or datetime.now(UTC)).isoformat(),
        }
    )


def _answer_refs(answer: str) -> list[CodeRef]:
    refs: list[CodeRef] = []
    seen: set[tuple[str, int, int]] = set()
    for match in _REF_RE.finditer(answer or ""):
        path = match.group(1).lstrip("./")
        start = int(match.group(2))
        end = int(match.group(3) or start)
        if end < start:
            start, end = end, start
        key = (path, start, end)
        if key in seen:
            continue
        seen.add(key)
        refs.append(
            CodeRef(
                raw=match.group(0).strip(),
                path=path,
                start_line=start,
                end_line=end,
            )
        )
    return refs


def verify_answer_refs(answer: str, pack: EvidencePack) -> tuple[list[CitationRef], list[str]]:
    verified: list[CitationRef] = []
    unverified: list[str] = []
    seen_verified: set[tuple[str, int, int, str]] = set()

    for ref in _answer_refs(answer):
        matched: CitationRef | None = None
        for item in pack.items:
            citation = item.citation
            if (
                citation.path == ref.path
                and citation.start_line <= ref.start_line
                and ref.end_line <= citation.end_line
            ):
                matched = citation
                break
        if matched is None:
            unverified.append(ref.raw)
            continue
        key = (matched.path, matched.start_line, matched.end_line, matched.artifact_hash)
        if key not in seen_verified:
            seen_verified.add(key)
            verified.append(matched)
    return verified, unverified
