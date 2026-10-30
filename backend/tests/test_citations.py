from __future__ import annotations

import uuid

import pytest

from app.kb.citations import extract_refs, verify_references


def test_extract_refs_handles_ranges_and_code_spans() -> None:
    text = (
        "登录逻辑在 `backend/app/services/auth.py:42-78`，"
        "入口是 app/main.py:10，再次 backend/app/services/auth.py:42-78 只算一次。"
    )

    refs = extract_refs(text)

    assert [(ref.path, ref.start_line, ref.end_line) for ref in refs] == [
        ("backend/app/services/auth.py", 42, 78),
        ("app/main.py", 10, 10),
    ]


def test_extract_refs_strips_dot_prefix_and_swaps_reversed_range() -> None:
    refs = extract_refs("见 ./src/app.tsx:30-12")

    assert len(refs) == 1
    assert refs[0].path == "src/app.tsx"
    assert (refs[0].start_line, refs[0].end_line) == (12, 30)


def test_extract_refs_ignores_urls() -> None:
    assert extract_refs("参考 https://example.com/docs/readme.md:12 的说明") == []


class _FakeResult:
    def __init__(self, rows: list[tuple[str, int]]) -> None:
        self._rows = rows

    def all(self) -> list[tuple[str, int]]:
        return self._rows


class _FakeSession:
    def __init__(self, rows: list[tuple[str, int]]) -> None:
        self._rows = rows

    async def execute(self, statement):  # noqa: ANN001 - 只用于测试
        return _FakeResult(self._rows)


@pytest.mark.asyncio
async def test_verify_references_flags_missing_file_and_out_of_range_lines() -> None:
    check = await verify_references(
        _FakeSession([("app/service.py", 40)]),
        uuid.uuid4(),
        "见 app/service.py:10-20、app/service.py:38-41、app/gone.py:3",
    )

    assert check.total == 3
    assert [ref.path for ref in check.valid] == ["app/service.py"]
    assert check.unverified == ["app/service.py:38-41", "app/gone.py:3"]
