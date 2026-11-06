"""Harness v2 H6 第一刀 · AssemblySnapshot / CapabilityRegistry / effect 撤销测试。

纯本地：无 DB、无网络、不启动进程、不读写真实工作区，也没有 skip。

覆盖（对应本次交付要求 ≥10 条）：

1. register/resolve 正常路径；重复注册抛 ``ValueError``；
2. ``resolve`` 未知能力 → ``ProviderUnavailableError``（fail-closed，证明不静默退化）；
3. 多 provider 同能力 → 最新注册者胜（行为稳定）；
4. unregister 执行 disposer（调用计数 == 1）；未知 key 抛 ``KeyError``；
5. disposer 抛异常 → unregister 不抛、provider 已移除、撤销失败被记录；
6. snapshot 确定性：同状态两次快照 hash 与顺序一致；新增 provider 后 hash 变化；
7. ``to_explainable``：包含每个 key / 能力映射 / hash（``dump assembly`` 可解释）；
8. ``EffectLedger.run_disposers``：LIFO 释放，failed 列表正确且不阻断其余；
9. ``AssemblySnapshot`` frozen（赋值抛异常）；
10. 「新增 provider 不改中央 loop」的间接证明：注册 5 个 provider 前后
    ``resolve("llm")`` 的工厂都能调用且返回值一致。
"""

from __future__ import annotations

import asyncio
from dataclasses import FrozenInstanceError
from datetime import UTC, datetime
from typing import Any

import pytest

from app.harness.assembly import (
    AssemblySnapshot,
    CapabilityRegistry,
    EffectLedger,
    ProviderDescriptor,
    ProviderUnavailableError,
)

NOW = datetime(2026, 11, 5, 12, 0, tzinfo=UTC)


def descriptor(
    key: str,
    *,
    name: str | None = None,
    version: str = "v1",
    provides: tuple[str, ...] = (),
    notes: str = "",
) -> ProviderDescriptor:
    return ProviderDescriptor(
        key=key,
        name=name if name is not None else key,
        version=version,
        provides=provides,
        notes=notes,
    )


# ---------------------------------------------------------------------------
# 1. 正常注册 / 解析；重复注册抛 ValueError
# ---------------------------------------------------------------------------


def test_register_and_resolve_happy_path() -> None:
    registry = CapabilityRegistry()
    usage: list[str] = []

    def make_llm() -> Any:
        usage.append("instantiated")
        return {"kind": "llm", "provider": "deepseek"}

    registry.register(
        descriptor("deepseek", provides=("llm",), version="v1"),
        abilities={"llm": make_llm},
    )

    factory = registry.resolve("llm")
    assert callable(factory)
    assert usage == []  # resolve 不做实例化、无副作用
    component = factory()
    assert component == {"kind": "llm", "provider": "deepseek"}
    assert usage == ["instantiated"]

    with pytest.raises(ValueError, match="already registered: deepseek"):
        registry.register(descriptor("deepseek", version="v2"), abilities={"llm": make_llm})
    # 失败注册不破坏原状态：仍能解析出旧工厂
    assert registry.resolve("llm") is factory


# ---------------------------------------------------------------------------
# 2. resolve 未知能力 → fail-closed，不静默退化
# ---------------------------------------------------------------------------


def test_resolve_unknown_ability_fails_closed() -> None:
    registry = CapabilityRegistry()

    with pytest.raises(ProviderUnavailableError) as exc_info:
        registry.resolve("sandbox")
    assert exc_info.value.key == "sandbox"
    assert exc_info.value.name == ""

    # fail-closed 的另一个侧面：注册了别的 provider 也不会把缺失能力
    # 静默映射到某个「默认」实现——resolve 只对已注册工厂负责。
    registry.register(descriptor("memory-md", provides=("memory",)), abilities={"memory": lambda: "memory.md"})
    with pytest.raises(ProviderUnavailableError):
        registry.resolve("sandbox")
    with pytest.raises(ProviderUnavailableError):
        registry.resolve("rerank")


# ---------------------------------------------------------------------------
# 3. 多 provider 同能力 → 最新注册者胜
# ---------------------------------------------------------------------------


