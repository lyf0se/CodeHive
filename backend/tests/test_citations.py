from __future__ import annotations

import uuid

import pytest

from app.kb.citations import extract_refs, rewrite_citations, verify_references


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

    def scalars(self):
        return iter([row[0] for row in self._rows])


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


@pytest.mark.asyncio
async def test_verify_references_rejects_bare_filenames() -> None:
    check = await verify_references(
        _FakeSession([("backend/app/services/chat_service.py", 900)]),
        uuid.uuid4(),
        "见 chat_service.py:10-20、gateway.py:5",
    )

    assert check.valid == []
    assert check.unverified == ["chat_service.py:10-20", "gateway.py:5"]


@pytest.mark.asyncio
async def test_verify_references_falls_back_to_the_workspace(tmp_path) -> None:
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "a.md").write_text("1\n2\n3\n4\n", encoding="utf-8")

    check = await verify_references(
        _FakeSession([]),
        uuid.uuid4(),
        "见 docs/a.md:2-4、docs/a.md:9、docs/missing.md:1",
        tmp_path,
    )

    assert [ref.path for ref in check.valid] == ["docs/a.md"]
    assert check.unverified == ["docs/a.md:9", "docs/missing.md:1"]


@pytest.mark.asyncio
async def test_verify_references_rejects_bare_filename_even_if_unique(tmp_path) -> None:
    target = tmp_path / "frontend" / "src" / "ui" / "Markdown.tsx"
    target.parent.mkdir(parents=True)
    target.write_text("a\nb\nc\nd\ne\n", encoding="utf-8")

    check = await verify_references(
        _FakeSession([]),
        uuid.uuid4(),
        "见 Markdown.tsx:2-4、frontend/src/ui/Markdown.tsx:2-4",
        tmp_path,
    )

    assert [ref.path for ref in check.valid] == ["frontend/src/ui/Markdown.tsx"]
    assert check.unverified == ["Markdown.tsx:2-4"]


@pytest.mark.asyncio
async def test_verify_references_keeps_ambiguous_basenames_unverified(tmp_path) -> None:
    for folder in ("a", "b"):
        target = tmp_path / folder / "gateway.py"
        target.parent.mkdir(parents=True)
        target.write_text("x\ny\n", encoding="utf-8")

    check = await verify_references(
        _FakeSession([]),
        uuid.uuid4(),
        "见 gateway.py:1",
        tmp_path,
    )

    assert check.valid == []
    assert check.unverified == ["gateway.py:1"]


@pytest.mark.asyncio
async def test_verify_references_rejects_paths_relative_to_a_subdirectory() -> None:
    check = await verify_references(
        _FakeSession([("backend/app/mcp/registry.py", 30)]),
        uuid.uuid4(),
        "见 app/mcp/registry.py:23 与 backend/app/mcp/registry.py:23",
    )

    assert [ref.path for ref in check.valid] == ["backend/app/mcp/registry.py"]
    assert check.unverified == ["app/mcp/registry.py:23"]


def test_rewrite_citations_expands_unique_suffixes() -> None:
    text = "见 registry.py:10-20 与 app/mcp/config.py:5。"

    rewritten, mapping = rewrite_citations(
        text,
        ["backend/app/skills/registry.py", "backend/app/mcp/config.py"],
    )

    assert mapping == {
        "registry.py": "backend/app/skills/registry.py",
        "app/mcp/config.py": "backend/app/mcp/config.py",
    }
    assert "backend/app/skills/registry.py:10-20" in rewritten
    assert "backend/app/mcp/config.py:5" in rewritten


def test_rewrite_citations_keeps_ambiguous_paths() -> None:
    text = "见 registry.py:10 和 gateway.py:20。"

    rewritten, mapping = rewrite_citations(
        text,
        [
            "backend/app/skills/registry.py",
            "backend/app/mcp/registry.py",
            "backend/app/agents/gateway.py",
        ],
    )

    assert mapping == {"gateway.py": "backend/app/agents/gateway.py"}
    assert "registry.py:10" in rewritten
    assert "backend/app/agents/gateway.py:20" in rewritten


def test_rewrite_citations_does_not_touch_complete_paths() -> None:
    text = "见 backend/app/skills/registry.py:10 与 registry.py:10。"

    rewritten, mapping = rewrite_citations(
        text,
        ["backend/app/skills/registry.py"],
    )

    assert (
        rewritten == "见 backend/app/skills/registry.py:10 与 backend/app/skills/registry.py:10。"
    )
    assert mapping == {"registry.py": "backend/app/skills/registry.py"}


def test_rewrite_citations_uses_workspace_files(tmp_path) -> None:
    text = "见 Markdown.tsx:1-5。"

    rewritten, mapping = rewrite_citations(
        text,
        [],
        ["frontend/src/components/ui/Markdown.tsx"],
    )

    assert mapping == {"Markdown.tsx": "frontend/src/components/ui/Markdown.tsx"}
    assert "frontend/src/components/ui/Markdown.tsx:1-5" in rewritten


def test_rewrite_citations_handles_dot_prefix_and_plain_text() -> None:
    rewritten, mapping = rewrite_citations(
        "见 ./chat_service.py:3 与 没有行号的 registry.py",
        ["backend/app/services/chat_service.py"],
    )

    assert rewritten == "见 backend/app/services/chat_service.py:3 与 没有行号的 registry.py"
    assert mapping == {"chat_service.py": "backend/app/services/chat_service.py"}
    assert rewrite_citations("没有引用", ["a.py"]) == ("没有引用", {})
