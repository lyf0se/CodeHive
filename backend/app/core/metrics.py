"""进程内降级计数器（CR-12）。

对话链路里有大量"坏了也不能中断本轮"的宽泛捕获（记忆、钩子、引用校验、
检索降级……）。捕获本身是对的，问题是**降级后无人知晓**。这里提供极轻量
的进程内计数，由 /api/health 暴露，便于发现"一直静默降级"的环境。

刻意不做：不加依赖、不落库、不引入 metrics 框架——单实例本地应用，
一个 Counter 足够；多 worker 时各进程各自计数（/health 反映被访问的那个
进程，符合排查直觉）。
"""

from __future__ import annotations

import threading
import time
from collections import Counter
from typing import Any

_lock = threading.Lock()
_counters: Counter[str] = Counter()
_last_seen: dict[str, float] = {}


def record(name: str, detail: str = "") -> None:
    """记一次降级。``name`` 用 ``域.动作`` 形式，如 ``retrieval.vector_fallback``。"""
    key = f"{name}:{detail}" if detail else name
    with _lock:
        _counters[key] += 1
        _last_seen[key] = time.time()


def snapshot() -> dict[str, Any]:
    """返回 ``{name: {count, last_seen}}``，供 health / 调试接口展示。"""
    with _lock:
        return {
            key: {"count": count, "last_seen": round(_last_seen.get(key, 0.0), 3)}
            for key, count in _counters.items()
        }


def reset() -> None:
    """测试用：清空计数。"""
    with _lock:
        _counters.clear()
        _last_seen.clear()
