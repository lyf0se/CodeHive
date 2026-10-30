from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from app.agents import orchestrator
from app.kb.citations import CitationCheck


class _FakeDB:
    def __init__(self, workspace: object | None) -> None:
        self.workspace = workspace

    async def get(self, model, pk):  # noqa: ANN001 - 测试桩
        return self.workspace

    async def execute(self, statement):  # noqa: ANN001 - 测试桩
        return _EmptyResult()


class _EmptyResult:
    def scalars(self):
        return iter([])

    def all(self):
        return []


class _FakeRun:
    def __init__(self, answer: str) -> None:
        self.id = uuid.uuid4()
        self.workspace_id = uuid.uuid4()
        self.result = {"answer": answer} if answer else {}


@pytest.mark.asyncio
async def test_attach_citation_check_merges_unverified_refs(monkeypatch: pytest.MonkeyPatch) -> None:
    workspace = SimpleNamespace(active_index_job_id=uuid.uuid4())
    run = _FakeRun("见 app/service.py:1-2 和 app/nope.py:3")

    async def fake_verify(db, index_job_id, text, root=None):  # noqa: ANN001
        return CitationCheck(total=2, valid=[], unverified=["app/nope.py:3"])

    monkeypatch.setattr("app.kb.citations.verify_references", fake_verify)

    await orchestrator.attach_citation_check(_FakeDB(workspace), run)  # type: ignore[arg-type]

    assert run.result["unverified_refs"] == ["app/nope.py:3"]
    assert run.result["verified_refs"] == 0


@pytest.mark.asyncio
async def test_attach_citation_check_skips_runs_without_answer() -> None:
    run = _FakeRun("")

    await orchestrator.attach_citation_check(_FakeDB(None), run)  # type: ignore[arg-type]

    assert "unverified_refs" not in run.result
