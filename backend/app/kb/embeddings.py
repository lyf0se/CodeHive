from __future__ import annotations

import asyncio
import hashlib
import logging
import math
import re
from functools import lru_cache
from typing import Any, Sequence


from app.ai.http import get_http_client, parse_retry_after

logger = logging.getLogger(__name__)

_TOKEN_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*|[一-鿿]")
_CAMEL_RE = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|\d+")


def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for raw in _TOKEN_RE.findall(text):
        if raw.isascii():
            parts = _CAMEL_RE.findall(raw) or [raw]
            for part in parts:
                tokens.extend(_normalize(part))
        else:
            tokens.append(raw)
    return tokens


def _normalize(token: str) -> list[str]:
    token = token.lower()
    if len(token) <= 3:
        return [token]
    forms = [token]
    for suffix in ("ing", "ed", "es", "s"):
        if token.endswith(suffix) and len(token) - len(suffix) >= 3:
            forms.append(token[: -len(suffix)])
            break
    return forms


class HashEmbedder:
    """Deterministic offline embedder based on feature hashing.

    It is not semantically deep, but it keeps the whole pipeline runnable
    without network access and gives stable results for tests and demos.
    """

    def __init__(self, dimension: int = 1024, model: str = "hash-v1") -> None:
        self.dimension = dimension
        self.name = model

    def _embed_one(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        tokens = tokenize(text)
        if not tokens:
            return vector
        counts: dict[str, float] = {}
        for token in tokens:
            counts[token] = counts.get(token, 0.0) + 1.0
        for token, count in counts.items():
            digest = hashlib.blake2b(token.encode("utf-8"), digest_size=8).digest()
            index = int.from_bytes(digest[:4], "little") % self.dimension
            sign = 1.0 if digest[4] & 1 else -1.0
            vector[index] += sign * (1.0 + math.log(count))
        norm = math.sqrt(sum(value * value for value in vector))
        if norm > 0:
            vector = [value / norm for value in vector]
        return vector

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        # 纯 CPU 的特征哈希放到线程池，避免建索引期间卡住事件循环（CR-07）。
        return await asyncio.to_thread(lambda: [self._embed_one(text) for text in texts])


class OpenAIEmbedder:
    """Any OpenAI-compatible /embeddings endpoint."""

    def __init__(
        self,
        *,
        base_url: str,
        api_key: str,
        model: str,
        dimension: int,
        supports_dimensions: bool = False,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.name = model
        self.dimension = dimension
        self.supports_dimensions = supports_dimensions
        # DashScope text-embedding-v4 caps `input` at 10 items per request;
        # the MaaS gateway capped at 20. 10 is the safe common denominator.
        self.batch_size = 10

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        if not self.api_key:
            raise RuntimeError("the embedding provider has no API key configured")
        results: list[list[float]] = []
        headers = {"Authorization": f"Bearer {self.api_key}"}
        client = get_http_client()
        for start in range(0, len(texts), self.batch_size):
            batch = list(texts[start : start + self.batch_size])
            body: dict[str, Any] = {"model": self.name, "input": batch}
            if self.supports_dimensions:
                # Ask for the index column's width so a 1536/3072-dim model
                # still fits; providers that cannot resize simply omit it.
                body["dimensions"] = self.dimension
            # 429 按 Retry-After 退避（至多 2 次）；其余 4xx 直接报错。
            for attempt in range(3):
                response = await client.post(
                    f"{self.base_url}/embeddings",
                    headers=headers,
                    json=body,
                )
                if response.status_code == 429 and attempt < 2:
                    import asyncio as _asyncio

                    await _asyncio.sleep(max(parse_retry_after(response), 1.0))
                    continue
                break
            if response.status_code >= 400:
                raise RuntimeError(
                    f"embedding request failed ({response.status_code}): "
                    f"{response.text[:300]}"
                )
            try:
                payload = response.json()
            except ValueError as exc:
                raise RuntimeError(
                    f"embedding endpoint returned non-JSON: {response.text[:200]}"
                ) from exc
            ordered = sorted(payload["data"], key=lambda item: item["index"])
            for item in ordered:
                vector = item["embedding"]
                if len(vector) != self.dimension:
                    raise RuntimeError(
                        f"embedding model {self.name} returned {len(vector)} dims, "
                        f"but the index column is {self.dimension}"
                    )
                results.append(vector)
        return results


class LocalEmbedder:
    """sentence-transformers on the local machine."""

    def __init__(self, model: str, dimension: int) -> None:
        from sentence_transformers import SentenceTransformer  # type: ignore

        self.name = model
        self.dimension = dimension
        self._model = SentenceTransformer(model)

    async def embed(self, texts: Sequence[str]) -> list[list[float]]:
        # sentence-transformers 的 encode 是同步 CPU 计算，放线程池（CR-07）。
        vectors = await asyncio.to_thread(
            lambda: self._model.encode(list(texts), normalize_embeddings=True)
        )
        return [list(map(float, row)) for row in vectors]


@lru_cache(maxsize=8)
def _build_embedder(
    provider: str,
    base_url: str,
    api_key: str,
    model: str,
    dimension: int,
    supports_dimensions: bool,
) -> Any:
    if provider == "hash":
        return HashEmbedder(dimension, model)
    if provider == "local":
        try:
            return LocalEmbedder(model, dimension)
        except Exception as exc:  # missing package or weights
            # 不静默退回 hash：那样索引和查询会落在不同语义空间，
            # 实验数字看起来正常但实际全是噪声。
            raise RuntimeError(
                f"local embedder {model} is unavailable ({exc}); "
                "install sentence-transformers or choose another provider"
            ) from exc
    if not api_key:
        raise RuntimeError(
            f"embedding provider {provider!r} needs an API key; "
            "set it in Settings → AI 模型, or use EMBEDDING_PROVIDER=hash explicitly"
        )
    return OpenAIEmbedder(
        base_url=base_url,
        api_key=api_key,
        model=model,
        dimension=dimension,
        supports_dimensions=supports_dimensions,
    )


def get_embedder(config: Any | None = None) -> Any:
    """Embedder for the active configuration (database override or `.env`)."""
    from app.ai.catalog import get_embedding_provider
    from app.ai.runtime import current

    cfg = config or current()
    preset = get_embedding_provider(cfg.embedding_provider)
    return _build_embedder(
        cfg.embedding_engine,
        cfg.embedding_base_url,
        cfg.embedding_api_key,
        cfg.embedding_model,
        cfg.embedding_dim,
        preset.supports_dimensions if preset else False,
    )


def reset_embedder_cache() -> None:
    _build_embedder.cache_clear()

