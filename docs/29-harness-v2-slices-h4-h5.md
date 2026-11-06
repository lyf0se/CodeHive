# 29 · Harness v2 切片合订（四）· H4–H5

> 状态：**合订归档** · 2026-11-06 · 只做合并，不改正文
> 覆盖：本文档由原 `docs/51`–`docs/58` 共 8 份逐刀切片文档合并而成。
> **本文档由原 docs/51–docs/58 合并**（原文件已归档删除，正文与验证证据逐字保留在本文件各小节内）。
> 原编号定位：原文中的 `docs/NN` 交叉引用（如「见 docs/30 §8」）**保持原样、未按新编号改写**；请先用下方映射表把原编号定位到本文档的对应小节，再在该小节内按原 `§N` 找段落。
> 合集主题：benchmark v2 分表、apply_patch 写类工具审批编排与写链 e2e、/api/v2 命令面、RunDetailPage trajectory 面板、AiPanel 拆 seats、ModelMessageProjection、run recorder 生产接线

## 合订说明与原文映射

- 「本文件小节」列按本文 `## 原 docs/…` 小节的出现顺序编号（§1 = 首个小节），与原文编号升序一一对应。
- 原文正文中以 `# ` 开头的行均位于代码围栏内，属 shell / Python 注释，不是文档标题。
- 原文指向旧文件名的相对链接（如 `26-harness-v2-h0-contract-freeze.md`）随原文件删除而失效；请用下表定位，不要按链接跳转。
- 原文的「状态」「明确未完成 / 已知限制」等自我限定表述一律保留，不因合订而上调。

| 原编号 | 本文件小节 | 原标题 |
|---|---|---|
| `docs/51` | §1 | Harness v2 · H7 第二刀：benchmark v2 分表记录（harness_version=v2） |
| `docs/52` | §2 | Harness v2 · H3 收口 2：apply_patch 写类工具接入审批编排（PatchOverlay + ApprovalStore + ApplyGate） |
| `docs/53` | §3 | Harness v2 — `/api/v2` 初刀：只读查询 + 审批决定 + run 状态写端点（最小写面） |
| `docs/54` | §4 | Harness v2 H5 第一刀 ①：RunDetailPage 的 Trajectory 只读面板（前端消费 projection） |
| `docs/55` | §5 | Harness v2 — H3 写链端到端闭环证据（BUILTIN_SCHEMAS + /api/v2 decide 连通验证） |
| `docs/56` | §6 | Harness v2 H5 第三刀 ③：AiPanel 拆 seats（纯重构，props-only） |
| `docs/57` | §7 | Harness v2 H2 收口 3：ModelMessageProjection（纯函数 fold） |
| `docs/58` | §8 | Harness v2 H4 生产接线：run 完成后的 RunSpec / RunNode / run ledger 记录 |

---

## 原 docs/51 · Harness v2 · H7 第二刀：benchmark v2 分表记录（harness_version=v2）

状态：**切片完成（不声称 H7 Phase 完成）**。对应 docs/25 §9.2（旧 benchmark CSV 与
`benchmark_runs` 保持不动；v2 结果另以 `harness_version=v2` 隔离）、§11.1 I12
（旧 benchmark 与 v2 benchmark 以 `harness_version` 隔离，不混算）、§11.2
Benchmark 行（v2 单独记录 `harness_version`、`spec_hash`、`snapshot_id`、
`policy_id`）、§12 H7（v1/v2 benchmark 分表；保留旧结果）。

## 1. 交付物

| 文件 | 内容 |
|---|---|
| `backend/app/models/benchmarks_v2.py` | **新建** `BenchmarkRunV2` 表（`benchmark_runs_v2`） |
| `backend/app/models/__init__.py` | **只追加**：+1 import + `__all__` 1 项（`BenchmarkRunV2`） |
| `backend/alembic/versions/c9d4e7a2b8f5_add_benchmark_runs_v2.py` | **新建** revision，`down_revision = 'e5b0c9d2a7f1'`（前一刀 head） |
| `backend/app/harness/benchmark_v2.py` | **新建** v2 结果记录器 `BenchmarkV2Store` + `derive_run_uid` |
| `backend/tests/test_harness_v2_benchmark_v2.py` | **新建** 契约测试（静态契约 / 迁移链 / sqlite / 真实 PG / I12 隔离） |
| `docs/51-harness-v2-benchmark-v2.md` | 本文档 |

## 2. 表 `benchmark_runs_v2`（列清单与隔离语义）

跨方言类型（`Uuid` / `String` / `Float` / `JSON` / `DateTime(timezone=True)`），
**无外键**（v2 行以 `spec_id` / `snapshot_id` / `policy_id` 字符串引用冻结对象）：

| 列 | 类型 | 空 | 说明 |
|---|---|---|---|
| `id` | Uuid PK | 否 | default `new_uuid` |
| `run_uid` | String，**唯一** `uq_benchmark_runs_v2_run_uid` | 否 | `v2-<arm>-<case>-<hash>`，防重跑混入 |
| `harness_version` | String(8) | 否 | 列名锁定 I12；default `"v2"`，写入方仍显式传 `"v2"` |
| `agent_mode` | String(16) | 否 | v1 四臂之一（经 `map_agent_mode` 规范化，`multi`→`fixed`） |
| `preset` | String(16) | 否 | 对应 `RunPreset`（取 `spec.preset.value`） |
| `spec_id` | String | 否 | 冻结 RunSpec 业务键 |
| `spec_hash` | String(64) | 否 | `graph_compiler.spec_hash(spec)` 复算，不信任调用方自报 |
| `snapshot_id` | String | 是 | 缺省回落 `spec.snapshot_id` |
| `policy_id` | String | 是 | 调用方显式提供 |
| `case_id` | String | 否 | benchmark case |
| `arm` | String | 否 | 规范化后的臂名 |
| `mrr` / `top1` / `latency_ms` | Float | 是 | 常用指标物化列（存在则写，缺则 None） |
| `metrics` | JSON | 否 | **原样完整指标 dict**（唯一事实；物化列只是读路径便利） |
| `notes` | String | 是 | 备注 |
| `created_at` | DateTime(tz) | 否 | `CreatedAtMixin`（`server_default=now()`） |

索引：`ix_benchmark_runs_v2_arm (arm, created_at)`、
`ix_benchmark_runs_v2_version (harness_version, created_at)`。

**隔离语义（I12）**：

- 旧表 `benchmark_runs`（`models/benchmark.py`）**零改动、零写入**——隔离靠
  分表承载，不是往旧表加列（旧表没有 `harness_version` 列）；
- v2 表内 `harness_version` 全为 `"v2"`（`verify_isolation` 可执行检查）；
- 旧表「未被新增行」由测试侧只读 `count(benchmark_runs)` 前后快照断言承载
  （`BenchmarkV2Store.count_legacy_runs` 是整个模块唯一触碰旧表的语句，
  且为 `SELECT count(*)`）。

## 3. `benchmark_v2.py` 记录器

- `derive_run_uid(agent_mode, case_id, spec_hash) -> str`：确定性纯函数，
  形状 `v2-<arm>-<case>-<hash>`；arm 走 `map_agent_mode` 规范化（`multi` 与
  `fixed` 同串）；未知 mode 抛 `ValueError`；
- `BenchmarkV2Store(session)`：async 门面，**不 commit**（与 `RunStore` 同
  事务约定，内部 `flush`）；
  - `record_v2_run(...)`：arm/spec preset 不一致抛 `ValueError`；`spec_hash`
    用 `spec_hash(spec)` 复算；`harness_version="v2"` 显式写入；同
    `run_uid` 已存在则返回既有行（**不覆盖**）；并发撞唯一约束后重查既有行；
  - `list_v2_runs(arm=None, limit=100)`：arm 可选过滤（别名等价），按
    `(created_at, run_uid)` 升序，limit 上限 1000；
  - `verify_isolation() -> bool`：v2 表内无任何非 `v2` 的
    `harness_version` 行；
  - `count_legacy_runs() -> int`：旧表只读计数（测试隔离快照原语）。

## 4. 验证记录（原样输出与 exit code）

工作目录 `backend/`；`$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r22-bench-uv-cache'`。

### 命令 1：本刀测试

```text
$ uv run pytest -o addopts="" -rs tests/test_harness_v2_benchmark_v2.py
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 26 items

tests\test_harness_v2_benchmark_v2.py ..........................         [100%]

============================= 26 passed in 0.51s ==============================
EXIT1:0
```

### 命令 2：回归（本刀 + run_tables + presets）

```text
$ uv run pytest -o addopts="" -rs tests/test_harness_v2_benchmark_v2.py tests/test_harness_v2_run_tables.py tests/test_harness_v2_presets.py
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 80 items

tests\test_harness_v2_benchmark_v2.py ..........................         [ 32%]
tests\test_harness_v2_run_tables.py ................                     [ 52%]
tests\test_harness_v2_presets.py ......................................  [100%]

============================= 80 passed in 0.64s ==============================
EXIT2:0
```

### 命令 3：ruff check

```text
$ uv run ruff check app/models/benchmarks_v2.py app/models/__init__.py app/harness/benchmark_v2.py alembic/versions/c9d4e7a2b8f5_add_benchmark_runs_v2.py tests/test_harness_v2_benchmark_v2.py
All checks passed!
EXIT:0
```

### 命令 4：alembic heads + check

```text
$ uv run alembic heads
c9d4e7a2b8f5 (head)
EXIT_HEADS:0
$ uv run alembic check
No new upgrade operations detected.
EXIT_CHECK:0
```

（stderr 另有 alembic 常规 INFO 行：`Context impl PostgresqlImpl.` /
`Will assume transactional DDL.` / autogenerate plugin setup，无异常。）

### 命令 5：git status --short

```text
$ git status --short
 M README.md
 M backend/app/agents/chat_tools.py
 M backend/app/kb/retrieval.py
 M backend/app/main.py
 M backend/app/models/__init__.py
 M backend/app/services/chat/answer.py
 M backend/app/services/chat/prepare.py
 M backend/app/services/chat/stream.py
 M backend/app/services/chat/types.py
 M backend/tests/test_chat_contract.py
 M docs/00-index.md
 M docs/06-multi-agent.md
?? backend/alembic/versions/a7d3f9c1e5b8_add_knowledge_and_command_tables.py
?? backend/alembic/versions/c4e8b2f6a1d9_add_approval_requests.py
?? backend/alembic/versions/c9d4e7a2b8f5_add_benchmark_runs_v2.py
?? backend/alembic/versions/e5b0c9d2a7f1_add_run_and_assembly_tables.py
?? backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py
?? backend/app/api/harness_events.py
?? backend/app/harness/
?? backend/app/models/approval.py
?? backend/app/models/benchmarks_v2.py
?? backend/app/models/knowledge.py
?? backend/app/models/ledger.py
?? backend/app/models/runs.py
?? backend/app/services/chat/ledger_hook.py
?? backend/tests/fixtures/
?? backend/tests/test_harness_v2_approval_store.py
?? backend/tests/test_harness_v2_assembly.py
?? backend/tests/test_harness_v2_benchmark_v2.py
?? backend/tests/test_harness_v2_chat_ledger.py
?? backend/tests/test_harness_v2_chat_ledger_hook.py
?? backend/tests/test_harness_v2_contracts.py
?? backend/tests/test_harness_v2_evidence_adapter.py
?? backend/tests/test_harness_v2_knowledge.py
?? backend/tests/test_harness_v2_knowledge_invariants.py
?? backend/tests/test_harness_v2_knowledge_tables.py
?? backend/tests/test_harness_v2_ledger.py
?? backend/tests/test_harness_v2_ledger_repository.py
?? backend/tests/test_harness_v2_ledger_store.py
?? backend/tests/test_harness_v2_presets.py
?? backend/tests/test_harness_v2_projections.py
?? backend/tests/test_harness_v2_replay_e2e.py
?? backend/tests/test_harness_v2_run_engine.py
?? backend/tests/test_harness_v2_run_governance.py
?? backend/tests/test_harness_v2_run_store.py
?? backend/tests/test_harness_v2_run_tables.py
?? backend/tests/test_harness_v2_sandbox.py
?? backend/tests/test_harness_v2_sse_compat.py
?? backend/tests/test_harness_v2_tool_bridge.py
?? backend/tests/test_harness_v2_tool_pipeline.py
?? docs/25-codehive-harness-v2.md
?? docs/26-harness-v2-h0-contract-freeze.md
?? docs/27-harness-v2-d07-adr-proposal.md
?? docs/28-harness-v2-h1-h2-slices.md
?? docs/29-harness-v2-h2-persistence-slice.md
?? docs/30-harness-v2-h1-invariants-slice.md
?? docs/31-harness-v2-h1-evidence-adapter-slice.md
?? docs/32-harness-v2-knowledge-and-command-tables.md
?? docs/33-harness-v2-ledger-repository.md
?? docs/34-harness-v2-command-inbox-and-chat-ledger.md
?? docs/35-harness-v2-h3-tool-pipeline-slice.md
?? docs/36-harness-v2-follow-page-and-sse-compat.md
?? docs/37-harness-v2-persistent-approval.md
?? docs/38-harness-v2-graph-compiler-and-run-engine.md
?? docs/39-harness-v2-sandbox-and-apply-gate.md
?? docs/40-harness-v2-chat-ledger-hook.md
?? docs/41-harness-v2-h4-governance.md
?? docs/42-harness-v2-preset-mapping.md
?? docs/43-test-hygiene-chat-ledger-cleanup.md
?? docs/44-harness-v2-h5-projections-and-endpoints.md
?? docs/45-harness-v2-assembly-governance.md
?? docs/46-harness-v2-run-and-assembly-tables.md
?? docs/47-harness-v2-replay-and-e2e.md
?? docs/48-harness-v2-run-store.md
EXIT:0
```

**本刀自证**：`git status` 里 `backend/app/models/benchmark.py`（旧表模型）
**不在 diff 列表**——零改动；`backend/app/models/__init__.py` 的 M 仅为本刀
2 行追加（import + `__all__`）。其余 M/?? 条目是共享工作区里此前各刀的
存量变更，本刀未触碰。

## 5. 真实 PG 隔离用例（I12 可执行证据）

`test_legacy_benchmark_runs_count_is_unchanged`：`count(benchmark_runs)` 前快照
→ 经 `record_v2_run` 记录 3 条 v2 行（single/fixed/direct）→ `count` 后快照
不变 → `verify_isolation()` 为 True。旧表本刀零写：模块对旧表的唯一语句是
`SELECT count(*)`（`count_legacy_runs`）。

## 6. 边界（本刀不做）

- 不改 `BenchmarkRun`、benchmark service、CSV 导出、`agents/*`、`services/*`、
  既有 harness 测试、`conftest.py`、`pyproject.toml`、`docs/25`–`50`、前端；
- 不重跑旧 benchmark、不生成 CSV、不建聚合视图；
- **不声称 H7 Phase 完成**——H7 还要求文档口径修订（`02/03/04/05/06/07/08/15/17`
  与 `09` 的 `harness_version` 口径）与 claim 巡检，属后续切片。

---

## 原 docs/52 · Harness v2 · H3 收口 2：apply_patch 写类工具接入审批编排（PatchOverlay + ApprovalStore + ApplyGate）