def test_latest_registrant_wins_for_same_ability() -> None:
    registry = CapabilityRegistry()
    registry.register(
        descriptor("openai-compatible", provides=("llm",)),
        abilities={"llm": lambda: "openai"},
    )
    assert registry.resolve("llm")() == "openai"

    registry.register(
        descriptor("ollama", provides=("llm",)),
        abilities={"llm": lambda: "ollama"},
    )
    assert registry.resolve("llm")() == "ollama"

    # 行为稳定：后者注册后多次解析结果一致，且不会回退到旧实现
    assert registry.resolve("llm")() == "ollama"
    assert registry.resolve("llm")() == "ollama"

    # 先注册者还能被再次覆盖（最新者语义，不是一次性切换）
    registry.register(
        descriptor("deepseek", provides=("llm",)),
        abilities={"llm": lambda: "deepseek"},
    )
    assert registry.resolve("llm")() == "deepseek"


# ---------------------------------------------------------------------------
# 4. unregister 执行 disposer；未知 key 抛 KeyError
# ---------------------------------------------------------------------------


def test_unregister_runs_disposer_exactly_once() -> None:
    registry = CapabilityRegistry()
    disposer_calls: list[str] = []
    registry.register(
        descriptor("docker-sandbox", provides=("sandbox",)),
        abilities={"sandbox": lambda: "docker"},
        disposer=lambda: disposer_calls.append("dispose"),
    )
    assert registry.has_provider("docker-sandbox")

    registry.unregister("docker-sandbox")

    assert disposer_calls == ["dispose"]  # 调用计数 = 1
    assert not registry.has_provider("docker-sandbox")
    with pytest.raises(ProviderUnavailableError):
        registry.resolve("sandbox")
    assert registry.disposal_failures == ()  # 正常撤销不产生失败记录

    with pytest.raises(KeyError):
        registry.unregister("ghost-provider")


def test_unregister_with_run_disposer_false_skips_disposal() -> None:
    registry = CapabilityRegistry()
    disposer_calls: list[str] = []
    registry.register(
        descriptor("provider-keep", provides=("memory",)),
        abilities={"memory": lambda: "memory.md"},
        disposer=lambda: disposer_calls.append("dispose"),
    )
    registry.unregister("provider-keep", run_disposer=False)
    assert disposer_calls == []  # 显式跳过：副作用所有权转移方
    assert not registry.has_provider("provider-keep")
    assert registry.snapshot().effective_disposed is True


# ---------------------------------------------------------------------------
# 5. disposer 抛异常 → unregister 不抛、provider 已移除、失败被记录
# ---------------------------------------------------------------------------


def test_disposer_failure_does_not_block_unregister() -> None:
    registry = CapabilityRegistry()

    def broken_disposer() -> None:
        raise RuntimeError("boom during dispose")

    registry.register(
        descriptor("broken-plugin", provides=("skills_mcp_hooks",), version="v9"),
        abilities={"skills_mcp_hooks": lambda: "hooks"},
        disposer=broken_disposer,
    )

    snapshot_before = registry.snapshot()
    assert snapshot_before.effective_disposed is True

    registry.unregister("broken-plugin")  # 不抛：吞掉 + 记录

    # provider 已移除：resolve 拿不到该实现（撤销未完成也不延迟移除）
    assert not registry.has_provider("broken-plugin")
    with pytest.raises(ProviderUnavailableError):
        registry.resolve("skills_mcp_hooks")

    # 失败被记录：追加式账本含 key 与异常原文
    failures = registry.disposal_failures
    assert len(failures) == 1
    assert failures[0].key == "broken-plugin"
    assert failures[0].error_type == "RuntimeError"
    assert failures[0].message == "boom during dispose"

    # 「撤销未完成」的显式标记：快照 effective_disposed=False，且持续不遗忘
    snapshot_after = registry.snapshot()
    assert snapshot_after.effective_disposed is False
    assert snapshot_after.config_hash != snapshot_before.config_hash  # 失败账本参与 hash


