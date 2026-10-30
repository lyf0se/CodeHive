from __future__ import annotations

from types import SimpleNamespace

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