对应 `docs/25` §4.5（`ApplyGate`：审批后将 patch 写入真实工作区，并写
`workspace/applied` 事件）、§7.2/§7.3（allowed-once、fail-closed、ApplyGate
执行世界）、§11.1 I6/I7（零副作用前置；Apply 只在 human_gate 后）、§12 H3
（821–826）。前置刀：`docs/35`（ToolPipeline）、`docs/37`（持久
`ApprovalStore`）、`docs/39`（`PatchOverlay` / `ApplyGate`）、`docs/50`
（`search_code` 只读桥接模式）。

**校正说明**：任务假设 `chat_tools.py` 已有写类分支（`apply_patch` 或
`write_file`）。以代码为准的核实结果：**两者都不存在**——`BUILTIN_SCHEMAS`
里全部是只读/记忆类工具，`run_builtin` 没有任何写文件分支。因此本刀的
chat_tools 改动是**新增** `apply_patch` 分支（而非改写既有分支），行为完全按
任务书第 2 条设计：先评估 effect（`needs_approval=True`）→ 无已决定审批时
不落盘、返回待审批形状。

## 1. 交付物

| 文件 | 动作 | 说明 |
|---|---|---|
| `backend/app/harness/write_gate_bridge.py` | 新建 | effect/policy 构造、幂等审批登记、fail-closed 落盘、`workspace/applied` 事件、pipeline 全链 |
| `backend/app/agents/chat_tools.py` | 最小改动 | 新增 `apply_patch` 分支：patch 进内存 overlay → pipeline guard → 无决定返回待审批形状；模块 docstring 与 2 行 import |
| `backend/tests/test_harness_v2_write_gate.py` | 新建 | 11 个用例：guard fail-closed、审批幂等、未批准/拒绝零副作用、allowed-once 真实落盘 + ledger 事件、pipeline 全链、chat_tools 待审批形状 |
| `docs/52-harness-v2-write-gate-bridge.md` | 新建 | 本文档 |

**未触碰**：`tool_pipeline.py`、`sandbox.py`、`approval_store.py`、
`chat_tool_bridge.py`、`contracts.py`、`services/chat/*`、`models/*`、
`alembic/*`、前端、`conftest.py`、`pyproject.toml`、`docs/25`–`51`、
`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`。

## 2. 写链语义：pending → decided → applied

```text
run_apply_patch_via_pipeline(patch_text, overlay, workspace_root, call_id, ...)
  ├─ overlay.apply_patch(patch_text)      # 纯内存（I7）；格式/冲突/越界在此拒绝
  ├─ ToolCall(tool="apply_patch", effect=写类, policy=ask, approval=decision?)
  └─ ToolPipeline.run
       pre → guard → (approval) → execute → post → settled
```

| 阶段 | 触发条件 | 真实工作区 | 审批行（`approval_requests`） | ledger |
|---|---|---|---|---|
| **pending** | 无 `ApprovalDecision`（chat 分支常态） | **0 写**（guard R3 `approval_unavailable` → `needs_approval` 终态，executor 不被调用） | `request_apply_approval` → `store.ask` 幂等插入 pending 行（`request_id` 由 `call_id` 确定性派生，重投递不重复建行） | 无 |
| **decided** | 外部流程（后续 `/api/v2` 刀）调用 `store.decide` | **仍 0 写**（decide 本身不产生任何副作用） | 行变 `decided` + outcome；`is_executable` 仅 `allowed-once` 为 True | 无 |
| **applied** | `execute_approved_apply(store, decision, overlay, workspace_root, human_gate_passed=True)` | 先 `store.is_executable` 复核（fail-closed 二次校验，False 抛 `ApplyRejectedError` 且一字节不写）→ `ApplyGate.apply`（非 allowed-once / human_gate 未过 / 路径越界都在写盘前拒绝；写入失败尽力回滚）真实落盘 | 行保持 `decided` | `type="workspace/applied"` 事件写入**独立 stream**（`LedgerStore.append`，seq 取 `latest_seq+1`；只 flush 不 commit，事务边界由调用方控制） |

### 2.1 effect / policy 分类

`apply_patch_tool_effect()`：`read_only=False`、
`side_effect_scope=workspace`、`needs_approval=True`、`network=none`
（patch 解析与落盘都是本地文件操作）、`executable=False`、
`enforcement=not_applicable`（不启动进程，路径越界由 `ApplyGate` 的 host
path guard 负责）。

`apply_patch_execution_policy()`：`policy_id="policy-chat-apply-patch"`、
`profile=workspace_write`（契约硬约束：必须 `approval=ask`、不得
`enforcement=partial`，故 `enforcement=full`）、`write_roots` 覆盖工作区、
`exec_allowlist` 为空。

### 2.2 `workspace/applied` 事件 payload

只含三个键，**不塞文件内容**（docs/25 §6.1：大对象走 hash 引用）：

- `change_id`：调用方提供或 `change-<uuid4>`；
- `paths`：排序后的 applied 相对路径列表；
- `content_hash`：对 `{路径: sha256(内容)}` 再做一次 sha256 的确定性指纹（64 hex）。

### 2.3 wire 形状变化（有意为之，测试已锁）

`run_builtin("apply_patch")` 是**新增分支**，无"原返回形状"可保持。无决定时
返回待审批形状，字段集合固定为（`test_run_builtin_apply_patch_returns_pending_shape_without_writing` 锁定）：

```json
{
  "ok": false,
  "pending_approval": true,
  "request_id": "approval-apply_patch-tool-call-<12hex>",
  "tool": "apply_patch",
  "paths": ["existing.txt", "notes/new.txt"],
  "error": "approval_unavailable: ..."
}
```

patch 为空 → `{"ok": false, "error": "patch is required"}`；patch 格式不支持
/ 与 base 冲突 / 越界 → `{"ok": false, "error": "patch rejected: ..."}`。
`pending_approval` 是新增键：`tool_message_content` 对模型可见，告知模型该次
写入需要人批准（与 SSE 的 `approval` 事件语义一致，docs/25 §8.3 兼容层）。

## 3. 测试与不变量证明

`backend/tests/test_harness_v2_write_gate.py`（11 用例；真实 PG + `tmp_path`，
唯一 id 清理；零副作用断言一律用**真实文件内容对比**或**落盘计数器**证明）：

1. **effect/policy + guard R3**：字段逐一断言；`evaluate_effect` 对无审批写
   操作 → `allowed=False`、`needs_approval=True`、`failure_kind=approval_unavailable`；
   pipeline 层用计数 `apply_fn` 证明 guard 拒绝时落盘 0 次，且 `existing.txt`
   内容逐字未变、新目录不存在。
2. **审批幂等**：同一 `call_id` 两次 `request_apply_approval` → 同一行视图、
   stream 内恰好 1 行（重投递不覆盖 payload）。
3. **未批准拒绝**：只 ask 不 decide → `is_executable=False` →
   `ApplyRejectedError`，内容对比证明工作区未变。
4. **拒绝后拒绝**：`decide(rejected)` → 仍拒、0 写。
5. **allowed-once + human_gate**：`execute_approved_apply` 真实写入
   `existing.txt`（整文件替换）与 `notes/new.txt`（新建目录 + 文件）；
   `workspace/applied` 事件写入独立 stream，可 `LedgerEvent.model_validate`
   JSON 往返校验，payload 键集合固定、`content_hash` 为 64 hex、正文不出现在
   事件 JSON 中。
6. **pipeline 全链**：无决定 → `needs_approval` + executor 0 次；decide
   allowed-once 后 → `completed`、`stages == ("pre","guard","approval",
   "execute","post","settled")`、executor 恰好 1 次、落盘内容正确。对照组：
   rejected 决定 → `denied`（R4 `approval_rejected`）+ executor 0 次。
7. **chat_tools 集成**：`run_builtin("apply_patch")` 无审批 → 待审批形状
   （字段集合锁定）+ 真实文件系统未变；空 patch / 不支持格式 / `Add File`
   冲突各自的 fail-closed 错误形状。

关于任务书测试 6 的表述校正：「无审批 → denied」按实际 guard 语义是
`needs_approval` 终态（R3 ASK+None → `_deny(..., needs_approval=True)`）；
`denied` 是 rejected 决定的终态（R4）。两类拒绝的 executor 调用次数都为 0，
测试分别覆盖。

**明确未做**（后续刀）：审批 decide 端点 / 审批 UI；`apply_patch` 加入
`BUILTIN_SCHEMAS`（模型可见工具列表是产品行为变化，与 decide 端点同属
`/api/v2` 刀，本刀 chat 分支只提供 run_builtin 分支与服务函数）；落盘成功后的
索引增量 / 新快照触发（docs/25 §4.5 后半句）；`write_file` / `run_tests` /
`!command` / Hooks / MCP 收编。**不声称 H3 Phase 完成。**

## 4. 验证命令与原样输出

（实际执行目录为 `backend/`，故命令中的 `backend/` 前缀省略；`uv run` 前按环境约定设置 `$env:UV_CACHE_DIR`。）

### 命令 1：`uv run pytest -o addopts="" -rs tests/test_harness_v2_write_gate.py`

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 11 items

tests\test_harness_v2_write_gate.py ...........                          [100%]

============================= 11 passed in 0.77s ==============================
```

（exit code 0）

### 命令 2（回归）：`uv run pytest -o addopts="" -rs tests/test_harness_v2_write_gate.py tests/test_harness_v2_tool_bridge.py tests/test_harness_v2_sandbox.py tests/test_harness_v2_approval_store.py tests/test_chat_tools.py`

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 74 items

tests\test_harness_v2_write_gate.py ...........                          [ 14%]
tests\test_harness_v2_tool_bridge.py ..........                          [ 28%]
tests\test_harness_v2_sandbox.py ...............................         [ 70%]
tests\test_harness_v2_approval_store.py ............                     [ 86%]
tests\test_chat_tools.py ..........                                      [100%]

============================= 74 passed in 2.56s ==============================
```

（exit code 0）

### 命令 3：`uv run ruff check app/harness/write_gate_bridge.py app/agents/chat_tools.py tests/test_harness_v2_write_gate.py`

```text
All checks passed!
```

（exit code 0）

### 命令 4：`git status --short`

```text
 M README.md
 M backend/app/agents/chat_tools.py
 M backend/app/kb/retrieval.py
 M backend/app/main.py
 M backend/app/models/__init__.py
 M backend/app/services/chat/answer.py
 M backend/app/services/chat/prepare.py
 M backend/app/services/chat/stream.py
 M backend/app/services/chat/types.py
 M backend/tests/test_chat_contract.py
 M docs/00-index.md
 M docs/06-multi-agent.md
 M frontend/src/features/runs/RunDetailPage.tsx
 M frontend/src/lib/api.ts
 M frontend/src/lib/types.ts
?? backend/alembic/versions/...（其余为共享工作区中其它刀的既有未跟踪文件，略）
?? backend/tests/test_harness_v2_write_gate.py
?? docs/53-harness-v2-api-v2-commands.md
?? frontend/src/features/runs/TrajectoryPanel.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.tsx
```

说明：工作区是共享的，`git status` 里有大量本刀之外的改动（其它 H 阶段刀的
产物；`backend/app/harness/` 整目录、`docs/25`–`52` 均为未跟踪）。本刀自身的
足迹只有：

- 新建 `backend/app/harness/write_gate_bridge.py`（位于未跟踪的 `backend/app/harness/` 目录内）
- 修改 `backend/app/agents/chat_tools.py`（`apply_patch` 分支 + 2 行 import + docstring）
- 新建 `backend/tests/test_harness_v2_write_gate.py`
- 新建 `docs/52-harness-v2-write-gate-bridge.md`

本刀未执行任何 git 写操作，未删除任何文件。

## 5. 自审与边界

- **零副作用是否用内容对比证明**：是。用例 1/3/4/6 第一段/7 都在
  `execute_approved_apply` 或 pipeline 拒绝后逐字读取 `existing.txt` 对比原
  内容，并断言新目录/文件不存在；pipeline 层另有计数 `apply_fn.calls == []`
  证明 executor 0 次调用，而不是只看 `side_effects_applied` 字段。
- **`workspace/applied` 是否真实写入**：是。用例 5 经 `LedgerStore.append`
  写入真实 PG `ledger_events` 表（测试内 commit），再 `window` 读回并用
  `LedgerEvent.model_validate` 做 JSON 往返校验；事件写入独立 stream，事务
  由调用方控制（桥内只 flush 不 commit）。
- **是否越界**：未改任何禁改文件；未实现 decide 端点 / UI；未把
  `apply_patch` 暴露进 `BUILTIN_SCHEMAS`；未触发索引增量；未执行 git 写操作。
- **`apply_patch` 实际函数名校正**：`chat_tools.py` 原本**没有**任何写类
  工具（无 `apply_patch`、无 `write_file`），本刀按任务书语义新增
  `apply_patch` 分支；落盘动作在 chat 分支中不存在，只能由外部决定流程经
  `execute_approved_apply` 完成。

---

## 原 docs/53 · Harness v2 — `/api/v2` 初刀：只读查询 + 审批决定 + run 状态写端点（最小写面）

> 证据前缀：`CH:` = 本仓库；`docs/25` = `CH:docs/25-codehive-harness-v2.md`。
> 状态：本切片完成；**不声称 H2/H4 Phase 完成**（见 §5）。

## 1. 范围与定位

docs/25 §8.3 把 v2 命令面定成「command → idempotency → event → projection」。
本刀把这条链路的第一段 HTTP 面落地，全部写路径经 `command_inbox` 幂等收件箱
（docs/25 §9.1「重投递不得二次执行」），只读路径直接读表，不做投影重放。

新增文件：

- `CH:backend/app/api/harness_commands.py` — `APIRouter(prefix="/api/v2", tags=["harness-v2"])`；
- `CH:backend/tests/test_harness_v2_api_commands.py` — 真实 PG + `httpx.ASGITransport` 用例；
- `CH:backend/app/main.py` 只追加接线（import + `app.include_router(harness_commands.router)`）。

## 2. 端点与幂等语义

### 2.1 端点表

| 端点 | 方法 | 语义 | 写面 |
|---|---|---|---|
| `/api/v2/commands` | POST | 幂等命令入口：查既有 → `CommandInboxStore.submit` → 按 kind 分派 → `mark` | inbox + ledger |
| `/api/v2/approvals?stream_id=...&limit=` | GET | `ApprovalStore.list_pending`（只返回 pending） | 无 |
| `/api/v2/runs/{run_id}/nodes` | GET | 直接 select `RunNodeRecord`，按 `updated_at` 降序；未知 run 返回合法空帧（不 404） | 无 |

`POST /commands` 请求体：`{"command_id","kind","session_id","payload"}`（`extra=forbid`，
多余字段 422）。返回 `{"command_id","status","deduplicated","result"}`。

### 2.2 kind 白名单与 lead 裁决

**lead 裁决（本刀生效）**：`kind="chat.turn"` **不做分派**。`/chat` 的 hook 已在
SSE 摄入刀（docs/49）接入 ledger 写入，这里再走 `ChatLedgerService.record_turn`
会对同一轮问答**双写** ledger。因此白名单只收两个 kind：

