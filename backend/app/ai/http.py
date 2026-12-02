"""进程级共享的出站 HTTP 客户端（审计后 CR-08）。

LLM 网关与 embedder 每次调用都新建 AsyncClient，等于每次请求都
重新 TCP+TLS 握手；多轮工具调用下延迟叠加。这里收敛为一个模块级单例，
连接数有上限，main.py 的 lifespan 关闭时释放。
"""

from __future__ import annotations

import asyncio
import random
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx

_client: httpx.AsyncClient | None = None
_lock = asyncio.Lock()

_DEFAULT_TIMEOUT = 120.0
DEFAULT_MAX_RETRY_DELAY_S = 60.0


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


def parse_retry_after_s(
    response: httpx.Response,
    cap: float = DEFAULT_MAX_RETRY_DELAY_S,
) -> float:
    """解析上游重试提示为秒数，优先 ``Retry-After-Ms``。

    支持秒数、HTTP-date 与毫秒头；非法或缺失返回 0，超过 ``cap``（默认 60s）
    时钳制到上限。用于会话级自动重试的可中断退避。
    """
    raw_ms = (
        response.headers.get("Retry-After-Ms")
        or response.headers.get("Retry-After_ms")
        or response.headers.get("X-Retry-After-Ms")
        or ""
    )
    if raw_ms:
        try:
            return max(0.0, min(float(raw_ms) / 1000.0, cap))
        except (TypeError, ValueError):
            pass
    raw = response.headers.get("Retry-After", "")
    if not raw:
        return 0.0
    try:
        seconds = float(raw)
    except (TypeError, ValueError):
        try:
            when = parsedate_to_datetime(raw)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            seconds = (when - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, OverflowError):
            return 0.0
    return max(0.0, min(seconds, cap))


def parse_retry_after(response: httpx.Response, cap: float = 5.0) -> float:
    """兼容旧调用：429/Retry-After 秒数（默认 5s 上限）。"""
    return parse_retry_after_s(response, cap=cap)


def retry_delay_seconds(
    attempt: int,
    retry_after_s: float = 0.0,
    *,
    cap_s: float = DEFAULT_MAX_RETRY_DELAY_S,
) -> float:
    """计算第 ``attempt`` 次自动重试的退避秒数。

    上游给出 Retry-After 时按其提示（受 60s 上限约束）；否则使用指数退避
    ``0.5 * 2^(attempt-1)``（单次最多 8s）并额外减去至多 25% 的抖动，避免
    大批请求同时苏醒。``attempt`` 从 1 开始。
    """
    cap = max(0.0, float(cap_s))
    if retry_after_s > 0:
        return min(float(retry_after_s), cap)
    base = min(0.5 * (2 ** max(0, int(attempt) - 1)), 8.0)
    jittered = base * (1.0 - random.random() * 0.25)
    return max(0.0, min(jittered, cap))