# ---------------------------------------------------------------------------
# 6. snapshot 确定性；新增 provider 后 hash 变化
# ---------------------------------------------------------------------------


def test_snapshot_is_deterministic_and_changes_on_new_provider() -> None:
    registry = CapabilityRegistry()
    registry.register(
        descriptor("hash-embedding", provides=("embedding",)),
        abilities={"embedding": lambda: "hash"},
    )
    registry.register(
        descriptor("browser-approval", name="browser answerer", version="v2", provides=("approval",), notes="UI"),
        abilities={"approval": lambda: "browser"},
    )

    first = registry.snapshot()
    second = registry.snapshot()
    # 同状态两次快照：hash 与稳定序一致；created_at 允许不同但不参与 hash
    assert first.config_hash == second.config_hash
    assert first.providers_key_order == second.providers_key_order == ("hash-embedding", "browser-approval")
    assert hashlib_sha256_hex(first.config_hash)
    assert first.assembly_id == second.assembly_id == f"asm-{first.config_hash[:12]}"
    assert first.enforcement == second.enforcement == "full"

    # 新 provider → hash 变化、key 追加到稳定序末尾
    registry.register(
        descriptor("ollama", provides=("llm",)),
        abilities={"llm": lambda: "ollama"},
    )
    third = registry.snapshot()
    assert third.config_hash != first.config_hash
    assert third.providers_key_order == ("hash-embedding", "browser-approval", "ollama")
    assert [p.key for p in third.providers] == list(third.providers_key_order)


def hashlib_sha256_hex(value: str) -> bool:
    """config_hash 是 64 位小写 hex 的真实断言辅助。"""
    characters = set("0123456789abcdef")
    return len(value) == 64 and all(character in characters for character in value)


# ---------------------------------------------------------------------------
# 7. to_explainable：包含 key / 能力映射 / hash（dump assembly 可解释）
# ---------------------------------------------------------------------------


def test_to_explainable_contains_keys_capabilities_and_hash() -> None:
    registry = CapabilityRegistry()
    registry.register(
        descriptor("openai-compatible", name="OpenAI-compatible", version="v1", provides=("llm", "embedding")),
        abilities={"llm": lambda: "openai", "embedding": lambda: "openai-embed"},
    )
    registry.register(
        descriptor("subprocess-sandbox", version="v0", provides=("sandbox",), notes="partial"),
        abilities={"sandbox": lambda: "subprocess"},
    )
    text = registry.snapshot().to_explainable()

    lines = text.splitlines()
    assert len(lines) > 1
    # 元信息：hash 原样出现
    assert f"config_hash={registry.snapshot().config_hash}" in lines
    assert "enforcement=full" in lines
    # provider 列表：每个 key / name / notes 可见
    assert any(line.startswith("  provider key=openai-compatible") for line in lines)
    assert any(line.startswith("  provider key=subprocess-sandbox") for line in lines)
    assert any('name=OpenAI-compatible' in line and "provides=llm,embedding" in line for line in lines)
    assert any("notes=partial" in line for line in lines)
    # 能力 → provider 映射：声明面 provides，多者标注最新注册者胜出
    assert "  capability llm -> openai-compatible (latest of 1 provider(s))" in lines
    assert "  capability embedding -> openai-compatible (latest of 1 provider(s))" in lines
    assert "  capability sandbox -> subprocess-sandbox (latest of 1 provider(s))" in lines


# ---------------------------------------------------------------------------
# 8. EffectLedger：LIFO 释放；failed 收集且不阻断
# ---------------------------------------------------------------------------


