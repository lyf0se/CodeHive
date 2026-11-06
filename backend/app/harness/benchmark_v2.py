"""Harness v2 H7 第二刀 · benchmark v2 结果记录器（``harness_version=v2`` 分区）。

docs/25 §9.2：旧 benchmark CSV 与 ``benchmark_runs`` 保持不动；v2 结果另以
``harness_version=v2`` 隔离，不能与 v1 数字混算（I12）。docs/25 §11.2
Benchmark 行：v2 单独记录 ``harness_version``、``spec_hash``、``snapshot_id``、
``policy_id``。

边界：

- 事务约定与 :class:`app.harness.run_store.RunStore` 一致：所有方法都
  **不 commit**，事务边界由调用方控制；写方法内部显式 ``flush``；
- **旧表零写**：本模块不 import :class:`app.models.benchmark.BenchmarkRun`
  的写入路径，唯一的旧表接触是测试侧只读 ``count`` 快照断言；
- ``spec_hash`` 复用 :func:`app.harness.graph_compiler.spec_hash`（规范化
  JSON 的 sha256），``preset`` 直接取 ``RunSpec.preset``（docs/26 §2.2：
  ``agent_mode`` 四臂经 ``RunSpec.preset`` 映射），不重复实现哈希与映射口径；
- 幂等：同 ``run_uid`` 已存在则返回既有行（**不覆盖**）；并发写撞数据库
  唯一约束后重查既有行，与 ``RunStore.freeze_spec`` 同一裁决路径。
"""

from __future__ import annotations

from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.harness.contracts import RunSpec
from app.harness.graph_compiler import spec_hash
from app.harness.presets import map_agent_mode
from app.models.benchmark import BenchmarkRun
from app.models.benchmarks_v2 import BenchmarkRunV2

#: v2 分区锁定的 harness_version 常量（I12：v1/v2 以此列隔离，不混算）。
HARNESS_VERSION_V2 = "v2"

#: ``run_uid`` 的分隔符，形状 ``v2-<arm>-<case>-<hash>``。
_RUN_UID_PREFIX = "v2"


def derive_run_uid(agent_mode: str, case_id: str, spec_hash: str) -> str:
    """确定性派生 ``run_uid``：同输入同串，不同 arm/case/hash 得到不同串。

    形状 ``v2-<agent_mode>-<case_id>-<spec_hash>``（``spec_hash`` 为 64 位
    sha256 小写 hex，全量携带避免截断碰撞）。``agent_mode`` 走
    :func:`app.harness.presets.map_agent_mode` 的规范化（``multi`` →
    ``fixed``、大小写/空白归一），保证同一臂的不同写法派生同一 ``run_uid``。
    未知 ``agent_mode`` 抛 ``ValueError``（与 ``map_agent_mode`` 同口径）。
    """

    arm = map_agent_mode(agent_mode).agent_mode
    return f"{_RUN_UID_PREFIX}-{arm}-{case_id}-{spec_hash}"


