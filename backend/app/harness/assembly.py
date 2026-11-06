"""Harness v2 H6 第一刀：CapabilityRegistry、AssemblySnapshot 与 effect 撤销。

纯内存 / 策略级切片（详见 docs/45-harness-v2-assembly-governance.md，
本刀**不声称 H6 Phase 完成**）：

- ``CapabilityRegistry``：provider 以稳定 key 注册；声明面
  （``ProviderDescriptor.provides``）与实现面（abilities 工厂）分离。
  ``resolve`` 只信实现面：能力缺失时 fail-closed 抛
  ``ProviderUnavailableError``，绝不静默换成默认实现；多个 provider 提供同一
  能力时按注册序「最新注册者胜出」。
- ``AssemblySnapshot``：确定性装配快照（``config_hash`` 为规范化 JSON 的
  sha256），``to_explainable()`` 实现 ``dump assembly`` 的语义——返回可读
  多行文本（provider 列表 + 能力 → provider 映射 + hash）。
- ``EffectLedger``：effect disposer 的账本；``run_disposers`` 按注册逆序
  （LIFO）释放全部 effect，单个 disposer 失败被收集记录、不阻断其余。

``unregister`` 的撤销失败语义（docstring 级契约，测试有真实断言）：

- provider 先移除、disposer 后运行，disposer 抛异常**不阻断 unregister**、
  不抛出调用方；异常被吞掉并写入 ``CapabilityRegistry.disposal_failures``
  （``DisposalFailure`` 记录，含 key / 异常类型 / 消息），此后所有
  ``snapshot().effective_disposed`` 为 ``False``，即「撤销未完成」的显式标记。
- 失败记录是追加式账本：一次撤销失败就会让该注册表的所有后续快照
  持续标记 ``effective_disposed=False``（语义：账本不遗忘，需要人工/工具介入）。

结构性声明（对应 docs/25 §12 H6 退出条件「新增 provider 不改中央 loop」）：

本模块**没有任何运行时中央 loop**。``resolve`` 是对注册表内容的一次性查询；
未来宿主（RunEngine / ToolPipeline 等）经由注册表取 provider，但 loop 本身不会
出现在这里。退出条件由测试的间接证明（新增 provider 前后 ``resolve`` 的外部
行为不变）与「本模块无 loop」这一结构性事实共同支撑。

明确的未落地边界（docs/25 §12 H6 属可选，未做即不冒充）：

- 受限 DSL（声明式 DAG / bounded loop / typed join）未做，按 docs/25 §12:843
  属可选交付。
- 未接真实 settings 装配、未做 DSH 式 HMR、未做插件市场 / ACP / 远端执行。
- 注册表纯内存：进程重启即丢、未持久化；不接真实 LLM / sandbox / DB / 网络。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

# ---------------------------------------------------------------------------
# 类型别名
# ---------------------------------------------------------------------------

AbilityFactory = Callable[[], Any]
"""能力工厂：``resolve`` 返回它，调用方负责 ``factory()`` 取真实组件。"""

Disposer = Callable[[], None]
"""effect 撤销 callable：同步、无参；抛异常由账本收集，不外抛。"""


def _now() -> datetime:
    return datetime.now(UTC)


def _canonical_json(payload: Any) -> str:
    """规范化 JSON：键排序 + 紧凑分隔符，保证同一状态得到同一字符串。"""
    return json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# ProviderDescriptor / AssemblySnapshot
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ProviderDescriptor:
    """provider 的声明面（``provides`` 只是声明；实现以 ``abilities`` 工厂为准）。"""

    key: str
    """稳定注册 key，如 ``"deepseek"``；注册表内唯一，重复注册抛 ``ValueError``。"""

    name: str
    """人类可读名称，如 ``"OpenAI-compatible"``。"""

    version: str
    """provider 版本标识（自由文本，如 ``"v1"`` / ``"2026-11"``）。"""

    provides: tuple[str, ...] = ()
    """能力键声明（如 ``("llm",)``、``("sandbox", "approval")``）；仅进快照与解释。"""

    notes: str = ""
    """补充说明（如 enforcement 范围 / 部分实现说明）。"""


@dataclass(frozen=True)
class AssemblySnapshot:
    """当前装配的确定性快照（``dump assembly`` 的数据源）。

    ``created_at`` 是唯一随时间变化的字段，不参与 ``config_hash``；同一注册
    状态两次 ``snapshot()`` 的 ``config_hash`` 与 ``providers_key_order`` 相同。
    """

    assembly_id: str
    """由 ``config_hash`` 派生的确定性 id（``asm-<hash 前 12 位>``）。"""

    providers: tuple[ProviderDescriptor, ...]
    """provider 描述元组，顺序与 ``providers_key_order`` 一致（注册序）。"""

    config_hash: str
    """规范化 JSON（providers + enforcement + 撤销失败账本 key 列表）的 sha256。"""

    enforcement: str
    """快照的 enforcement 口径（如 ``"full"`` / ``"partial"``），参与 hash。"""

    created_at: datetime
    """快照生成时刻（不参与 hash）。默认由 ``CapabilityRegistry.snapshot`` 注入。"""

    providers_key_order: tuple[str, ...]
    """稳定序的 provider key 元组（= 注册序；先注册在前，卸载即移除）。"""

    effective_disposed: bool = True
    """撤销是否已全部完成；注册表存在撤销失败记录时为 ``False``（追加式，不遗忘）。"""

    def to_explainable(self) -> str:
        """返回 ``dump assembly`` 语义的可读多行文本。

        每一 provider 一行（含 key/name/version/provides/notes），每一个被声明
        的能力一行（声明面 ``provides`` → provider 映射，多 provider 时标注
        最新注册者胜出；声明面 / 实现面口径说明见模块 docstring），外加
        assembly_id / enforcement / config_hash / effective_disposed 元信息行。
        """
        lines = [
            f"assembly_id={self.assembly_id}",
            f"enforcement={self.enforcement}",
            f"config_hash={self.config_hash}",
            f"created_at={self.created_at.isoformat()}",
            f"effective_disposed={self.effective_disposed}",
            "providers:",
        ]
        for descriptor in self.providers:
            provides = ",".join(descriptor.provides) if descriptor.provides else "-"
            notes = f" notes={descriptor.notes}" if descriptor.notes else ""
            lines.append(
                f"  provider key={descriptor.key} name={descriptor.name} "
                f"version={descriptor.version} provides={provides}{notes}"
            )
        seen_capabilities: list[str] = []
        for descriptor in self.providers:
            for capability in descriptor.provides:
                if capability not in seen_capabilities:
                    seen_capabilities.append(capability)
        if seen_capabilities:
            lines.append("capabilities:")
            for capability in seen_capabilities:
                owners = [d.key for d in self.providers if capability in d.provides]
                lines.append(
                    f"  capability {capability} -> {owners[-1]} "
                    f"(latest of {len(owners)} provider(s))"
                )
        return "\n".join(lines)


# ---------------------------------------------------------------------------
# ProviderUnavailableError
# ---------------------------------------------------------------------------


class ProviderUnavailableError(RuntimeError):
    """``resolve`` 在无 provider 提供目标能力时抛出（fail-closed，不静默退化）。

    - ``key``：缺失的能力键（即调用方传入的 ``ability_key``）；
    - ``name``：相关 provider 名称；能力完全无人提供时为空字符串。
    """

    def __init__(self, key: str, name: str = "") -> None:
        self.key = key
        self.name = name
        if name:
            detail = f"key={key} provider={name}"
        else:
            detail = f"key={key} (无任何 provider 提供该能力)"
        super().__init__(f"provider unavailable: {detail}")


# ---------------------------------------------------------------------------
# CapabilityRegistry（纯内存，非 DB）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class DisposalFailure:
    """一次未完成的 effect 撤销的追加式记录。"""

    key: str
    """发生撤销失败时正在卸载的 provider key。"""

    error_type: str
    """被吞掉的异常类型名（如 ``RuntimeError``）。"""

    message: str
    """被吞掉的异常消息原文。"""


class CapabilityRegistry:
    """provider 注册表：纯内存、按注册序保存、支持快照与 effect 撤销。

    设计口径：

    - ``ProviderDescriptor.provides`` 是**声明面**，只进入
      ``AssemblySnapshot`` / ``to_explainable`` 的能力映射；
      ``abilities`` 是**实现面**，``resolve`` 只信实现面（有工厂才算提供）。
      习惯上两者保持一致（声明 = 实现），注册表不做自动补全或魔法对齐。
    - ``resolve`` 无 provider 提供该能力 → ``ProviderUnavailableError``
      （fail-closed），不静默换成默认实现。
    - 多个 provider 提供同一能力 → **最新注册者胜**（见 ``resolve`` docstring）。
    - 重复注册同一 key 抛 ``ValueError``；卸载未知 key 抛 ``KeyError``。

    本类没有任何运行时 loop；这是「新增 provider 不改中央 loop」的结构性前提。
    """

    def __init__(self) -> None:
        # dict 的插入序即注册序：providers 的遍历顺序稳定且确定。
        self._providers: dict[str, ProviderDescriptor] = {}
        self._abilities: dict[str, dict[str, AbilityFactory]] = {}
        self._disposers: dict[str, Disposer] = {}
        self._disposal_failures: list[DisposalFailure] = []

    # -- 查询 ------------------------------------------------------------

    @property
    def disposal_failures(self) -> tuple[DisposalFailure, ...]:
        """追加式撤销失败账本（含历史全部失败记录，语义见模块 docstring）。"""
        return tuple(self._disposal_failures)

    def has_provider(self, key: str) -> bool:
        """key 是否已注册（测试与诊断用，不参与 resolve 语义）。"""
        return key in self._providers

    # -- 注册 / 卸载 ------------------------------------------------------

    def register(
        self,
        descriptor: ProviderDescriptor,
        *,
        abilities: dict[str, Callable[[], Any]] | None = None,
        disposer: Callable[[], None] | None = None,
    ) -> None:
        """注册 provider。

        - 重复 key 抛 ``ValueError``；
        - ``abilities`` 是「能力键 → 工厂 callable」的实现面映射（可拷贝保存，
          调用方后续修改传入 dict 不影响注册表）；
        - ``disposer`` 是该 provider 的 effect 撤销 callable，``unregister``
          时按 ``run_disposer`` 决定是否执行。
        """
        if descriptor.key in self._providers:
            raise ValueError(f"provider already registered: {descriptor.key}")
        self._providers[descriptor.key] = descriptor
        self._abilities[descriptor.key] = dict(abilities or {})
        if disposer is not None:
            self._disposers[descriptor.key] = disposer

    def unregister(self, key: str, *, run_disposer: bool = True) -> None:
        """卸载 provider。

        - 未知 key 抛 ``KeyError``；
        - 先移除 provider（含实现面工厂），再运行 disposer；因此失败后
          ``resolve`` 已拿不到该 provider（测试以真实断言证明）；
        - 有 disposer 且 ``run_disposer=True`` 时执行 disposer：disposer 抛异常
          **不得阻断 unregister**——异常被吞掉并写入 ``disposal_failures``
          （``DisposalFailure`` 记录），本方法不外抛、不返回值；
          此后 ``snapshot().effective_disposed`` 恒为 ``False``，即「撤销未
          完成」的显式标记（追加式账本，不遗忘）；
        - ``run_disposer=False`` 表示显式跳过撤销、转移副作用所有权，不算失败，
          不写失败账本。
        """
        if key not in self._providers:
            raise KeyError(key)
        del self._providers[key]
        self._abilities.pop(key, None)
        disposer = self._disposers.pop(key, None)
        if disposer is None or not run_disposer:
            return
        try:
            disposer()
        except Exception as exc:  # noqa: BLE001 - 显式吞掉并记录，语义见 docstring
            self._disposal_failures.append(
                DisposalFailure(
                    key=key,
                    error_type=type(exc).__name__,
                    message=str(exc),
                )
            )

    # -- 解析（fail-closed） -----------------------------------------------

    def resolve(self, ability_key: str) -> Callable[[], Any]:
        """解析一个能力的工厂 callable。

        - 无 provider 提供该能力 → ``ProviderUnavailableError``（fail-closed，
          不静默换默认实现；调用方必须显式处理缺失）；
        - 多个 provider 提供同一能力 → **最新注册者胜**：注册表按插入序保存
          provider，``resolve`` 取最后一个注册该能力工厂的 provider。后来者
          替代前者（如 OpenAI-compatible 之后注册 Ollama，``llm`` 即由 Ollama
          提供），且不回退到旧实现——旧 provider 仍注册着，只是不再胜出。
        - 返回的是工厂 callable 本身（``factory()`` 由调用方触发）；本方法
          不做任何组件实例化、无副作用。
        """
        winner_factory: AbilityFactory | None = None
        for provider_abilities in self._abilities.values():
            factory = provider_abilities.get(ability_key)
            if factory is not None:
                winner_factory = factory  # 注册序遍历，最后命中即最新注册者
        if winner_factory is None:
            raise ProviderUnavailableError(key=ability_key, name="")
        return winner_factory

    # -- 快照 --------------------------------------------------------------

    def snapshot(self, *, enforcement: str = "full") -> AssemblySnapshot:
        """当前装配的确定性快照。

        确定性：同一注册状态（providers + abilities 的键集 + 撤销失败账本）
        两次快照的 ``config_hash`` 与 ``providers_key_order`` 相同；
        ``created_at`` 不同但**不参与** hash。``enforcement`` 参与构造
        ``config_hash`` 的 JSON payload。

        ``config_hash`` = sha256(规范化 JSON)，payload 含：

        - ``providers``：descriptor 按注册序展开（key/name/version/provides/notes）；
        - ``enforcement``：本快照的 enforcement 口径；
        - ``disposal_failures``：撤销失败账本中的 provider key 列表（按追加序）。
        """
        payload: dict[str, Any] = {
            "providers": [
                {
                    "key": descriptor.key,
                    "name": descriptor.name,
                    "version": descriptor.version,
                    "provides": list(descriptor.provides),
                    "notes": descriptor.notes,
                }
                for descriptor in self._providers.values()
            ],
            "enforcement": enforcement,
            "disposal_failures": [failure.key for failure in self._disposal_failures],
        }
        config_hash = _sha256(_canonical_json(payload))
        return AssemblySnapshot(
            assembly_id=f"asm-{config_hash[:12]}",
            providers=tuple(self._providers.values()),
            config_hash=config_hash,
            enforcement=enforcement,
            created_at=_now(),
            providers_key_order=tuple(self._providers.keys()),
            effective_disposed=not self._disposal_failures,
        )


# ---------------------------------------------------------------------------
# EffectLedger
# ---------------------------------------------------------------------------


class EffectLedger:
    """effect disposer 账本：逆序（LIFO）释放，失败收集、不阻断其余。

    - ``register``：同名 key 后注册者覆盖先注册者（与注册表 resolve 的
      「最新注册者胜」口径一致）；query 立即生效，ledger 不冻结列表；
    - ``run_disposers``：按当前注册序的**逆序**执行全部 disposer；全部执行
      （某一个失败只记录，其余照常）；返回
      ``{"disposed": [key, ...], "failed": [{"key": ..., "error_type": ...,
      "message": ...}, ...]}``；不修改账本内容：是否可重复释放由 disposer
      自身的幂等性负责。
    """

    def __init__(self) -> None:
        self._disposers: dict[str, Disposer] = {}

    def register(self, key: str, disposer: Disposer) -> None:
        """登记一个 effect 的撤销 callable（同名 key 覆盖，最后注册者参与释放）。"""
        self._disposers[key] = disposer

    async def run_disposers(self) -> dict[str, Any]:
        """按注册逆序（LIFO）执行全部 disposer，返回 ``disposed`` / ``failed``。"""
        disposed: list[str] = []
        failed: list[dict[str, str]] = []
        # 先快照当前条目再逆序执行，避免执行期间注册变化干扰遍历序。
        for key, disposer in reversed(list(self._disposers.items())):
            try:
                disposer()
            except Exception as exc:  # noqa: BLE001 - 收集失败、继续其余撤销
                failed.append(
                    {"key": key, "error_type": type(exc).__name__, "message": str(exc)}
                )
            else:
                disposed.append(key)
        return {"disposed": disposed, "failed": failed}