| kind | 分派 | 副作用 |
|---|---|---|
| `approval.decide` | `ApprovalStore.decide` + ledger 追加 `approval/decided`（session 流） | 决定行 + 1 条事件 |
| `run.cancel` | 只做事件登记：ledger 追加 `run/cancelled`（`run_id` 流，RUN kind） | 1 条事件 |
| 其它（含 `chat.turn`） | `mark(status="rejected", result={"error": "unsupported kind"})` | 无 |

白名单外 kind 返回 **200**（命令已受理、结果为拒绝）；422 只保留给请求体 /
payload 契约错误。`outcome="unavailable"` 不开放给 HTTP 决定（那是超时路径的
专用 outcome，fail-closed 语义见 `ApprovalStore`）。

### 2.3 幂等语义与 HTTP 错误表

- 任何既有 inbox 行（`pending` / `completed` / `rejected`）→ `deduplicated=true`，
  原样返回既有 `status` + `result`，**不重复执行**。`pending` 行（上次 mark 前崩溃）
  保守不重放——宁可卡在 pending，不冒双写风险；跨进程重放留后续刀。
- 实现顺序是**先 `inbox.get` 再 `submit`**：`submit` 对「新插入」与「既有 pending」
  都返回 `"pending"`，单靠返回值无法区分，会把崩溃残留行二次执行（本刀开发中
  真实踩过并由此修正，见测试 `test_duplicate_pending_command_is_not_reexecuted`）。
- 已知边界：两个并发请求同时通过 get 检查的竞态由 `submit` 唯一约束兜底，但
  并发方回读到 pending 行仍会二次分派；本刀按「单进程串行分派」假设处理，
  多 worker 互斥留后续刀。

| 情形 | HTTP | inbox status |
|---|---|---|
| 新命令、分派成功 | 200 | completed |
| 新命令、kind 不在白名单 | 200 | rejected（`unsupported kind`） |
| 重复 `command_id` | 200 | 既有 status（不改动） |
| payload 缺字段 / outcome 非法 | 422 | rejected |
| 未知 `request_id` | 404 | rejected |
| 审批已 decided（重复决定，`ValueError` 翻译） | 409 | rejected |
| 未预期异常 | 500 | rejected |

所有失败路径先 `mark(rejected)` 并 commit 再抛 HTTP 错误，inbox 与响应一致。

### 2.4 事件形状约定

- `approval/decided`：`event_id = "approval/decided:{request_id}"`（request 全局
  唯一且只能决定一次，事件 id 天然唯一）；`decided_seq` 取该 stream 的
  `latest_seq + 1`，与事件的 seq 相同——决定行直接指向 stream 里的对应事件，
  可回放对账；actor=human、stream_kind=session、`causation_id=command_id`。
- `run/cancelled`：`event_id = "run/cancelled:{run_id}:{command_id}"`；actor=system、
  stream_kind=run；payload `{"run_id","reason","source":"api_v2"}`。不同命令对
  同一 run 的取消各自成行（审计链），同一命令经 inbox 去重。
- 两类事件的 `workspace_id` 取 payload 的 `workspace_id`，缺省兜底
  `"workspace-unknown"`（`LedgerEvent.workspace_id` 是必填 Identifier）。

### 2.5 `run.cancel` 的边界（如实标注）

engine 内 cancel 是进程内对象；本端点**只做事件登记**，不与任何运行中的
`RunEngineCore` 通信。跨进程级联 cancel（child / pending approval / LLM stream /
Docker，docs/25 §10.3）留后续刀。**不声称 H4 的 cancel cascade 完成。**

## 3. 认证与接线

- 认证沿用全局 `require_api_token` 中间件（`API_TOKEN` 非空时所有 `/api` 路径
  需带 token），不新增授权面、不做 workspace 级授权。
- `main.py` 接线与 harness_events 刀相同：import 行并入 + 一行
  `app.include_router(harness_commands.router)`。
- 事务：路由内显式 `await db.commit()`（`get_db` 不 commit，与 `app/api` 其它
  写端点一致）；`CommandInboxStore` / `ApprovalStore` / `LedgerStore` 均只 flush。

## 4. 验证（原样输出与 exit code）

### 4.1 命令 1：新增测试

```text
$ uv run pytest -o addopts="" -rs tests/test_harness_v2_api_commands.py
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 11 items

tests\test_harness_v2_api_commands.py ...........                        [100%]

============================= 11 passed in 1.42s ==============================
[exit code: 0]
```

（首次运行 10 passed 1 failed：暴露了 §2.3 的 pending 行误重放缺陷，修正为先
get 后 submit 后全绿——缺陷与修正均已记录。）

### 4.2 命令 2：回归

```text
$ uv run pytest -o addopts="" -rs tests/test_harness_v2_api_commands.py tests/test_harness_v2_sse_compat.py tests/test_harness_v2_projections.py tests/test_harness_v2_approval_store.py
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 59 items

tests\test_harness_v2_api_commands.py ...........                        [ 18%]
tests\test_harness_v2_sse_compat.py ......................               [ 55%]
tests\test_harness_v2_projections.py ..............                      [ 79%]
tests\test_harness_v2_approval_store.py ............                     [100%]

============================= 59 passed in 2.81s ==============================
[exit code: 0]
```

### 4.3 命令 3：ruff

```text
$ uv run ruff check app/api/harness_commands.py app/main.py tests/test_harness_v2_api_commands.py
All checks passed!
[exit code: 0]
```

### 4.4 命令 4：`git status --short`

