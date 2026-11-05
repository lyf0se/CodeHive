"""进程级共享的出站 HTTP 客户端（审计后 CR-08）。

LLM 网关、embedder、reranker 每次调用都新建 AsyncClient，等于每次请求都
重新 TCP+TLS 握手；多轮工具调用下延迟叠加。这里收敛为一个模块级单例，
连接数有上限，main.py 的 lifespan 关闭时释放。
"""

from __future__ import annotations

import asyncio

import httpx

_client: httpx.AsyncClient | None = None
_lock = asyncio.Lock()

_DEFAULT_TIMEOUT = 120.0


def get_http_client() -> httpx.AsyncClient:
    global _client
    if _client is None:
        _client = httpx.AsyncClient(
            timeout=_DEFAULT_TIMEOUT,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
    elif not isinstance(_client, httpx.AsyncClient):
        # 测试注入的假客户端：按原样返回（由测试负责替换/还原）。
        return _client
    elif _client.is_closed:
        _client = httpx.AsyncClient(
            timeout=_DEFAULT_TIMEOUT,
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )
    return _client


async def close_http_client() -> None:
    global _client
    async with _lock:
        if _client is not None and not _client.is_closed:
            await _client.aclose()
        _client = None


def parse_retry_after(response: httpx.Response, cap: float = 5.0) -> float:
    """429/Retry-After 秒数；缺失或非法时返回 0（由调用方的退避兜底）。"""
    raw = response.headers.get("Retry-After", "")
    try:
        return max(0.0, min(float(raw), cap))
    except (TypeError, ValueError):
        return 0.0
