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


def test_long_symbol_chunks_preserve_line_boundaries_and_exact_spans() -> None:
    """超长函数应按完整行边界切分，且每个子块给出精准递进的行号区间。"""
    body_lines = [f"    value_{i} = {i}" for i in range(40)]
    long_source = "def very_long_func():\n" + "\n".join(body_lines) + "\n    return value_39\n"
    parsed = PythonLanguage().parse("app/long_mod.py", long_source)
    chunks = build_chunks(parsed, long_source, max_tokens=60)
    func_chunks = [c for c in chunks if c.symbol_qualified_name == "app.long_mod.very_long_func"]
    assert len(func_chunks) > 1
    assert func_chunks[0].kind == "function"
    assert all(c.kind == "function_part" for c in func_chunks[1:])
    # 确认每个子块的起始/结束行号是递进且收敛于子块实际跨度的，不再全部复用整函数行号
    assert func_chunks[0].start_line == 1
    assert func_chunks[0].end_line < func_chunks[-1].end_line
    assert func_chunks[-1].end_line == len(long_source.splitlines())
    for chunk in func_chunks:
        # 切分不切断行内容：正文每一行都能完整回溯到原源码对应行
        raw_body = [
            line
            for line in chunk.content.splitlines()
            if not line.startswith("# file:")
            and not line.startswith("# symbol:")
            and not line.startswith("# signature:")
        ]
        assert raw_body
        assert all(line in long_source.splitlines() for line in raw_body)