工作区含大量其它子代理/前序刀的未提交改动（README、services/chat/*、docs/25–51、
既有 harness 测试等），本刀只新增/修改以下三项，未触碰其它文件、未做任何 git 写
操作（完整原样输出已随报告提交给 lead）：

```text
 M backend/app/main.py
?? backend/app/api/harness_commands.py
?? backend/tests/test_harness_v2_api_commands.py
```

## 5. 明确不做（与后续）

- 不做 `chat.turn` 命令分派（lead 裁决，避免与 `/chat` hook 双写，§2.2）；
- 不做跨进程 engine cancel（§2.5）；
- 不做 workspace 级授权、不做多 worker 命令互斥（§2.3 已知边界）；
- 不改 `harness_events.py` / `chat.py` / `services/*` / `agents/*` / `harness/*`
  各模块（只 import）/ `models/*` / `alembic/*` / 前端 / `conftest.py`；
- **不声称 H2/H4 Phase 完成**：本刀只是 v2 命令面的第一段 HTTP 写面。

---

## 原 docs/54 · Harness v2 H5 第一刀 ①：RunDetailPage 的 Trajectory 只读面板（前端消费 projection）

状态：**DONE_WITH_CONCERNS**（功能与验证全部完成；有一处环境副作用需 lead 知悉，见 §5）。

## 1. 范围

本刀只做一件事：在 `frontend/src/features/runs/RunDetailPage.tsx` 挂载一个**只读**
的 Harness v2 轨迹面板，消费后端
`GET /api/harness/streams/{stream_id}/projection/trajectory`（`backend/app/api/harness_events.py`
的 `read_projection`，target 白名单 `chat` / `trajectory` / `session-list`）。
后端**零改动**；`vite.config.ts` / `package.json` 零改动；未新增任何依赖
（react-query v5 + 现有 UI 原语足够）。

明确不做（与任务书一致）：AiPanel 拆 seats、替换既有 4s/1.8s 轮询、follow 消费、
SessionClient、`useChatSession` 任何触碰、`docs/25`–`docs/53` / `README.md` /
`docs/00-index.md` / `docs/06-multi-agent.md` 任何改动。**不声称 H5 Phase 完成**。

## 2. 空态语义与「生产未接线」事实（如实标注）

- 后端事实（binding）：`run` 流的 `stream_id == run_id`（`run_engine.py:1383`）；
  但**生产路径尚未把 RunEngineCore 接进 orchestrator**——现有 run 的 ledger 流为空，
  `trajectory` projection 返回空 state（`status: null`、`nodes: {}`、`last_seq: 0`）。
- 因此本刀的空态是**合法状态而非错误**：面板显示
  「Harness v2 运行轨迹暂无事件（引擎接线后填充）」（`TrajectoryPanel.tsx:48`，
  空态分支 `:93-101`），
  不崩、不渲染错误横幅、不误报失败。`state === null`（查询失败/未就绪）同样
  走空态分支，保证网络异常时也不白屏。
- **面板就绪、数据待 engine 接线后填充**——接线完成后无需再改前端，节点表、
  settlement 摘要与 `last_seq` 会自动出现。

## 3. 组件设计（props-only）

`TrajectoryPanel` 是 **props-only** 组件，满足 docs/25「组件 props-only」要求：

```tsx
<TrajectoryPanel
  state={trajectory.data?.state ?? null}   // TrajectoryProjectionState | null
  lastSeq={trajectory.data?.last_seq ?? 0} // 响应 envelope 的 last_seq
  isLoading={trajectory.isLoading}         // 父级 useQuery 的加载态
/>
```

- 组件自身**不发任何请求**；数据获取在父级 `RunDetailPage` 的
  `useQuery(["trajectory", runId])` 中完成（`RunDetailPage.tsx:99-107`）。
- 渲染内容：run status 徽章（`running/completed/failed/cancelled/superseded/needs_human`）、
  nodes 表（`node_id / status / attempts / finished_seq / error`）、settlement
  摘要（折叠 `<details>`，剥离 `_seq` 锚点单独展示）、`last_seq`。
- 类型按 `backend/app/harness/projections.py` 的 `trajectory_fold` 真实产出定义
  （`types.ts:383-413`），并对旧 schema 快照缺字段做了防御（`state?.nodes ?? {}`）。
- 轮询选择说明：`refetchInterval` 对齐既有 run 轮询的 **1800ms**，并在投影进入
  终态（`completed/failed/cancelled/superseded/needs_human`）后停止轮询
  （`RunDetailPage.tsx:103-106`）。既有 run/diff/tests 查询、mutation、路由、
  store 一律未动。

文案说明：面板文案用字面量而非 i18n key——本刀交付物限定文件清单，不越界改
`src/i18n/messages.ts`；后续接线切片可一并补 key。

## 4. 验证（原样命令、输出与 exit code）

> 本机 PATH 无 pnpm，使用 DSH 运行时自带的 pnpm（`...dependencies\pnpm\bin\pnpm.mjs`），
> 等价于 `pnpm run typecheck` / `pnpm test`。

### 命令 1：`pnpm run typecheck`

```text
$ tsc --noEmit
（无错误输出）
EXIT=0
```

exit code **0**（伴随 pnpm 的 `ERR_PNPM_IGNORED_BUILDS: esbuild@0.28.2` 警告，
esbuild 的 postinstall 未跑但 tsc/vitest 均正常工作，见 §5）。

### 命令 2：`pnpm test`（vitest run 全量）

```text
 ✓ src/features/chat/conversationBridge.test.ts (1 test) 5ms
 ✓ src/components/code/FileTree.test.ts (2 tests) 4ms

 Test Files  25 passed (25)
      Tests  88 passed (88)
   Start at  01:10:24
   Duration  5.96s (environment 64%, setup 17%, tests 9%, import 6%, transform 3%, worker 1%)
```

exit code **0**，汇总行 `Tests 88 passed (88)`（含本刀新增 7 例，先 2 例断言写法
失败、修正后通过）。

### 命令 3：`git status --short -- frontend docs/54-harness-v2-h5-frontend-trajectory.md`

```text
 M frontend/src/features/runs/RunDetailPage.tsx
 M frontend/src/lib/api.ts
 M frontend/src/lib/types.ts
?? frontend/pnpm-lock.yaml
?? frontend/src/features/runs/TrajectoryPanel.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.tsx
```

`frontend/pnpm-lock.yaml` 是验证时 pnpm 自动 install 产生的**非预期新文件**
（见 §5），本刀源码改动只有上述 3 改 2 新。

## 5. 环境副作用（concern，需 lead 知悉）

首次执行 `pnpm run typecheck` 时，pnpm 的 `verifyDepsBeforeRun` 检测到
`node_modules` 由**其它包管理器**（npm，`package-lock.json` 在库）安装，自动执行了
install：把原 npm 安装的包移入 `frontend/node_modules/.ignored/`（未删除，可回滚），
并按 `package.json` 重装了 454 个包（pnpm 布局），同时生成 `frontend/pnpm-lock.yaml`。
影响与处置：

- `node_modules` 现为 pnpm 布局且与 `package.json` 同步；typecheck / vitest 验证
  全部通过。若团队继续用 npm，可 `rm -rf frontend/node_modules && npm ci` 完整还原
  （原包在 `.ignored` 里也有一份快照）；`pnpm-lock.yaml` 可按需保留或删除。
- esbuild 的 postinstall 被 pnpm 忽略（`ERR_PNPM_IGNORED_BUILDS`），未影响本刀
  验证；若后续 `vite build` 报 esbuild 二进制问题，`pnpm approve-builds` 一次即可。
- 本刀未做任何 git 写操作、未删除任何既有文件。

## 6. 文件清单（`文件:行号`）

改动（3）：

- `frontend/src/lib/types.ts:379-413`：新增 `HarnessProjectionTarget`、
  `TrajectoryProjectionNode`、`TrajectoryProjectionState`、
  `HarnessProjectionResponse`（state: unknown，具体投影用子接口窄化）、
  `TrajectoryProjectionResponse`。
- `frontend/src/lib/api.ts:843-857`：api 对象新增只读方法 `harnessProjection`，
  签名 `(streamId: string, target: "chat"|"trajectory"|"session-list")`，走既有
  `request()`（token 注入、超时、401 重试、ApiError 均复用）；`"trajectory"` 重载
  返回精确的 `TrajectoryProjectionResponse`，其余 target 返回通用 envelope。
- `frontend/src/features/runs/RunDetailPage.tsx:34-37`（import + 终态白名单常量）、
  `:94-107`（trajectory useQuery）、`:319-323`（挂载 `<TrajectoryPanel>` 于
  AgentFlow 之后）。

新建（2）：

- `frontend/src/features/runs/TrajectoryPanel.tsx`（全文，173 行）：props-only
  面板；空态判定 `:61`、空态分支 `:93-101`；节点表 `:108-153`；settlement 摘要
  `:156-170`。
- `frontend/src/features/runs/TrajectoryPanel.test.tsx`（全文，130 行）：7 个
  Vitest 用例——空态（state 空对象 / state 为 null）、isLoading 骨架、completed
  （徽章+节点表+settlement）、attempts 计数（×1/×2）、failed（error 文本显示）、
  needs_human（徽章+escalation 错误）。

新建文档（1）：

- `docs/54-harness-v2-h5-frontend-trajectory.md`（本文件）。

## 7. 明确未完成

- 生产数据仍为空态：RunEngineCore → orchestrator 接线不在本刀，接线后本面板
  无需改动即可显示真实轨迹。
- e2e mock 路由补充（`page.route("**/api/harness/**")`）**未做**：本刀组件测试
  已覆盖渲染分支，e2e 待 engine 接线、有真实数据语义可断言时再补，避免 mock
  出后端尚未产生的形状。
- `RunDetailPage` 的 query mock 集成测试（任务书可选项）未做：页面级 mock 需要
  router + i18n + 5 个 query 的全套 stub，性价比低，组件级测试已覆盖注入路径。
- i18n key 未入 `messages.ts`（原因见 §3）。
- 未声称 H5 Phase 完成；H5 其余刀（follow 消费、SessionClient 等）未动。

---

## 原 docs/55 · Harness v2 — H3 写链端到端闭环证据（BUILTIN_SCHEMAS + /api/v2 decide 连通验证）

> 证据前缀：`CH:` = 本仓库；`docs/25` = `CH:docs/25-codehive-harness-v2.md`。
> 状态：本刀完成；措辞保守——本文只声称「**H3 写链闭环证据补齐**」，
> **不声称 H3 Phase 完成**（未完成项见 §5）。
> 前置刀：`docs/52`（write_gate_bridge，§5 明确「apply_patch 未入
> BUILTIN_SCHEMAS」的原因是等 decide 端点就绪）、`docs/53`（`/api/v2`
> `approval.decide` 端点已验收）。lead 裁决（本刀生效）：闭环条件成立，
> 把 `apply_patch` 加入 `BUILTIN_SCHEMAS` 并用端到端测试证明全链连通。

## 1. 交付物

| 文件 | 动作 | 说明 |
|---|---|---|
| `CH:backend/app/agents/chat_tools.py` | 改 | `apply_patch` 加入 `BUILTIN_SCHEMAS`（`run_builtin` 分支逻辑不变，仍是 docs/52 的待审批形状） |
| `CH:backend/tests/test_harness_v2_write_chain_e2e.py` | 新建 | 端到端闭环用例：真实 PG + `tmp_path` + ASGI 客户端 |
| `CH:backend/tests/test_chat_tools.py` | 改 | 新增 1 条「apply_patch 已在 BUILTIN_SCHEMAS」防回归断言 |
| `CH:docs/55-harness-v2-write-chain-e2e.md` | 新建 | 本文档 |

**未触碰**：`write_gate_bridge.py`、`harness_commands.py`、`tool_pipeline.py`、
`sandbox.py`、`services/chat/*`、`models/*`、`alembic/*`、前端、
`conftest.py`、`pyproject.toml`、`docs/25`–`54`、`README.md`、
`docs/00-index.md`、`docs/06-multi-agent.md`。未做任何 git 写操作、未删除
任何文件。

## 2. 闭环图（模型 → pending → decide → applied → 事件）

```text
模型（apply_patch 已在 BUILTIN_SCHEMAS，description 声明需人工批准）
  │  run_builtin("apply_patch", {"patch": ...})          [chat_tools.py 分支不变]
  ▼
PatchOverlay.apply_patch（纯内存解析，I7：格式/冲突/越界在此拒绝，不碰磁盘）
  │  run_apply_patch_via_pipeline → ToolPipeline pre→guard
  ▼
guard 无 ApprovalDecision → R3 fail-closed → needs_approval 终态（executor 0 次）
  │  wire：{ok:false, pending_approval:true, request_id, tool, paths, error}
  ▼
编排侧 request_apply_approval（request_id 由 call_id 确定性派生，幂等登记）
  │  ApprovalStore.ask → approval_requests 一行 pending（policy-chat-apply-patch）
  ▼
人工决定：POST /api/v2/commands {kind:"approval.decide", outcome:"allowed-once"}
  │  CommandInbox（幂等）→ ApprovalStore.decide（一次性）→ ledger 追加
  │  type="approval/decided" 事件（decided_seq = latest_seq+1，与事件 seq 相同）
  ▼
execute_approved_apply（store.is_executable 二次复核，fail-closed）
  │  ApplyGate.apply（零副作用前置：非 allowed-once / human_gate 未过 / 越界
  │  都在写盘前拒绝；失败尽力回滚）→ 真实落盘
  ▼
ledger 独立 stream 追加 type="workspace/applied" 事件
  │  payload 只含 {change_id, paths, content_hash}，不塞文件内容
  ▼
重放同 command_id → inbox deduplicated=true，无第二次 decide / 落盘 / 事件
```

### 2.1 wire 形状（本刀未改变 docs/52 §2.3 的锁定形状）

模型调用侧（`run_builtin("apply_patch")`，无决定时）：

```json
{
  "ok": false,
  "pending_approval": true,
  "request_id": "approval-apply_patch-tool-call-<12hex>",
  "tool": "apply_patch",
  "paths": ["existing.txt", "notes/new.txt"],
  "error": "approval_unavailable: ..."
}
```

决定命令侧（`POST /api/v2/commands`，docs/53 §2 形状）：

```json
{
  "command_id": "cmd-<hex>",
  "kind": "approval.decide",
  "session_id": "session-<hex>",
  "payload": {"request_id": "approval-apply_patch-tool-call-<12hex>",
               "outcome": "allowed-once", "reason": "...", "workspace_id": "..."}
}
```

响应：`{"command_id", "status":"completed", "deduplicated":false,
"result":{"request_id","outcome","decided_seq","event_id","seq","approval"}}`；
重放同 `command_id` → `deduplicated=true`、`result` 原样。

### 2.2 `apply_patch` 的 BUILTIN_SCHEMA 形状

- 参数：`patch`（string，必填，唯一参数）；
- description 同时含英文锚句与中文语义：*"Requires human approval before any
  disk write"* +「调用本工具不会立即写盘——先进入待审批状态并返回
  request_id，用户批准（allowed-once）后才会真正落盘；未批准前零副作用」；
- `run_builtin` 的 `apply_patch` 分支逐行未动；`services/chat/tools.py` 的
  `PLAN_MODE_BLOCKED` 原本就含 `apply_patch`（计划模式自动剔除）；
  `subagents.py` 的 `READONLY_TOOLS` 白名单不含它（只读子代理不可见）。

### 2.3 编排侧如何把 wire 的 request_id 与持久行对齐（闭环不打断的关键）

`request_id = "approval-apply_patch-" + call_id`（docs/52 确定性派生）。
`run_builtin` 内部生成 call_id，因此 e2e 测试从 wire 形状还原
`call_id = request_id.removeprefix("approval-apply_patch-")` 后调
`request_apply_approval` 登记——持久行的 `request_id` 与 wire 严格一致，
decide 命令可直接引用 wire 里的 `request_id`。真实编排器接入时用同样的
确定性派生即可，无需额外状态。

## 3. 端到端测试证明什么（`test_harness_v2_write_chain_e2e.py`，2 用例）

**用例 1 `test_write_chain_e2e_allowed_once_decide_apply_and_replay`（全链）**：

1. `run_builtin("apply_patch")` → 待审批形状（字段集合 == docs/52 §2.3 锁定的
   6 键）→ `request_apply_approval` 登记 → `approval_requests` 恰好一行
   pending（`kind="tool"`、`outcome=None`）；**真实文件系统未变**（内容对比 +
   新目录不存在）；
2. `POST /api/v2/commands`（allowed-once）→ 200、`is_executable=True`、
   `approval/decided` 事件在审批 stream（seq/类型/payload 逐一断言）；
3. `execute_approved_apply` → **真实落盘内容对比**：`existing.txt` 逐字变为
   `replaced entirely\n`、`notes/new.txt` 新建为 `created by apply_patch\n`；
   `workspace/applied` 事件写入独立 stream（paths/change_id 断言，事件不含正文）；
4. 幂等重放：同 `command_id` 再 POST → `deduplicated=true`、`result` 原样；
   **文件 mtime（`st_mtime_ns`）与内容都不变**、两 stream 的 ledger 行数不变
   ——无第二次落盘、无第二条事件。

**用例 2 `test_write_chain_e2e_rejected_decision_never_writes`（rejected 对照）**：

decide(rejected) → 200、`is_executable=False` → `execute_approved_apply` 抛
`ApplyRejectedError` → 内容对比证明一个字节没写、无 `workspace/applied` 事件、
只有 `approval/decided`（outcome=rejected）。

清理：每用例唯一 token 派生全部 id；`finally` 中删除 `approval_requests` /
`ledger_events` / `projection_snapshots` / `command_inbox` 本用例行并 commit，
不污染开发库。

**防回归断言**（`test_chat_tools.py::test_apply_patch_is_declared_in_builtin_schemas`）：
`apply_patch` 在 `BUILTIN_NAMES`；schema 参数恰为必填 `patch`（string）；
description 含 "Requires human approval before any disk write" 与「零副作用」
——防止后续被误移出 `BUILTIN_SCHEMAS` 或丢失审批语义声明。

## 4. 验证（原样输出与 exit code，含汇总行）

（实际执行目录 `backend/`；`uv run` 前按环境约定设置 `$env:UV_CACHE_DIR`。）

### 4.1 命令 1：`uv run pytest -o addopts="" -rs tests/test_harness_v2_write_chain_e2e.py`

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 2 items

tests\test_harness_v2_write_chain_e2e.py ..                              [100%]

============================== 2 passed in 1.06s ==============================
[exit code: 0]
```

（首轮 2 failed：断言了 `ApprovalStore._to_dict` 视图里不存在的 `policy_id`
键——该键只在 ORM 行上，端点直接读行；改为断言 `kind="tool"` 后全绿。）

### 4.2 命令 2（回归）：`uv run pytest -o addopts="" -rs tests/test_harness_v2_write_chain_e2e.py tests/test_harness_v2_write_gate.py tests/test_harness_v2_tool_bridge.py tests/test_harness_v2_api_commands.py tests/test_chat_tools.py`

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 45 items

tests\test_harness_v2_write_chain_e2e.py ..                              [  4%]
tests\test_harness_v2_write_gate.py ...........                          [ 28%]
tests\test_harness_v2_tool_bridge.py ..........                          [ 51%]
tests\test_harness_v2_api_commands.py ...........                        [ 75%]
tests\test_chat_tools.py ...........                                     [100%]

============================= 45 passed in 2.80s ==============================
[exit code: 0]
```

### 4.3 命令 3：`uv run ruff check app/agents/chat_tools.py tests/test_harness_v2_write_chain_e2e.py`

```text
All checks passed!
[exit code: 0]
```

（首轮报 F401 未使用 import `SimpleNamespace`，删除后复跑通过。）

### 4.4 命令 4：`git status --short`

工作区是共享的，含大量其它子代理/前序刀的未提交改动（完整原样输出已随报告
提交给 lead）。本刀自身的足迹只有：

```text
 M backend/app/agents/chat_tools.py
 M backend/tests/test_chat_tools.py
?? backend/tests/test_harness_v2_write_chain_e2e.py
?? docs/55-harness-v2-write-chain-e2e.md
```

本刀未执行任何 git 写操作，未删除任何文件。

## 5. 自审与明确未完成

- **零副作用是否内容对比证明**：是。pending 段与 rejected 段都逐字读回
  `existing.txt` 对比原内容并断言新目录不存在；不是只看返回字段。
- **幂等重放是否真证**：是。同 `command_id` 重放后断言 `deduplicated=true`
  之外，还比对文件 `st_mtime_ns` + 内容 + 两 stream ledger 行数三者均不变；
  不是只信 inbox 返回值。
- **是否越界**：未改任何禁改文件；未做审批通知推送到前端；未做索引增量
  触发；未接 orchestrator；未声称 H3 Phase 完成。

**明确未完成（留后续刀）**：

1. 审批通知推送到前端（现在 pending 只在 `approval_requests` 表 + wire 形状
   里，前端无实时推送/审批 UI 入口）；
2. 落盘成功后的索引增量 / 新快照触发（docs/25 §4.5 后半句，`ApplyGate.apply`
   之后仍需调用方手动重建索引）；
3. 真实 orchestrator / chat 服务把「pending 形状 → `request_apply_approval`
   登记 → 前端展示 → decide → execute」自动串起来（本刀证明了每一段连通，
   编排器接线未做）；
4. allowed-once 的「执行一次后自动失效」记账（`is_executable` 在 decide 后
   恒为 True，once 语义目前由「每个 call_id 只对应一次 pipeline 执行」约束，
   跨进程防重放留后续）。

---

## 原 docs/56 · Harness v2 H5 第三刀 ③：AiPanel 拆 seats（纯重构，props-only）

状态：DONE（纯结构重构，行为不变；未声称 H5 Phase 完成）

对应 `docs/25-codehive-harness-v2.md` §12 Phase H5（835–839「AiPanel 拆 seats」「组件 props-only」）与 §11（654：AiPanel 只收 props，不收 raw event / transport / ctx）。

## 1. 侦察校正（以实际代码为准）

任务侦察描述「AiPanel 单文件 1366+ 行，含 MessageList/MessageRow/InlineInteraction/PlanStrip/TurnContext 的挂载与局部逻辑」与实际结构的差异：

- `MessageList.tsx`、`MessageRow.tsx`、`InteractionCards.tsx`（InlineInteraction/ResolvedInteraction）、`TurnContext.tsx`（PlanStrip/StatusPopover/latestSteps/latestTodos）**已经是独立文件且已是 props-only 组件**，本刀不再重复拆分。
- 巨石（实际 1406 行）真正内联的部分是：状态浮层区块、历史会话下拉、会话标签行、消息滚动容器挂载、整个输入区（约 330 行，含命令/技能/文件菜单、排队消息、动作条）。
- `zustand` 订阅边界：AiPanel 编排层订阅 `chatCommands` / `chatDraft` / `chatInteractions` / `sendBehavior` / `settings` / `planMode` / `useChatInteractions`；`ApprovalModeControl`（seat 内渲染）自身订阅 `approvalMode`——与迁移前一致，未新增任何 seat 内 store 订阅。

## 2. 拆分前后结构对照

拆分前（AiPanel.tsx 单文件 1406 行，全部 JSX 内联）：

```
aside
├── PaneHeader（标题栏按钮组）
├── [statusOpen] 遮罩 div + StatusPopover          ← 内联
├── [historyOpen] 历史会话下拉（搜索/切换/重命名/归档/加载更多）← 内联
├── [openTabs.length] 会话标签行（未读点/pending 禁用）      ← 内联
├── PlanStrip
├── 滚动容器 div + MessageList                      ← 内联容器
├── 输入区（AddMenu、技能/文件菜单、排队消息、Textarea、动作条）← 内联
└── 4 个 Modal（context / skillDetail / edit / rename）
```

拆分后（AiPanel.tsx 编排层 1003 行 + `seats/` 5 个文件）：

```
AiPanel.tsx（编排层：全部状态、effects、queries、mutations、命令执行逻辑）
├── PaneHeader（保留在编排层：纯头部，非巨石痛点）
├── [statusOpen]   <StatusSeat>       seats/StatusSeat.tsx
├── [historyOpen]  <HistorySeat>      seats/HistorySeat.tsx
├── [openTabs]     <SessionTabsSeat>  seats/SessionTabsSeat.tsx
├── PlanStrip（原文件已是 props-only，直接挂载）
├── <MessageListSeat>                 seats/MessageListSeat.tsx
├── <ComposerSeat>                    seats/ComposerSeat.tsx
└── 4 个 Modal（保留在编排层：与 skillDetail/renameTarget 等编排层状态强耦合）
```

新增文件（均在 `frontend/src/features/chat/seats/`）：

| 文件 | 职责 |
| --- | --- |
| `StatusSeat.tsx` | 状态浮层（遮罩 + StatusPopover） |
| `HistorySeat.tsx` | 历史会话下拉 |
| `SessionTabsSeat.tsx` | 会话标签行 |
| `MessageListSeat.tsx` | 滚动容器 + MessageList 挂载 |
| `ComposerSeat.tsx` | 输入区整体（含菜单 / 排队消息 / 动作条），并导出 `ComposerMenu` 类型 |

## 3. props 表（全部显式 props-only，无 store 订阅、无数据请求）

### StatusSeat

| prop | 类型 | 说明 |
| --- | --- | --- |
| `changes` | `GitChange[]` | 工作区改动 |
| `branch` | `string?` | 当前分支 |
| `steps` / `tests` / `servers` | `ChatStep[]` / `TestRun[]` / `MCPServer[]` | 运行上下文 |
| `onOpenChange` | `(change: GitChange) => void` | 点击改动 chip（导航留在编排层） |
| `onOpenTests` | `() => void` | 打开测试页 |
| `onDismiss` | `() => void` | 点遮罩关闭 |

### HistorySeat

| prop | 类型 | 说明 |
| --- | --- | --- |
| `query` / `onQueryChange` | `string` / `(value: string) => void` | 会话搜索词 |
| `conversations` | `Conversation[]` | 会话列表（编排层 `conversations.data ?? []`） |
| `conversationId` | `string \| null` | 当前会话 |
| `onSwitchTab` | `(id: string) => void` | 切换（编排层闭包含 `setHistoryOpen(false)`，与原内联一致） |
| `onRename` | `(item: Conversation) => void` | 打开重命名弹窗 |
| `onArchive` | `(id: string) => void` | 归档（编排层 `archiveSession.mutate`） |
| `archivePending` | `boolean` | 归档 mutation pending |
| `canLoadMore` / `onLoadMore` | `boolean` / `() => void` | 加载更多 |

### SessionTabsSeat

| prop | 类型 | 说明 |
| --- | --- | --- |
| `tabs` | `{ id: string; title: string }[]` | 打开的标签 |
| `conversationById` | `Map<string, Conversation>` | 标题/时间查询 |
| `readMap` | `Record<string, string>` | 已读位点（编排层 ref 值） |
| `conversationId` | `string \| null` | 当前会话 |
| `pending` | `boolean` | 生成中禁用态 |
| `onSwitchTab` / `onCloseTab` / `onNewSession` | 回调 | 切换 / 关闭 / 新建 |

### MessageListSeat

| prop | 类型 | 说明 |
| --- | --- | --- |
| `scrollerRef` | `RefObject<HTMLDivElement \| null>` | 滚动容器 ref（跟随流式输出 / 滚动恢复仍由编排层持有） |
| `onScroll` | `() => void` | 滚动位置记录 |
| 其余 14 项 | 同 `MessageList` 原签名逐字透传（`messages` / `storedInteractions` / `interaction` / `answer` / `setAnswer` / `onResolve` / `pending` / `hideTodosIndex` / `hasEarlier?` / `loadingEarlier?` / `onLoadEarlier?` / `onCitation` / `onEdit` / `onRegenerate` / `onOpenFile` / `onOpenRun` / `home`） | `home` 类型取自 `ComponentProps<typeof MessageList>["home"]` |

### ComposerSeat（并导出 `ComposerMenu` 类型）

| prop | 类型 | 说明 |
| --- | --- | --- |
| `input` / `composerRef` / `onInputChange` | `string` / ref / `(value, caret) => void` | 草稿文本、textarea ref、输入统一入口（编排层内 `setInput` + `updateMenu` 顺序不变） |
| `pending` / `hasIndex` / `hasConversation` | `boolean` | 状态派生（`hasConversation = Boolean(conversationId)`） |
| `sendBehavior` | `SendBehavior` | 发送行为偏好 |
| `queued` / `removeQueued` | `QueuedMessage[]` / 回调 | 排队消息 |
| `menu` / `setMenu` / `menuIndex` / `setMenuIndex` / `menuListRef` | 菜单状态与 setter | setState 原样下沉为 props |
| `menuOptions` / `menuTotal` / `addMenuSkills` | 数组 / 数 | 候选项派生留在编排层（`skillChoices`、`mentionFiles.data`） |
| `onInsertCommand` / `onPickSkill` / `onPickFile` / `onOpenSkillDetail` | 回调 | 菜单选择动作 |
| `onSend` / `onSendPlain` | `() => void` | **区分两路发送**：回车/排队按钮走 `handleSend`（斜杠命令检查），右下角发送按钮走裸 `send()`——与拆分前逐字一致 |
| `onInterject` / `onStop` | 回调 | 插话 / 停止 |
| `onStartRun` / `runPending` | `(goal: string) => void` / `boolean` | 发起 change run（mutation 留在编排层） |
| `planMode` / `onTogglePlanMode` | `boolean` / 回调 | 计划模式 |
| `promptDialog` / `onPromptDialogChange` / `onSubmitPrompt` | 状态 / 回调 | 目标/反馈弹窗（提交 API 留在编排层） |
| `usedPct` / `modelLabel` | `number` / `string?` | 上下文环 / 模型名（ai-config 查询留在编排层） |
| `onOpenContext` / `onOpenModelSettings` | 回调 | 打开弹窗 / 设置 |

编排层保留（未下沉）：所有 `useState`、全部 `useEffect`（Esc Esc 停止、跟随滚动、草稿、tabs/readMap、快捷键、chatDraft 预填、菜单索引与外点收起）、`useChatSession`、`useQuery`（ai-config / context / git / tests / mcp / skills / mention-files / skill）、`useMutation`（archive / fork / rename / startChangeRun）、`submitPrompt` / `insertCommand` / `handleSend` / `onAddAction` / `updateMenu` / `pickSkill` / `pickFile` / `switchTab` / `closeTab`。

## 4. 行为不变证据

1. **逐字迁移**：五个 seat 的 JSX 与原 AiPanel 内联 JSX 逐字相同（除回调换名为 props、`conversationId` 换 `hasConversation`、`readMapRef.current` 换 `readMap` prop、`startChangeRun.isPending` 换 `runPending`、`aiConfig.data?.llm?.model` 换 `modelLabel`），seat 不引入任何包裹元素，DOM 树等价。
2. **关键行为点逐条核对**：右下角发送按钮 `send()` vs 回车 `handleSend()` 的差异在拆分中被显式保留为 `onSendPlain` / `onSend` 两个 props（拆分初版曾误并为一个，核对原码后已纠正）；`insertCommand` 的双 `requestAnimationFrame` 抢焦点、ComposerSeat `onKeyDown` 的 composing/Enter/方向键/Escape 分支、StatusSeat 遮罩层级、HistorySeat 切换后收起、SessionTabsSeat 未读点与 pending 禁用，均原样保留。
3. **既有测试全过**：重构不破坏既有 88 用例（含 `TurnContext.test.tsx` 的 PlanStrip/StatusPopover、`ApprovalModeControl.test.tsx` 等）。
4. **新增 props 渲染测试 9 条**：`StatusSeat.test.tsx`(1)、`HistorySeat.test.tsx`(2)、`SessionTabsSeat.test.tsx`(2)、`MessageListSeat.test.tsx`(1)、`ComposerSeat.test.tsx`(3)，覆盖渲染输出与回调上抛。
5. **副作用零迁移**：store 订阅、react-query、SSE（`useChatSession` 内 `api.chatStream`）全部留在编排层，seat 纯展示；ref（scrollerRef/composerRef/menuListRef）仍由编排层创建并经 props 附着，效果依赖与执行顺序未变（无 effect 在父/子间搬动）。

## 5. 验证原样输出（含汇总行与 exit code）

命令 1：`pnpm run typecheck`

```
$ tsc --noEmit
[exit code: 0]
```

命令 2：`pnpm test`（尾部输出）

```
 ✓ src/features/chat/seats/ComposerSeat.test.tsx (3 tests) 607ms
 ✓ src/features/chat/ApprovalModeControl.test.tsx (3 tests) 1202ms
 ✓ src/lib/utils.test.ts (6 tests) 20ms
 ✓ src/lib/shortcuts.test.ts (7 tests) 13ms
 ✓ src/store/diffComments.test.ts (2 tests) 10ms
 ✓ src/store/typeScale.test.ts (4 tests) 11ms
 ✓ src/store/sendBehavior.test.ts (2 tests) 8ms
 ✓ src/store/presentation.test.ts (2 tests) 10ms
 ✓ src/features/chat/chatSuggestions.test.ts (4 tests) 9ms
 ✓ src/features/chat/conversationBridge.test.ts (1 test) 6ms
 ✓ src/features/chat/chatQueue.test.ts (3 tests) 8ms
 ✓ src/store/diff.test.ts (2 tests) 6ms
 ✓ src/features/chat/seats/MessageListSeat.test.tsx (1 test) 74ms
 ✓ src/store/chatInteractions.test.ts (2 tests) 6ms
 ✓ src/features/chat/seats/StatusSeat.test.tsx (1 test) 166ms
 ✓ src/features/chat/seats/HistorySeat.test.tsx (2 tests) 365ms
 ✓ src/components/code/FileTree.test.ts (2 tests) 5ms

 Test Files  30 passed (30)
      Tests  97 passed (97)
   Start at  01:30:07
   Duration  7.74s (environment 62%, setup 18%, tests 9%, import 6%, transform 4%, worker 1%)
[exit code: 0]
```

（88 既有 + 9 新增 = 97，全过；30 个测试文件 = 25 既有 + 5 新增。）

命令 3：`git status --short -- frontend`

```
 M frontend/src/features/chat/AiPanel.tsx
 M frontend/src/features/runs/RunDetailPage.tsx
 M frontend/src/lib/api.ts
 M frontend/src/lib/types.ts
?? frontend/pnpm-lock.yaml
?? frontend/src/features/chat/seats/
?? frontend/src/features/runs/TrajectoryPanel.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.tsx
```

**校正**：以上 `RunDetailPage.tsx` / `api.ts` / `types.ts` / `TrajectoryPanel*` / `pnpm-lock.yaml` 是并行刀（H5 ① TrajectoryPanel）在同一工作区的改动，**非本刀所为**。本刀实际改动仅：`M frontend/src/features/chat/AiPanel.tsx`、`?? frontend/src/features/chat/seats/`（5 个 seat + 5 个测试，共 10 个新文件）。

## 6. 自审与边界

- **props-only 守住**：5 个 seat 均无 store 订阅、无 `api.*` 调用、无 react-query；`useI18n`（文案）与渲染自身的临时无状态逻辑（如未读点、tone 推导）沿用既有 props-only 样例（`TrajectoryPanel`、`MessageList`）的同等做法。
- **DOM 等价性**：逐字 JSX 迁移 + seat 无包裹元素 + 类名/属性原样；测试断言渲染输出一致；无 effect 搬动，effect 执行顺序不变。
- **未越界**：未改 `useChatSession.ts`、`api.ts`、`sse.ts`、`store/*`、路由、后端、`docs/25`–`55`、`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`；无 git 写操作；未删除任何文件。
- **明确未完成（不在本刀范围）**：PaneHeader 与 4 个 Modal 仍内联在编排层（体积可控、与编排层状态强耦合，留待后续刀评估）；`useChatSession.ts` 内 4s 轮询真源替换、follow 消费、SessionClient 均未做；H5 Phase 未完成，不声称完成。

---

## 原 docs/57 · Harness v2 H2 收口 3：ModelMessageProjection（纯函数 fold）

状态：**DONE**（3/3 交付物完成，4 条验证命令全绿；H2 Phase 不声称完成，见 §5）。

## 1. 范围

本刀实现 docs/25 §6.2 投影表的 `ModelMessageProjection` 行：从 ledger 事件
**纯函数重放**出「provider messages 列表」（I2 不变量「模型请求的任何输入都能
从 ledger 重建」的投影侧）。交付物：

- 改 `backend/app/harness/projections.py`：新增 `MODEL_MESSAGES_TARGET =
  "model-messages"` 与 `model_messages_fold(state, event) -> dict`；
  `register_default_projections` 增注册第 4 个默认投影（先查后注册，幂等不变）；
  **既有 `trajectory_fold` / `session_list_fold` 行为零改动**；
- 新建 `backend/tests/test_harness_v2_model_messages.py`（12 个纯函数用例，无 DB）；
- 新建本文档。

明确不做：不改 `ledger.py` / `ledger_store.py` / `chat_ledger.py` / `sse_ingest.py`
等任何既有模块；不做真实 TurnEngine 接入；不做 system prompt 入 ledger；
不声称 H2 Phase 完成。

## 2. 输入事件、role 映射与忽略规则

### 2.1 输入事件（进 provider messages 的白名单）

| 事件口径 | 条件 | role |
|---|---|---|
| `user/message` / `assistant/message` | `stream_kind=SESSION` 且 `model_visible=True` | 按 actor：`USER`/`HUMAN` → `user`，`AGENT` → `assistant` |
| `tool/*`（`tool/call`、`tool/result` 等） | `model_visible=True`（session 流与 run 流均可） | 按类型定 role → `tool`（actor 不参与） |
| type 含 `error`（如 ingest 产出的 `error`） | `model_visible=True` | 按 actor 分支（`tool/*` 类型优先级最高）：`SYSTEM`/`PROVIDER`/`AGENT` → `assistant`；`USER`/`HUMAN` → `user`（现实事件流不出现的理论分支） |

role 判定优先级（`_message_role`）：`tool/*` 类型 → `tool` ＞ actor 为
`USER`/`HUMAN` → `user` ＞ `AGENT` → `assistant` ＞ `SYSTEM`/`PROVIDER` 且
type 含 `error` → `assistant` ＞ 其余 → 不映射（忽略）。

content 取值顺序（`_message_content`）：`payload["text"]` → `payload["content"]`
→（error 类事件回退）`payload["message"]` / error dict 的 `message` → 空串。
每条消息项形状：`{role, content, event_id, seq, type, actor}`（`type` / `actor`
为溯源字段）。

### 2.2 忽略规则（不猜，docs/25 §6.1「未知 discriminator 不猜测」）

- `model_visible=False` 事件**全部忽略**（逐 token delta、`knowledge/stale`、
  run journal 等瞬态/内部事件）——只推进 `last_seq` 记账，不进消息序列；
- run 流上的 `user/message` / `assistant/message` 忽略（不是会话对话）；
- 非 error 的 `Actor.SYSTEM` / `Actor.PROVIDER` 可见事件忽略（`_message_role`
  返回 `None` 者一律不进消息序列）；
- 未知事件类型忽略（只推进 `last_seq`）。

### 2.3 输出 state

```python
{
    "messages": [  # 按 seq 升序
        {"role": "user"|"assistant"|"tool", "content": str,
         "event_id": str, "seq": int, "type": str, "actor": str},
    ],
    "last_seq": int,  # 已见最大事件 seq（含被忽略事件），max 累进
    "count": int,     # == len(messages)
}
```

## 3. 乱序确定性证明方式

与 `trajectory_fold` 同口径（docs/25 §9.3「重建结果与实时增量必须一致」）：

- 消息按 `event.seq` **二分插入**（`bisect.insort(key=lambda m: m["seq"])`），
  任一次 fold 调用结束后列表都处于 seq 升序，因此任意到达序的最终
  `messages` / `count` 逐字段一致；
- `last_seq` 用 `max` 累进，顺序无关。

测试证明（`test_harness_v2_model_messages.py` 的
`assert_order_independent`，与既有 projections 测试同一助手）：同一批事件按
**seq 升序 / seq 降序 / 固定种子乱序（`random.Random(20261106).shuffle`）**
三种顺序重放，最终 state 与升序基线**逐字段相等**（覆盖 6 条可见消息 + 1 条
不可见 delta 的混合流）。

## 4. 验证（原样输出与 exit code）

> `uv run` 前置 `$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r41-mmp-uv-cache'`，
> 在 `backend/` 下执行。

**命令 1**：`uv run pytest -o addopts="" -rs tests/test_harness_v2_model_messages.py`

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 12 items

tests\test_harness_v2_model_messages.py ............                     [100%]

============================= 12 passed in 0.20s ==============================
[exit code: 0]
```

**命令 2（回归）**：`uv run pytest -o addopts="" -rs tests/test_harness_v2_model_messages.py tests/test_harness_v2_projections.py tests/test_harness_v2_chat_ledger.py`

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 34 items

tests\test_harness_v2_model_messages.py ............                     [ 35%]
tests\test_harness_v2_projections.py ..............                      [ 76%]
tests\test_harness_v2_chat_ledger.py ........                            [100%]

============================= 34 passed in 1.36s ==============================
[exit code: 0]
```

**命令 3**：`uv run ruff check app/harness/projections.py tests/test_harness_v2_model_messages.py`

```text
All checks passed!
[exit code: 0]
```

**命令 4**：`git status --short`

```text
（节选——与本刀相关的新增/修改项；工作区另有大量并行子代理的未提交改动，未触碰）
?? backend/app/harness/                       ← 含本刀修改的 projections.py
?? backend/tests/test_harness_v2_model_messages.py
?? docs/57-harness-v2-model-messages-projection.md
[exit code: 0]
```

## 5. 已知边界（如实标注）

- **system prompt 不在 ledger**：`prepare.py` 组装的 `SYSTEM_PROMPT` / repo map /
  instructions / memory / skills 等 system 注入均未写入事件，因此本投影重建的
  是「**对话可见部分**」（user / assistant / tool / provider 可见 error），
  **不含 system 消息**——I2 的诚实边界；system 注入的 ledger 化属后续刀。
- 与 `chat_snapshot_fold` 的差异：chat 投影不过滤 `model_visible`（历史口径），
  model-messages 严格按 `model_visible=True` 过滤；一致性测试（§6）在
  user/assistant 消息均可见的真实口径（`chat_turn_events` 固定
  `model_visible=True`）下验证两者计数相等。
- TurnEngine / Node runtime 对 `model-messages` 的**真实消费未接线**（本刀只做
  纯函数 fold + 注册）；生产消息流对 provider 的实际重建路径不变。

## 6. 一致性 sanity（测试覆盖）

`test_chat_projection_message_count_matches_user_assistant_subset`：同一批事件
（2 轮问答 + 1 条 tool/call）分别重放 `chat` 与 `model-messages` 投影，断言
`chat.messages 数 == model-messages 中 role∈{user, assistant} 的消息数`，且两者
`last_seq` 相等——同一事件真源、两个投影口径对齐。

---

## 原 docs/58 · Harness v2 H4 生产接线：run 完成后的 RunSpec / RunNode / run ledger 记录

本刀把「一次 agent run 真正结束后，把这次 run 的冻结图（`run_specs`）、节点实例
（`run_nodes`）与 RUN ledger 事件（`ledger_events`）留档」接进既有 v1 编排链路。
硬约束：**任何情况下都不让既有 agent run / chat 行为变差**——新增记录逻辑整体包在
`try/except Exception` 里，异常只 `warning` + 进程内降级计数后返回 `False`，绝不改变
run 的返回值 / 状态 / 事件，也不改任何既有返回形状。

新增文件：`backend/app/harness/run_recorder.py`；测试：`backend/tests/test_harness_v2_run_recorder.py`。
未改 `run_engine.py` / `run_store.py` / `presets.py` / `graph_compiler.py` /
`ledger*.py` / `chat_ledger.py` / `models/*` / `alembic/*` / 前端 / `conftest.py`。

## 58.1 接线点（文件:行号）与选择理由

**调用点：`backend/app/agents/orchestrator.py:87` 的 `_remember_episode()`**，实际
`await` 在 `orchestrator.py:102`（`import` 在 `:100`，`except` 在 `:104`）：

```python
# orchestrator.py:87  _remember_episode(run)
    ...
    # H4 生产接线：run 已结束时把 RunSpec/RunNode/run ledger 留档（fail-safe，
    # 内部独立 session + 整体 try/except，绝不影响上面/既有的 run 行为）。
    try:
        from app.harness.run_recorder import record_agent_run_safely
        await record_agent_run_safely(getattr(run, "id", None))
    except Exception:
        logger.warning("could not record finished run to harness", exc_info=True)
```

**为什么选 `_remember_episode` 作为「唯一的 run 结束落点」**：orchestrator 里 run 终态
并不是只有一处——`_execute_single()`（`orchestrator.py:970` 置 completed）、
`_execute()`（`:1091` 置 completed）、`_decide_diff()`（`:682`）、以及 `launch_run` /
`resume_run` / `resume_failed_run` 的异常分支都会各自写终态。但**所有这些终态分支在
`await db.commit()` 之后都会调用 `_remember_episode(run | failed)`**（调用点：
`orchestrator.py:406, 446, 460, 488, 497, 506, 520, 578, 595, 654, 668, 684, 701`）。
它是既有代码里 run 结束的**唯一公共落点**，因此只在这里加 1 个 `await` + 1 个延迟
`import`，即可覆盖 v1 四臂（single/direct/fixed/supervisor）与 resume/approval 全部
终态，而不触碰任何执行逻辑。

**为什么记录逻辑放在独立 session、而不是复用调用方事务**：`_remember_episode` 没有
`AsyncSession`，且传入的 ORM 对象在 `commit()` 后通常已 `expire_on_commit`，直接读属性
会触发异步懒加载问题。`record_agent_run_safely(run_id)` 因此用独立 `SessionLocal`
按 id 重新载入该 run，再调用 `record_finished_run(...)`；成功后独立 `commit`
（side-channel）。`run_id` 非 UUID 形状（单元测试里的 Fake run）直接跳过，避免误查真库。

> 简化说明：本刀没有真实 engine 逐节点结算，`record_agent_run_safely` 用 `AgentRun.plan`
> 里的步骤 `agent` 名构造节点摘要（`<agent>@<序号>` 保证 instance 唯一）；plan 为空时退化为
> **单节点 summary**（`run@1`）。节点 `status` 用 run 级终态近似（completed/failed/
> cancelled…），**不是**真实逐节点状态——这是本刀明确的简化，见 §58.4。

## 58.2 fail-safe 与幂等证明

fail-safe（`run_recorder.py`）：

- `record_finished_run` 整体包在 `try/except Exception`（`run_recorder.py:285` 起）：
  除未知 `agent_mode` 是「`logger.warning` + `return False`」（不抛）外，任何异常都
  `logger.warning(..., exc_info=True)` + `metrics.record("harness.run_record_failed")`
  （`FAILURE_METRIC`，`run_recorder.py:56`）+ `return False`，绝不向上抛。
- 所有写库动作包在**一层 SAVEPOINT**（`async with session.begin_nested()`）：失败时回滚到
  保存点，**不留下 freeze 半截行 / 半截事件**，调用方 session 仍可继续 `execute/commit`
  （不会停在 `PendingRollbackError`）。
- 本函数**不 commit**，事务边界交给调用方；`record_agent_run_safely` 在其外层再包一层
  `try/except Exception`，且独立 session 的 `commit` 失败也只会 warning + `False`。
- 未知 `agent_mode`（`map_agent_mode` 抛 `ValueError`）→ 记 warning 后 `return False`，
  不写任何行、不抛。

验证用例 `test_failure_is_swallowed_and_session_stays_usable` 用 monkeypatch 让
`RunStore.upsert_nodes` 抛 `RuntimeError`：断言 `False`、`metrics` 计数 +1、
`run_specs`/ledger 无残留、随后 `SELECT 1` 与 `commit` 仍正常。

幂等：

- `spec_id = f"spec-{run_id}"`，`RunStore.freeze_spec` 对同 `spec_id` + 同 `content_hash`
  **幂等**返回既有行（`run_store.py` 既有语义）；
- `upsert_nodes` 以 `(run_id, node_id, instance_id)` 幂等 upsert，不产生重复行；
- 事件写入前先 `LedgerStore.latest_seq(run_id)`：**若已 > 0 则跳过事件写入**（记 debug），
  只补 nodes；`event_id = f"{run_id}-{seq}"` 也天然唯一。
- `test_record_finished_run_is_idempotent` 连调两次：仍 1 行 spec、3 行 nodes、5 条事件。

## 58.3 run 事件形状（journal 等价语义）

无 engine 实例，故自行构造 RUN 事件：`stream_id = run_id`，`stream_kind = StreamKind.RUN`，
`seq` 从 1 连续，`model_visible = False`，`correlation_id = run_id`，`causation_id` 链向
上一条事件，`workspace_id` 必填（缺失用 `"workspace"` 占位），`snapshot_id`/`policy_id`
透传。payload 只放轻量字段（大对象走 artifact 引用，本刀不落 artifact）：

| seq | type | actor | payload（轻量） |
| --- | --- | --- | --- |
| 1 | `run/started` | `system` | `run_id`, `workspace_id`, `snapshot_id`, `policy_id`, `spec_id`, `spec_hash`, `node_count`, `input_keys=[]` |
| 2..N+1 | `node/completed` \| `node/failed` \| `node/cancelled` \| `node/superseded` \| `node/blocked` | `agent` | `node_id`, `instance_id`, `status`, `usage`, `citation_count`, `evidence_pack_ids`, `artifact_count`, `output_keys`,（失败时）`error` |
| N+2 | `run/settled` | `system` | `status`, `failure_kind`, `spec_hash`, `node_count`, `completed`, `failed`, `cancelled` |

写入完成后用 `ProjectionRegistry` + `register_default_projections`（含
`projections.trajectory_fold`）**全量重放**该 stream，再 `put_projection` 刷新
`trajectory` 投影（等价 `rebuild_projection`）。测试断言
`projection["last_seq"] == 事件数`、`snapshot.status == run 终态`、节点状态与事件一致。
所有事件都能通过 `LedgerEvent.model_validate(event.model_dump(mode="json"))`。

## 58.4 验证证据与明确未完成

### 验证命令与结果（原样汇总行）

1. `uv run pytest -o addopts="" -rs tests/test_harness_v2_run_recorder.py`
   → `7 passed in 1.06s`（exit 0）
2. `uv run pytest -o addopts="" -rs tests/test_harness_v2_run_recorder.py tests/test_harness_v2_run_store.py tests/test_harness_v2_run_tables.py`
   → `30 passed in 1.35s`（exit 0）
3. `uv run pytest -o addopts="" -rs tests/ -k "agent or orchestrator or chat"`
   → `117 passed, 897 deselected, 3 warnings in 11.10s`（exit 0；3 个 warning 均为既有测试的
   asyncio 标记提示，与本刀无关）
4. `uv run ruff check app/harness/run_recorder.py app/agents/orchestrator.py tests/test_harness_v2_run_recorder.py`
   → `All checks passed!`（exit 0）
5. `git status --short` → 本刀新增 `backend/app/harness/run_recorder.py`、
   `backend/tests/test_harness_v2_run_recorder.py`、`docs/58-harness-v2-run-recorder.md`，
   修改 `backend/app/agents/orchestrator.py`（详见交付报告）。

### 明确未完成（本刀不声称 H4 Phase 完成）

- **真实 engine 逐节点结算替换**：当前 `record_agent_run_safely` 用 run 级状态近似节点
  状态、用 plan 步骤名构造节点摘要；真正的逐节点 `NodeResult`（含真实 started/finished、
  usage、citations、artifacts）应由 `RunEngineCore` + `persist_settlement` 在 engine 内
  结算后替换本接线，而不是本文的近似。
- **四臂 benchmark 重跑**：本刀只保证记录逻辑不影响既有行为，未重跑四臂 benchmark 对比。
- **Approval 事件**：`approval/asked` / `approval/decided` 等人工门事件未纳入 run ledger
  记录（本刀只记录 run/started、节点终态、run/settled）。
- **amend / supersede 事件**：`run/amended` / `run/superseded` / `node/superseded` 的
  amend、supersede 流未接线（`superseded_by` 生成新 spec 的语义属后续切片）。
- 未接 FastAPI/SSE；未改前端；未改既有 `RunDetailPage` / `run_events` 的返回形状。

---

## 附：v1 四臂可比性 harness（Round 9）

### 1. 定位与 binding 口径

本刀把 v1 benchmark 的四臂（`single` / `direct` / `fixed` / `supervisor`，以
`tests/fixtures/harness_v2/run_v1_presets.json` 的 `v1_benchmark_arm` 为权威）放进
**同一条 v2 执行链**，证明它们「可编译、可运行、可记录、可比较结构性指标」。

必须同时读 docs/25 §11.1 I12：旧 benchmark 与 v2 benchmark 以
`harness_version` 隔离、**不混算**；本刀只写 `benchmark_runs_v2`，旧
`benchmark_runs` 零写。

**本仓没有真实 LLM / 向量索引**，因此本刀只做**管级可比性（plumbing
comparability）**，不产出召回质量对比；`compare_arms` 的 `comparable=True`
只表示「四臂的结构性指标可以放在同一张表里比较」，**不表示**真实质量可比。
真实质量对比必须在具备索引与 LLM 的外部环境重跑（见 §7）。

### 2. 交付物与实现口径

新建 `backend/app/harness/benchmark_arms.py`：

- `ARMS = ("single", "direct", "fixed", "supervisor")`（与 fixture 一致，测试
  `test_arms_match_v1_benchmark_fixture` 守护漂移）；
- `run_arm_benchmark(arm, *, case_id, goal, run_id, workspace_id, registry=None,
  store=None, session=None) -> dict`：`map_agent_mode → build_run_spec →
  compile_spec → run_graph_with_providers`，汇总 `node_count` / `status` /
  `duration_ms` / `preset` / `spec_hash` / `node_statuses`；注入 `store` +
  `session` 时调用 `BenchmarkV2Store.record_v2_run`（`harness_version="v2"`、
  `arm`、`case_id`、`metrics`），**不 commit**；
- `run_all_arms(*, case_id, goal, **kwargs) -> dict[str, dict]`：四臂各跑一次，
  返回 `{arm: metrics}`（保持 `ARMS` 顺序）；
- `compare_arms(results) -> dict`：输出 `{"arms", "comparable", "checks",
  "reasons", "table"}`；`checks` 四键 `same_harness_version` / `all_compiled`
  / `all_settled` / `distinct_spec_hashes`，四臂齐全且全为 `True` 才
  `comparable=True`，否则 `reasons` 给出可读原因。

关键语义：

- **默认注册表**用 `real_handlers.build_real_registry()`（真实 handler 适配层；
  coder 无索引时 fail-closed 降级为「无证据」，tester 只跑无副作用命令）；
  `registry` 可注入任意 `NodeProviderRegistry`，测试用占位注册表保证确定性；
- **幂等**：`spec_id = benchmark-<arm>-<case_id>` 确定性派生，`run_id` 只做非空
  校验、**不进入 `RunSpec`**；因此同 case 重复跑（哪怕 `run_id` 不同）复算出同
  一 `spec_hash` / `run_uid`，`record_v2_run` 返回既有行、不新增、不覆盖；
- **节点状态**：先从引擎 journal 的节点事件重建（含 `blocked` / `pending` 这类
  没有 `NodeResult` 的状态），再用 `settlement.node_results` 的终态覆盖（结果
  对象权威）；
- **不伪造质量指标**：写入 `benchmark_runs_v2.metrics` 的只有 `node_count` /
  `latency_ms` / `settled` / 各状态节点数 / `node_statuses` /
  `quality_metrics_available=0.0`；`mrr` / `top1` 留空；
- **编译失败不抛**：返回 `compiled=False` / `status="failed"` /
  `failure_kind="compile_error"` 的结构化结果，交由 `compare_arms` 判不可比；
  未知 `arm` 仍抛 `ValueError`（输入错误，不是 benchmark 结果）。

### 3. 四臂实测指标表

本地实测（Round 9，`case_id=round9-doc-real`、`workspace_id=workspace-round9`、
`registry` 缺省 = `build_real_registry()`，即真实 handler 适配层；无索引降级路径）：

| 臂 | node_count | status | duration_ms | preset | spec_hash（前 16） | node_statuses |
| --- | --- | --- | --- | --- | --- | --- |
| `single` | 1 | completed | 0.229 | single | `2f4c1e54b0f28a3b` | coder=completed |
| `direct` | 2 | completed | 0.420 | direct | `d601c32510263d6b` | planner=completed, coder=completed |
| `fixed` | 4 | completed | 39.951 | fixed | `7acb4b65d951897c` | planner/coder/tester/reviewer=completed |
| `supervisor` | 3 | completed | 0.208 | supervisor | `548a5c9993338bbf` | supervisor/worker/reviewer=completed |

`compare_arms` 结论：

```json
{
  "comparable": true,
  "checks": {
    "same_harness_version": true,
    "all_compiled": true,
    "all_settled": true,
    "distinct_spec_hashes": true
  },
  "reasons": []
}
```

说明：`fixed` 的 39.951 ms 主要来自 tester 的真实无副作用子进程
（`python -c "print(1)"`）；`single` / `direct` / `supervisor` 的 coder 在无索引
时降级为「无证据」，但节点仍结算 `completed`。这些时长是**本机管级墙钟**，
不能与 v1 CSV 的历史 latency 混算（I12）。

### 4. 覆盖矩阵

| 要求 | 实现/证据 | 测试用例 |
| --- | --- | --- |
| 四臂常量以 fixture 为准 | `ARMS` + fixture 解析断言 | `test_arms_match_v1_benchmark_fixture` |
| 四臂可编译、可运行、节点数 1/2/4/3 | `run_arm_benchmark` | `test_each_arm_completes_with_expected_node_count`（参数化 4 例） |
| 结构性指标齐全 | `node_count/status/duration_ms/preset/spec_hash/node_statuses` | 同上 + `test_all_arms_report_v2_and_non_negative_duration` |
| 四臂 `spec_hash` 互不相同 | 四臂各编译一次 | `test_spec_hashes_are_distinct_across_arms` |
| 全绿 → 可比 | `compare_arms` 四 checks | `test_compare_arms_all_green` |
| 单臂失败 → 不可比 + 原因 | tester 注入失败只影响 `fixed` | `test_one_failed_arm_breaks_comparability` |
| 编译失败 → 不可比 + 原因 | `GraphCompilationError` 降级 | `test_compile_failure_is_reported_not_raised` |
| 缺臂 / 空输入不可比 | `distinct_spec_hashes` 要求恰好四臂 | `test_compare_arms_rejects_incomplete_arm_set` / `test_compare_arms_empty_input_is_not_comparable` |
| 默认真实 handler 适配层可跑通 | `build_real_registry()` 无索引降级 | `test_default_registry_uses_real_handler_adapters` |
| v2 记录幂等（同 case 1 行） | `record_v2_run` + 确定性 `run_uid` | `test_record_is_idempotent_and_legacy_table_unchanged`（真实 PG） |
| I12：旧表零写、行数不变 | 只写 `benchmark_runs_v2` | 同上（只读 `count` 前后快照）+ `test_module_does_not_import_legacy_benchmark_model` |
| 不伪造质量指标 | `mrr` / `top1` 不写入 | PG 用例断言 `row.mrr is None` / `row.top1 is None` |

### 5. 记录幂等与 I12 隔离证据（真实 PG）

同一 case、两次不同 `run_id`（`doc-run-1` / `doc-run-2`）、`arm=fixed`：

```text
first_run_uid  = v2-fixed-round9-doc-idem-456e82bd...abafc501
second_run_uid = v2-fixed-round9-doc-idem-456e82bd...abafc501
same_run_uid = true
v2_rows_for_case = 1
row.harness_version = "v2"
row.arm = "fixed"
row.metrics keys = blocked_nodes, completed_nodes, failed_nodes, latency_ms,
                  node_count, node_statuses, quality_metrics_available, settled
row.mrr = null
row.top1 = null
legacy benchmark_runs rows: before=153, after=153, unchanged=true
```

- v2 行只有 1 行：同 `run_uid` 幂等、既有行未被覆盖；
- 旧表 `benchmark_runs` 前后都是 153 行：本刀**零写**（I12）；
- 静态断言：`benchmark_arms.py` 的 AST import 集合不含
  `app.models.benchmark`，结构上无法写旧表。

### 6. 验证命令与原样输出

工作目录 `backend/`；`$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r121-arms-uv-cache'`。

#### 命令 1：本刀测试

```text
$ uv run pytest -o addopts="" -rs tests/test_harness_v2_benchmark_arms.py
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 15 items

tests\test_harness_v2_benchmark_arms.py ...............                  [100%]

============================== 15 passed in 0.42s ==============================
EXIT:0
```

#### 命令 2（回归）：本刀 + benchmark_v2 + presets + node_providers

```text
$ uv run pytest -o addopts="" -rs tests/test_harness_v2_benchmark_arms.py tests/test_harness_v2_benchmark_v2.py tests/test_harness_v2_presets.py tests/test_harness_v2_node_providers.py
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 97 items

tests\test_harness_v2_benchmark_arms.py ...............                  [ 15%]
tests\test_harness_v2_benchmark_v2.py ..........................         [ 42%]
tests\test_harness_v2_presets.py ......................................  [ 81%]
tests\test_harness_v2_node_providers.py ..................               [100%]

============================== 97 passed in 0.73s ==============================
EXIT:0
```

#### 命令 3：ruff check

```text
$ uv run ruff check app/harness/benchmark_arms.py tests/test_harness_v2_benchmark_arms.py
All checks passed!
EXIT:0
```

#### 命令 4：git status --short（本刀相关条目）

完整输出含大量本刀之前既有的 `M` / `??` 条目（未由本刀改动，不在此展开）；
本刀相关文件如下（`docs/29` 是既有未跟踪文件，本刀只追加本节，**未新建文档**）：

```text
$ git status --short -- backend/app/harness/benchmark_arms.py backend/tests/test_harness_v2_benchmark_arms.py docs/29-harness-v2-slices-h4-h5.md
?? backend/app/harness/benchmark_arms.py
?? backend/tests/test_harness_v2_benchmark_arms.py
?? docs/29-harness-v2-slices-h4-h5.md
EXIT:0
```

（`git status --short` 全量输出中，`benchmark_arms.py` 归并在既有的
`?? backend/app/harness/` 未跟踪目录条目下，测试文件与本节所在文档分别单列；
本刀未修改 `presets.py` / `node_providers.py` / `real_handlers.py` /
`run_engine.py` / `benchmark_v2.py` / `models/*` / `alembic/*` /
`services/*` / `api/*` / `agents/*` / 前端 / `conftest.py` /
`pyproject.toml` / docs 其它 / README / 00-index。）

### 7. 局限声明（必须与结论一起读）

- **无真实 LLM / 向量索引**：本刀不产出召回质量（mrr / top1）对比，写入
  `benchmark_runs_v2` 的质量列**显式留空**，`metrics` 以
  `quality_metrics_available=0.0` 标注仅结构性数据；
- **`comparable=True` 的边界**：只证明四臂在同一 harness 下可编译、可运行、
  可记录、`spec_hash` 互异、都结算 `completed`；**不是**「真实质量可比」，
  H4 #3 不能据此写成「已满足真实可比」；
- **时长不可跨版本混算**：本表 `duration_ms` 是本机管级墙钟（含 `fixed` 的
  tester 子进程、无索引降级等），不能与 v1 CSV 的历史 latency 或其它机器的
  数字直接比较；真实质量 / 真实延迟对比需在具备索引与 LLM 的外部环境重跑；
- 默认注册表的 coder 在无索引时降级为「无证据」，reviewer 的 verdict 可能是
  `reject`，但节点与 Run 仍结算 `completed`——**`completed` 只表示调度层面
  成功，不表示任务质量**；
- 测试中的占位注册表（`default_in_memory_registry`）只用于确定性，不代表生产
  执行路径；默认路径（`build_real_registry`）由单独用例覆盖。

### 8. 明确不做

- 不重跑真实 benchmark、不产出质量对比结论、不新增迁移；
- 不改 `presets.py` / `node_providers.py` / `real_handlers.py` /
  `run_engine.py` / `benchmark_v2.py` / `models/*` / `alembic/*` /
  `services/*` / `api/*` / `agents/*` / 前端 / `conftest.py` /
  `pyproject.toml` / docs 其它 / README / 00-index；
- 不新建文档（本节即本刀唯一文档改动）。

## 附二：真实检索 benchmark 与 v1 对比（Round 9）

### 1. 结论摘要

- 用仓库自带 `benchmarks/datasets/retrieval.json`（v0.2，30 题）**真实跑通**
  一次检索评测：30/30 题、0 错误，指标为 Recall@5=0.8000、
  Recall@10=0.9000、MRR=0.7089、Top-1=0.6000；
- 结果已写入 `benchmark_runs_v2`（`harness_version="v2"`、`arm="single"`、
  `case_id="round9-retrieval-hybrid-v02"`），旧表 `benchmark_runs` 行数
  **153 → 153 不变**（I12）；
- 与同数据集、同模式、同向量模型的 v1 基线
  `2026-10-30-A-hybrid-v4flash` 对比：Top-1 持平（0.6000），
  Recall@5/10、MRR 小幅下降（-0.0222 / -0.0333 / -0.0189）；
  差异**全部来自 CodeHive 自身 10 题**，两个示例仓库 10+10 题逐题指标
  **完全一致**；
- 同一索引快照下连续两次运行，质量指标逐题一致；第二次记录命中同一
  `run_uid`，返回既有行、未覆盖（幂等）；
- 该结果只证明「检索指标可真实测量、可复现、可写入 v2 分表」，
  **不代表四臂编排质量**；四臂质量仍需真实 LLM 另行评测（见 §9 局限）。

### 2. 数据集、模式与索引（与 v1 对齐的口径）

| 项 | v1 基线 | 本次 v2 |
|---|---|---|
| 数据集 | `benchmarks/datasets/retrieval.json` v0.2 | 同左 |
| 题数 / 构成 | 30 = Python 10 + Java 10 + CodeHive 10 | 同左 |
| 模式 | `hybrid`（向量 + 关键词 + 符号名 + 图扩展） | 同左 |
| 重排序 | 关闭 | 关闭 |
| `top_k` | 10 | 10 |
| 并列排序 | `md5(content)` | 同左 |
| 向量模型 | `qwen-dashscope/text-embedding-v4`（1024 维） | 同左（读开发库 AI 配置） |
| 结果标签 | `2026-10-30-A-hybrid-v4flash` | `2026-11-06-A-hybrid-v2-round9` |
| 调用路径 | 运行中的后端 HTTP API | 进程内 `hybrid_search`（同一产品实现） |

索引**没有重建**，直接复用开发库中三个工作区的活动索引（`IndexJob.status=completed`）：

| 工作区 | workspace id | index job | chunks | 索引快照 |
|---|---|---|---:|---|
| `agent_develop/CodeHive` | `11fead9d-2b50-4871-a151-6134484e91f1` | `6d843fb4-520d-4fd9-be89-f6fa1044547a` | 1918 | commit `328e304b…`（2026-11-02） |
| `examples/sample-java` | `31e48ea2-f30b-405e-8db2-fa96d36c8771` | `3cf4176e-a1b3-40a2-bb33-279dbdac3b28` | 61 | 本地示例 |
| `examples/sample-python` | `a503a610-9093-4ef5-abfc-857056630dcc` | `10f87293-29e9-4bae-a8a0-065d56979d6f` | 50 | 本地示例 |

当前 HEAD 为 `7348571e…`（2026-11-05 16:25），索引快照早于 HEAD 且工作树
有未索引改动；因此 CodeHive 子集反映的是 **2026-11-02 索引快照**，
不是 HEAD 的实时内容（见 §9）。

### 3. 交付物

| 文件 | 说明 |
|---|---|
| `benchmarks/retrieval_v2.py` | 唯一新增脚本：复用 `benchmarks/runner.py` 的 `evaluate_item` / `aggregate` 指标口径，数据源换成进程内 `hybrid_search` + 已有索引；落盘并写 v2 分表 |
| `backend/tests/test_harness_v2_benchmark_arms.py` | 追加 2 个测试：同输入重复打分/聚合逐字段一致；真实落盘 summary 与 detail CSV 重算一致 |
| `benchmarks/results/2026-11-06-A-hybrid-v2-round9/` | 本次明细 `retrieval_v2_detail.csv` + 汇总 `retrieval_v2_summary.json` |
| `benchmarks/results/2026-11-06-A-hybrid-v2-round9-repeat/` | 复跑落盘，用于逐题可复现比对 |
| `benchmarks/results/2026-11-06-A-hybrid-v2-round9-smoke/` | 正式记录前的 `--no-record` 预跑（同指标，验证通路；不写库） |
| `docs/29-harness-v2-slices-h4-h5.md` | 本节（追加，**未新建文档**） |

未改 `benchmarks/runner.py`、`retrieval.py`、`index_service.py`、既有 v1
结果 CSV、models/alembic、前端、其它 docs、README、00-index。

### 4. 命令与原样输出

工作目录 `backend/`；`$env:UV_CACHE_DIR = Join-Path $env:TEMP
'codehive-r140-realbench-uv-cache'`。

#### 命令 1：真实评测并写入 v2 分表

```text
$ uv run python ../benchmarks/retrieval_v2.py --label 2026-11-06-A-hybrid-v2-round9
[env] dataset=D:\Develop\Code project\agent_develop\CodeHive\benchmarks\datasets\retrieval.json version=v0.2 items=30 mode=hybrid top_k=10 rerank=False
[env] embedding_provider=qwen-dashscope model=text-embedding-v4 dim=1024

== retrieval benchmark: 2026-11-06-A-hybrid-v2-round9 (mode=hybrid) ==
| 组 | 题数 | Recall@5 | Recall@10 | MRR | Top-1 |
|---|---:|---:|---:|---:|---:|
| agent_develop/CodeHive | 10 | 0.6000 | 0.8000 | 0.5267 | 0.4000 |
| examples/sample-java | 10 | 0.8000 | 0.9000 | 0.8167 | 0.8000 |
| examples/sample-python | 10 | 1.0000 | 1.0000 | 0.7833 | 0.6000 |
| **合计** | 30 | 0.8000 | 0.9000 | 0.7089 | 0.6000 |
Hit@5=0.8000 Hit@10=0.9000 SymbolHit@10=0.9000 errors=0 avg_latency_ms=318

detail CSV:  D:\Develop\Code project\agent_develop\CodeHive\benchmarks\results\2026-11-06-A-hybrid-v2-round9\retrieval_v2_detail.csv
summary JSON: D:\Develop\Code project\agent_develop\CodeHive\benchmarks\results\2026-11-06-A-hybrid-v2-round9\retrieval_v2_summary.json

== benchmark_runs_v2 ==
id=7ad27714-ac87-4196-bea8-d85614e4d385 run_uid=v2-single-round9-retrieval-hybrid-v02-314d1a0767aa31427f6c1ac8068fed3461cf738cb4e0a0f1890befb0f398f416 harness_version=v2 arm=single preset=single case_id=round9-retrieval-hybrid-v02
mrr=0.7089 top1=0.6 latency_ms=317.5 metrics_keys=['errors', 'hit10', 'hit5', 'items', 'latency_ms', 'mrr', 'quality_metrics_available', 'recall10', 'recall5', 'symbol_hit10', 'top1', 'top_k']
legacy benchmark_runs rows: before=153 after=153 unchanged=True
harness_version isolation ok: True
EXIT:0
```

#### 命令 2：同输入复跑（可复现 + 记录幂等）

```text
$ uv run python ../benchmarks/retrieval_v2.py --label 2026-11-06-A-hybrid-v2-round9-repeat
[...同表，逐行一致...]
| **合计** | 30 | 0.8000 | 0.9000 | 0.7089 | 0.6000 |
Hit@5=0.8000 Hit@10=0.9000 SymbolHit@10=0.9000 errors=0 avg_latency_ms=286

== benchmark_runs_v2 ==
id=7ad27714-ac87-4196-bea8-d85614e4d385 run_uid=v2-single-round9-retrieval-hybrid-v02-314d1a0767aa31427f6c1ac8068fed3461cf738cb4e0a0f1890befb0f398f416 harness_version=v2 arm=single preset=single case_id=round9-retrieval-hybrid-v02
mrr=0.7089 top1=0.6 latency_ms=317.5 metrics_keys=[...同上...]
legacy benchmark_runs rows: before=153 after=153 unchanged=True
harness_version isolation ok: True
EXIT:0
```

逐题比对（`top1 / recall_at_5 / recall_at_10 / hit_at_5 / hit_at_10 /
first_gold_rank / reciprocal_rank / symbol_rank / symbol_hit_at_10 /
top_paths` 十列）：**两次运行 30 题全部一致**。差异仅 `latency_ms`
（317.5 vs 286），而 v2 行保留首次写入的 317.5——第二次**未覆盖**既有行。

### 5. v1 vs v2 指标对比

v1 基线取 `benchmarks/results/2026-10-30-A-hybrid-v4flash/`：同为 30 题、
`hybrid`、`top_k=10`、重排关闭、`text-embedding-v4`。这是与本次**唯一同
向量模型**的 v1 全量 30 题 hybrid 记录（2026-10-28 的 `A-hybrid-v02` 用的是
`qwen/qwen3.7-text-embedding`，不可直接混算）。

#### 5.1 总体

| 指标 | v1（2026-10-30-A-hybrid-v4flash） | v2（2026-11-06-A-hybrid-v2-round9） | Δ（v2−v1） |
|---|---:|---:|---:|
| 题数 | 30 | 30 | 0 |
| 错误题数 | 0 | 0 | 0 |
| Recall@5 | 0.8222 | 0.8000 | **-0.0222** |
| Recall@10 | 0.9333 | 0.9000 | **-0.0333** |
| MRR | 0.7278 | 0.7089 | **-0.0189** |
| Top-1 | 0.6000 | 0.6000 | 0.0000 |
| Hit@5 | 0.8333 | 0.8000 | -0.0333 |
| Hit@10 | 0.9333 | 0.9000 | -0.0333 |
| SymbolHit@10 | 0.9333 | 0.9000 | -0.0333 |
| 平均耗时 (ms) | 2170 | 318 | 不可比（调用路径不同） |

#### 5.2 分工作区

| 工作区 | 题数 | 指标 | v1 | v2 | Δ |
|---|---:|---|---:|---:|---:|
| agent_develop/CodeHive | 10 | Recall@5 | 0.6667 | 0.6000 | -0.0667 |
| | | Recall@10 | 0.9000 | 0.8000 | -0.1000 |
| | | MRR | 0.5833 | 0.5267 | -0.0566 |
| | | Top-1 | 0.4000 | 0.4000 | 0.0000 |
| | | SymbolHit@10 | 0.8000 | 0.7000 | -0.1000 |
| examples/sample-java | 10 | Recall@5 | 0.8000 | 0.8000 | 0.0000 |
| | | Recall@10 | 0.9000 | 0.9000 | 0.0000 |
| | | MRR | 0.8167 | 0.8167 | 0.0000 |
| | | Top-1 | 0.8000 | 0.8000 | 0.0000 |
| | | SymbolHit@10 | 1.0000 | 1.0000 | 0.0000 |
| examples/sample-python | 10 | Recall@5 | 1.0000 | 1.0000 | 0.0000 |
| | | Recall@10 | 1.0000 | 1.0000 | 0.0000 |
| | | MRR | 0.7833 | 0.7833 | 0.0000 |
| | | Top-1 | 0.6000 | 0.6000 | 0.0000 |
| | | SymbolHit@10 | 1.0000 | 1.0000 | 0.0000 |

**结论**：两个示例仓库 20 题的全部指标逐题一致，说明同一检索实现 + 同一
嵌入模型 + 未变的索引能复现 v1 数字；总体差异 100% 来自 CodeHive 自身
10 题，不是 v2 harness 或 `hybrid_search` 的行为回归（本刀未改检索代码）。

#### 5.3 逐题差异与可解释性

30 题中只有 3 题的「首个 gold 排名 / Top-1」发生变化：

| 题 | v1 首个 gold 排名 | v2 首个 gold 排名 | 观测与解释 |
|---|---:|---:|---|
| `ch-003` | 1（Top-1 命中） | 未进 top10 | 该题 gold 为 `backend/app/core/security.py` + `file_service.py`。当前索引的 HNSW 40 候选窗口中**没有**这两个文件的 chunk；把扫描窗口放宽到 200 后它们才出现在 rank 1/3/5——是近似向量召回候选集差异，不是文件缺失（两文件均仍在库且各有 10/12 个 chunk、embedding 非空） |
| `ch-006` | 6 | 10 | 该题含英文词 `Python`，`query_terms` 得到 `['python']`，关键词/符号/图扩展参与融合；gold `python_lang.py` 在向量分支 rank 1，但融合后被 9 个在关键词/符号分支得分更高的 chunk 超过。v1/v2 索引内容不同，关键词分布随之改变 |
| `ch-009` | 2 | 1 | 向量分支 rank 1，融合后仍为 Top-1；属正常波动 |

其余 27 题的 Top-1 判定与首个 gold 排名一致（部分题第 2 名以后的路径顺序
不同，不影响 Recall/MRR 口径）。`ch-003`/`ch-009` 这类纯中文查询的
`query_terms` 为空（分词按单字、`len<2` 被过滤），只能依赖向量分支——
这是**既有产品行为**，本刀未修改，但会放大 HNSW 候选窗口的敏感性。

### 6. 可复现性与写入证明

#### 6.1 同一索引快照下可复现

- 两次独立进程运行，30 题十列明细逐字段一致；
- 汇总 JSON 的 `items/errors/recall_at_5/recall_at_10/mrr/top1/hit_at_5/
  hit_at_10/symbol_hit_at_10` 全部相等；
- 唯一变化是墙钟 `avg_latency_ms`（317.5 vs 286.5），不进入质量结论。

#### 6.2 v2 行与 I12

真实 PG 只读核验（`benchmark_runs_v2` / `benchmark_runs`）：

```text
legacy benchmark_runs = 153
v2 total = 1
rows for case = 1
id= 7ad27714-ac87-4196-bea8-d85614e4d385 run_uid= v2-single-round9-retrieval-hybrid-v02-314d1a0767aa31427f6c1ac8068fed3461cf738cb4e0a0f1890befb0f398f416 version= v2 arm= single preset= single mrr= 0.7089 top1= 0.6 latency= 317.5
metrics= {'mrr': 0.7089, 'top1': 0.6, 'recall5': 0.8, 'recall10': 0.9, 'hit5': 0.8, 'hit10': 0.9, 'symbol_hit10': 0.9, 'items': 30.0, 'errors': 0.0, 'top_k': 10.0, 'latency_ms': 317.5, 'quality_metrics_available': 1.0}
```

- `harness_version="v2"` 显式写入；`mrr/top1/latency_ms` 物化列非空；
- 旧表 `benchmark_runs` 前后均 153 行：本刀对旧表**零写**（I12）；
- 同 `case_id` 复跑返回**同一行**（同 `id` / 同 `run_uid`），未新增、未覆盖。

### 7. 测试与静态检查

#### 命令 3：本刀测试（含新增可复现用例）

```text
$ uv run pytest -o addopts="" -rs tests/test_harness_v2_benchmark_arms.py
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 17 items

tests\test_harness_v2_benchmark_arms.py .................                [100%]

============================== 17 passed in 0.58s ==============================
EXIT:0
```

新增 2 个用例：

- `test_retrieval_metrics_are_deterministic_across_repeated_scoring`：同一
  gold/hits 输入重复调用 `score_item` / `build_detail_row` / `aggregate_rows`，
  结果逐字段相等，且 Top-1=0、首个 gold rank=2、RR=0.5、Recall@5=1.0 等
  定义值与 docs/09 口径一致；
- `test_persisted_retrieval_summary_matches_detail_recompute`：读取本次
  真实落盘的 `retrieval_v2_summary.json` 与 `retrieval_v2_detail.csv`，
  用 detail 重算后与 summary 的六项指标逐项相等（不存在产物时 skip，
  避免污染其它 checkout）。

#### 命令 4：ruff

```text
$ uv run ruff check ../benchmarks/retrieval_v2.py tests/test_harness_v2_benchmark_arms.py
All checks passed!
EXIT:0
```

#### 命令 5：git status --short（本刀相关条目）

```text
$ git status --short -- benchmarks/retrieval_v2.py benchmarks/results/2026-11-06-A-hybrid-v2-round9 benchmarks/results/2026-11-06-A-hybrid-v2-round9-repeat benchmarks/results/2026-11-06-A-hybrid-v2-round9-smoke backend/tests/test_harness_v2_benchmark_arms.py docs/29-harness-v2-slices-h4-h5.md
?? backend/tests/test_harness_v2_benchmark_arms.py
?? benchmarks/results/2026-11-06-A-hybrid-v2-round9-repeat/
?? benchmarks/results/2026-11-06-A-hybrid-v2-round9-smoke/
?? benchmarks/results/2026-11-06-A-hybrid-v2-round9/
?? benchmarks/retrieval_v2.py
?? docs/29-harness-v2-slices-h4-h5.md
EXIT:0
```

`git status --short` 全量共 100 条，均为本刀之前既有条目；本刀只新增上述
脚本/结果目录，并修改既有未跟踪测试文件与 docs/29（**未新建 doc**）。

### 8. 这次对比能说明什么 / 不能说明什么

能说明：

1. v2 harness 可以**真实**调用产品检索栈（同一 `hybrid_search`、同一索引、
   同一 `text-embedding-v4`）跑完 30 题并计算 docs/09 定义的指标；
2. 同索引快照下结果可复现（两次运行逐题一致），且 v2 记录幂等、旧表零写；
3. 在未变的两个示例仓库上，v2 结果与 v1 逐题一致——说明换到 v2 记录链路
   没有改变检索质量。

不能说明：

1. 这不是四臂编排质量对比：检索指标只覆盖「找文件/找符号」，不覆盖
   planner/coder/tester/reviewer 的协作、评审、返工；
2. 不能用总体 -0.0222/-0.0333/-0.0189 断言「v2 比 v1 差」：差异集中在
   CodeHive 自身 10 题，且索引快照不同（v1 为 2026-10-30 前后，本次为
   2026-11-02 快照）；
3. 平均耗时不能横向比较：v1 经 HTTP 后端（含中间件/网络），本次为进程内
   直接调用，2170ms → 318ms 是调用路径差异，不是性能优化结论；
4. 30 题样本量小，单题变化即可造成 0.03 级别波动，不构成统计显著性。

### 9. 局限（必须与结论一起读）

- **索引快照漂移**：CodeHive 索引构建于 commit `328e304`（2026-11-02），
  当前 HEAD 为 `7348571`（2026-11-05），且工作树存在未索引改动。为遵守
  「复用已有索引、不改产品实现」的边界，本次**未重建**索引；因此
  CodeHive 子集反映 11-02 快照，不是 HEAD 实时内容；
- **HNSW 是近似检索**：向量分支只取 40 个候选（`retrieval.py` 的既有常量），
  `ch-003` 的 gold 在 40 候选中缺席、扫描窗口放宽到 200 才出现。这意味着
  「同一索引快照内可复现」，但**重建索引后数字不保证不变**；跨快照对比必须
  把它当作环境差异，而不是模型/实现差异；
- **纯中文查询无关键词兜底**：`query_terms` 对中文按单字分词后过滤掉长度
  <2 的 token，纯中文题（如 `ch-003`/`ch-009`）没有 keyword/symbol 分支，
  只能依赖向量召回；该行为是既有实现，本刀未改，但会放大候选窗口敏感性；
- **外部嵌入依赖**：本次查询嵌入走 `qwen-dashscope/text-embedding-v4`，
  需要网络与 API Key；离线时 `hybrid_search` 会降级为仅关键词，指标不可
  与本结果直接比较；
- **v1 CSV 是冻结历史**：无法在今天的索引上重跑 v1，因此对比是「同数据集 +
  同模式 + 同嵌入模型」，不是「同索引快照」；真正严格的 A/B 需要固定同一
  索引快照后再切换记录链路；
- **`arm="single"` 只是 v2 分区的归属标签**：检索评测与四臂编排无关，
  不能把该行当作 `single` 臂的质量结果；四臂质量仍需真实 LLM 与独立评测；
- 只跑了 `hybrid` 一种模式、一个数据集版本（v0.2），未覆盖 vector/keyword
  消融，也未做多 seed / 置信区间。

### 10. 明确不做

- 不改 `retrieval.py` / `index_service.py` / 其它产品实现，只调用；
- 不改 models/alembic、前端、其它 docs、README、00-index；
- 不改既有 v1 结果 CSV，不调用 `runner.upsert_summary` 改写全局
  `benchmarks/results/summary.csv`；
- 不重建索引、不改 `benchmark_runs` 旧表；
- 不伪造指标：所有数字来自本次真实运行；跑不通时脚本以非零退出并打印
  `[BLOCKED]`，不会写占位值；
- 不新建文档（本节追加在既有 docs/29 末尾）。