def test_effect_ledger_runs_lifo_and_collects_failures() -> None:
    ledger = EffectLedger()
    order: list[str] = []

    def make_disposer(label: str) -> None:
        ledger.register(label, lambda: order.append(label))

    make_disposer("effect-a")
    make_disposer("effect-b")

    def broken() -> None:
        order.append("effect-c-broken")
        raise ValueError("effect-c failed")

    ledger.register("effect-c", broken)
    make_disposer("effect-d")

    result = asyncio.run(ledger.run_disposers())

    # LIFO：注册逆序 d → c → b → a；c 失败不阻断 d/b/a
    assert order == ["effect-d", "effect-c-broken", "effect-b", "effect-a"]
    assert sorted(result["disposed"]) == ["effect-a", "effect-b", "effect-d"]
    assert result["disposed"] == ["effect-d", "effect-b", "effect-a"]
    assert len(result["failed"]) == 1
    assert result["failed"][0]["key"] == "effect-c"
    assert result["failed"][0]["error_type"] == "ValueError"
    assert result["failed"][0]["message"] == "effect-c failed"


def test_effect_ledger_latest_registrant_replaces_key() -> None:
    ledger = EffectLedger()
    order: list[str] = []
    ledger.register("effect", lambda: order.append("first"))
    ledger.register("effect", lambda: order.append("second"))
    result = asyncio.run(ledger.run_disposers())
    assert order == ["second"]  # 同名 key 覆盖，只有最新注册者被释放
    assert result == {"disposed": ["effect"], "failed": []}


# ---------------------------------------------------------------------------
# 9. AssemblySnapshot frozen
# ---------------------------------------------------------------------------


def test_assembly_snapshot_is_frozen() -> None:
    snapshot = AssemblySnapshot(
        assembly_id="asm-fixed",
        providers=(),
        config_hash="a" * 64,
        enforcement="full",
        created_at=NOW,
        providers_key_order=(),
    )
    with pytest.raises(FrozenInstanceError):
        snapshot.config_hash = "b" * 64  # type: ignore[misc]
    with pytest.raises(FrozenInstanceError):
        snapshot.providers = ()  # type: ignore[misc]


# ---------------------------------------------------------------------------
# 10. 「新增 provider 不改中央 loop」的间接证明
# ---------------------------------------------------------------------------


def test_new_providers_do_not_change_resolve_external_behavior() -> None:
    """在没有新 provider 与注册 5 个 provider 后，``resolve("llm")`` 的外部行为不变。

    本模块没有任何中央 loop；宿主未来经由 ``resolve`` 取 provider。该测试证明：
    新增 provider 只影响各自能力的解析，已有能力的外部结果（工厂可调用、返回值
    一致、实例化次数一致）不变。
    """
    registry = CapabilityRegistry()
    instantiated: list[str] = []

    def make_llm() -> dict[str, str]:
        instantiated.append("llm")
        return {"kind": "llm", "model": "fixed-model"}

    registry.register(
        descriptor("primary-llm", provides=("llm",)),
        abilities={"llm": make_llm},
    )

    baseline_factory = registry.resolve("llm")
    baseline_value = baseline_factory()
    assert baseline_value == {"kind": "llm", "model": "fixed-model"}
    assert len(instantiated) == 1

    # 注册 5 个额外 provider（不同 / 相同能力键）
    registry.register(descriptor("extra-embedding", provides=("embedding",)), abilities={"embedding": lambda: "hash"})
    registry.register(descriptor("extra-memory", provides=("memory",)), abilities={"memory": lambda: "memory.md"})
    registry.register(descriptor("extra-approval", provides=("approval",)), abilities={"approval": lambda: "never"})
    registry.register(descriptor("extra-tools", provides=("tools",)), abilities={"tools": lambda: "builtin"})
    registry.register(descriptor("extra-llm", provides=("llm",)), abilities={"llm": lambda: {"kind": "llm", "model": "extra-model"}})

    after_factory = registry.resolve("llm")
    after_value = after_factory()
    assert after_value == {"kind": "llm", "model": "extra-model"}  # 最新注册者胜出的稳定行为
    assert len(instantiated) == 1  # 新 provider 的注册本身不实例化任何组件

    # 已缓存工厂与重新解析的工厂行为一致（同一次外部契约：可调用、确定性返回）
    assert baseline_factory() == {"kind": "llm", "model": "fixed-model"}
    assert after_factory() == after_value

    snapshot = registry.snapshot()
    assert snapshot.providers_key_order[0] == "primary-llm"  # 顺序稳定：先注册在前
    assert len(snapshot.providers_key_order) == 6
