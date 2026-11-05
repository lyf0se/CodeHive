"""检索结果重排序（rerank）。

两种请求体：

- ``dashscope``：阿里云原生 text-rerank，URL 已是完整端点；
- ``openai``：OpenAI 兼容的 ``/rerank``。

任何失败（未配置、网络、鉴权、响应格式不对）都**降级为原始顺序**并记日志，
绝不向检索链路抛异常。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any, Sequence


from app.ai.catalog import get_rerank_provider
from app.ai.runtime import AIConfig, current

logger = logging.getLogger(__name__)

DEFAULT_TIMEOUT = 30.0


@dataclass(slots=True)
class RerankScore:
    index: int
    score: float


class Reranker:
    """按相关性重排候选文档，失败时保持原顺序。"""

    def __init__(self, config: AIConfig | None = None) -> None:
        self.config = config or current()

    @property
    def enabled(self) -> bool:
        """Settings 开关打开且配置完整；用于决定请求未显式传参时的默认行为。"""
        return bool(self.config.rerank_enabled and self.config.rerank_configured)

    @property
    def available(self) -> bool:
        """配置完整即可用；显式传 rerank=true 时不受开关限制。"""
        return bool(self.config.rerank_configured)

    @property
    def api_style(self) -> str:
        preset = get_rerank_provider(self.config.rerank_provider)
        return preset.api_style if preset else "openai"

    def build_request(self, query: str, documents: Sequence[str], top_n: int) -> tuple[str, dict[str, Any]]:
        """返回 (url, body)；两种 api_style 的请求体差异只在这里。"""
        base_url = self.config.rerank_base_url.rstrip("/")
        if self.api_style == "dashscope":
            body: dict[str, Any] = {
                "model": self.config.rerank_model,
                "input": {"query": query, "documents": list(documents)},
                "parameters": {"return_documents": False, "top_n": top_n},
            }
        else:
            body = {
                "model": self.config.rerank_model,
                "query": query,
                "documents": list(documents),
                "top_n": top_n,
            }
        return base_url, body

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json"}
        # 重排序 Key 留空时复用对话模型的 Key：本地部署基本是同一把 DashScope Key。
        key = (self.config.rerank_api_key or self.config.llm_api_key).strip()
        if key:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    @staticmethod
    def parse_response(payload: dict[str, Any], size: int) -> list[RerankScore]:
        """兼容两种返回体：``output.results`` 与 ``results``。"""
        output = payload.get("output") if isinstance(payload, dict) else None
        raw = None
        if isinstance(output, dict):
            raw = output.get("results")
        if raw is None and isinstance(payload, dict):
            raw = payload.get("results")
        if not isinstance(raw, list):
            raise ValueError("rerank response has no results array")

        scores: list[RerankScore] = []
        for item in raw:
            if not isinstance(item, dict):
                continue
            index = item.get("index")
            if index is None:
                index = item.get("document_index")
            value = item.get("relevance_score")
            if value is None:
                value = item.get("score")
            if index is None or value is None:
                continue
            index = int(index)
            if index < 0 or index >= size:
                continue
            scores.append(RerankScore(index=index, score=float(value)))
        if not scores:
            raise ValueError("rerank response has no usable scores")
        return scores

    async def rank(
        self,
        query: str,
        documents: Sequence[str],
        top_n: int,
    ) -> list[RerankScore]:
        # 测试连接时即使开关未打开也应能请求，因此这里只校验配置完整性。
        if not self.config.rerank_configured:
            raise RuntimeError("reranker is not configured")
        url, body = self.build_request(query, documents, top_n)
        from app.ai.http import get_http_client

        response = await get_http_client().post(url, headers=self._headers(), json=body)
        if response.status_code >= 400:
            raise RuntimeError(
                f"rerank request failed ({response.status_code}): {response.text[:300]}"
            )
        try:
            payload = response.json()
        except ValueError as exc:
            raise RuntimeError(
                f"rerank endpoint returned non-JSON: {response.text[:200]}"
            ) from exc
        return self.parse_response(payload, len(documents))

    async def reorder(
        self,
        query: str,
        documents: Sequence[str],
        top_k: int,
    ) -> tuple[list[int], list[float], str]:
        """返回 (保留下来的原始下标, 对应分数, 状态)。

        状态取值：``ok`` / ``disabled`` / ``failed``。失败时不改动顺序，
        调用方据此决定是否记 warning。
        """
        if not self.available or not documents:
            return list(range(len(documents))), [], "disabled"
        try:
            scores = await self.rank(query, documents, min(top_k, len(documents)))
        except Exception as exc:
            logger.warning("rerank failed, keeping the original order: %s", exc)
            return list(range(len(documents))), [], "failed"

        ranked = sorted(scores, key=lambda item: item.score, reverse=True)[:top_k]
        return [item.index for item in ranked], [item.score for item in ranked], "ok"


def get_reranker(config: AIConfig | None = None) -> Reranker:
    return Reranker(config)
