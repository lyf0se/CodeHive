from __future__ import annotations

import uuid
from types import SimpleNamespace

import pytest

from app.models.index import IndexJob
from app.models.workspace import Workspace
from app.services import index_service
from app.services.index_service import _should_reuse


def _previous(**overrides):
    base = {
        "content_hash": "abc",
        "size_bytes": 120,
        "skip_reason": None,
        "language": "python",
        "indexed": True,
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def test_should_reuse_when_everything_matches() -> None:
    assert _should_reuse(_previous(), "abc", 120, None, "python", True)


def test_should_not_reuse_when_content_changed() -> None:
    assert not _should_reuse(_previous(), "def", 120, None, "python", True)


def test_should_not_reuse_when_size_or_language_changed() -> None:
    assert not _should_reuse(_previous(), "abc", 121, None, "python", True)
    assert not _should_reuse(_previous(), "abc", 120, None, "java", True)


def test_should_not_reuse_skipped_file_after_it_becomes_indexable() -> None:
    previous = _previous(content_hash=None, skip_reason="binary", indexed=False)
    assert not _should_reuse(previous, "abc", 120, None, "python", True)


def test_should_not_reuse_without_previous_snapshot() -> None:
    assert not _should_reuse(None, "abc", 120, None, "python", True)


@pytest.mark.asyncio
async def test_run_index_job_marks_failed_and_restores_workspace_on_exception(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """异常回滚后不能再访问已过期 ORM workspace.id，必须收口为 failed 并复位 workspace.status。"""
    ws_id = uuid.uuid4()
    job_id = uuid.uuid4()

    class _FakeWorkspace:
        def __init__(self) -> None:
            self._id = ws_id
            self.status = "ready"
            self.expired = False

        @property
        def id(self) -> uuid.UUID:
            if self.expired:
                raise RuntimeError("MissingGreenlet: expired ORM attribute accessed after rollback")
            return self._id

    class _FakeJob:
        def __init__(self) -> None:
            self.id = job_id
            self.workspace_id = ws_id
            self.status = "pending"
            self.started_at = None
            self.finished_at = None
            self.error_message = None
            self.stats = {"force": False, "chunk_strategy": "ast"}

    ws_obj = _FakeWorkspace()
    job_obj = _FakeJob()

    class _FakeSession:
        async def __aenter__(self) -> _FakeSession:
            return self

        async def __aexit__(self, *_args) -> None:
            return None

        async def get(self, model, ident):
            if model is IndexJob and ident == job_id:
                return job_obj
            if model is Workspace and ident == ws_id:
                ws_obj.expired = False
                return ws_obj
            return None

        async def commit(self) -> None:
            return None

        async def rollback(self) -> None:
            ws_obj.expired = True

    async def _fail_index(*_args) -> None:
        raise NotImplementedError()

    monkeypatch.setattr(index_service, "SessionLocal", lambda: _FakeSession())
    monkeypatch.setattr(index_service, "_index_workspace", _fail_index)

    await index_service.run_index_job(job_id)

    assert job_obj.status == "failed"
    assert job_obj.error_message == "NotImplementedError"
    assert job_obj.stats["phase"] == "failed"
    assert job_obj.finished_at is not None
    assert ws_obj.status == "ready"
