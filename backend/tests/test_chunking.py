from __future__ import annotations

from app.kb.chunking import build_chunks, estimate_tokens
from app.kb.embeddings import HashEmbedder, tokenize
from app.kb.languages.python_lang import PythonLanguage

SOURCE = '''
"""Sample module."""

class Greeter:
    def hello(self, name: str) -> str:
        return f"hello {name}"

    def bye(self, name: str) -> str:
        return f"bye {name}"
'''


def test_chunks_carry_file_and_symbol_headers() -> None:
    parsed = PythonLanguage().parse("app/greeter.py", SOURCE)
    chunks = build_chunks(parsed, SOURCE)
    assert chunks
    assert all(chunk.content.startswith("# file: app/greeter.py") for chunk in chunks)
    symbols = {chunk.symbol_qualified_name for chunk in chunks}
    assert "app.greeter.Greeter.hello" in symbols
    assert "app.greeter.Greeter.bye" in symbols


def test_chunk_hash_is_stable() -> None:
    parsed = PythonLanguage().parse("app/greeter.py", SOURCE)
    first = build_chunks(parsed, SOURCE)
    second = build_chunks(parsed, SOURCE)
    assert [chunk.content_hash for chunk in first] == [chunk.content_hash for chunk in second]
    assert all(chunk.token_count == estimate_tokens(chunk.content) for chunk in first)


def test_tokenizer_splits_camel_case_and_stems() -> None:
    tokens = tokenize("OrderService created orders")
    assert "order" in tokens
    assert "service" in tokens
    assert "create" in tokens or "created" in tokens


async def test_hash_embedder_is_normalized_and_deterministic() -> None:
    embedder = HashEmbedder(128)
    first = await embedder.embed(["parse java source files"])
    second = await embedder.embed(["parse java source files"])
    assert first == second
    assert len(first[0]) == 128
    norm = sum(value * value for value in first[0]) ** 0.5
    assert abs(norm - 1.0) < 1e-6


def test_embedder_refuses_silent_hash_fallback() -> None:
    """配置了云端 embedding 却没 Key 时必须报错，不能悄悄退回 hash。"""

    from app.kb.embeddings import _build_embedder

    _build_embedder.cache_clear()
    try:
        import pytest

        with pytest.raises(RuntimeError, match="needs an API key"):
            _build_embedder("openai-compatible", "https://example.com/v1", "", "m", 1024, True)
    finally:
        _build_embedder.cache_clear()
