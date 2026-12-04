"""会话级 Prompt Cache 预热调度器。

一个会话对应一个 ``SessionCacheManager``：每轮真实请求完成后，依据模型 TTL
在 90% 处安排一次 ``maxTokens:1`` 的重放；重放与真实请求共享同一把异步锁，
保证互斥。任何取消入口（新真实请求、会话关闭、超时保护）都会中断定时器并
向正在进行的重放发送 abort 信号。
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass, field
from typing import Any

from app.ai.capabilities import ModelPricing
from app.ai.types import LLMMessage, StreamEnd, StreamError, StreamEvent, Usage

from .policy import (
    CacheWarmingDecision,
    CacheWarmingPhase,
    CacheWarmingPolicy,
    evaluate_cache_warming,
)
from .stats import (
    CacheMiss,
    CacheWasteTotals,
    PreviousRequest,
    detect_cache_miss,
    estimate_usage_cost,
    next_previous_request,
)

LOGGER = logging.getLogger(__name__)

# 连续预热失败达到该次数后熔断，避免对无效快照无限重放浪费上游额度。
MAX_CONSECUTIVE_WARM_FAILURES = 3

ReplayCallable = Callable[["WarmRequest", asyncio.Event], AsyncIterator[StreamEvent]]


@dataclass(frozen=True, slots=True)
class WarmRequest:
    """一次真实请求的可重放快照；重放时仅把输出上限压到 1。"""

    messages: tuple[LLMMessage, ...]
    replay: ReplayCallable = field(repr=False, compare=False)
    system_prompt: str = ""
    tools: tuple[dict[str, Any], ...] | None = None
    tool_choice: str | None = None
    temperature: float | None = 0.0
    role: str = "chat"
    thinking_level: str | None = None
    prompt_tokens: int = 0
    pricing: ModelPricing | None = None
    ttl_s: float | None = None
    # 真实请求采用的缓存保留档位与上游服务档位，用于 1h 写单价与倍率估算。
    cache_retention: str = "short"
    service_tier: str = ""
    model_key: str = ""
    replayable: bool = True
    created_at: float = 0.0


class SessionCacheManager:
    """单个会话的缓存预热与失配归因状态机。"""

    def __init__(
        self,
        conversation_id: str,
        *,
        policy: CacheWarmingPolicy | None = None,
        clock: Callable[[], float] = time.time,
        logger: logging.Logger = LOGGER,
    ) -> None:
        self.conversation_id = str(conversation_id or "")
        self.policy = policy or CacheWarmingPolicy()
        self._clock = clock
        self._logger = logger
        # 真实请求与预热重放共用：谁先拿到谁先发，绝不允许并发。
        self.request_lock = asyncio.Lock()

        self._previous: PreviousRequest | None = None
        self._warm: WarmRequest | None = None
        self._generation = 0
        self._scheduled_task: asyncio.Task[None] | None = None
        self._abort_event: asyncio.Event | None = None
        self._warm_in_flight = False
        # 终态：一旦 close() 置位，任何在途流收尾都不允许再复活孤儿预热循环。
        self._closed = False
        # 熔断：不可重试错误（401/403/400）或连续失败达到阈值后停止调度，
        # 直到下一次真实请求成功（record_request）时重置计数。
        self._consecutive_failures = 0
        self._circuit_open = False

        self._phase: CacheWarmingPhase = "idle"
        self._active_runs = 0
        self._chain_started_at = 0.0
        self._next_warm_at: float | None = None
        self._deadline_at: float | None = None
        self._state = "inactive"
        self._reason = "waiting for first request"
        self._last_decision: CacheWarmingDecision | None = None

        self.totals = CacheWasteTotals()
        self.last_miss: CacheMiss | None = None
        # 供进程级注册表做容量淘汰：仅在收到真实请求/启动运行时更新。
        self.last_used_at = time.monotonic()

    # ------------------------------------------------------------------
    # 生命周期
    # ------------------------------------------------------------------
    def begin_run(self) -> None:
        """Agent 运行开始：后续预热按“运行中”续用概率评估。"""
        self.last_used_at = time.monotonic()
        self._active_runs += 1
        if self._phase == "streaming":
            return
        self._phase = "streaming"
        # 进行中的重放不打断：它完成后的重新调度会自然采用运行中相位。
        if self._warm is not None and not self._warm_in_flight and self._scheduled_task:
            self._schedule()

    def end_run(self) -> None:
        """Agent 运行结束：切换到空闲概率，并按空闲存活上限重新评估。"""
        self._active_runs = max(0, self._active_runs - 1)
        if self._active_runs or self._phase == "idle":
            return
        self._phase = "idle"
        if self._warm is None or self._warm_in_flight:
            return
        self._schedule()

    def begin_real_request(self) -> None:
        """真实请求即将发起：立即取消待执行/进行中的预热，避免与其并发。"""
        self._cancel_scheduled("real request started")

    def note_context_reset(self) -> None:
        """上下文被压缩/改写：下一轮的 prompt 是新内容，不应归因为缓存失配。"""
        self._previous = None

    def close(self) -> None:
        """会话关闭：进入终态，取消已调度/进行中的预热并清空消息快照，释放内存。

        终态不可逆：关闭后 ``record_request`` / ``_schedule`` 直接 no-op，
        防止在途流收尾时在一个已脱离注册表的 manager 实例上复活孤儿预热循环。
        """
        self._closed = True
        self._cancel_scheduled("inactive")
        self._warm = None
        self._previous = None
        self._state = "inactive"
        self._reason = "inactive"

    @property
    def has_active_work(self) -> bool:
        """是否仍有运行中的 Agent、待执行或进行中的预热（容量淘汰时跳过）。"""
        if self._active_runs > 0 or self._warm_in_flight:
            return True
        return self._scheduled_task is not None and not self._scheduled_task.done()

    @property
    def has_snapshot(self) -> bool:
        """是否仍持有可重放的消息快照（终止/关闭后应为 False）。"""
        return self._warm is not None

    @property
    def status(self) -> dict[str, Any]:
        if not self.policy.enabled:
            return {
                "state": "inactive",
                "reason": "cache warming disabled",
                "decision": self._last_decision,
            }
        if self._warm_in_flight:
            return {"state": "refreshing", "reason": "", "decision": self._last_decision}
        if self._scheduled_task is not None and not self._scheduled_task.done():
            return {
                "state": "scheduled",
                "reason": "",
                "next_warm_at": self._next_warm_at,
                "decision": self._last_decision,
            }
        return {
            "state": "inactive",
            "reason": self._reason,
            "decision": self._last_decision,
        }

    @property
    def last_decision(self) -> CacheWarmingDecision | None:
        return self._last_decision

    # ------------------------------------------------------------------
    # 真实请求记录：归因 + 重新调度
    # ------------------------------------------------------------------
    def record_request(self, request: WarmRequest, usage: Usage) -> CacheMiss | None:
        """记录一次成功的真实请求，返回本次缓存失配归因（若有）。

        已关闭的 manager 进入终态：不再记录快照、不再调度预热。
        """
        if self._closed:
            return None
        timestamp = request.created_at or self._clock()
        self.last_used_at = time.monotonic()
        miss = detect_cache_miss(
            self._previous,
            usage=usage,
            pricing=request.pricing,
            model_key=request.model_key,
            timestamp=timestamp,
        )
        if miss is not None:
            # 模型切换会重计整段前缀，但不是空闲导致的浪费：只保留标志与日志，
            # 不累计进 cache_miss_tokens / cache_miss_cost_usd。
            if miss.counts_as_waste:
                self.totals.add_miss(miss)
            self.last_miss = miss
            self._logger.info(
                "Prompt Cache 失配：会话=%s 空闲=%dms 重复计费=%d tokens ($%.6f) "
                "模型切换=%s 计入浪费=%s",
                self.conversation_id,
                miss.idle_ms,
                miss.missed_tokens,
                miss.missed_cost,
                miss.model_changed,
                miss.counts_as_waste,
            )
        self._previous = next_previous_request(
            self._previous,
            usage=usage,
            model_key=request.model_key,
            timestamp=timestamp,
        )
        # 真实请求成功：预热熔断恢复到试探状态，下一轮重新尝试。
        self._circuit_open = False
        self._consecutive_failures = 0
        self._warm = request
        self._chain_started_at = timestamp
        self._schedule()
        return miss

    # ------------------------------------------------------------------
    # 调度
    # ------------------------------------------------------------------
    def _schedule(self) -> None:
        if self._closed:
            return
        self._cancel_scheduled(None)
        warm = self._warm
        if not self.policy.enabled:
            self._stop("cache warming disabled")
            return
        if self._circuit_open:
            self._stop("warming circuit open")
            return
        if warm is None:
            self._stop("waiting for first request")
            return
        if not warm.replayable:
            self._stop("request cannot be replayed safely")
            return
        ttl_s = float(warm.ttl_s) if warm.ttl_s is not None else None
        delay_s = self.policy.warm_delay_s(ttl_s)
        if ttl_s is None or delay_s is None:
            self._stop("cache lifetime unavailable")
            return

        decision = evaluate_cache_warming(
            warm.prompt_tokens,
            warm.pricing,
            self._phase,
            self.policy,
            cache_retention=warm.cache_retention,
            service_tier=warm.service_tier or None,
        )
        self._last_decision = decision
        if not decision.economics_available:
            self._stop("cache economics unavailable", decision)
            return
        if decision.action != "warm":
            self._stop("expected savings below threshold", decision)
            return

        now = self._clock()
        next_warm_at = now + delay_s
        # 安全上限按有效 TTL 派生：long 档的 1h 缓存在 TTL 90%（约 54 分钟）
        # 处刷新，不能被面向 5 分钟短缓存的空闲 30 分钟上限直接终止。
        if next_warm_at - self._chain_started_at > self.policy.max_age_s(
            self._phase, ttl_s
        ):
            self._stop("cache warming safety limit reached", decision)
            return

        self._next_warm_at = next_warm_at
        self._deadline_at = self.policy.refresh_deadline_s(ttl_s, next_warm_at, delay_s)
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            self._stop("no running event loop", decision)
            return
        self._generation += 1
        generation = self._generation
        self._state = "scheduled"
        self._reason = ""
        self._scheduled_task = asyncio.create_task(self._wait_and_warm(generation, next_warm_at))

    async def _wait_and_warm(self, generation: int, next_warm_at: float) -> None:
        delay_s = max(0.0, next_warm_at - self._clock())
        if delay_s > 0:
            await asyncio.sleep(delay_s)
        await self._warm_once(generation)

    async def _warm_once(self, generation: int) -> None:
        if generation != self._generation or self._warm is None:
            return
        now = self._clock()
        if self._deadline_at is not None and now > self._deadline_at:
            self._stop("cache refresh deadline missed")
            return

        warm = self._warm
        decision = evaluate_cache_warming(
            warm.prompt_tokens,
            warm.pricing,
            self._phase,
            self.policy,
            cache_retention=warm.cache_retention,
            service_tier=warm.service_tier or None,
        )
        self._last_decision = decision
        if not self.policy.enabled or decision.action != "warm":
            self._stop(
                "cache warming disabled"
                if not self.policy.enabled
                else (
                    "expected savings below threshold"
                    if decision.economics_available
                    else "cache economics unavailable"
                ),
                decision,
            )
            return

        abort_event = asyncio.Event()
        self._abort_event = abort_event
        self._warm_in_flight = True
        self._state = "refreshing"
        self._reason = ""
        failed = False
        circuit_reason = ""
        try:
            async with self.request_lock:
                if generation != self._generation:
                    return
                async for event in warm.replay(warm, abort_event):
                    if isinstance(event, StreamEnd):
                        if event.stop_reason in {"error", "aborted"}:
                            failed = True
                            continue
                        self.totals.warm_count += 1
                        self.totals.warm_cost += estimate_usage_cost(warm.pricing, event.usage)
                    elif isinstance(event, StreamError):
                        failed = True
                        self._logger.debug(
                            "Prompt Cache 预热失败：会话=%s 错误=%s",
                            self.conversation_id,
                            event.error,
                        )
                        # 不可重试错误（401/403/400 等）立即熔断，不再按 TTL 反复重放。
                        if not event.retryable or event.status_code in {400, 401, 403}:
                            circuit_reason = f"non-retryable stream error: {event.error}"
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - 预热是尽力而为，绝不影响真实请求
            failed = True
            self._logger.debug(
                "Prompt Cache 预热异常：会话=%s", self.conversation_id, exc_info=True
            )
        finally:
            # 只在本轮仍归属于当前 abort 事件时清理状态：外部取消后可能已经
            # 排入新的预热任务并写入了新的 _abort_event，不能误清新任务句柄。
            if self._abort_event is abort_event:
                self._warm_in_flight = False
                self._abort_event = None
            # 只清理自己：外部取消后可能已排入新的预热任务，不能误清新任务的引用。
            if self._scheduled_task is asyncio.current_task():
                self._scheduled_task = None

        if generation != self._generation:
            return
        # 失败计数与熔断：不可重试错误立即断开，连续失败达到阈值后熔断。
        if circuit_reason:
            self._circuit_open = True
            self._stop(circuit_reason)
            return
        if failed:
            self._consecutive_failures += 1
            if self._consecutive_failures >= MAX_CONSECUTIVE_WARM_FAILURES:
                self._circuit_open = True
                self._stop(
                    f"circuit opened after {self._consecutive_failures} consecutive warm failures"
                )
                return
        else:
            self._consecutive_failures = 0
        # 会话已关闭（终态）时不再复活预热循环；否则按既有节奏调度下一轮。
        if not self._closed:
            self._schedule()

    # ------------------------------------------------------------------
    # 取消
    # ------------------------------------------------------------------
    def _cancel_scheduled(self, reason: str | None) -> None:
        self._generation += 1
        task, self._scheduled_task = self._scheduled_task, None
        if task is not None and not task.done():
            task.cancel()
        if self._abort_event is not None:
            self._abort_event.set()
            self._abort_event = None
        self._warm_in_flight = False
        self._next_warm_at = None
        self._deadline_at = None
        if reason is not None:
            self._state = "inactive"
            self._reason = reason

    def _stop(self, reason: str, decision: CacheWarmingDecision | None = None) -> None:
        self._cancel_scheduled(None)
        if decision is not None:
            self._last_decision = decision
        self._state = "inactive"
        self._reason = reason
        # 预热已终止（开关关闭/TTL 缺失/不划算/超龄）：立即释放完整消息快照，
        # 避免 manager 常驻注册表时长期占用大对象；下次真实请求会重新写入。
        self._warm = None


# ----------------------------------------------------------------------
# 进程级会话注册表
# ----------------------------------------------------------------------
# 线程约束：本注册表只在事件循环线程访问（CacheWarmingProvider / 聊天桥接 /
# 归档删除 / 应用退出均由 async 主线程调用）。任务取消与 asyncio.Event 本身
# 也不是线程安全的，因此不支持从工作线程调用 get/close/reset；若未来需要，
# 必须整体迁移到事件循环调度（run_coroutine_threadsafe），而不是只加互斥锁。
_MANAGERS: dict[str, SessionCacheManager] = {}
# 跨请求预热需要会话 manager 在运行结束后继续存活，因此必须设置容量上限：
# 超出时淘汰最久未使用且当前空闲（无运行中 Agent / 无在途预热）的条目。
MAX_CACHE_MANAGERS = 256


def _evict_oldest_idle_manager() -> str | None:
    candidates = [key for key, manager in _MANAGERS.items() if not manager.has_active_work]
    if not candidates:
        return None
    oldest_key = min(candidates, key=lambda key: _MANAGERS[key].last_used_at)
    manager = _MANAGERS.pop(oldest_key, None)
    if manager is not None:
        manager.close()
    return oldest_key


def close_cache_manager(conversation_id: str) -> bool:
    """会话关闭/删除/归档：取消预热并从注册表移除，返回是否实际命中条目。"""
    key = str(conversation_id or "")
    manager = _MANAGERS.pop(key, None)
    if manager is None:
        return False
    manager.close()
    return True


def policy_from_settings() -> CacheWarmingPolicy:
    """从全局配置读取开关与门槛；缺失时使用保守默认值。"""
    try:
        from app.core.config import settings

        return CacheWarmingPolicy(
            enabled=bool(getattr(settings, "agent_prompt_cache_warming", True)),
            minimum_expected_savings_usd=float(
                getattr(settings, "agent_prompt_cache_warming_min_savings_usd", 0.05)
            ),
        )
    except Exception:  # noqa: BLE001 - 配置不可用时回退默认策略
        return CacheWarmingPolicy()


def get_cache_manager(conversation_id: str, *, create: bool = True) -> SessionCacheManager | None:
    key = str(conversation_id or "")
    if not key:
        return None
    manager = _MANAGERS.get(key)
    if manager is None and create:
        if len(_MANAGERS) >= MAX_CACHE_MANAGERS:
            evicted = _evict_oldest_idle_manager()
            if evicted is None:
                # 全部会话都有活跃工作：接受临时超限，但留下可观测信号。
                LOGGER.debug(
                    "Prompt Cache manager 容量压力：%d/%d 全部活跃，临时超限创建会话 %s",
                    len(_MANAGERS),
                    MAX_CACHE_MANAGERS,
                    key,
                )
        manager = SessionCacheManager(key, policy=policy_from_settings())
        _MANAGERS[key] = manager
    return manager


def cache_stats_for(conversation_id: str) -> dict[str, Any] | None:
    """返回可写入会话 ``context_stats`` 的缓存统计快照。"""
    manager = _MANAGERS.get(str(conversation_id or ""))
    if manager is None:
        return None
    totals = manager.totals
    return {
        "cache_miss_tokens": int(totals.missed_tokens),
        "cache_miss_cost_usd": round(float(totals.missed_cost), 6),
        "cache_miss_count": int(totals.miss_count),
        "cache_warm_count": int(totals.warm_count),
        "cache_warm_cost_usd": round(float(totals.warm_cost), 6),
    }


async def areset_cache_managers() -> None:
    """异步清空进程内会话预热状态（进程优雅关闭阶段使用）。

    先取消所有 manager 的在途预热，再逐个等待其任务退出，
    确保 HTTP 客户端关闭前不再有后台重放使用旧连接。
    """
    managers = list(_MANAGERS.values())
    _MANAGERS.clear()
    # close() 会清空 _scheduled_task 引用，必须先收集在途任务再取消。
    pending_tasks = [
        manager._scheduled_task
        for manager in managers
        if manager._scheduled_task is not None and not manager._scheduled_task.done()
    ]
    for manager in managers:
        manager.close()
    if pending_tasks:
        await asyncio.wait(set(pending_tasks))


def reset_cache_managers() -> None:
    """同步重置（测试隔离 / 无事件循环场景）。"""
    for manager in list(_MANAGERS.values()):
        manager.close()
    _MANAGERS.clear()