class BenchmarkV2Store:
    """``benchmark_runs_v2`` 的异步读写门面（不 commit，内部 flush）。

    构造时注入 ``AsyncSession``；不持有 engine、不管理生命周期。旧表
    ``benchmark_runs``（:class:`app.models.benchmark.BenchmarkRun`）在
    ``verify_isolation`` 里只做**只读计数**，本类对旧表零写（I12）。
    """

    def __init__(self, session: AsyncSession) -> None:
        """绑定一个由调用方管理的 ``AsyncSession``（本类不 commit）。"""
        self._session = session

    async def record_v2_run(
        self,
        *,
        agent_mode: str,
        case_id: str,
        spec: RunSpec,
        spec_id: str,
        metrics: dict[str, float],
        snapshot_id: str | None = None,
        policy_id: str | None = None,
        notes: str | None = None,
    ) -> dict[str, Any]:
        """记录一条 v2 benchmark 结果并返回该行 dict（幂等，不覆盖）。

        - ``preset`` 直接取 ``spec.preset.value``；``agent_mode`` 经
          ``map_agent_mode`` 规范化（``multi`` → ``fixed``），两者不一致
          （调用方给了错误的 arm/spec 组合）抛 ``ValueError``；
        - ``spec_hash`` 用 :func:`app.harness.graph_compiler.spec_hash` 复算
          传入 spec，**不信任调用方自报**；
        - ``harness_version="v2"`` 显式写入，不依赖列 default（I12 锁死）；
        - ``mrr`` / ``top1`` / ``latency_ms`` 从 ``metrics`` 里取，存在则
          物化，**``metrics`` 原样入行**（不删除键、不裁剪）；
        - ``snapshot_id`` 缺省回落到 ``spec.snapshot_id``；``policy_id`` /
          ``notes`` 由调用方显式提供（可空）；
        - **幂等语义**：同 ``run_uid`` 已存在 → 返回既有行 dict，不修改
          任何字段；并发写撞 ``uq_benchmark_runs_v2_run_uid`` → 重查既有行
          返回（重查为空则重新抛出）。
        """
        mapping = map_agent_mode(agent_mode)
        arm = mapping.agent_mode
        preset = str(spec.preset.value)
        if preset != str(mapping.preset.value):
            raise ValueError(
                f"agent_mode/spec preset mismatch: agent_mode={agent_mode!r} maps "
                f"to preset={mapping.preset.value!r}, but spec.preset={preset!r}"
            )
        hash_value = spec_hash(spec)
        run_uid = derive_run_uid(arm, case_id, hash_value)

        existing = await self._record(run_uid)
        if existing is not None:
            return self._to_dict(existing)

        record = BenchmarkRunV2(
            run_uid=run_uid,
            harness_version=HARNESS_VERSION_V2,
            agent_mode=arm,
            preset=preset,
            spec_id=spec_id,
            spec_hash=hash_value,
            snapshot_id=snapshot_id if snapshot_id is not None else spec.snapshot_id,
            policy_id=policy_id,
            case_id=case_id,
            arm=arm,
            mrr=_metric(metrics, "mrr"),
            top1=_metric(metrics, "top1"),
            latency_ms=_metric(metrics, "latency_ms"),
            metrics=dict(metrics),
            notes=notes,
        )
        self._session.add(record)
        try:
            async with self._session.begin_nested():
                await self._session.flush()
        except IntegrityError:
            # 并发写同一 run_uid 撞唯一约束：重查既有行，按幂等语义裁决。
            existing = await self._record(run_uid)
            if existing is None:
                raise
            return self._to_dict(existing)
        return self._to_dict(record)

    async def list_v2_runs(
        self, *, arm: str | None = None, limit: int = 100
    ) -> list[dict[str, Any]]:
        """按 ``arm``（可选）过滤读取 v2 行，按 ``(created_at, run_uid)`` 升序。

        ``arm`` 走 ``map_agent_mode`` 规范化（``multi`` 与 ``fixed`` 等价）；
        ``limit`` 上限 1000，防误用拖全表。
        """
        query = select(BenchmarkRunV2)
        if arm is not None:
            query = query.where(BenchmarkRunV2.arm == map_agent_mode(arm).agent_mode)
        query = query.order_by(BenchmarkRunV2.created_at, BenchmarkRunV2.run_uid)
        if limit < 0:
            raise ValueError("limit must be >= 0")
        rows = (
            await self._session.scalars(query.limit(min(limit, 1000)))
        ).all()
        return [self._to_dict(row) for row in rows]

    async def verify_isolation(self) -> bool:
        """I12 的可执行证据（本刀可断言的部分）。

        - ``benchmark_runs_v2`` 内**所有行**的 ``harness_version`` 都是
          ``"v2"``（出现任何非 v2 值即隔离被破坏）；
        - 旧表 ``benchmark_runs``：**本刀零写**——该表没有 ``harness_version``
          列、无法从行内断言「未被新增」，因此「旧表未变」由测试侧的只读
          ``count`` 前后快照断言承载（见
          ``tests/test_harness_v2_benchmark_v2.py`` 的隔离用例），本方法
          对旧表只做只读计数供快照使用。
        """
        non_v2 = await self._session.scalar(
            select(func.count())
            .select_from(BenchmarkRunV2)
            .where(BenchmarkRunV2.harness_version != HARNESS_VERSION_V2)
        )
        return (non_v2 or 0) == 0

    async def count_legacy_runs(self) -> int:
        """只读计数旧表 ``benchmark_runs``（测试隔离断言的快照原语）。

        本类对旧表**零写**；这是整个模块唯一触碰旧表的语句，且为
        ``SELECT count(*)``。
        """
        total = await self._session.scalar(select(func.count()).select_from(BenchmarkRun))
        return int(total or 0)

    # ------------------------------------------------------------------ helpers

    async def _record(self, run_uid: str) -> BenchmarkRunV2 | None:
        return await self._session.scalar(
            select(BenchmarkRunV2).where(BenchmarkRunV2.run_uid == run_uid)
        )

    @staticmethod
    def _to_dict(record: BenchmarkRunV2) -> dict[str, Any]:
        """v2 行的 dict 视图（``created_at`` 原样）。"""
        return {
            "id": record.id,
            "run_uid": record.run_uid,
            "harness_version": record.harness_version,
            "agent_mode": record.agent_mode,
            "preset": record.preset,
            "spec_id": record.spec_id,
            "spec_hash": record.spec_hash,
            "snapshot_id": record.snapshot_id,
            "policy_id": record.policy_id,
            "case_id": record.case_id,
            "arm": record.arm,
            "mrr": record.mrr,
            "top1": record.top1,
            "latency_ms": record.latency_ms,
            "metrics": record.metrics,
            "notes": record.notes,
            "created_at": record.created_at,
        }


def _metric(metrics: dict[str, float], key: str) -> float | None:
    """从 metrics 取物化指标：键缺失存 ``None``，存在则原值（含 0.0）。"""
    value = metrics.get(key)
    if value is None:
        return None
    return float(value)
