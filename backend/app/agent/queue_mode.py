"""队列消费模式与轮间热切（对齐 Pi `QueueMode` / `prepareNextTurn`）。

- ``steering_mode`` / ``follow_up_mode`` 独立支持 ``one-at-a-time``（每轮只消费队首）
  与 ``all``（每轮排空队列）。
- ``TurnConfig`` 承载轮间可热切的 Provider / 模型 / 思考级别 / 上下文窗口，
  通过 ``prepare_next_turn`` 在每个 Turn 开始前解析，由循环层据此创建 Provider
  并决定是否续跑（等价 `finishTurn` 的 end/continue 决策）。
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace
from typing import Any, Literal, TypeAlias

from app.ai.types import AgentMessage

QueueMode: TypeAlias = Literal["one-at-a-time", "all"]
VALID_MODES: frozenset[str] = frozenset({"one-at-a-time", "all"})


def normalize_mode(value: str | None, default: QueueMode = "all") -> QueueMode:
    """规范化队列模式；非法值回退默认值。"""
    text = str(value or "").strip().lower()
    return text if text in VALID_MODES else default  # type: ignore[return-value]


def drain_queue(
    queue: deque[AgentMessage] | None,
    mode: QueueMode = "all",
) -> list[AgentMessage]:
    """按模式消费队列：``one-at-a-time`` 只取队首，``all`` 全部排空。"""
    if not queue:
        return []
    normalized = normalize_mode(mode)
    if normalized == "one-at-a-time":
        return [queue.popleft()]
    items = list(queue)
    queue.clear()
    return items


@dataclass(slots=True)
class TurnConfig:
    """下一轮的 Provider / 模型 / 思考级别 / 上下文热切配置。"""

    provider: str = ""
    model: str = ""
    thinking_level: str | None = None
    context_window_tokens: int | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(slots=True)
class TurnDecision:
    """``finishTurn`` 的决策结果：结束运行，或带着新配置开启下一轮。"""

    action: Literal["end", "continue"]
    config: TurnConfig | None = None


def prepare_next_turn(
    current: TurnConfig,
    *,
    updates: Any | None = None,
    runtime_overrides: Any | None = None,
) -> TurnConfig:
    """解析下一轮生效配置：运行时热切 > 显式更新 > 当前值。"""
    result = current
    for source in (updates, runtime_overrides):
        if source is None:
            continue
        if isinstance(source, TurnConfig):
            result = replace(source)
            continue
        if hasattr(source, "profile_id") or hasattr(source, "provider"):
            provider = str(getattr(source, "provider", "") or "").strip()
            model = str(getattr(source, "model", "") or "").strip()
            profile_id = str(getattr(source, "profile_id", "") or "").strip()
            thinking = getattr(source, "thinking_level", None)
            if hasattr(source, "thinking_level") and thinking is None:
                thinking = ""
            result = replace(
                result,
                provider=provider or result.provider,
                model=model or result.model,
                thinking_level=(str(thinking).strip() or None)
                if thinking is not None
                else result.thinking_level,
                metadata={**result.metadata, "profile_id": profile_id}
                if profile_id
                else result.metadata,
            )
        elif isinstance(source, dict):
            result = replace(
                result,
                provider=str(source.get("provider") or result.provider),
                model=str(source.get("model") or result.model),
                thinking_level=(
                    str(source["thinking_level"]).strip() or None
                    if source.get("thinking_level") is not None
                    else result.thinking_level
                ),
                context_window_tokens=source.get(
                    "context_window_tokens", result.context_window_tokens
                ),
                metadata={**result.metadata, **source.get("metadata", {})},
            )
    return result


def finish_turn(
    *,
    aborted: bool = False,
    follow_ups: list[AgentMessage] | None = None,
    decision: TurnDecision | None = None,
) -> TurnDecision:
    """``finishTurn``：abort 或未排队 follow_up 时结束，否则带配置继续下一轮。"""
    if aborted:
        return TurnDecision(action="end")
    if decision is not None:
        return decision
    return TurnDecision(action="continue") if follow_ups else TurnDecision(action="end")
