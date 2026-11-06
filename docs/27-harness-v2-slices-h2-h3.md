# 27 · Harness v2 切片合订（二）· H2–H3

> 状态：**合订归档** · 2026-11-06 · 只做合并，不改正文
> 覆盖：本文档由原 `docs/35`–`docs/42` 共 8 份逐刀切片文档合并而成。
> **本文档由原 docs/35–docs/42 合并**（原文件已归档删除，正文与验证证据逐字保留在本文件各小节内）。
> 原编号定位：原文中的 `docs/NN` 交叉引用（如「见 docs/30 §8」）**保持原样、未按新编号改写**；请先用下方映射表把原编号定位到本文档的对应小节，再在该小节内按原 `§N` 找段落。
> 合集主题：H3 ToolPipeline / ExecutionPolicy 门禁 / 审批状态机 / 沙箱执行世界 / ApplyGate、H2 follow-page 只读接口与 SSECompatAdapter、H4 GraphCompiler + RunEngineCore、human_gate 与并发治理、v1 四臂 preset 映射

## 合订说明与原文映射

- 「本文件小节」列按本文 `## 原 docs/…` 小节的出现顺序编号（§1 = 首个小节），与原文编号升序一一对应。
- 原文正文中以 `# ` 开头的行均位于代码围栏内，属 shell / Python 注释，不是文档标题。
- 原文指向旧文件名的相对链接（如 `26-harness-v2-h0-contract-freeze.md`）随原文件删除而失效；请用下表定位，不要按链接跳转。
- 原文的「状态」「明确未完成 / 已知限制」等自我限定表述一律保留，不因合订而上调。

| 原编号 | 本文件小节 | 原标题 |
|---|---|---|
| `docs/35` | §1 | Harness v2 H3 第一刀：ToolPipeline / ExecutionPolicy 门禁 / Approval 状态机 |
| `docs/36` | §2 | Harness v2 H2 第 4 刀：follow/page 只读 HTTP + SSECompatAdapter 翻译层 |
| `docs/37` | §3 | Harness v2 H3 第二刀：持久审批（`approval_requests` + `ApprovalStore`） |
| `docs/38` | §4 | Harness v2 H4 第一刀：GraphCompiler + RunEngineCore（纯 harness 层切片） |
| `docs/39` | §5 | Harness v2 H3 第三刀：SandboxProvider 与执行世界（ReadOnlyView / PatchOverlay / TestSandbox / ApplyGate） |
| `docs/40` | §6 | Harness v2 H2 第 4 刀：Chat 接入 ledger 事件与投影 |
| `docs/41` | §7 | Harness v2 H4 第二刀：human_gate / escalation / amend / supersede / ConcurrencyGovernor |
| `docs/42` | §8 | Harness v2 H4 第三刀：v1 四臂 → RunSpec.preset 映射 + 兼容层（纯函数层） |

---

## 原 docs/35 · Harness v2 H3 第一刀：ToolPipeline / ExecutionPolicy 门禁 / Approval 状态机

> 状态：**H3 第一刀（策略级 + 状态机级）可接收** · 2026-11-05  
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md) §7、§11.1（I6/I7/I9）、§11.3、§12 H3；[26 · H0 契约冻结](26-harness-v2-h0-contract-freeze.md) §5

> **本刀定位**：把 H3 的第一块纯 harness 层地基做出来——`ExecutionPolicy` + `ToolEffect` 的
> fail-closed 门禁（`evaluate_effect`）、固定阶段机（`ToolPipeline`）、以及进程内审批状态机
> （`ApprovalStateMachine`）。本刀**只做策略级判定与内存状态机**，**不声称 H3 Phase 完成**：
> 真实 Docker / 沙箱、`ReadOnlyView` / `PatchOverlay` / `TestSandbox` / `ApplyGate`、
> 持久化审批、以及 Chat/Hooks/MCP/`!command`/`run_tests`/`apply_patch`/`write_file` 的
> 真实接入全部未落地，逐条标注见 §5。

## 1. 本刀范围与交付物

交付物**恰好 3 个文件，全部为新建**，没有修改任何既有文件：

| 类型 | 路径 |
|---|---|
| 新建 | `backend/app/harness/tool_pipeline.py` |
| 新建 | `backend/tests/test_harness_v2_tool_pipeline.py` |
| 新建 | `docs/35-harness-v2-h3-tool-pipeline-slice.md`（本文件） |

- 未改 `backend/app/harness/contracts.py`；未改 `knowledge_invariants.py`、`knowledge.py`、
  `ledger*.py`、`app/models/*`、`alembic/*`、业务/API/前端、`conftest.py`、`pyproject.toml`、
  `docs/25`–`docs/34`（`docs/32`–`docs/34` 由其它子代理并发写入，本刀未触碰）。
- 未执行任何 git 写操作（`add`/`commit`/`stash`/`clean`/`checkout`/`reset`），未删除任何文件，
  未在仓库内创建临时文件；全程只执行只读的 `git status --short`。
- 不建表、不写 migration、不连数据库、不调 LLM/embedding、不发网络、不启 Docker。
- 只 import H0 `contracts.py` 的既有枚举/模型（`ToolEffect`、`ExecutionPolicy`、
  `ApprovalRequest`、`ApprovalDecision`、`ApprovalOutcome`、`ApprovalStatus`、`ApprovalMode`、
  `SideEffectScope`、`NetworkPolicy`、`Enforcement`、`Actor`）；未引入任何新依赖，
  只用标准库 `inspect` / `dataclasses` / `datetime` / `enum` / `collections.abc` / `typing`。

## 2. `evaluate_effect`：ExecutionPolicy 门禁

```python
def evaluate_effect(
    policy: ExecutionPolicy,
    effect: ToolEffect,
    *,
    approval: ApprovalDecision | None = None,
    sandbox_available: bool = True,
) -> GuardDecision
```

`GuardDecision` 是 frozen dataclass：`allowed`、`needs_approval`、`reason`、
`warnings: tuple[str, ...]`、`failure_kind: str | None`（取值来自 docs/25 §11.3 的分类）。

### 2.1 规则表（全部真实实现并被测试覆盖）

| 编号 | 条件 | 结果（`failure_kind`） |
|---|---|---|
| R1 | `effect.read_only=False` 或 `effect.executable=True`，但 `effect.needs_approval=False` | 拒绝 `policy_too_weak` |
| R2 | `effect.read_only=False` 且 `policy.approval` 为 `NEVER` / `DENY` | 拒绝 `policy_too_weak` |
| R3 | 需要审批但 `approval is None`；`policy.approval=ask` 时为 `needs_approval=True` | 拒绝 `approval_unavailable` |
| R4 | 已给出决定的 `outcome != allowed-once`：rejected / cancelled / unavailable | 拒绝 `approval_rejected` / `user_cancelled` / `approval_unavailable` |
| R5 | `effect.executable=True` 且 `effect.enforcement=partial`，而 `policy.enforcement=full` | 拒绝 `sandbox_partial` |
| R6 | `effect.executable=True`、`effect.enforcement=full` 且 `sandbox_available=False` | 拒绝 `sandbox_unavailable`（Docker 缺失 fail-closed） |
| R7 | `effect.network=allowlist` 而 `policy.network=none` | 拒绝 `policy_too_weak` |

放行口径：

- 只读且 `side_effect_scope=none` 的 effect **无审批直接放行**（`needs_approval=False`）；
- 需要审批的 effect 只有两条合法路径：持有 `allowed-once` 的 `ApprovalDecision`，或
  `policy.approval=preapproved` 的策略级预授权（后者必然带 warning：`preapproval_id`
  尚未与持久 `ApprovalDecision` 校验）；
- `executable + enforcement=partial` 在 `policy.enforcement=partial` 下放行但记
  `sandbox_partial` 语义的 warning（subprocess 不是安全边界）；
- `policy.enforcement` 未声明 full、或网络 allowlist 被策略允许等“能力-策略不一致但
  不构成拒绝”的情况，一律转成 warning 而不是静默忽略。

### 2.2 判定顺序（能力硬约束先于审批）

规则求值顺序是 **R1 → R2 → R5/R6 → R7 → R4 → R3**。理由写进 docstring：sandbox 不可用、
策略强度不足属于“审批也无法解除”的硬约束——即使拿到 allowed-once，也不能凭空变出 Docker；
所以先报告 `sandbox_unavailable`，而不是先报 `approval_unavailable`。这条优先级被测试显式
覆盖：`test_sandbox_unavailable_is_reported_even_with_approval` 在 `approval=None` 与
`approval=allowed-once` 两种输入下都断言 `sandbox_unavailable`。

### 2.3 已落地判定样例（与测试一一对应）

| 输入 | 判定 |
|---|---|
| 只读 + `scope=none` + 只读策略（preapproved） | `allowed=True`，`needs_approval=False`，无 warning |
| `write_file` 形状的写 effect + `policy.approval=never` | `allowed=False`，`policy_too_weak` |
| 写 effect + `approval=ask` + `approval=None` | `allowed=False`，`needs_approval=True`，`approval_unavailable` |
| 写 effect + `approval=ask` + rejected / cancelled / unavailable | `allowed=False`，`approval_rejected` / `user_cancelled` / `approval_unavailable` |
| 写 effect + `approval=ask` + `allowed-once` | `allowed=True`，`needs_approval=False` |
| `run_tests` 形状（executable、enforcement=full）+ `sandbox_available=False` | `allowed=False`，`sandbox_unavailable` |
| executable、enforcement=partial + 策略 enforcement=full | `allowed=False`，`sandbox_partial` |
| executable、enforcement=partial + 策略 enforcement=partial | `allowed=True` + partial warning |
| 写 effect 但 `needs_approval=False`（`model_construct` 绕过契约） | `allowed=False`，`policy_too_weak` |
| `network=allowlist` + `policy.network=none` | `allowed=False`，`policy_too_weak` |
| `needs_approval=True` 的只读 effect + preapproved 策略 | `allowed=True` + “preapproval 未与持久决定校验” warning |

R1 的测试对象用 `ToolEffect.model_construct(...)` 构造：H0 契约的 `ToolEffect` validator
**已经禁止**这种形状，但旧数据 / 反序列化 / model_construct 仍可绕过契约；本刀在门禁层
再防御一次，而不是依赖上游一定合法。

## 3. `ToolPipeline`：固定阶段机

`PipelineStage`：`PRE` / `GUARD` / `APPROVAL` / `EXECUTE` / `POST` / `SETTLED`（值为小写字符串）。

```python
ToolPipeline(policy_resolver=None, sandbox_available=True, executor=None, hooks=None)
async def run(call: ToolCall) -> FrozenToolResult
async def run_many(calls: list[ToolCall]) -> list[FrozenToolResult]
```

`ToolCall` 字段：`call_id`、`tool`、`arguments`、`effect`、`policy`，外加可选
`approval: ApprovalDecision | None = None`（见 §7 契约偏差说明）。
`FrozenToolResult` 字段：`call_id`、`tool`、`status`、`output`、`error`、`stages`、
`approved`、`side_effects_applied`，外加 `warnings: tuple[str, ...]`（post-hook warning 的落点）。

### 3.1 每个终态的 stage 序列与副作用

| 情形 | `status` | `stages` | executor 调用 | `side_effects_applied` |
|---|---|---|---|---|
| 只读、guard 放行 | `completed` | `pre, guard, execute, post, settled` | 1 | `True` |
| 写操作 + allowed-once | `completed` | `pre, guard, approval, execute, post, settled` | 1 | `True` |
| 写操作 + 没有审批决定 | `needs_approval` | `pre, guard, approval, settled` | **0** | `False` |
| guard 拒绝（策略过弱 / rejected / unavailable / sandbox 缺失 / partial 不匹配 / 网络） | `denied` | `pre, guard, settled` | **0** | `False` |
| 审批 `cancelled` | `cancelled` | `pre, guard, settled` | **0** | `False` |
| pre-hook 抛异常 | `failed` | `pre, settled` | **0** | `False` |
| 没有注册 executor（默认） | `failed` + `internal_error` | `pre, guard, execute, settled` | 0（不存在） | `False` |
| executor 自身抛异常 | `failed` + `internal_error` | `pre, guard, execute, settled` | 1 | `True`（可能已部分发生） |
| post-hook 抛异常 | `completed`（只加 warning） | `pre, guard, execute, post, settled` | 1 | `True` |

- **默认不执行**：`executor=None` 时结果是 `failed` + `internal_error: no executor provider ...`，
  绝不静默成功——这条被 `test_default_pipeline_without_executor_fails_closed` 直接断言。
- **hook 语义**：`hooks={"pre_hooks": [...], "post_hooks": [...]}`，按注册顺序执行；
  pre-hook 返回 mapping 时合并进输出（executor 输出优先），返回其它类型只记 warning；
  pre-hook 抛异常 → `failed` 且 executor 调用次数为 0；post-hook 收到已完成（冻结）的
  provisional 结果，抛异常只追加 warning，不改变 `status`、不产生第二份真源。
- **`policy_resolver`**：可选；返回 `ExecutionPolicy` 时覆盖 `call.policy`（用于按会话/快照
  动态选策略），返回 `None` 时沿用调用自带策略；解析失败一律 `failed` + `internal_error`。
- **`run_many`**：顺序执行、不做并发（避免副作用顺序不确定），单个调用被拒绝不影响后续调用。
- **不可变**：`FrozenToolResult` / `GuardDecision` / `ToolCall` 都是 frozen dataclass，
  对结果字段赋值会抛 `FrozenInstanceError`（有测试）。

## 4. `ApprovalStateMachine`：审批状态机

`ApprovalTicket`：`request_id`、`status`、`outcome`、`decided_at`、`expires_at`。

| 操作 | 未知 id | pending | 已决定 allowed-once | 已决定其它 outcome | 已 expire |
|---|---|---|---|---|---|
| `request(request)` | 新建 pending 票据 | 重复 request_id → `ValueError` | 已决定请求 → `ValueError` | 同左 | 同左 |
| `decide(id, outcome)` | `KeyError` | 决定成功，返回 `ApprovalDecision` | 再次决定 → `ValueError`（单次决定） | 再次决定 → `ValueError` | `ValueError` |
| `expire(id)` | `KeyError` | → `unavailable`，`is_executable=False` | `ValueError`（不允许改写决定） | `ValueError` | — |
| `is_executable(id)` | `KeyError` | `False` | `True` | `False` | `False` |

- `expire` 只产生 `ApprovalOutcome.UNAVAILABLE`，**不是允许**；`rejected` / `cancelled` /
  `unavailable` 全部 `is_executable=False`。
- 未知 `request_id` 一律 `KeyError`，不默认放行。
- 进程内实现：没有持久化 `ApprovalRequest` / `ApprovalDecision`，没有接 UI / Future /
 多 worker；`decided_seq` 默认 1 只是占位，真实 ledger seq 属于 H2 持久层。

## 5. 逐条「策略级 / 状态机级」边界标注

| 能力 | 本刀落地 | 验证级别 | 真实组件（未落地，属后续 H3 刀） |
|---|---|---|---|
| 效果分类门禁 | `evaluate_effect` 七条 fail-closed 规则 + warning | 策略级 | 真实 `ToolSpec` 注册表、effect 由工具提供方如实声明 |
| Docker 缺失 fail-closed | `sandbox_available` 注入为 `False` 时拒绝 `executable + full` | 策略级（注入事实，**非真实探针**） | 真实 `SandboxProvider` capability probe、Docker 启停、`docker ps` 探测 |
| subprocess 只标 partial | effect `enforcement=partial`，policy full 时拒绝、policy partial 时只 warning | 策略级 | 真实 subprocess 执行、资源限制（`ResourceLimits`）强制 |
| 阶段机与零副作用 | `ToolPipeline.run` 固定 pre→guard→(approval)→execute→post→settled，拒绝路径 executor 计数 0 | 状态机级 | 真实 `ReadOnlyView` / `PatchOverlay` / `TestSandbox` / `ApplyGate`、真实工具执行 |
| 审批状态机 | `ApprovalStateMachine` 单次决定、过期不允许、未知 id `KeyError` | 状态机级 | `ApprovalService` 持久化 request/decision、UI 审批卡、多 worker 一致性、超时驱动 |
| 审批与执行衔接 | `ToolCall.approval` 携带已决定结果，guard 只认 `allowed-once` | 策略级 | 真实审批流水线（提问 → UI → 决定 → 唤醒执行）、`preapproval_id` 与持久决定校验 |
| Hooks | pre/post hook 顺序、异常语义（阻止执行 / 只加 warning） | 状态机级 | 真实 Hooks 加载、信任边界、`!command` 解析 |
| 工具接入 | 未接任何真实工具；executor 是注入的替身 | 未落地 | Chat 工具、MCP、`run_tests`、`apply_patch`、`write_file`、`!command` 全部收归同一流水线 |
| 审计事件 | 未产生 `tool/call` / `tool/result` ledger 事件 | 未落地 | H2 ledger 写入与 projection 更新 |
| 超时语义 | `expire` → `unavailable`（按 §11.3 的 `approval_unavailable` 归类） | 状态机级 | §11.3 的 `approval_timeout` 分类尚未有对应 `ApprovalOutcome`（契约缺口，见 §7） |

明确**不声称**：H3 Phase 完成；「拒绝/超时/刷新/多 worker 零副作用」全链路达标；
「Docker 缺失 fail-closed 的真实运行测试」达标（本刀只验证注入 `sandbox_available=False`
时的策略判定，不是真实 Docker 探测）。

## 6. 验证（原样输出与 exit code）

环境：Windows / PowerShell 7，工作目录 `D:\Develop\Code project\agent_develop\CodeHive`；
命令 1–3 在 `backend/` 下执行；裸 `uv run` 会因默认缓存目录报 `os error 5`（docs/26 §5 已记录），
因此统一前置：

```powershell
$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r1-h3-uv-cache'
```

缓存目录在仓库外（`%TEMP%`），未在仓库内产生新文件。以下均为本刀最终代码上的真实运行结果。

### 命令 1

```text
uv run pytest -q tests/test_harness_v2_tool_pipeline.py -rs
.................................................                        [100%]
pytest_exit=0
```

49 个点 = 本刀 49 个用例全部通过；输出无 `s`/`skip` 标记（`-rs` 无 skip 报告），无 warning。
`exit code: 0`。

### 命令 2

```text
uv run pytest -q tests/test_harness_v2_contracts.py tests/test_harness_v2_knowledge_invariants.py tests/test_harness_v2_tool_pipeline.py
........................................................................ [ 75%]
........................                                                 [100%]
pytest_exit=0
```

96 个点 = 既有 47 个用例（H0 契约 + H1 不变量）与 49 个本刀用例全部通过，无 skip。
`exit code: 0`。

### 命令 3

```text
uv run ruff check app/harness/tool_pipeline.py tests/test_harness_v2_tool_pipeline.py
All checks passed!
ruff_exit=0
```

`exit code: 0`。新模块与新测试零 ruff 违规；`except Exception  # noqa: BLE001` 与仓库既有
`answer.py` / `stream.py` 的写法保持一致（用于说明“这里必须 fail-closed 兜底”的意图）。

### 命令 4

```text
git status --short
 M README.md
 M backend/app/kb/retrieval.py
 M backend/app/main.py
 M backend/app/models/__init__.py
 M backend/app/services/chat/answer.py
 M backend/app/services/chat/prepare.py
 M backend/app/services/chat/stream.py
 M backend/app/services/chat/types.py
 M docs/00-index.md
 M docs/06-multi-agent.md
?? backend/alembic/versions/a7d3f9c1e5b8_add_knowledge_and_command_tables.py
?? backend/alembic/versions/c4e8b2f6a1d9_add_approval_requests.py
?? backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py
?? backend/app/api/harness_events.py
?? backend/app/harness/
?? backend/app/models/approval.py
?? backend/app/models/knowledge.py
?? backend/app/models/ledger.py
?? backend/tests/fixtures/
?? backend/tests/test_harness_v2_approval_store.py
?? backend/tests/test_harness_v2_chat_ledger.py
?? backend/tests/test_harness_v2_contracts.py
?? backend/tests/test_harness_v2_evidence_adapter.py
?? backend/tests/test_harness_v2_knowledge.py
?? backend/tests/test_harness_v2_knowledge_invariants.py
?? backend/tests/test_harness_v2_knowledge_tables.py
?? backend/tests/test_harness_v2_ledger.py
?? backend/tests/test_harness_v2_ledger_repository.py
?? backend/tests/test_harness_v2_ledger_store.py
?? backend/tests/test_harness_v2_sse_compat.py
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
git_exit=0
```

`exit code: 0`。说明：本仓库是 H0–H3 多刀并行的工作区，`git status` 里同时出现其它子代理
并发新增的文件（`backend/app/models/approval.py`、`backend/app/api/harness_events.py`、
`backend/tests/test_harness_v2_sse_compat.py`、`backend/tests/test_harness_v2_approval_store.py`、
`backend/alembic/versions/c4e8b2f6a1d9_*`、`backend/app/main.py` 等）；本刀自己的新增严格是
3 个文件：`backend/app/harness/tool_pipeline.py`、
`backend/tests/test_harness_v2_tool_pipeline.py`、
`docs/35-harness-v2-h3-tool-pipeline-slice.md`。未修改任何既有文件、未删除任何文件。

## 7. 自审

### 7.1 零副作用是否真的用计数器验到

是。测试里的 `RecordingExecutor` 是真实 async callable，每次被调用就 `calls.append(call)`；
断言直接看 `len(executor.calls)`，不是只看 `side_effects_applied` 字段：

- 断言 **executor 0 次** 的用例：写操作 + `never` 策略、写操作无审批、rejected / cancelled /
  unavailable 三种 outcome（参数化）、`sandbox_unavailable`、`policy_too_weak`（R1）、
  `network=allowlist` 被拒、partial executable 在 full 策略下被拒、pre-hook 异常、
  policy_resolver 收紧策略。
- 断言 **executor 1 次** 的用例：只读放行、allowed-once 写操作、partial executable 在
  partial 策略下放行、pre-hook 正常、post-hook 异常、executor 自身抛异常。
- `run_many` 用例用 `[call_id for call in executor.calls] == ["call-1", "call-3"]` 证明被拒绝的
  `call-2` 确实没有触达 executor。

### 7.2 是否越界

- 只新建 3 个文件，未改任何既有文件（`contracts.py` 原样，`git status` 中没有它的修改标记）。
- 未碰 `docs/32`–`docs/34`（其它子代理并发写入），未碰 `conftest.py` / `pyproject.toml` /
  `models/*` / `alembic/*` / API / 前端。
- 未执行任何 git 写操作；未删除文件；未在仓库内建临时文件（`UV_CACHE_DIR` 指向 `%TEMP%`）。
- 测试纯本地、无 DB、无网络、无 Docker、无 skip，`-rs` 无 skip 报告。

### 7.3 契约是否够用（缺口与偏差，未改契约）

`contracts.py` 足够承载本刀，但有 5 处需要显式说明（本刀均**不改契约**）：

1. **`ToolEffect` validator 已禁止 R1 形状**：`read_only=False` 必须有
   `needs_approval=True`。所以 R1 的测试用 `ToolEffect.model_construct` 绕过契约，验证门禁
   自身的防御性。若未来接受旧数据/反序列化输入，门禁层这道检查是必要的。
2. **`GuardDecision` 没有 `approved` 字段**（任务书的字段列表也没有）。本刀没有加字段，
   而是在 pipeline 内用 `_approval_was_granted(call, policy)` 从“已放行 + effect 需要审批 +
   持有 allowed-once 或 preapproved”还原 `approved` 标记。
3. **`ToolCall` 需要携带已决定审批**：`run(call)` 签名按任务书固定为单参数，因此
   `ToolCall` 增加可选字段 `approval: ApprovalDecision | None = None`（默认 None，不影响
   其它字段与构造方式）。
4. **`FrozenToolResult` 需要一个 warning 落点**：post-hook 异常“只加 warning”必须有可观测位置，
   因此增加 `warnings: tuple[str, ...] = ()`；status / output / stages 等既有语义不变。
5. **§11.3 有 `approval_timeout`，但 `ApprovalOutcome` 没有超时取值**：
   `expire` 只能产生 `unavailable`，本刀按 `approval_unavailable` 归类，**不声称**覆盖
   `approval_timeout` 分类；这属于契约与失败分类的缺口，留待后续 H3 刀统一（不在本刀改契约）。

另：`policy_resolver` 的语义（返回非 None 时覆盖 `call.policy`）任务书未定义，本刀在 docstring
与本文件中显式固定，并用 `test_policy_resolver_can_tighten_the_call_policy` 证明“能收紧策略”。

## 8. 结论与下一刀入口

- 本刀可接收：`evaluate_effect` 的 7 条 fail-closed 规则、阶段机的“拒绝不执行”、
  审批状态机的“单次决定 / 过期不允许 / 未知 id fail-closed”都有真实测试与真实输出。
- **不声称 H3 Phase 完成**：真实 sandbox、审批持久化、工具与 ledger 接入仍全部未落地（§5）。
- 下一刀建议顺序：
  1. `SandboxProvider` 真实 capability probe（Docker 缺失 → `sandbox_available=False`）与
     `ReadOnlyView` / `PatchOverlay` / `TestSandbox` / `ApplyGate`；
  2. `ApprovalService` 持久化 request/decision，替换进程内状态机，补 `approval_timeout` 契约；
  3. 把 Chat 工具、Hooks、MCP、`!command`、`run_tests`、`apply_patch`、`write_file` 逐个收归
     `ToolPipeline`，并产生 `tool/call` / `tool/result` ledger 事件。

---

## 原 docs/36 · Harness v2 H2 第 4 刀：follow/page 只读 HTTP + SSECompatAdapter 翻译层

> 状态：本切片完成（`follow` / `page` 两个只读 HTTP 接口 + v1 SSE 纯函数翻译层 + 22 个用例），**不声称 H2 Phase 完成**；Chat 业务接线、前端 `SessionClient`、删除轮询真源均未开始 · 2026-11-05
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md) §6.1（统一事件真源）、§6.2（投影表）、§6.3（Host/Client 边界：opening frame、`page(after_seq, limit)`、SSECompatAdapter）、§9.3（重建一致性）、§11.2（API 测试矩阵：follow baseline/cursor、v1 SSE 兼容）、§12 H2（`follow/page`）；[28 · H1/H2 小步切片](28-harness-v2-h1-h2-slices.md) §6；[33 · Ledger/Projection repository](33-harness-v2-ledger-repository.md)；[34 · CommandInbox 与 Chat 事件投影](34-harness-v2-command-inbox-and-chat-ledger.md)

## 1. 定位与边界

docs/25 §12 H2 的主链路是 `command → event → projection → SSECompatAdapter`。docs/33 已落 `LedgerStore`（事件/投影 repository），docs/34 已落 `CommandInboxStore` + `ChatLedgerService`。本刀补**只读出口**与**兼容翻译**两块：

1. `app/harness/sse_compat.py`：把 ledger 事件翻译成 v1 SSE 事件名与最小字段的**纯函数**层（无 IO），并提供 opening baseline / 分页帧 / SSE 序列化；
2. `app/api/harness_events.py`：`GET /api/harness/streams/{stream_id}/page` 与 `GET /api/harness/streams/{stream_id}/follow`；
3. `app/main.py` 只追加 2 行（import + `include_router`）；
4. `tests/test_harness_v2_sse_compat.py`（22 用例）与本文档。

边界（严格不做）：

- **未接 Chat 业务路径**：`/chat`、`/chat/stream`、`services/chat/*`、`agents/*` 一行未改；`ChatLedgerService` 仍未被任何路由调用；旧 `messages` 表仍不由 projector 写入。
- **未做前端 `SessionClient`**：浏览器侧 `eventWindow + cursor + generation + projectionBaseline` 的维护、baseline/replace/append/prepend/gap repair 全在前端切片。
- **未删除轮询真源**：`frontend/src/features/chat/useChatSession.ts` 的轮询路径原样保留，docs/25 §12 H2「删除活跃 Run 轮询作为真源的路径」未执行。
- 只读：不写 ledger / 投影，不执行 command，不建表，不建迁移。
- 不改 `app/api/chat.py`（现有 `/chat/stream` 的 `format_sse` 原样保留）、`services/chat/*`、`models/*`、`alembic/*`、`harness/ledger*.py`、`harness/chat_ledger.py`、`harness/command_inbox.py`、`tests/conftest.py`、`pyproject.toml`、前端、`docs/25`–`docs/37`、`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`。
- **不声称 H2 Phase 完成**：docs/25 §12 H2 的退出条件（Chat 接入、断线/gap/generation 全套、v1 SSE 逐字段兼容对照）仍未达成。

## 2. 交付物（5 个文件：2 个新建 py + main.py 追加 + 1 个测试 + 本文档）

| 类型 | 路径 | 内容 |
|---|---|---|
| 新建 | `backend/app/harness/sse_compat.py` | `V1_EVENTS` / `V1_MINIMUM_FIELDS` / `LEDGER_TO_V1`、`to_v1_event`、`to_event_item`、`make_cursor`、`stream_generation`、`baseline_frame`、`page_frame`、`format_sse`（全部纯函数，无 IO） |
| 新建 | `backend/app/api/harness_events.py` | `APIRouter(prefix="/api/harness", tags=["harness"])` + `read_page` + `follow_stream` + 常量 |
| 追加 | `backend/app/main.py` | 仅 2 行：`from app.api import harness_events`、`app.include_router(harness_events.router)` |
| 新建 | `backend/tests/test_harness_v2_sse_compat.py` | 22 个用例（16 个纯函数 + 6 个真实 PG/HTTP） |
| 新建 | `docs/36-harness-v2-follow-page-and-sse-compat.md` | 本文件 |

## 3. API 与实现要点

### 3.1 `sse_compat.py`：v1 事件映射表

事件名与最小字段**逐字对齐** `backend/tests/fixtures/harness_v2/sse_v1_events.json`（v1 权威清单）与 `tests/test_harness_v2_contracts.py` 的 `SSE_MINIMUM_FIELDS`。模块内不做 IO，故常量是复制而非读取夹具；测试 `test_v1_constants_match_golden_fixture` 反查夹具，两处一旦漂移即失败。

v1 事件名（8 个，不多不少）：`meta` / `step` / `todo` / `approval` / `question` / `delta` / `error` / `done`。

ledger `type` → v1 `event` 完整映射：

| ledger `type` | v1 event | payload 生成规则 | 无对应时的行为 |
|---|---|---|---|
| `user/message` | `meta` | 仅当 payload 含 `conversation_id` / `citations` / `injection_warnings` / `skill` / `compacted` 之一；`conversation_id` 缺省取 `event.stream_id`，`citations`/`injection_warnings` 缺省 `[]`，`skill` 缺省 `null`，`compacted` 缺省 `false` | 不含上述任一键 → 返回 `None`（跳过）。理由：v1 的 `meta` 是「会话开场卡」，不是「每条用户消息」；无条件产出会把每轮消息都翻成重复 meta |
| `assistant/message` | `done` | `conversation_id`（payload 或 `stream_id`）、`message_id`（payload 的 `message_id`/`id` 或 `event_id`）、`citations`、`unverified_refs`、`content`（`content` 或 `text`）、`rewritten_refs`、`changed_files` | 恒有 `done`。ledger 只存「完整 assistant 消息」（docs/25 §6.1：逐 token delta 不入库），所以它天然对应 v1 终态帧 |
| `assistant/delta` | `delta` | `{"text": ...}` | 恒有 `delta`。这是**瞬态**事件类型（H2 不写库），保留映射是为了将来 transport 直接复用同一翻译层，不代表库里会有这类事件 |
| `run/step` | `step` | `id`（`id`/`step_id`/`event_id`）、`tool`（`tool`/`name`）、`status`（`running|done|error`，不认识的值归一为 `running`）、`args`（JSON 值压成字符串）、可选 `summary` | 恒有 `step`。v1 卡片只有三态，是瞬时 UI 状态而非审计事实，故不编造新状态 |
| `tool/call` | `step` | `status` 固定 `running`，`id` 取 `call_id`/`id`/`event_id`，`args` 压成字符串 | 恒有 |
| `tool/result` | `step` | `status`：`failed`/`error`/`cancelled`/`timeout`/`rejected` 或 payload 带 `error` → `error`，否则 `done` | 恒有 |
| `todo/updated` | `todo` | `{"items": payload["items"]}`，原样透传（v1 前端只读 `items`） | payload 无非空 `items` → `None`（不伪造待办） |
| `approval/asked` | `approval` | `id`（`id`/`request_id`/`event_id`）、`tool`（`tool`/`kind`）、`args`（字符串）、`server`（无则 `null`） | 恒有 |
| `approval/decided` | **无对应** | — | 恒返回 `None`。v1 没有「决定」事件：前端通过 `POST .../interactions` 提交决定后自行清卡，凭空造一个 v1 事件名会破坏「事件名只来自权威清单」的约束 |
| `question/asked` | `question` | `id`、`question`（`question`/`text`）、`options`（字符串数组）、`allow_free_text`（缺省 `true`） | 无题干 → `None`（不伪造问题） |
| `error` / `run/error` | `error` | `{"message": payload.message ?? payload.error ?? payload.detail ?? event.type}` | 恒有。没有 message 时用事件类型兜底，避免产出 `message: null` 的非法帧 |
| 其它（`run/settled`、`knowledge/*`、`command/*` 等） | **无对应** | — | `LEDGER_TO_V1` 里没有该键 → `None`（未知 discriminator 不猜，docs/25 §6.1） |

**「不丢成 error」的落地**：`to_v1_event` 无对应时返回 `None`；页帧 / baseline 用 `to_event_item` 把这类事件保留成 `{"seq","event_id","type","supported": false, "event": null, "data": null}`。客户端能看见「这里有一条事件，但 v1 没有对应帧」，既不是静默丢失，也没有被伪装成 `error`（docs/25 §6.1「只读兼容模式显示为 unsupported，不猜测」）。

**`format_sse`**：`f"event: {name}\ndata: {json}\n\n"`，单行 JSON、`ensure_ascii=False`，与 `app/api/chat.py` 现有实现同形状，但独立实现（未 import、未改动 chat.py）。事件名为空或含换行直接 `ValueError` —— 那会产出非法 SSE 帧，属于实现 bug，应 fail loud。

**帧与游标**：游标统一 `"<generation>:<seq>"`，与 `app/harness/ledger.py` 既有 `LedgerWindow.cursor` 同形，避免客户端为两种游标写两套解析。

- `baseline_frame(stream_id, generation, cursor, tail, projection)` 返回 5 个键：`stream_id` / `generation` / `cursor` / `tail_page` / `projection_baseline`。
  - `tail_page` 每项是 `to_event_item` 的形状；
  - `projection_baseline` 是 `LedgerStore.get_projection` 的原始返回（`{"last_seq","schema_version","snapshot"}`），没有投影时为 `None`；翻译层不解释、不裁剪，交给前端；
  - §6.3 还提到 `header`，但 H0/H2 尚无 header 契约（模型/策略/快照版本等未定稿），本切片**不编造字段**，docstring 里留 TODO。
- `page_frame(events, stream_id, cursor)` 返回 3 个键：`stream_id` / `cursor` / `events`。

### 3.2 `harness_events.py`：路由清单

| 方法 | 路径 | 参数 | 返回 |
|---|---|---|---|
| GET | `/api/harness/streams/{stream_id}/page` | `after_seq`（默认 0，`ge=0`）、`limit`（默认 50，`1..200`） | `200 {"stream_id","cursor","events":[...]}`；越界 `422` |
| GET | `/api/harness/streams/{stream_id}/follow` | 无（订阅起点 = 当前 head） | `text/event-stream`：`baseline` 帧 + 0..N 个 `append` 帧 |

`main.py` 只追加 2 行，路由前缀在 router 上写死为 `/api/harness`（不叠加 `settings.api_prefix`，避免出现 `/api/api/...`）。以 OpenAPI schema 只读核对，注册结果正确：

```text
GET /api/harness/streams/{stream_id}/follow [('stream_id', 'path', True)]
GET /api/harness/streams/{stream_id}/page [('stream_id', 'path', True), ('after_seq', 'query', False), ('limit', 'query', False)]
```

**`page` 的游标语义**：`cursor = "<generation>:<本页最后一条 seq>"`，即**下一页的 `after_seq` 起点**；本页为空时回落到请求里的 `after_seq`。这样客户端可以做 `after_seq = cursor 的 seq 部分` 的增量拉取，不需要额外维护 `has_more`。

**`limit` 越界为什么是 422 而不是静默夹取**：gap repair 依赖客户端知道 `limit` 是否被兑现——若请求 500 却只拿到 200 条，客户端会误判「已到 head」而漏事件。`limit < 1`、`limit > 200`、`after_seq < 0` 都是调用方契约错误，交给 FastAPI 的声明式校验显式返回 422（响应体带字段名），比压成 `200 + 少数据` 更安全。已在 `read_page` docstring 与本文件写明理由。

**`follow` 帧序列与循环**：

1. 进入时读一次 `latest_seq` → `head_seq`，取**窗口尾部**（`after_seq = max(0, head - 50)`、`limit = 50`，即最多最近 50 条，不是「从 0 开始的前 50 条」），再读 `chat` 投影，组 `baseline` 帧；
2. 立即 `yield` `format_sse("baseline", baseline)`，`cursor_seq = head_seq`；
3. 循环：`is_disconnected()` → 退出；连续空转 ≥ `FOLLOW_IDLE_TIMEOUT`（60s）→ 退出；否则 `asyncio.sleep(min(0.5, 剩余空转))` 后 `LedgerStore.page(after_seq=cursor_seq, limit=200)`，有事件就推一帧 `append`（payload = `page_frame`）并把 `cursor_seq` 推到该批最后一条 seq，无事件则继续；
4. 响应头与 `/chat/stream` 一致：`Cache-Control: no-cache, no-transform`、`Connection: keep-alive`、`X-Accel-Buffering: no`。

**空 stream / 不存在的 stream 不抛 500**：`head_seq = 0`、`tail = []`、`projection = None`，仍然发一帧合法 `baseline`（`cursor = "1:0"`），之后按空转上限正常结束。`page` 同理返回 `{"events": []}`。

**`baseline` / `append` 是不是「自创 v1 事件名」？** 不是。`sse_v1_events.json` 约束的是**v1 兼容事件名**（`to_v1_event` 的产出，只有那 8 个）；`baseline` / `append` 是 docs/25 §6.3 定义的 **v2 follow 传输帧**（§6.3「baseline/replace/append/prepend/gap repair」），两者分属不同协议层，测试也据此分开断言。

**已知限制（写进 docstring 与本文件）**：轮询是「定时查库」而不是 PostgreSQL `LISTEN/NOTIFY` 推送；`db` 依赖的 session 在流结束前一直打开，每个并发 follow 占一个连接池位（`pool_size=5 / max_overflow=10`）；`page` / `follow` 只做了全局 API Token 鉴权，**没有** workspace 级授权（与现有 `/api` 路由一致，未新增安全模型）。

### 3.3 generation 语义（读 `LedgerStore` 能力后的决定）

`LedgerStore` 提供 `page` / `window` / `latest_seq` / `get_projection` / `put_projection` / `delete_projection` / `rebuild_projection` / `verify_projection_consistency`，**没有** generation 列，也没有 replace / compact 能力。两个候选都不可用：

- `projection_snapshots.schema_version` 表示「投影快照 payload 的 schema 版本」，与「事件窗口第几代」是两个语义；重用它会让客户端在投影 schema 升级时误判需要整窗替换。
- `len(window)` 实际上就是 `head_seq`（事件条数），任何 append 都会变；拿它当 generation 会让客户端每收到一条消息就整窗替换，等于关掉增量 append。

因此本切片诚实返回常量 `1`（`stream_generation()`），语义写死在 docstring：**generation 一旦变化，客户端必须丢弃本地 `eventWindow` 并用新的 opening frame 原子替换（docs/25 §6.3、§10.3）**；当前 `1 → 1` 表示「没有发生 replace/compact」。`TODO(H2-follow)`：未来接 replace/compact 时，应在 `ledger_events` 增加显式 generation 维度（或新增 `stream_generations` 表），把该函数改为查询，并补「新 generation 原子替换窗口」测试。

### 3.4 测试设计（22 用例）

文件：`backend/tests/test_harness_v2_sse_compat.py`。16 个纯函数用例（无 DB）+ 6 个真实 Postgres / 真实 HTTP 用例。

纯函数部分（同步，不依赖 DB）：

| # | 用例 | 覆盖 |
|---|---|---|
| 1 | `test_v1_constants_match_golden_fixture` | 反查 `sse_v1_events.json`：事件名集合、最小字段、`LEDGER_TO_V1` 的取值都在 v1 清单内（防漂移、防自创） |
| 2 | `test_every_v1_event_name_has_a_producer` | 8 个 v1 事件名各有一个能产出它的 ledger 类型，且都在映射表里 |
| 3–10 | `test_each_v1_event_maps_with_minimum_fields[meta/step/todo/approval/question/delta/error/done]` | 参数化 8 个 name：`to_v1_event` 返回同名 `(name, payload)`，payload 覆盖该事件的**全部**最小字段，且可 JSON 往返 |
| 11 | `test_events_without_v1_counterpart_return_none` | `approval/decided`、`run/settled`、`knowledge/pack-attached`、无会话信息的 `user/message`、无 items 的 `todo/updated`、无题干的 `question/asked` 全部 `None`；`to_event_item` 标 `supported=False` 且保留 seq/type |
| 12 | `test_known_events_are_marked_supported_in_items` | 已知事件在页帧条目里 `supported=True` |
| 13 | `test_tool_and_step_payloads_follow_v1_card_shape` | `tool/call`→running、`tool/result`→done/error、`approval/asked` 四字段、`run/step` 未知 status 归一 running、dict 型 args 压成 JSON 字符串 |
| 14 | `test_format_sse_shape` | `event:` / `data:` / 空行三段、JSON 可解析、非 ASCII 不转义、空名与换行名抛 `ValueError` |
| 15 | `test_baseline_frame_carries_opening_fields` | 键集合恰为 §6.3 的 5 个；tail 条目形状；`projection_baseline` 原样透传；空 tail + `projection=None` |
| 16 | `test_page_frame_shape_and_cursor` | 3 个键；条目顺序与 name；`make_cursor` 格式；`stream_generation() == 1` |

API 部分（`db_session` 真实 Postgres + `httpx.AsyncClient` + `ASGITransport(app)`，真实发出 HTTP 请求；`stream_id` 夹具唯一化并在 `finally` 删两表 + commit）：

| # | 用例 | 覆盖 |
|---|---|---|
| 17 | `test_page_returns_events_after_seq` | 先经 `LedgerStore` 写 3 条事件并 commit；`?after_seq=1` 返回 seq 2/3、`cursor="1:3"`、翻译名 `["done","step"]`；`limit=1` 返回 1 条、`cursor="1:2"`；`after_seq=3` 合法空帧且 `cursor="1:3"` |
| 18 | `test_page_rejects_out_of_range_limit` | `after_seq=-1`、`limit=0/201/-5` 全部 422；`MAX_PAGE_LIMIT == 200` |
| 19 | `test_page_for_unknown_stream_returns_empty_frame` | 不存在的 stream → 200、`events=[]`、`cursor="1:0"`，不 500 |
| 20 | `test_follow_first_frame_is_baseline` | 写 3 条事件 + `chat` 投影并 commit；`follow` 首帧是 `baseline`，含 5 个键、`generation=1`、`cursor="1:3"`、`tail_page` 3 条且 name 为 `["meta","done","step"]`、`projection_baseline.last_seq==3`；无新事件时**只有** baseline 一帧 |
| 21 | `test_follow_unknown_stream_returns_empty_baseline` | 不存在的 stream → 200、`text/event-stream`、只有 1 帧 baseline（`tail_page=[]`、`projection_baseline=None`、`cursor="1:0"`） |
| 22 | `test_follow_tail_is_window_tail_not_head_page` | 把 `DEFAULT_PAGE_LIMIT` 调成 2、写 3 条事件：`tail_page` 是 seq `[2,3]`（窗口尾部）而不是 `[1,2]`（从 0 开始的首页） |

**为什么 follow 用例要把超时调小**：`httpx` 0.28 的 `ASGITransport` 实现是 `await self.app(scope, receive, send)` 跑完后才构造响应（源码里 `assert response_complete.is_set()`），无法在服务端流未结束时读到首帧。因此用例用 `monkeypatch` 把 `FOLLOW_IDLE_TIMEOUT` 调成 0.3–0.4s、`FOLLOW_POLL_INTERVAL` 调成 0.05s，让流按**设计内的空转上限**自然结束，再解析收到的帧——请求仍是一次真实 HTTP 调用（走 FastAPI 路由、真实 DB 查询、真实 SSE 序列化），只是不依赖「读到首帧就关闭」的传输能力。`follow` 的空转上限本身也是为此类「等应用跑完」的测试/网关准备的，见 §3.2。

## 4. 验证（原样输出与 exit code）

环境：Windows + `pwsh`，工作目录 `backend/`。裸 `uv run` 在本沙箱默认缓存目录会报 `os error 5`，按 docs/26 / docs/28 / docs/29 / docs/33 / docs/34 的既有做法把 `UV_CACHE_DIR` 指向仓库外临时目录；`pwsh` 每次调用都是新进程，所以每条命令都在同一条命令里先设置环境变量。实际前置：

```powershell
$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r2-sse-uv-cache'
```

### 命令 1（本刀新测试，带 `-rs`）

```powershell
uv run pytest -q tests/test_harness_v2_sse_compat.py -rs
```

原样输出：

```text
......................                                                   [100%]
```

`exit code: 0`

22 个用例全部通过（16 纯函数 + 6 真实 PG/HTTP，与 §3.4 的表一一对应）。`-rs` 未打印任何 `SKIPPED` / skip reason 行，**本环境真实 Postgres 可用，无 skip**。`pyproject.toml` 的 `addopts = "-q"` 叠加命令行 `-q` 后为 `-qq`，因此只有进度点、没有 `22 passed` 汇总行；`db_session` 夹具走 `database_ready` → `init_db()` → Alembic `upgrade head`，本轮未触发 `pytest.skip`。

### 命令 2（三文件聚焦回归）

```powershell
uv run pytest -q tests/test_harness_v2_sse_compat.py tests/test_harness_v2_chat_ledger.py tests/test_harness_v2_ledger_repository.py
```

原样输出：

```text
.....................................                                    [100%]
```

`exit code: 0`

37 个用例 = 本刀 22 个 + docs/34 的 `test_harness_v2_chat_ledger.py` 8 个 + docs/33 的 `test_harness_v2_ledger_repository.py` 7 个，全部通过（说明本刀对 `LedgerStore` 只有读调用，没有改变既有写入/投影行为）。

### 命令 3（ruff，仅本刀两个新 `.py`、被追加的 `main.py` 与测试文件）

```powershell
uv run ruff check app/harness/sse_compat.py app/api/harness_events.py app/main.py tests/test_harness_v2_sse_compat.py
```

原样输出：

```text
All checks passed!
```

`exit code: 0`

未使用 `# noqa`，未放宽 `pyproject.toml` 的 lint 配置。

### 命令 4（工作区范围）

在仓库根目录执行：

```powershell
git status --short
```

原样输出：

```text
 M README.md
 M backend/app/kb/retrieval.py
 M backend/app/main.py
 M backend/app/models/__init__.py
 M backend/app/services/chat/answer.py
 M backend/app/services/chat/prepare.py
 M backend/app/services/chat/stream.py
 M backend/app/services/chat/types.py
 M docs/00-index.md
 M docs/06-multi-agent.md
?? backend/alembic/versions/a7d3f9c1e5b8_add_knowledge_and_command_tables.py
?? backend/alembic/versions/c4e8b2f6a1d9_add_approval_requests.py
?? backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py
?? backend/app/api/harness_events.py
?? backend/app/harness/
?? backend/app/models/approval.py
?? backend/app/models/knowledge.py
?? backend/app/models/ledger.py
?? backend/tests/fixtures/
?? backend/tests/test_harness_v2_approval_store.py
?? backend/tests/test_harness_v2_chat_ledger.py
?? backend/tests/test_harness_v2_contracts.py
?? backend/tests/test_harness_v2_evidence_adapter.py
?? backend/tests/test_harness_v2_knowledge.py
?? backend/tests/test_harness_v2_knowledge_invariants.py
?? backend/tests/test_harness_v2_knowledge_tables.py
?? backend/tests/test_harness_v2_ledger.py
?? backend/tests/test_harness_v2_ledger_repository.py
?? backend/tests/test_harness_v2_ledger_store.py
?? backend/tests/test_harness_v2_sse_compat.py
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
```

`exit code: 0`

本刀涉及的 5 个文件：`backend/app/api/harness_events.py`（新增，`??`）、`backend/app/harness/sse_compat.py`（新增，包含在未跟踪目录 `backend/app/harness/` 中）、`backend/tests/test_harness_v2_sse_compat.py`（新增，`??`）、`docs/36-harness-v2-follow-page-and-sse-compat.md`（新增，`??`）、`backend/app/main.py`（**唯一修改的既有文件**，`M`，只加了 2 行 import + `include_router`）。其余 `M` / `??` 均为工作区**原有**或其它并行切片的未提交成果（含并行切片的 `backend/app/models/approval.py`、`test_harness_v2_approval_store.py`、`test_harness_v2_tool_pipeline.py`、`docs/35`、`docs/37`、`a7d3f9c1e5b8_*` / `c4e8b2f6a1d9_*` 迁移与 `docs/32`），本刀未读写、未改动。

### 4.1 测试数据清理核对（附加只读检查，不属规定的 4 条命令）

用例结束时按唯一 `stream_id`（`h2-sse-<uuid4>`）删除 `ledger_events` / `projection_snapshots` 行并 commit。测试跑完后用一次性 `uv run python -c`（不落盘）统计：

```text
leftover_events=0 leftover_projections=0
```

`exit code: 0`，开发库中没有本刀测试残留的 `h2-sse%` 行。

### 4.2 路由注册核对（附加只读检查，不属规定的 4 条命令）

用 `uv run python -c` 读 `app.main.app.openapi()`，只读、不落盘：

```text
GET /api/harness/streams/{stream_id}/follow [('stream_id', 'path', True)] responses: ['200', '422']
GET /api/harness/streams/{stream_id}/page [('stream_id', 'path', True), ('after_seq', 'query', False), ('limit', 'query', False)] responses: ['200', '422']
```

`exit code: 0`，确认 `main.py` 的 2 行追加生效，且路径没有 `/api/api` 双前缀。

## 5. 明确未完成

- **未接 Chat 业务路径**：`/chat`、`/chat/stream`、`services/chat/*`、`agents/*` 未改；写事件仍只有 `ChatLedgerService`（也未被路由调用）；`command → event` 的 `causation_id` / `correlation_id` 自动接线未做。
- **未做前端 `SessionClient`**：`eventWindow + cursor + generation + projectionBaseline`、baseline/replace/append/prepend/gap repair、断线重连全部未实现；本刀只提供 Host 侧只读出口。
- **未删除轮询真源**：`useChatSession.ts` 的轮询路径原样保留（docs/25 §12 H2 的另一半）。
- **generation 固定为 1**：没有 replace/compact 语义、没有持久化 generation 维度；`baseline` 里的 `generation` 目前恒为 1（§3.3 已说明理由与 TODO）。
- **`header` 未实现**：§6.3 的 opening frame 还有 `header`，H0/H2 没有该契约，本切片不编造。
- **follow 是轮询不是推送**：固定 0.5s 查库，未接 `LISTEN/NOTIFY` / 事件总线；每个 follow 占用一个 DB 连接直到流结束（池上限 5+10）。
- **无 workspace 级授权**：两个接口只受全局 `API_TOKEN` 保护（与现有 `/api` 路由一致），没有校验 `stream_id` 属于哪个 workspace；多租户/分享场景前必须补。
- **`approval/decided`、`run/settled` 等无 v1 对应**：只以 `supported=False` 出现在页帧中，v1 前端不会消费它们（符合「不猜」），但也没有对应的 v2 传输帧消费方。
- **`assistant/delta` 映射虽在，但 H2 不写 delta 事件**，没有任何调用方会触发它；等 transport 切片复用。
- **未做 v1 SSE 逐字段兼容对照测试**：本刀只保证「翻译器产出的 payload 覆盖 v1 最小字段」这一层，没有把真实 `/chat/stream` 输出与本翻译层逐字段 diff（那是 docs/25 §12 H2 退出条件之一）。
- **未建表、未写迁移、未演练 `downgrade()`**；H3 ToolPipeline 持久审批、H4 RunEngineCore、H5 UI projection 未开始。
- **未声称 H2 Phase 完成**；未提交、未推送；未执行任何 git 写操作。

## 6. 下一步

按 docs/25 §12 H2 / §6.3 的顺序，在本刀之上：

1. 把 `CommandInboxStore` + `ChatLedgerService` 接进 `/chat` 写入路径（`command/accepted` → `user/message` → `assistant/message`），再让 `/chat/stream` 改由 `sse_compat` 从 ledger 翻译（真正的 SSECompatAdapter 接线）；
2. 前端 `SessionClient` 接 `follow` / `page`，用 `cursor + generation` 做 baseline/append/gap repair，随后才能删除轮询真源；
3. 补断线 / gap / generation 的端到端测试（含 replace/compact 后的整窗替换），以及 `header` 契约与 workspace 级授权；
4. 评估把轮询换成 `LISTEN/NOTIFY` 或事件总线，并限定并发 follow 数。

## 7. 自审

- **是否真发 HTTP**：是。§3.4 的 6 个 API 用例全部通过 `httpx.AsyncClient(transport=ASGITransport(app=app))` 真实调用 `GET /api/harness/streams/{id}/page|follow`，进入 FastAPI 路由、执行真实 `LedgerStore.page/latest_seq/get_projection` 查询并返回真实响应；不是只调函数、不是 mock 路由、也没有用 `dependency_overrides` 替换数据库（写用 `db_session`，读用路由自己的 `get_db`，靠 `commit` 后的跨 session 可见性联通，这本身也验证了真实事务边界）。
- **测试是否只测首帧**：`follow` 的两个用例断言帧列表长度为 1（除 baseline 外没有 append），证明空转上限生效、测试不会挂死；`page` 用例覆盖了非空、单条、已到 head 三种页。
- **清理是否真做**：`stream_id` 夹具在 `finally` 删除事件与投影并 commit；§4.1 只读统计残留为 0。
- **是否越界**：只新建 5 个文件（2 个 `app/` 下的 `.py` + 1 个测试 + 本文档；`main.py` 只追加 2 行 import 与 `include_router`，无其它改动）；没有 git 写操作、没有删除任何已有文件、没有清理工作区；没有读 / 碰 `docs/32`–`docs/37` 中的其它切片文档；`UV_CACHE_DIR` 指向仓库外临时目录，未在仓库内产生缓存或临时文件。
- **映射是否自创事件名**：否。`V1_EVENTS` 与 `V1_MINIMUM_FIELDS` 由 `sse_v1_events.json` 反查（用例 1），`to_v1_event` 内部还有一道 `name not in V1_EVENTS → ValueError` 的自检；`approval/decided` 等无对应类型明确返回 `None` 而不是编造。
- **generation 是否含糊**：不含糊。`stream_generation()` 返回常量 1，docstring 写清「为何不用 `schema_version` / `len(window)`」以及 replace/compact 落地时的 TODO；文档 §3.3 同步记录。

---

## 原 docs/37 · Harness v2 H3 第二刀：持久审批（`approval_requests` + `ApprovalStore`）

> 状态：本切片完成（真实 Postgres 读写、一次性决定、超时 fail-closed、迁移单 head），**不声称 H3 Phase 完成**（ToolPipeline 全量接线 / FastAPI 端点 / 旧审批 UI 替换仍未做）；2026-11-05
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md) §7.2 / §7.3 / §9.1 / §11.1 I6 / §11.3 / §12 H3、[28 · H1/H2 小步切片](28-harness-v2-h1-h2-slices.md) §6

## 1. 定位与边界

docs/25 §12 H3 要求「`ApprovalService` 持久化 request/decision；进程内 Future 降级为 shim 后删除」，§9.1 定义了 `approval_requests` 表，§11.1 I6 要求「高风险工具在 approval allowed-once 前零副作用」，§7.2 规定 `rejected / cancelled / unavailable / timeout` 都按拒绝。

本刀只补**持久审批数据层**：

- 新建 `approval_requests` 表与 Alembic migration；
- 新建 `ApprovalStore`：登记（幂等）、查询、一次性决定、超时失效、可执行判定；
- 用真实 Postgres 证明：重复 `ask` 只有一行且不覆盖已决定结果、重复 `decide` 被拒绝、`unavailable` 不可执行、过期批量失效只命中过期 pending、不 commit 时同 session 可见（flush 生效）。

**fail-closed 是唯一语义**：只有 `status="decided"` 且 `outcome="allowed-once"` 才是可执行；`pending` / `rejected` / `cancelled` / `unavailable` / 不存在一律不可执行。超时写 `unavailable`，**不是允许**。

严格不做：

- 不实现进程内 Future / `ApprovalService` 编排 / ToolPipeline 接入；不改 `harness/tool_pipeline.py`、`contracts.py`、`ledger*.py`、`chat_ledger.py`、`command_inbox.py`。
- 不接 FastAPI 审批端点、不改任何 Service / API / Agent / 前端；不改现有审批 UI 路径。
- 不建其它表，不改 docs/25–docs/36，不改 `conftest.py` / `pyproject.toml`。
- 不声称 H3 Phase 完成，不声称多 worker 审批广播或 `follow` 推送已落地。

## 2. 交付物（6 个文件）

| 类型 | 路径 | 内容 |
|---|---|---|
| 新建 | `backend/app/models/approval.py` | `ApprovalRequestRecord`（表 `approval_requests`） |
| 只追加 | `backend/app/models/__init__.py` | +1 import、`__all__` +1 项；既有行未动 |
| 新建 | `backend/alembic/versions/c4e8b2f6a1d9_add_approval_requests.py` | `down_revision = 'a7d3f9c1e5b8'` |
| 新建 | `backend/app/harness/approval_store.py` | 持久 `ApprovalStore` |
| 新建 | `backend/tests/test_harness_v2_approval_store.py` | 12 个用例（8 个函数，含 5 组参数化；11 个走真实 PG） |
| 新建 | `docs/37-harness-v2-persistent-approval.md` | 本文件 |

## 3. 表结构与迁移

### 3.1 `approval_requests` 列

只使用跨方言类型（`Uuid` / `String` / `Integer` / `Boolean` / `JSON` / `DateTime(timezone=True)`），**无外键**。

| 列 | 类型 | 可空 | 默认 | 说明 |
|---|---|---|---|---|
| `id` | `Uuid` | 否 | `new_uuid()`（Python 侧） | 主键 |
| `request_id` | `String` | 否 | — | 业务键，唯一约束 `uq_approval_requests_request_id` |
| `stream_id` | `String` | 否 | — | 所属事件流 |
| `kind` | `String(32)` | 否 | — | `tool` / `plan` / `diff` / `question` / `escalation` |
| `status` | `String(16)` | 否 | `"pending"` | 仅 `pending` / `decided` |
| `outcome` | `String(32)` | 是 | — | `allowed-once` / `rejected` / `cancelled` / `unavailable` |
| `payload` | `JSON` | 否 | `dict`（Python 侧） | 请求上下文摘要，不存源码 / patch 等大对象 |
| `policy_id` | `String` | 是 | — | 执行策略标识 |
| `asked_seq` | `Integer` | 否 | `0`（ORM）/ 调用方通常写 >= 1 | 请求发生时的事件序号 |
| `decided_seq` | `Integer` | 是 | — | 决定发生时的事件序号 |
| `expires_at` | `DateTime(timezone=True)` | 是 | — | 超时时间；过期后按 `unavailable` 处理 |
| `updated_at` | `DateTime(timezone=True)` | 否 | `now()` | `TimestampMixin` |
| `created_at` | `DateTime(timezone=True)` | 否 | `now()` | `CreatedAtMixin` |

索引：`ix_approval_requests_stream_status (stream_id, status, created_at)`。

约束：主键 `id`；唯一约束 `uq_approval_requests_request_id (request_id)`。

迁移文件内列序与 ORM metadata **逐列一致**（`TimestampMixin` 的 `updated_at` 排在继承来的 `created_at` 之前），实测：

```text
['id', 'request_id', 'stream_id', 'kind', 'status', 'outcome', 'payload', 'policy_id', 'asked_seq', 'decided_seq', 'expires_at', 'updated_at', 'created_at']
```

### 3.2 Alembic 链

| 项 | 值 |
|---|---|
| revision | `c4e8b2f6a1d9` |
| down_revision | `a7d3f9c1e5b8`（本刀开始时当前唯一 head） |
| 文件名 | `backend/alembic/versions/c4e8b2f6a1d9_add_approval_requests.py` |
| `upgrade()` | `create_table('approval_requests', ...)` + `create_index(...)` |
| `downgrade()` | 逆序 `drop_index` → `drop_table` |

已在本机真实 Postgres 执行 `uv run alembic upgrade head`，`uv run alembic current` 为 `c4e8b2f6a1d9 (head)`（截至 docs/37 时点；当前 head 为 `e5b0c9d2a7f1`，见 docs/46）；`uv run alembic check` 输出 `No new upgrade operations detected.`（ORM metadata 与库内结构一致）。

## 4. `ApprovalStore` API 与 fail-closed 规则

### 4.1 API 清单

`class ApprovalStore:`，`__init__(self, session: AsyncSession)`；所有方法 async、不 commit、内部 `flush`。

| 方法 | 行为 | 错误 / 边界 |
|---|---|---|
| `ask(request, *, stream_id=None, asked_seq=0, expires_at=None) -> dict` | 幂等登记。已有同 `request_id` 行则原样返回，**不覆盖**已 decided 状态、payload、`asked_seq`、`expires_at`；否则插入 `pending`。`stream_id` 非 None 覆盖合同值；`asked_seq <= 0` 退回 `request.asked_seq`；`expires_at` 非 None 覆盖合同值。并发用 `begin_nested()` + `IntegrityError` 回读。 | 返回 9 键视图 |
| `get(request_id) -> dict \| None` | 按业务键读取。 | 不存在返回 `None`，不默认放行 |
| `list_pending(stream_id, *, limit=50) -> list[dict]` | 只返回 `status="pending"`，按 `created_at` 升序（同刻用 `id` 稳定排序）。 | `limit < 1` 抛 `ValueError` |
| `decide(request_id, decision, *, decided_seq=None) -> dict` | 单次决定：写 `status="decided"`、`outcome`、`decided_seq`（显式参数优先，否则 `decision.decided_seq`）。 | 不存在抛 `KeyError`；已 decided 再调抛 `ValueError("approval already decided")`；`decision.request_id` 与参数不一致抛 `ValueError` |
| `expire(request_id, *, decided_seq=None) -> dict` | pending → `decided` + `outcome="unavailable"`（超时不是允许）。已 decided 原样返回、不改写。 | 不存在抛 `KeyError` |
| `is_executable(request_id) -> bool` | 仅 `status=="decided"` 且 `outcome=="allowed-once"` 为 `True`。 | 其它全部 `False` |
| `expire_overdue(*, now=None, limit=100) -> int` | 把 `expires_at < now` 的 pending 批量置 `decided` + `unavailable`，返回处理条数；未过期 / 无 `expires_at` / 已 decided 不动。 | `limit < 1` 抛 `ValueError` |

### 4.2 fail-closed 规则表

| 持久状态 | `is_executable` | 说明 |
|---|---|---|
| 不存在 | `False` | 未知 `request_id` 不默认放行 |
| `pending` | `False` | 未批准前零副作用（I6） |
| `decided` + `allowed-once` | `True` | 唯一放行态；一次性使用由上层消费 |
| `decided` + `rejected` | `False` | 拒绝 |
| `decided` + `cancelled` | `False` | 取消 |
| `decided` + `unavailable` | `False` | 超时 / 审批不可用，**不是允许** |

### 4.3 实现要点

- **事务边界**：全部方法不 commit（包括 `expire_overdue`），由调用方控制事务。`SessionLocal` 关闭了 `autoflush`，写方法显式 `flush` 保证同 session 后续读取可见（测试 7 专门锁定）。
- **`ask` 幂等与并发**：先查 `request_id` 命中即返回；插入包在 `session.begin_nested()` 保存点内，撞 `uq_approval_requests_request_id` 时捕获 `IntegrityError` 再回读。保存点回滚不破坏调用方外层事务。
- **一次性决定**：`decide` 先按 `request_id` 读取并检查 `status == decided`，重复决定不会产生第二次写入；并发下的最终防线仍是唯一业务键与状态检查，跨 worker 广播不在本刀。
- **超时语义**：`expire` / `expire_overdue` 写 `outcome="unavailable"`；`expire` 对已 decided 行是只读空操作，绝不把允许改写成拒绝，也绝不把拒绝改写成允许。
- **payload 摘要**：只写 `{"description": request.description}`，不存大对象。
- **时间**：写入与比较前把 naive datetime 按 UTC 补齐，与 `timestamptz` 往返一致。
- **类型红线**：无 JSONB / ARRAY / VECTOR / 原生 PG 类型；无 legacy `Query`；无 `# noqa`、未放宽 lint。

## 5. 测试设计（12 个用例，其中 11 个走真实 PG）

`backend/tests/test_harness_v2_approval_store.py` 使用 `db_session` 夹具（真实 Postgres），模块级 `pytestmark = pytest.mark.asyncio(loop_scope="session")`。第 1–7 个用例（含参数化共 11 例）读写真实库；第 8 个用例只校验视图键集合，不依赖数据库。每个数据用例通过 `approval_keys` 夹具拿到唯一 `(req-<uuid4>, stream-<uuid4>)`，`finally` 按 `stream_id` 删除 `approval_requests` 本用例行并 commit。

| # | 用例 | 覆盖 |
|---|---|---|
| 1 | `test_ask_is_idempotent_and_never_overwrites_decided` | 两次 `ask` 只有 1 行，第二次不覆盖 payload；`decide` 后再次 `ask` 返回 decided 且 outcome / decided_seq 不被覆盖 |
| 2 | `test_decide_writes_outcome_once_and_rejects_repeat_or_unknown` | `decide` 写 `outcome="allowed-once"`、`decided_seq` 显式覆盖；重复 `decide` 抛 `ValueError("approval already decided")`；未知 id 抛 `KeyError`；失败后既有决定与事务可继续使用 |
| 3 | `test_is_executable_is_fail_closed`（5 组参数化） | `allowed-once` → True；`rejected` / `cancelled` / `unavailable` / `pending` / 不存在 → False |
| 4 | `test_expire_marks_unavailable_and_never_allows` | `expire` 后 `outcome="unavailable"`、不可执行；再次 `expire` 不修改已决定行；未知 id 抛 `KeyError` |
| 5 | `test_expire_overdue_only_touches_overdue_pending` | 两条过期 pending 按 `limit` 分批处理；future / 无 `expires_at` 保持 pending；已 decided 的 rejected 不被改写；`limit < 1` 抛 `ValueError` |
| 6 | `test_list_pending_returns_only_pending_in_created_order` | 3 条中 1 条已决定，只返回 2 条 pending；按 `created_at` 升序；`limit` 生效；其它 stream 返回空；`limit < 1` 抛 `ValueError` |
| 7 | `test_writes_visible_in_same_session_without_commit` | 不 commit 时 `ask` 后 `get` 可见、行数 1；`decide` 后同 session 读到 decided 与可执行；证明内部 flush 生效 |
| 8 | `test_view_shape_is_stable` | 视图键集合恰为 `request_id/stream_id/kind/status/outcome/asked_seq/decided_seq/expires_at/payload` |

## 6. 验证（5 条命令原样输出与 exit code）

### 命令 1（本刀测试）

```powershell
uv run pytest -q tests/test_harness_v2_approval_store.py -rs
```

原样输出：

```text
............                                                             [100%]
```

`exit code: 0`（12 passed）

### 命令 2（本刀 + 相邻 ledger 回归）

```powershell
uv run pytest -q tests/test_harness_v2_approval_store.py tests/test_harness_v2_ledger_repository.py tests/test_harness_v2_ledger_store.py
```

原样输出：

```text
........................                                                 [100%]
```

`exit code: 0`（24 passed = 12 + 7 + 5）

### 命令 3（ruff，本刀 5 个 `.py`）

```powershell
uv run ruff check app/models/approval.py app/models/__init__.py app/harness/approval_store.py alembic/versions/c4e8b2f6a1d9_add_approval_requests.py tests/test_harness_v2_approval_store.py
```

原样输出：

```text
All checks passed!
```

`exit code: 0`

### 命令 4（Alembic head）

在 `backend/` 执行：

```powershell
uv run alembic heads
```

原样输出：

```text
c4e8b2f6a1d9 (head)
```

`exit code: 0`，仅一条 head，即本刀新 revision。

### 命令 5（工作区范围）

在仓库根目录执行：

```powershell
git status --short
```

原样输出：

```text
 M README.md
 M backend/app/kb/retrieval.py
 M backend/app/main.py
 M backend/app/models/__init__.py
 M backend/app/services/chat/answer.py
 M backend/app/services/chat/prepare.py
 M backend/app/services/chat/stream.py
 M backend/app/services/chat/types.py
 M docs/00-index.md
 M docs/06-multi-agent.md
?? backend/alembic/versions/a7d3f9c1e5b8_add_knowledge_and_command_tables.py
?? backend/alembic/versions/c4e8b2f6a1d9_add_approval_requests.py
?? backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py
?? backend/app/api/harness_events.py
?? backend/app/harness/
?? backend/app/models/approval.py
?? backend/app/models/knowledge.py
?? backend/app/models/ledger.py
?? backend/tests/fixtures/
?? backend/tests/test_harness_v2_approval_store.py
?? backend/tests/test_harness_v2_chat_ledger.py
?? backend/tests/test_harness_v2_contracts.py
?? backend/tests/test_harness_v2_evidence_adapter.py
?? backend/tests/test_harness_v2_knowledge.py
?? backend/tests/test_harness_v2_knowledge_invariants.py
?? backend/tests/test_harness_v2_knowledge_tables.py
?? backend/tests/test_harness_v2_ledger.py
?? backend/tests/test_harness_v2_ledger_repository.py
?? backend/tests/test_harness_v2_ledger_store.py
?? backend/tests/test_harness_v2_sse_compat.py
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
```

`exit code: 0`

本刀新增文件对应：`backend/app/models/approval.py`、`backend/alembic/versions/c4e8b2f6a1d9_add_approval_requests.py`、`backend/tests/test_harness_v2_approval_store.py`、`docs/37-harness-v2-persistent-approval.md`，以及未跟踪目录 `backend/app/harness/` 中的 `approval_store.py`；`backend/app/models/__init__.py` 的 `M` 是追加 1 行 import + 1 项 `__all__`。其余 `M` / `??` 为工作区原有或其它并行切片的未提交成果。全程只执行只读 `git status --short`，未做任何 git 写操作。

## 7. 明确未完成

- 未实现进程内 Future 降级 shim / `ApprovalService` 编排；未把 `ApprovalStore` 接入 ToolPipeline、Chat、`!command`、Hooks、MCP、`run_tests`、`apply_patch`、`write_file`。
- 未接 FastAPI 审批端点（`/api/v2/interactions/{request_id}/decide` 等）、未改 SSE / 前端审批 UI。
- 未实现多 worker 审批广播 / `follow` 推送 / 跨进程唤醒；当前只保证单库单 session 的持久状态与 fail-closed 判定。
- 未实现决定后的「一次性消费」计数（`allowed-once` 的消费凭证与二次使用拒绝由上层 ToolPipeline 负责，本表只持久 outcome）。
- 未演练 `downgrade()`；未做并发双进程插入压测（保存点兜底路径有实现，未做竞态实测）。
- 未改 `docs/25`–`docs/36`、`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`。
- 未声称 H3 Phase 完成；ToolPipeline 全量接线、sandbox full/partial、零副作用端到端仍属后续切片。

## 8. 自审

- **越界**：仅新建上述文件，并对 `backend/app/models/__init__.py` 做追加式修改（1 个 import + 1 个 `__all__` 项）；未改任何禁止文件。
- **真实 DB**：12 个用例中 11 个走 `db_session`（真实 Postgres），非 mock；第 8 个是纯视图形状断言。迁移已在本地库执行，`alembic check` 无差异。
- **迁移链**：`alembic heads` 只有 `c4e8b2f6a1d9 (head)`；`down_revision` 为 `a7d3f9c1e5b8`，未产生分支 head。
- **测试数据**：每用例唯一 `req-` / `stream-`，`finally` 删除并 commit，未在开发库留下本刀用例行。
- **未伪造**：§6 的命令与输出均为本轮真实执行结果。

---

## 原 docs/38 · Harness v2 H4 第一刀：GraphCompiler + RunEngineCore（纯 harness 层切片）

> 状态：本刀完成（**纯内存 / 策略级**），**不声称 H4 Phase 完成** · 2026-11-05
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md) §5（Typed Collaborative Agent Graph）、§10.2–§10.3（端到端流程、恢复与取消）、§11.1 I1/I3/I8/I11/I12、§11.2 GraphCompiler/RunEngineCore 行、§11.3 失败分类、§12 Phase H4

## 1. 定位与边界

本刀是 H4 的**第一刀**：只落地「RunSpec 静态编译」与「Run 内存状态机」两个纯 harness 层组件。

- **只做纯内存 / 策略级**：不调用真实 LLM、不读写真实文件、不启动 Docker / 子进程、不连数据库、不发网络请求。
- **只消费既有契约**：`contracts.py`、`ledger.py`、`knowledge_invariants.py` 均未修改；新增代码只 `import` 既有对象。
- **未接生产链路**：`orchestrator` / `supervisor` / Chat subagents / v1 四臂 benchmark 全部未改；H4 的 A/B/C 三类图可编译运行、真实 `human_gate` 审批、真实 `ApplyGate`、`amend/supersede`、Governor 并发、DB 持久化均**未做**。
- **不声称 H4 退出条件达成**：docs/25 §12:833 的「A/B/C 三类图可编译运行；I1–I4、I8、I11 有测试；v1 benchmark 四臂可比」只做了 I11 的纯内存计数器级证明与部分 I1/I3 形状约束，其余未做。

## 2. 交付物

恰好 4 个**新建**文件，未修改任何既有文件：

| 文件 | 内容 |
|---|---|
| `backend/app/harness/graph_compiler.py` | `CompiledNode` / `CompiledGraph` / `GraphCompilationError` / `compile_spec` / `spec_hash` |
| `backend/app/harness/run_engine.py` | `RunJournalEntry` / `RunSettlement` / `RunEngineCore`（调度、join、cancel、retry、interrupt/resume、journal→LedgerEvent） |
| `backend/tests/test_harness_v2_run_engine.py` | 13 个纯本地用例（无 DB / 无网络 / 无 skip） |
| `docs/38-harness-v2-graph-compiler-and-run-engine.md` | 本文件 |

`CompiledNode` 在任务要求的字段之外保留 `agent_node: AgentNode`（`repr=False` / `compare=False`）：运行引擎的 `node_runner` 需要真实 `AgentNode`，若从编译投影重建会丢失 `input_schema` / `output_schema` / `execution_policy`。该字段不参与节点序、`hash`、`CompiledNode` 比较。

## 3. GraphCompiler

### 3.1 编译产物

- `CompiledNode`：`node_id`、`role`、`depends_on`（**`depends_on` 与 `edges` 的并集**，去重排序）、`depth`、`allowed_tools`（排序）、`evidence_policy`、`budget`、`join`、`human_gate`、`agent_node`。
- `CompiledGraph`：`spec_id`、`nodes`（拓扑序）、`edges`（有效依赖对，排序）、`max_depth`、`hash`。
- `depth` 从 **1** 开始（根节点 depth=1），与 docs/25 §5.7 的 `max_depth` 同口径。
- 节点序 = 按 `(depth, node_id)` 排序：既满足拓扑序，又保证同层按 `node_id` 字典序；同一 spec 重复编译节点序与 `hash` 完全一致。
- `hash = spec_hash(spec)`：对 `spec.model_dump(mode="json")` 的规范化 JSON（`sort_keys=True`、紧凑分隔符、UTF-8）求 sha256 小写 hex，用作 benchmark 的 `spec_hash`。

### 3.2 拒绝规则

所有拒绝都抛 `GraphCompilationError(f"{reason}: {detail}")`；`reason` 从消息前缀解析，前缀稳定。

| 检查 | `reason` | detail 示例 |
|---|---|---|
| `node_id` 重复（契约已挡，仍防御） | `graph_invalid` | `duplicate node_id values: [...]` |
| `edges` / `depends_on` 指向未声明节点 | `graph_invalid` | `edge references undeclared node: ...` |
| 有环（含自环） | `graph_invalid` | `cycle detected among nodes: a, b` |
| `input_schema` / `output_schema` 不在 `known_schemas` | `schema_invalid` | `unknown output_schema 'X' on node 'a'` |
| `allowed_tools` 不在 `known_tools` | `schema_invalid` | `unknown allowed_tools ['kb.delete'] on node 'a'` |
| `join` 非 `all/any/quorum`（契约 Literal 已挡，防御） | `schema_invalid` | `invalid join 'race' ...` |
| 节点数 > `max_nodes` | `budget_exceeded` | `node count 3 exceeds max_nodes=2` |
| 图深度 > `max_depth` | `budget_exceeded` | `graph depth 4 exceeds max_depth=2` |
| 节点 `budget` / `global_budget` 出现负值 | `budget_exceeded` | `negative budget fields ['max_tokens'] ...` |
| `role=applier` 但图中没有任何 `human_gate` 节点 | `graph_invalid` | `applier nodes require a human_gate node in the graph`（契约 `approval_gates` 已使该路径不可达，仍防御） |
| `role=applier` 但没有任何 `human_gate` **祖先** | `policy_too_weak` | `applier 'apply' is not gated by a human_gate ancestor` |
| `preset=single` 但节点数 != 1 | `graph_invalid` | `preset=single requires exactly one node, got 2` |
| `preset=single` 且唯一节点是 `human_gate` / `applier` | `graph_invalid` | `preset=single cannot compile role ...` |

说明：

- `known_schemas` / `known_tools` 传 `None` 时跳过对应注册表校验（纯策略级默认）；这是刻意的，避免在没有注册表的纯单元测试里伪造全局注册中心。
- docs/25 §5.3 的 `unknown_tool` 不在 §11.3 的失败分类表中；本刀按任务口径把未知工具折叠为稳定的 `schema_invalid` 前缀，并在 detail 中写明工具名。
- docs/25 §5.3 的 `typed_edge_mismatch`、`write_tool_before_apply_gate`、`missing_patch_overlay`、`missing_evidence`、`missing_diff_approval`、`nested_delegate_forbidden`、`non_serializable_result` 等**未实现**；它们需要 schema 注册表、ToolEffect/PatchOverlay 与子 Agent 策略，属于后续切片。

## 4. RunEngineCore

### 4.1 调度与 join

- 按 `CompiledGraph.nodes` 的稳定拓扑序逐个调度；本刀**顺序执行**，`max_concurrency` 仅作占位与后续 Governor 接口，docstring 已明确「并发留到后续」。
- `join="all"`：全部依赖 `completed` 才执行；任一依赖 `failed` / `blocked` / `cancelled` → 节点 `blocked`，不调用 `node_runner`。
- `join="any"`：任一依赖 `completed` 即执行；所有依赖都终止且无一完成 → `blocked`。
- `join="quorum"`：完成数 **严格过半**（`floor(n/2) + 1`）即执行；剩余未终止依赖已不足以达到门槛 → `blocked`。
- 依赖失败不立即终止整个 Run：其他可调度分支继续执行（否则 quorum 无法验证），依赖失败节点的下游被 `blocked`，最终 Run 结算 `failed` / `node_failed`。
- `node_runner` 的入参为 `(AgentNode, dict)`，dict 含 `run_inputs` / `upstream`（上游 `NodeResult` 的 JSON dump）/ `attempt`。

### 4.2 失败、重试与终态

- `node_runner` 返回的 `NodeResult.status` 必须是 `completed` 或 `failed`；其他状态（含 `cancelled` / `needs_human` / `superseded`）按契约违反处理：节点 `failed`、`failure_kind=node_failed`、合成 `error.kind=invalid_node_status`。
- `node_runner` 抛异常：在同一节点上有界重试，总尝试次数上限为 `budget["max_attempts"]`（默认 1）；重试耗尽后节点 `failed` + `budget_exceeded`，`error.kind=retry_exhausted`。没有无界循环。
- `node_runner` 返回 `failed`：**不重试**（NodeResult 是语义终态），节点 `failed`，Run 结算 `failure_kind=node_failed`。
- Run 终态优先级：`cancel` → `cancelled` / `user_cancelled`；全部节点 completed → `completed`；`interrupt` → `failed` / `internal_error`；存在失败节点 → `failed`（有 `budget_exceeded` 则优先该值，否则 `node_failed`）；其余防御性 `failed` / `internal_error`。
- 合成失败 `NodeResult` 仍写入 `node_results`，保证终态携带真实错误 envelope（docs/25 §11.3 末段口径）。

### 4.3 cancel / interrupt / resume

- `cancel(reason)`：级联取消。当前节点执行完后停止调度，所有 `pending` 节点补记 `node/cancelled`（**不调用** `node_runner`），结算 `cancelled` / `user_cancelled`；`resume()` 拒绝恢复已取消 Run。
- `interrupt(reason)`：本刀新增的可恢复停机钩子（模拟进程中断 / 测试用）。停止调度且未执行节点保持 `pending`，结算 `failed` / `internal_error`；这是**策略级占位**，不是真实进程崩溃恢复。
- `resume()`：仅支持 `interrupt()` 造成的停机；从既有 settlement 的 journal 续跑，只执行 `pending` 节点；已完成节点的 `node_runner` 调用次数不增加（I11）。再次 `resume()` 已完成 Run 为纯 no-op，不新增 journal 条目。
- 已在 run 中途取消 / 节点失败的 Run 不在本刀 resume 范围：失败节点是否重试、副作用如何回放需要后续切片决定。

### 4.4 journal 与 LedgerEvent

- `RunJournalEntry(seq, type, node_id, payload, created_at)`；`seq` 从 1 连续递增，run 内唯一。
- 事件类型：`run/started`、`node/started`、`node/retry`、`node/completed`、`node/failed`、`node/blocked`、`node/cancelled`、`run/resumed`、`run/settled`。
- `to_ledger_events(settlement, workspace_id=...)` 把 journal 翻译为 `StreamKind.RUN` 的 H0 `LedgerEvent`：
  - `stream_id = run_id`、`seq` 与 journal 一一对应、`event_id = f"{run_id}-{seq}"`；
  - `snapshot_id` / `policy_id` 取 run 上下文；`causation_id` 链接上一条事件，`correlation_id = run_id`；
  - `actor`：run 级 `SYSTEM`，`human_gate` → `HUMAN`，`applier` → `TOOL`，其余节点 `AGENT`；
  - `model_visible=False`（journal 不进入模型上下文）；`payload` 只保留轻量字段，不携带完整 NodeResult output；
  - 只构造对象、**不落库**；测试逐条 `LedgerEvent.model_validate` 通过。

## 5. 验证（原样输出与 exit code）

环境：Windows / PowerShell，工作目录 `backend/`。裸 `uv run` 在本沙箱默认缓存目录会报 `os error 5`，每条命令前均设置：

```powershell
$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r4-graph-uv-cache'
```

### 命令 1

```powershell
uv run pytest -q tests/test_harness_v2_run_engine.py -rs
```

原样输出：

```text
.............                                                            [100%]
```

`exit code: 0`（13 个用例全 PASSED；`-rs` 无 SKIPPED / skip reason 汇总行）

### 命令 2

```powershell
uv run pytest -q tests/test_harness_v2_contracts.py tests/test_harness_v2_run_engine.py
```

原样输出：

```text
..................................                                       [100%]
```

`exit code: 0`（契约回归 + 新用例共 34 个，全 PASSED）

### 命令 3

```powershell
uv run ruff check app/harness/graph_compiler.py app/harness/run_engine.py tests/test_harness_v2_run_engine.py
```

原样输出：

```text
All checks passed!
```

`exit code: 0`

### 命令 4

```powershell
git status --short
```

原样输出（本文件落盘后执行，未做任何 git 写操作）：

```text
 M README.md
 M backend/app/kb/retrieval.py
 M backend/app/main.py
 M backend/app/models/__init__.py
 M backend/app/services/chat/answer.py
 M backend/app/services/chat/prepare.py
 M backend/app/services/chat/stream.py
 M backend/app/services/chat/types.py
 M docs/00-index.md
 M docs/06-multi-agent.md
?? backend/alembic/versions/a7d3f9c1e5b8_add_knowledge_and_command_tables.py
?? backend/alembic/versions/c4e8b2f6a1d9_add_approval_requests.py
?? backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py
?? backend/app/api/harness_events.py
?? backend/app/harness/
?? backend/app/models/approval.py
?? backend/app/models/knowledge.py
?? backend/app/models/ledger.py
?? backend/tests/fixtures/
?? backend/tests/test_harness_v2_approval_store.py
?? backend/tests/test_harness_v2_chat_ledger.py
?? backend/tests/test_harness_v2_contracts.py
?? backend/tests/test_harness_v2_evidence_adapter.py
?? backend/tests/test_harness_v2_knowledge.py
?? backend/tests/test_harness_v2_knowledge_invariants.py
?? backend/tests/test_harness_v2_knowledge_tables.py
?? backend/tests/test_harness_v2_ledger.py
?? backend/tests/test_harness_v2_ledger_repository.py
?? backend/tests/test_harness_v2_ledger_store.py
?? backend/tests/test_harness_v2_run_engine.py
?? backend/tests/test_harness_v2_sse_compat.py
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
```

`exit code: 0`

范围自证：本节 4 条命令只读/只跑测试；`backend/app/harness/` 目录在本刀开始前已是 `??` 未跟踪目录，因此 `git status --short` 不会逐文件列出其中新增的 `graph_compiler.py` / `run_engine.py`；本刀新增路径中可在顶层状态直接看到的只有 `backend/tests/test_harness_v2_run_engine.py` 与 `docs/38-...md`。未执行 `git add` / `commit` / `stash` / `clean` / `checkout` / `reset`，未删除任何文件、未清理工作区。

## 6. 自审

1. **resume 不重复与零执行是否用计数器真实证明？** 是，均为真实 `node_runner` 调用计数，不是断言日志：
   - 正常 3 节点：`calls == {"retrieve":1,"code":1,"review":1}`；
   - 失败阻断：`b` 失败后 `calls.get("c", 0) == 0`；
   - cancel：中途 cancel 后 `c` 为 0；run 前 cancel 时 0 次调用；
   - 重试：`max_attempts=2` 时始终抛异常，调用次数精确为 2（无第 3 次），成功一次即停止；
   - interrupt + resume：中断时 `{"a":1,"b":1}`，resume 后 `{"a":1,"b":1,"c":1,"d":1}`，已完成节点计数未增加；再次 resume 计数与 journal 长度均不变；
   - quorum：4 节点图中 `c` 失败后 `d` 仍被调用 1 次；同图 `join="all"` 时 `d` 调用次数为 0；
   - any：`b` 失败、`a` 完成后 `c` 被调用 1 次。
2. **是否越界？** 只新建 4 个文件；未改 `contracts.py`、`ledger*.py`、`knowledge*.py`、`chat_ledger.py`、`command_inbox.py`、`approval_store.py`、`tool_pipeline.py`、`app/models/*`、`alembic/*`、`services/*`、`api/*`、`agents/*`、前端、`conftest.py`、`pyproject.toml`、`docs/25`–`docs/37`、README、`docs/00-index.md`、`docs/06-multi-agent.md`。未做真实 LLM / provider / benchmark 四臂 / orchestrator 改造。
3. **契约是否够用？** 基本够用，但有三处需要在文档中显式标注：
   - `NodeResult` 没有 `failure_kind` 字段：Run 级 `failure_kind` 放在 `RunSettlement`，节点级失败原因放在 synthetic `NodeResult.error` 与 journal payload；这是本刀的临时口径，后续若要让 `failure_kind` 成为交接物的一部分，需要 H0 契约修订。
   - `AgentNode.budget` 是自由 `dict[str,int]`：`max_attempts` 只是本刀约定的 key，没有 schema 常量；负数会被编译器拒绝，0 由引擎按 1 处理。后续应把预算 key 收敛为显式契约。
   - `RunSpec` 同时有 `edges` 与 `node.depends_on`：契约不要求二者一致，本刀取并集作为有效依赖（避免静默丢边），并在编译产物中暴露排序后的 `edges`；若后续要强制 canonical 形式，应加 `graph_invalid` 校验。
   - `CompiledNode.agent_node` 是任务字段清单外的补充字段，理由见 §2；若评审要求严格字段清单，可改为由 `CompiledGraph` 持有 `RunSpec` 的私有引用，但那会把「编译投影」与「原始 spec」耦合得更紧。

## 7. 明确未完成（不得宣称 H4 完成）

- 真实 provider / LLM 调用、真实 `orchestrator` / `supervisor` / Chat subagents 接入、preset 映射（docs/25 §5.9）全部未做。
- 未落库：RunJournal / NodeResult / LedgerEvent 只构造对象，未写 `ledger_events` 或任何 repository；`spec_hash` 未进入 benchmark 记录。
- 未做真实并发：`max_concurrency` 仅占位，未实现 Governor / seat gate / provider 并发上限。
- 未做真实 `human_gate` 审批、`ApprovalDecision` 消费、`ApplyGate`、`PatchOverlay`、`TestSandbox`。
- 未做 `amend` / `superseded` / 前驱结果缓存、跨进程 resume、真实进程崩溃恢复。
- 未做输出 schema 校验（`NodeResult.output` 对 `output_schema`）、`evidence_policy=required` 的强制校验、`can_escalate` / 子 Agent 工具裁剪。
- 未做 v1 四臂 benchmark 兼容与 `harness_version` 隔离；I1/I2/I4/I8 只有部分形状级覆盖，不声称全部满足。
- 未提交、未推送；未执行任何 git 写操作。

---

## 原 docs/39 · Harness v2 H3 第三刀：SandboxProvider 与执行世界（ReadOnlyView / PatchOverlay / TestSandbox / ApplyGate）

> 状态：**H3 第三刀（provider + 执行世界 + ApplyGate）可接收** · 2026-11-05  
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md) §4.5、§7.2、§7.3、§11.1（I7/I9）、§12 H3；[26 · H0 契约冻结](26-harness-v2-h0-contract-freeze.md) §5；[35 · H3 第一刀](35-harness-v2-h3-tool-pipeline-slice.md)

> **本刀定位**：H3 第一刀只做了策略/状态机层，`sandbox_available` 是调用方注入的布尔值；
> 本刀补上**真实能力探测 + 两类 sandbox provider + 四个执行世界组件**：
> `SandboxProvider`（`SubprocessSandbox` / `DockerSandbox`）、`ReadOnlyView`、
> `PatchOverlay`、`TestSandbox`、`ApplyGate`。  
> **不声称 H3 Phase 完成**：未接 `ToolPipeline` / Chat / `!command` / Hooks / MCP 的调用路径，
> 未写 `workspace/applied` 事件，未做 Docker 资源加固，逐条边界见 §6。

## 1. 本刀范围与交付物

交付物**恰好 3 个文件，全部为新建**，没有修改任何既有文件：

| 类型 | 路径 |
|---|---|
| 新建 | `backend/app/harness/sandbox.py` |
| 新建 | `backend/tests/test_harness_v2_sandbox.py` |
| 新建 | `docs/39-harness-v2-sandbox-and-apply-gate.md`（本文件） |

- 未改 `contracts.py`、`tool_pipeline.py`、`knowledge_invariants.py`、`ledger*.py`、`chat_ledger.py`、
  `command_inbox.py`、`approval_store.py`、`app/models/*`、`alembic/*`、`services/*`、`api/*`、
  `agents/*`、前端、`conftest.py`、`pyproject.toml`。
- 未碰 `docs/25`–`docs/38`（`docs/32`–`docs/38` 由其它子代理并发写入），未改
  `README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`。
- 未执行任何 git 写操作（`add`/`commit`/`stash`/`clean`/`checkout`/`reset`），未删除任何文件，
  未在仓库内建临时文件；只执行只读的 `git status --short`。
- 不建表、不连数据库、不调 LLM/embedding、不发网络、不启动容器；测试里的临时目录由
  `tempfile.mkdtemp()` / pytest `tmp_path` 创建并在结束时清理。
- 只新增标准库依赖（`asyncio`、`subprocess`、`tempfile`、`shutil`、`time`、`re`、`pathlib`
  等）与既有 `app.core.security.PathEscapeError`；未引入第三方依赖。
- `knowledge_invariants.validate_test_target` 通过既有的 `ensure_test_target` 复用，**未修改**
  该模块；`PathEscapeError` 直接复用 `app.core.security` 的既有异常类型，避免同名异常分裂。

## 2. 能力探测与 SandboxProvider

### 2.1 `probe_sandbox`：真实探测，失败即 fail-closed

```python
def probe_sandbox(*, docker_bin: str = "docker", runner: Callable[..., Any] | None = None)
    -> SandboxAvailability
```

- 默认真实执行 `subprocess.run([docker_bin, "version"], capture_output=True, timeout=5)`；
  `runner` 注入只用于测试。
- `SandboxAvailability` 是 frozen dataclass：`full`（Docker 可用）、`partial`（subprocess 可用，
  恒 `True`）、`reason`；额外提供只读属性 `enforcement`（`full=True` → `FULL`，否则 `PARTIAL`）。
- **任何异常、非 0 退出码、超时、返回对象缺少整数 `returncode` → `full=False`，函数本身不抛异常**。
  `reason` 保留失败原因（含截断的 stderr），供调用方记录到失败分类 `sandbox_unavailable`。
- `partial` 恒为 `True` 不是“探测通过”的意思：subprocess 永远存在，但只是便利边界。

### 2.2 provider 语义（两种 provider 的显式差异）

| 维度 | `SubprocessSandbox` | `DockerSandbox` |
|---|---|---|
| `name` | `subprocess` | `docker` |
| `availability()` | `full=False`，`partial=True` | 每次调用真实 `probe_sandbox` |
| `enforcement` | 恒 `PARTIAL` | 可用时 `FULL` |
| `run_command` 不可用时 | 不适用 | **抛 `SandboxUnavailableError`**，绝不回退到 subprocess |
| 命令形态 | 只接受 argv 列表，`shell=False` | `docker run ...` argv 列表，`shell=False` |
| 超时 | `timed_out=True`、`returncode=-1`，不抛 | 同左（`FULL` 语义） |
| 网络 | 继承宿主（无隔离） | 固定 `--network none` |
| 文件系统 | 宿主路径（无隔离） | 只把调用方 `cwd` 挂到 `/workspace` |
| 运行期 Docker 消失 | 不适用 | `OSError` → `SandboxUnavailableError` |

`DockerSandbox` 的 fail-closed 选择是**抛异常**而不是返回 `-1` 结果：不可用属于“调用前提不成立”，
让调用方在进入工具执行前失败更不容易被误当成“命令执行失败”。`run_tests` 与 `run_command`
共用同一检查；`cwd=None` 对 Docker 是非法参数（没有挂载目录就不执行）。

subprocess 的硬约束：

- 只接受 `Sequence[str]`，传入 `str` 直接 `TypeError`，从类型上拒绝 `sh -c` / `cmd /c` 的拼接入口；
- `subprocess.run(..., shell=False, capture_output=True, timeout=...)`；
- 超时被转换为 `CommandResult(timed_out=True, returncode=-1)`，不向上抛；
- 启动失败（如可执行文件不存在）返回 `returncode=-1` + stderr，不伪装成功。

## 3. 执行世界

### 3.1 `ReadOnlyView`：只有读方法

- `__init__(root)`：`root` 必须存在且是目录，内部 `resolve()` 后固定。
- `read(relative_path)` / `list_files(pattern="**/*")` / `exists()` / `stat()`；**不实现任何
  写、删、建目录方法**。
- 路径守卫 `_resolve_in_root`：拒绝空路径、绝对路径（含 Windows drive/UNC）、`..` 段、空字节；
  `resolve()` 之后必须仍在 root 内，因此指向外部的 symlink / junction 也会触发
  `PathEscapeError`。
- `list_files` 逐项 `resolve()` 过滤，越界链接既不会被读取，也不会出现在返回列表里。

### 3.2 `PatchOverlay`：只写内存，不写真实工作区（I7）

```python
PatchOverlay(base: ReadOnlyView | None = None)
write(relative_path, content) -> None      # 只进内存 dict
read(relative_path) -> str                 # overlay 优先，回落 base
apply_patch(patch_text) -> list[str]       # 只支持新增 / 整文件替换子集
changed_paths() -> list[str]
to_dict() -> dict
```

支持的 patch 子集（超出即显式失败，不静默跳过）：

1. `*** Begin Patch` 风格：`*** Add File: <path>`（新增）与 `*** Update File: <path>`
   （整文件替换）；`*** Delete File` / `*** Move to` / 其它指令 → `UnsupportedPatchError`。
2. unified diff：`--- a/<path>` + `+++ b/<path>` + **单个整文件 hunk**
   （`@@ -1,N +1,M @@`，新增文件为 `@@ -0,0 +1,M @@`）；多 hunk、删除、重命名、二进制 →
   `UnsupportedPatchError`。

选择语义：

- `*** Add File` 的目标必须**不存在**（overlay 与 base 都查），否则 `PatchConflictError`；
- `*** Update File` 的目标必须已存在，内容整体替换；
- unified diff 的 hunk old side 必须与**当前完整文件内容**逐行相等，否则
  `UnsupportedPatchError`（本子集不做局部合并）；
- 解析先完成、校验通过后才一次性提交到内存，失败不会留下半应用状态；
- 所有内容统一规范成“非空则以一个换行结尾”，避免 Windows/Linux 行尾差异；
- `write` 也走与 `ReadOnlyView` 相同的相对路径守卫，`../escape` 等在进入 overlay 前就被拒绝。

**I7 证据**：测试在 `tmp_path` 建真实 base 文件，apply 前后对比磁盘内容不变，且新增文件
在磁盘上不存在；`write()` 同理。

### 3.3 `TestSandbox`：只跑 overlay，不跑真实工作区

- 构造：`TestSandbox(provider, overlay)`。
- `run(target, command)` 第一步调用 `ensure_test_target(target)`（内部即
  `validate_test_target`，只允许 `patch_overlay`），非该值直接 `ValueError`，此时不创建临时目录、
  不调用 provider。
- 校验通过后：
  1. `tempfile.mkdtemp(prefix="codehive-test-sandbox-")` 创建独立目录；
  2. 把 overlay 的**全部 changed files** materialize 进去（逐文件做路径守卫）；
  3. `cwd` 指向该临时目录，调用 `provider.run_tests(...)`；
  4. `finally` 中 `shutil.rmtree(..., ignore_errors=True)`，异常路径也会清理。
- provider 的选择决定 enforcement：Docker 可用是 `FULL`，subprocess 是 `PARTIAL`；
  `TestSandbox` 本身不降级、不选择 provider。

### 3.4 `ApplyGate`：allowed-once + human gate 才写真实工作区

```python
ApplyGate(overlay, *, workspace_root: Path)
apply(decision: ApprovalDecision | None, *, human_gate_passed: bool) -> list[str]
```

检查顺序（**零副作用前置**）：

| 顺序 | 条件 | 结果 | 写入文件数 |
|---|---|---|---|
| 1 | `decision is None` | `ApplyRejectedError` | 0 |
| 2 | `decision.outcome != allowed-once` | `ApplyRejectedError` | 0 |
| 3 | `human_gate_passed is False` | `ApplyRejectedError` | 0 |
| 4 | overlay 任一路径越界（绝对 / `..` / symlink 逃逸） | `ApplyPathEscapeError`（同时是 `ApplyRejectedError` 与 `PathEscapeError`，`__cause__` 为 `PathEscapeError`） | 0 |
| 5 | 全部通过 | 逐文件写入并返回排序后的路径列表 | N |
| 6 | 写入中途失败 | `ApplyFailedError`，携带 `ApplyFailureReport` | 已写文件尽力回滚 |

实现细节：

- 所有目标路径先预检，再开始写；因此越界是“一个字节也不写”，不是“写到一半发现”。
  越界异常 `ApplyPathEscapeError` 同时继承 `ApplyRejectedError` 与 `PathEscapeError`，
  调用方按任一语义捕获都成立。
- 每个文件写前登记备份（原字节或“不存在”），写完才继续下一个。
- 失败时逆序回滚：新文件 unlink，旧文件写回原字节；回滚本身失败会进入
  `report.dangling`，`report.partial is True`，异常消息显式提示“磁盘可能不是原状”。
- `report.written` / `report.rolled_back` / `report.dangling` 是元组，调用方可直接记录到
  失败分类 / 审计事件；本刀不写 ledger。
- overlay 为空时返回 `[]`（成功 no-op），不创建目录。

## 4. 验证（原样输出与 exit code）

环境：Windows / PowerShell 7，工作目录 `D:\Develop\Code project\agent_develop\CodeHive`；
命令 1–3 在 `backend/` 下执行；裸 `uv run` 会因默认缓存目录报 `os error 5`（docs/26 §5 已记录），
因此统一前置：

```powershell
$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r5-sandbox-uv-cache'
```

缓存目录在仓库外（`%TEMP%`），未在仓库内产生新文件。以下均为本刀最终代码上的真实运行结果；
代码块里的 `pytest_exit=` / `ruff_exit=` / `git_exit=` 是执行完命令后由 shell 追加的退出码标记。

### 命令 1

```text
uv run pytest -q tests/test_harness_v2_sandbox.py -rs
...............................                                          [100%]
pytest_exit=0
```

31 个点 = 本刀 31 个用例全部通过；输出无 `s`/`skip` 标记（`-rs` 无 skip 报告），无 warning。
`exit code: 0`。

### 命令 2

```text
uv run pytest -q tests/test_harness_v2_sandbox.py tests/test_harness_v2_tool_pipeline.py tests/test_harness_v2_knowledge_invariants.py
........................................................................ [ 67%]
..................................                                       [100%]
pytest_exit=0
```

106 个点 = 本刀 31 个用例 + 既有 H3 第一刀与 H1 不变量用例全部通过，无 skip。
`exit code: 0`。

### 命令 3

```text
uv run ruff check app/harness/sandbox.py tests/test_harness_v2_sandbox.py
All checks passed!
ruff_exit=0
```

`exit code: 0`。新模块与新测试零 ruff 违规。

### 命令 4

```text
git status --short
 M README.md
 M backend/app/kb/retrieval.py
 M backend/app/main.py
 M backend/app/models/__init__.py
 M backend/app/services/chat/answer.py
 M backend/app/services/chat/prepare.py
 M backend/app/services/chat/stream.py
 M backend/app/services/chat/types.py
 M docs/00-index.md
 M docs/06-multi-agent.md
?? backend/alembic/versions/a7d3f9c1e5b8_add_knowledge_and_command_tables.py
?? backend/alembic/versions/c4e8b2f6a1d9_add_approval_requests.py
?? backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py
?? backend/app/api/harness_events.py
?? backend/app/harness/
?? backend/app/models/approval.py
?? backend/app/models/knowledge.py
?? backend/app/models/ledger.py
?? backend/app/services/chat/ledger_hook.py
?? backend/tests/fixtures/
?? backend/tests/test_harness_v2_approval_store.py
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
?? backend/tests/test_harness_v2_run_engine.py
?? backend/tests/test_harness_v2_sandbox.py
?? backend/tests/test_harness_v2_sse_compat.py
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
git_exit=0
```

`exit code: 0`。说明：本仓库是 H0–H3 多刀并行的工作区，`git status` 里同时出现其它子代理
并发新增的文件；本刀自己的新增严格是 3 个文件：
`backend/app/harness/sandbox.py`、`backend/tests/test_harness_v2_sandbox.py`、
`docs/39-harness-v2-sandbox-and-apply-gate.md`。未修改任何既有文件、未删除任何文件。

### 4.1 过程中的真实红测与修正（保留记录）

首次运行命令 1 时出现 1 项失败与 1 条收集警告，均在本刀代码内修正后重跑。失败摘要（节选）：

```text
E         Left contains one more item: ['docker', 'version']
PytestCollectionWarning: cannot collect test class 'TestSandbox' because it has a __init__ constructor
```

- 失败原因是测试少算了一次真实探测（`availability()` + `run_command` + `run_tests` 各探测一次，
  共 3 次），修正的是**测试期望值**，不是放松实现；
- 收集警告来自 `TestSandbox` 类名以 `Test` 开头，已在类上显式设置 `__test__ = False`；
- 修正后命令 1 为 31 个用例全部通过（上方的最终原样输出），命令 2 为 106 个用例全部通过。

## 5. 自审

### 5.1 fail-closed 是否真的用真实行为证明

- **探测失败**：`probe_sandbox` 的 5 类输入（成功 / 非 0 / 异常 / 超时 / 返回形状非法）都有用例；
  非 0 与异常用例断言 `full=False`、`partial=True`、`reason` 包含原因，且**函数不抛**。
- **Docker 不可用不降级**：`test_docker_sandbox_unavailable_refuses_without_calling_runner` 注入的
  执行 runner 一旦被调用就 `pytest.fail`；两个入口均抛 `SandboxUnavailableError`，runner 调用
  次数为 0，证明没有静默回退到 `SubprocessSandbox`（I9）。
- **超时不抛**：`test_subprocess_sandbox_timeout_is_a_result_not_an_exception` 用真实子进程
  `sleep(5)` + `timeout_s=0.2`，断言 `timed_out=True`、`returncode=-1`。
- **subprocess 不是安全边界**：`SubprocessSandbox.availability().full is False` 且返回值
  `enforcement is PARTIAL`，测试显式断言。

### 5.2 “overlay 不写真实工作区”是否用真实文件对比证明

是，不是只看 `changed_paths()`：

- `test_patch_overlay_write_reads_overlay_and_base`：base 文件 `src/app.py` 在 `write` 后磁盘内容
  仍为 `base\n`，overlay 新增的 `src/new.py` 在磁盘上不存在。
- `test_patch_overlay_star_patch_never_touches_disk`：apply 前后读取真实文件字节内容相同，
  `src/added.py` 在磁盘上不存在。
- `test_patch_overlay_unified_diff_whole_file_replacement`：同样在 apply 后对比磁盘原文。
- `test_test_sandbox_runs_in_temp_dir_and_cleans_it_up`：假 provider 在**调用当下**读取
  materialize 目录内容，断言 cwd 是 `codehive-test-sandbox-*` 临时目录、不等于真实 workspace，
  且返回后目录已删除、真实 workspace 文件未变。
- `test_apply_gate_*`：拒绝路径逐一断言真实 workspace 文件仍为 `original\n`、新目录不存在；
  成功路径才断言 `changed\n` / `created\n`；回滚用例断言失败后旧文件恢复为 `original\n`。

### 5.3 是否越界

- 只新建 3 个文件；`git status` 中没有本刀对既有文件的修改标记（并发子代理的在途改动不计入本刀）。
- 未碰 `docs/25`–`docs/38`（尤其未碰 `docs/32`–`docs/38`），未碰 `conftest.py` / `pyproject.toml` /
  models / alembic / services / api / agents / 前端。
- 未执行 git 写操作；未删除文件；未在仓库内建临时文件（`UV_CACHE_DIR` 指向 `%TEMP%`，
  测试用 `tempfile` / `tmp_path`）。
- 未修改 `tool_pipeline.py`；本刀只提供 provider 与门，不接流水线。

### 5.4 是否真的不依赖 Docker 存在

- 测试不读环境、不探测真实 Docker：命令 1/2 中所有 Docker 行为都由注入的 `probe_runner` /
  `runner` 决定，`test_docker_sandbox_uses_network_none_and_full_enforcement` 也只校验
  构造出的 `docker run` argv，不启动容器、不拉镜像。
- 本机实际探测恰好为
  `SandboxAvailability(full=True, partial=True, reason='docker version succeeded')`；即便 Docker
  完全缺失，测试也只会从注入 runner 得到结果，不会因宿主环境改变而失败或 skip。
- 无网络、无 DB、无 LLM、无 `pytest.skip`。

## 6. 边界与下一刀（不声称 H3 Phase 完成）

1. **未接流水线**：`ToolPipeline` / Chat 工具 / `!command` / Hooks / MCP / `run_tests` /
   `apply_patch` / `write_file` 的真实调用路径仍未接入；`ApplyGate` 也未写 `workspace/applied` 事件、
   未触发索引增量（这些属于后续 H3 刀 / H1 索引链路）。
2. **Docker 加固不足**：只做 `--network none` + 单目录挂载；没有 seccomp / 只读根 / PID / CPU /
   memory 配额、没有镜像 digest 固定、没有输出大小截断。镜像由调用方传入，
   `ResourceLimits` 尚未映射到 Docker flag。
3. **PatchOverlay 子集**：不支持删除、重命名、多 hunk 局部合并、二进制 patch；这些会被显式
   `UnsupportedPatchError` 拒绝，不会静默忽略。`apply_patch` 的“整文件替换”口径要求
   old side 与当前文件逐行一致。
4. **ApplyGate 回滚是尽力而为**：回滚失败只记录 `report.dangling` 与 `partial=True`，不能保证
   磁盘恢复原状；也未处理跨文件系统 / 权限恢复 / 目录回滚（只回滚文件内容）。
5. **路径守卫边界**：`ReadOnlyView` / `PatchOverlay` / `ApplyGate` 共用本模块的严格解析器，
   拒绝任何 `..` 段（即使最终仍在 root 内）与 Windows drive/ADS 形态；这是有意收紧，
   不是平台 bug。
6. **能力探测频率**：`DockerSandbox.availability()` 每次调用都真实探测，未做缓存；好处是
   不把过期能力当事实，代价是每次工具入口多一次 `docker version`。后续可加短 TTL 缓存，
   但必须保留“探测失败即 fail-closed”的语义。
7. **Docker 路径未在真实容器中端到端跑过**：本环境的测试按任务约束不依赖 Docker，只验证
   probe 语义与 argv 构造；真实 `docker run` 的挂载/权限/退出码行为需要后续集成测试覆盖。
8. **取消不会杀进程**：`asyncio.to_thread(subprocess.run)` 在 async 任务被取消时不会终止
   子进程 / 容器，它们会继续运行到命令完成或 timeout。取消级联需要后续用 process group /
   `docker stop` 实现；本刀不声称覆盖 cancel 语义。

下一刀建议顺序：

1. 把 `TestSandbox` / `ApplyGate` / `ReadOnlyView` 接进 `ToolPipeline` 的 executor 选择，
   由 `evaluate_effect` 的 `sandbox_available` 换成真实 `SandboxProvider.availability()`；
2. `ApplyGate` 成功后写 `workspace/applied` 事件并触发 H1 索引增量；
3. 用 `docker run --read-only --cap-drop ALL --pids-limit ...` 等真实加固重做 Docker provider，
   并补一条“真实容器端到端”集成测试（可标记为本机可选）；
4. 补持久审批 → apply 的跨进程一致性，以及 `approval_timeout` 契约缺口。

---

## 原 docs/40 · Harness v2 H2 第 4 刀：Chat 接入 ledger 事件与投影

> 状态：本切片完成，并已修复首版「钩子写事件+投影后不提交、真实请求结束时被回滚」的功能性缺陷：`record_turn_safely` 默认在写完事件与投影后**自行 commit**（side-channel 独立提交，`commit=False` 可把事务边界交还调用方）；6 个真实 PG 用例 + 1 个静态接线检查全部通过，其中 `test_recorded_turn_survives_session_close` 是跨会话持久化的回归测试。**不声称 H2 Phase 完成**。事件已接入，但 `messages` 仍由现有路径写、SSE 仍走旧 transport、前端 `SessionClient` 未做 · 2026-11-05
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md) §6.1（统一事件真源）、§6.2（投影）、§9.2（旧 `messages` 兼容投影）、§12 H2；[28 · H1/H2 小步切片](28-harness-v2-h1-h2-slices.md)；[29 · H2 持久化切片](29-harness-v2-h2-persistence-slice.md)；[33 · Ledger/Projection repository](33-harness-v2-ledger-repository.md)；[34 · CommandInbox + Chat 事件投影服务](34-harness-v2-command-inbox-and-chat-ledger.md)

## 1. 定位与边界

docs/25 §12 H2 的主链路是 `command → event → projection → SSECompatAdapter`。docs/34 已交付 `ChatLedgerService` / `chat_turn_events`（纯服务层，未接业务写入路径）。本刀补**第一步接线**：在 `/chat` 与 `/chat/stream` 的回答已经落库之后，把这一轮问答追加成 2 条 `user/message` / `assistant/message` 事件，并把 `chat` 投影刷新到当前 head。

严格边界（明确不做）：

- 不把 `messages` 写入改为 projector（docs/25 §9.2 的 `LegacyBackfillProjection` / 兼容投影留给后续刀）；不改 `Message.citations` 形状。
- 不建表、不写迁移、不改 `SSE` 事件名 / 顺序 / 载荷；`POST /chat/stream` 仍是旧 transport，不是 `SSECompatAdapter`。
- 不改 `harness/*`、`models/*`、`alembic/*`、`api/*`、`agents/*`、前端、`conftest.py`、`pyproject.toml`、`settings`、`docs/25`–`docs/39`、`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`。
- 不实现 `follow` / `page` HTTP、`SessionController`、`command/accepted` 事件；前端 `SessionClient` 未做。
- 不声称 H2 Phase 完成（docs/25 §12 H2 退出条件还差 follow/page、断线/gap/generation、v1 SSE 逐字段兼容）。

## 2. 交付物（5 个文件）

| 类型 | 路径 | 内容 |
|---|---|---|
| 新建 | `backend/app/services/chat/ledger_hook.py` | `record_turn_safely`（安全接线，吞异常、默认独立提交；`commit=False` 时交还事务边界）+ `enabled` 开关收敛点 |
| 改 | `backend/app/services/chat/answer.py` | 仅新增 1 处调用（`_save_assistant` 之后）+ 1 行 import + 1 行 debug 日志 |
| 改 | `backend/app/services/chat/stream.py` | 仅新增 1 处调用（`_save_assistant` 之后、`yield "persisted"` 之前）+ 1 行 import + 1 行 debug 日志 |
| 新建 | `backend/tests/test_harness_v2_chat_ledger_hook.py` | 6 个真实 PG 用例 + 1 个接线存在性静态检查（含跨会话持久化回归、提交失败静默用例） |
| 新建 | `docs/40-harness-v2-chat-ledger-hook.md` | 本文件 |

本次缺陷修复只改 3 个文件：`ledger_hook.py`（新增 `commit` 参数与提交/回滚分支）、`test_harness_v2_chat_ledger_hook.py`（新增 2 个用例）、本文件（§3.1 / §3.3 / §4.1 / §5）。**`answer.py` / `stream.py` 两个调用点一行未改**，继续用默认 `commit=True`。

没有修改 `backend/app/services/chat_service.py`、`chat/__init__.py` 或任何 `harness/` 文件；新模块由两个调用点直接以相对导入使用。

## 3. 实现要点

### 3.1 `ledger_hook.py`

```python
async def record_turn_safely(
    session: AsyncSession,
    *,
    conversation_id: uuid.UUID,
    workspace_id: uuid.UUID | None,
    question: str,
    answer: str,
    question_message_id: uuid.UUID | None = None,
    answer_message_id: uuid.UUID | None = None,
    snapshot_id: str | None = None,
    commit: bool = True,
) -> bool
```

实现顺序与约束：

1. **复用，不重写**：内部构造 `ProjectionRegistry()` 并注册公共 `chat_snapshot_fold`（注册名取自 `chat_projection_target()`），再用 `LedgerStore(session)` 组 `ChatLedgerService`，调用 `record_turn(session_id=str(conversation_id), workspace_id=str(workspace_id), question=..., answer=..., snapshot_id=...)`。事件形状、序号续写、投影全量重放全部沿用 docs/34 已验收的实现。
2. **绝不向上抛**：从开关判断到写入、提交的整段包在 `try` 里；`LedgerSequenceError`（`event_id` 重复 / `seq` 断档）单独捕获——视为「这一轮已经记录过 / 序号被并发占用」，`debug` 后返回 `False`，不重试、不记降级计数；其它任何 `Exception` 都 `logger.warning(..., exc_info=True)` + `metrics.record("chat.ledger_record_failed")` 后返回 `False`。成功返回 `True`。
3. **默认独立提交，提交失败静默回滚**：写入仍包在 `async with session.begin_nested()` 里（失败只回滚到保存点，不污染调用方后续语句）。成功退出保存点后，`commit=True`（默认）由钩子 `await session.commit()`——这是对首版「写完不提交、真实请求关闭会话即回滚」缺陷的修复（§4.1，lead 裁决：side-channel 独立提交，不在业务调用点散布 commit）。提交失败时捕获异常，先尝试 `await session.rollback()`（rollback 再失败也吞掉），再 `warning` + 降级计数并返回 `False`，绝不向上抛，也不把调用方 session 留在 `PendingRollbackError` 状态。`commit=False` 时保持旧行为：不 commit，由调用方统一提交（留给未来可能移动的事务边界）。
4. **使用前提（docstring 已写明）**：调用点必须在**助手消息已落库之后**；此时会话里唯一未提交内容就是本法写入的事件与投影行。若将来把钩子移到仍有其它未提交改动的位置（例如 `_save_assistant` 不再自己 commit），必须传 `commit=False`，否则会把无关改动一起提交。
5. **不伪造事件**：`workspace_id` 是 H0 事件合同的非空标识（`Identifier = str, min_length=1, pattern=\S`），为 `None` 时跳过记录并 `debug`，不填占位值；`question_message_id` / `answer_message_id` 目前只进成功日志，不进入事件 `payload`（payload 保持 `{"text": ...}`，不改变 docs/34 的事件形状）。
6. **开关收敛点**：`enabled()` 当前恒为 `True`——本刀**不新增配置项、不改 `settings`**；后续需要灰度时在这个函数里读既有 settings 字段即可，调用方与测试无需改动（docstring 已写明）。
7. 不 `import settings`、不注册新的投影 target；默认只提交本钩子写入的内容，`commit=False` 时完全不碰事务边界。

### 3.2 两个调用点

| 文件 | 位置 | 参数 |
|---|---|---|
| `answer.py` | `assistant_message = await _save_assistant(...)` 之后、`memory_store.schedule_consolidation(...)` 之前 | `db`、`conversation_id=prepared.conversation_id`、`workspace_id=prepared.workspace_id`、`question=prepared.question`、`answer=content`、`answer_message_id=assistant_message.id`、`snapshot_id=str(prepared.index_job_id) if prepared.index_job_id else None` |
| `stream.py` | `message = await _save_assistant(...)` 之后、`if prepared.memory_ids:` / `yield "persisted"` 之前（仍在 `async with SessionLocal() as session` 内） | 同上，session 换成 `session`、`answer_message_id=message.id` |

两处都只用返回值写一行 `logger.debug("chat ledger turn recorded=%s", recorded)`：

- **未改既有返回值**：`ChatResponse` 字段与 `done` payload 字段一个没动；
- **未改 SSE 事件**：没有新增/删除/重排任何事件，钩子在 `persisted` 之前完成，失败也不产生额外事件；
- **未改异常处理**：钩子不抛异常，因此不会触发 `stream.py` 的 `chat.persist_failed` 或 `answer.py` 的既有降级分支；
- **事务边界**：两个调用点前后没有新增 commit / rollback，一行未改；钩子在 `_save_assistant` 自己 commit 之后独立提交它写入的事件与投影（默认 `commit=True`）。首版「事件被回滚」的缺口因此闭环（§4.1）。

### 3.3 测试设计（6 个真实 PG 用例 + 1 个静态检查）

`tests/test_harness_v2_chat_ledger_hook.py` 使用 `db_session` 夹具（真实 Postgres，`database_ready` 会 `init_db()` / `upgrade head`），模块级 `pytestmark = pytest.mark.asyncio(loop_scope="session")` 与夹具 loop 作用域对齐。每个用例拿到唯一 `conversation_id = uuid4()`（其 `str()` 即 ledger `stream_id`）；fixture 在 `finally` 里按 `stream_id` / `event_id` 前缀删除 `ledger_events`、按 `stream_id` 删除 `projection_snapshots`，并 commit。

| # | 用例 | 覆盖 |
|---|---|---|
| 1 | `test_record_turn_safely_writes_events_and_projection` | 返回 `True`；`LedgerStore.window` 恰好 2 条（seq 1/2、type/actor/payload/workspace_id/snapshot_id 正确）；`chat` 投影 `last_seq==2` 且 2 条 message |
| 2 | `test_record_turn_safely_appends_across_turns` | 同会话第二次调用返回 `True`，事件变 4 条（seq 1–4），文本顺序正确，投影 `last_seq==4`、4 条 message（续写不重放错位） |
| 3 | `test_failure_is_swallowed_and_session_stays_usable` | monkeypatch `ChatLedgerService.record_turn` 抛 `RuntimeError` → 返回 `False`、**未包 `pytest.raises`**（真抛就 FAIL）、`chat.ledger_record_failed` 计数 +1；保存点回滚后同 session 仍可查询并 commit（无 `PendingRollbackError`），无事件、无投影 |
| 4 | `test_duplicate_event_id_is_treated_as_already_recorded` | 先手工写入一条同 stream（seq=1）但占用 `<conv>:2` 的历史事件 → 钩子返回 `False`，不重复写、不报错，仍只有 1 条事件、`latest_seq==1`、无投影 |
| 5 | `test_recorded_turn_survives_session_close` | **跨会话持久化回归**：独立 `SessionLocal()` 会话 A 只调钩子（不额外 commit）→ 返回 `True`；关闭 A 后新会话 B 读到 2 条事件（seq 1/2、文本正确）与 `last_seq==2` 的 `chat` 投影；`finally` 用独立会话清理两张表并 commit |
| 6 | `test_commit_failure_is_swallowed` | **提交失败路径**：`monkeypatch.context()` 内把 `AsyncSession.commit` 换成抛 `RuntimeError` → 钩子返回 `False`、不抛异常、降级计数 +1；同一 session 随后仍能 `execute("SELECT 1")`（无 `PendingRollbackError`），且事件/投影都已被回滚 |
| 7 | `test_chat_paths_still_call_ledger_hook` | **接线存在性静态检查**：`inspect.getsource` 读 `answer.py` / `stream.py`，断言两处仍含 `record_turn_safely`。只防后续误删，不证明运行时行为 |

原有用例 1–4 保留原样通过。它们当年在钩子后显式 `db_session.commit()` 是为了读回未提交数据；现在钩子默认已提交，这一行变成冗余的二次 commit（`AsyncSession.commit()` 在无活动事务时是空操作），不影响断言，因此未按新语义删改——跨会话可见性由用例 5 单独证明。

原有用例 3（`test_failure_is_swallowed_and_session_stays_usable`）仍是「失败不影响主链路」的核心证明：注入点在真实服务类方法上，异常沿真实调用链到达钩子的 `except`；用例 4 用真实数据库唯一性/预检路径证明重复 `event_id` 被当作「已记录」而不是错误。二者都不 mock 数据库。新增用例 5 与 6 同样只依赖真实 Postgres：5 用两个独立会话证明「关闭写入会话后仍可见」，6 用真实事务回滚证明「提交失败不污染调用方 session」。

## 4. 验证（原样输出与 exit code）

环境：Windows + `pwsh`，工作目录 `backend/`（命令 4 在仓库根目录）。裸 `uv run` 在本沙箱默认缓存目录会报 `os error 5`，按 docs/26 / docs/28 / docs/29 / docs/33 / docs/34 的既有做法把 `UV_CACHE_DIR` 指向仓库外临时目录；`pwsh` 每次调用都是新进程，所以每条命令都在同一条命令里先设置环境变量。实际前置：

```powershell
$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r8-hookfix-uv-cache'
```

### 命令 1（本刀测试，带 `-rs`）

```powershell
uv run pytest -q tests/test_harness_v2_chat_ledger_hook.py -rs
```

原样输出：

```text
.......                                                                  [100%]
```

`exit code: 0`

7 个用例全部通过；`-rs` 未打印任何 `SKIPPED` / skip reason 行，**本环境真实 Postgres 可用，无 skip**。`pyproject.toml` 的 `addopts = "-q"` 叠加命令行 `-q` 后为 `-qq`，因此只有进度点、没有 `7 passed` 汇总行；dots 数（7）与 §3.3 的 6 个 PG 用例 + 1 个静态检查一一对应。

### 命令 2（Chat 主链路回归 + 本刀）

```powershell
uv run pytest -q tests/test_harness_v2_chat_ledger_hook.py tests/test_harness_v2_chat_ledger.py tests/test_chat_contract.py tests/test_chat_stream.py -rs
```

原样输出：

```text
.........................                                                [100%]
```

`exit code: 0`

25 个用例 = 本刀 7 个 + docs/34 的 8 个 chat ledger 用例 + `test_chat_contract.py` 6 个 + `test_chat_stream.py` 4 个，全部真实通过（无 skip）。其中 `test_chat_contract.py` 的流式/非流式用例真的走 `stream_answer` / `answer_question`，说明钩子新增的独立提交没有改变 `meta → delta → persisted → done` 的事件序列与返回内容。

### 命令 3（ruff，仅本次改动的 2 个 `.py`）

```powershell
uv run ruff check app/services/chat/ledger_hook.py tests/test_harness_v2_chat_ledger_hook.py
```

原样输出：

```text
All checks passed!
```

`exit code: 0`

未使用 `# noqa`，未放宽 `pyproject.toml` 的 lint 配置。

### 命令 4（工作区范围，仓库根目录）

```powershell
git status --short
```

原样输出：

```text
 M README.md
 M backend/app/kb/retrieval.py
 M backend/app/main.py
 M backend/app/models/__init__.py
 M backend/app/services/chat/answer.py
 M backend/app/services/chat/prepare.py
 M backend/app/services/chat/stream.py
 M backend/app/services/chat/types.py
 M docs/00-index.md
 M docs/06-multi-agent.md
?? backend/alembic/versions/a7d3f9c1e5b8_add_knowledge_and_command_tables.py
?? backend/alembic/versions/c4e8b2f6a1d9_add_approval_requests.py
?? backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py
?? backend/app/api/harness_events.py
?? backend/app/harness/
?? backend/app/models/approval.py
?? backend/app/models/knowledge.py
?? backend/app/models/ledger.py
?? backend/app/services/chat/ledger_hook.py
?? backend/tests/fixtures/
?? backend/tests/test_harness_v2_approval_store.py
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
?? backend/tests/test_harness_v2_run_engine.py
?? backend/tests/test_harness_v2_run_governance.py
?? backend/tests/test_harness_v2_sandbox.py
?? backend/tests/test_harness_v2_sse_compat.py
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
```

`exit code: 0`

本刀现状对应：`backend/app/services/chat/ledger_hook.py`、`backend/tests/test_harness_v2_chat_ledger_hook.py`、`docs/40-harness-v2-chat-ledger-hook.md` 为**未跟踪**文件（切片新增），本次修复在它们之上原地修改；`answer.py` / `stream.py` 的 `M` 是首刀接线留下的改动，本次**未再触碰**。其余 `M` / `??` 均为工作区**原有**或其它并行切片的未提交成果（`prepare.py` / `types.py` / `kb/retrieval.py` / `test_harness_v2_sandbox.py` / docs/39 等本次未改动）。

### 4.1 缺陷修复记录与只读实测（不属规定的 4 条命令）

**缺陷现象**（上一刀实测）：`record_turn_safely` 写事件 + 投影后不 commit；`answer.py` / `stream.py` 两个调用点在钩子之后也不会 commit（`_save_assistant` 已先提交自己的消息，只有 `prepared.memory_ids` 非空时才顺带 commit）。因此 `async with SessionLocal()` 正常退出时，事件与投影被事务回滚。实测表现为钩子返回 `True`，但关闭会话后新会话读到 0 条事件、投影为 `None`。

**lead 裁决（binding）**：让钩子自己提交它写入的事件（side-channel 独立提交），不在业务调用点散布 commit。落地方案：`record_turn_safely(..., commit: bool = True)`，成功写完事件与投影、退出 SAVEPOINT 后 `await session.commit()`；两个调用点保持默认值，一行未改。

**使用前提**：调用点必须在助手消息已落库之后，此时会话内唯一未提交内容是本法写入的事件与投影行；若将来移动到有其它未提交改动的位置，必须传 `commit=False` 由调用方统一提交。

**失败路径**：commit 失败 → 尝试 `session.rollback()`（rollback 失败也吞掉）→ `logger.warning(..., exc_info=True)` + `metrics.record("chat.ledger_record_failed")` → 返回 `False`，绝不向上抛，也不让调用方 session 停在 `PendingRollbackError`。

修复后用仓库外临时脚本（`uv run python -c`，未在仓库内落盘）核对跨会话可见性，原样输出：

```text
A hook returns: True
A session closed
B events after A close: 2
B projection last_seq: 2
cleanup done
```

`exit code: 0`

A = 只调钩子、不额外 commit 的 `SessionLocal()` 会话；关闭后新会话 B 仍读到 2 条事件与 `last_seq==2` 的投影。另一段脚本把 `AsyncSession.commit` 临时替换成抛 `RuntimeError`，原样输出：

```text
commit failure returns: False
session still usable after failure: True
```

`exit code: 0`

即提交失败被吞掉、返回 `False`，且同一 session 随后仍可执行查询。第一段脚本清理了写入行；第二段在钩子内已回滚，本就没有落库。

**测试数据残留（如实记录）**：本次修复让真实 `/chat` 路径会提交事件，因此 `test_chat_contract.py` / `test_chat_stream.py` 里的临时会话也会在开发库留下事件与投影；这两个文件只清理 workspace / conversation，不清理 `ledger_events` / `projection_snapshots`。验证结束时只读统计（不属 4 条命令）：

```text
ledger_events_uuid_stream_rows= 28
projection_snapshots_uuid_stream_rows= 14
uuid_streams_without_conversation= 14
```

`exit code: 0`

这些 UUID stream 对应的会话均已不存在（14 个 stream 全部无对应 conversation，按创建时间可分为两批：4 轮早于本刀、10 轮来自本次两次命令 2 的 chat 回归测试，每次 5 轮）。此后任何重跑都会继续累加。不影响用例隔离（`stream_id` 是唯一 UUID），但建议后续给这些既有测试补 ledger 清理；本次新增/修改的 6 个 PG 用例自身都在 `finally` 里按唯一 `stream_id` 删除两张表行并 commit。

## 5. 明确未完成 / 遗留（重要）

1. **事件持久化缺口已修复（本刀）。** 首版钩子写事件 + 投影后不 commit、调用点也不 commit，导致真实 `/chat` 请求结束时被回滚（现象、裁决与实测见 §4.1）。现在 `record_turn_safely` 默认在写完事件与投影后自行 `commit`，`answer.py` / `stream.py` 两个调用点一行未改；`test_recorded_turn_survives_session_close` 证明关闭写入会话后新会话仍能读到 2 条事件与 `last_seq==2` 的投影，`test_commit_failure_is_swallowed` 证明提交失败只返回 `False` 且 session 仍可用。**使用前提**：钩子必须位于助手消息已落库之后；若将来把钩子移到仍有其它未提交改动的位置，必须显式传 `commit=False`，由调用方统一提交。
2. 测试数据卫生：真实 chat 回归测试（`test_chat_contract.py` / `test_chat_stream.py`）现在会真的提交 ledger 行，而它们只清理 workspace / conversation，会在开发库留下 UUID stream 的孤儿 `ledger_events` / `projection_snapshots` 行（§4.1 有实测计数）。不影响用例隔离，但建议后续补清理。
3. `messages` 仍由现有 `persist.py` 路径写，不是 docs/25 §9.2 的兼容投影 / projector；`Message.citations` 形状未动。
4. SSE 仍是旧 transport（`format_sse` + `_stream_answer` 直接产出事件），没有 `SSECompatAdapter`；事件名 / 顺序 / `done` 字段未做 v1 逐字段对照。
5. 无 `follow` / `page` HTTP、无 `command/accepted` 事件、无 `SessionController`；前端 `SessionClient` 未接。
6. 事件 `payload` 只有 `{"text": ...}`；`question_message_id` 未传、`answer_message_id` 只进日志，未进入事件或去重键。
7. 单写者假设：并发 turn 的 `latest_seq + 1` 竞态会由 `LedgerStore.append` 抛 `LedgerSequenceError`，钩子按「已记录过」返回 `False`——这意味着**并发下可能静默少记一轮**，需要后续 command 串行化 / 重试策略。
8. 投影仍每轮全量重放（O(N)），未改增量 fold。
9. H3 ToolPipeline / 持久审批、H4 RunEngineCore、H5 UI projection 均未开始；**未声称 H2 Phase 完成**。
10. 未提交、未推送；未执行任何 git 写操作。

## 6. 下一步

1. §5 第 1 条的持久化缺口已按 lead 裁决闭环（钩子独立提交 + 跨会话回归）；后续若要移动 `_save_assistant` 的提交点或把钩子挪到别的事务位置，记得给它传 `commit=False`。
2. 给 `test_chat_contract.py` / `test_chat_stream.py` 补 ledger 两张表的清理，避免继续在开发库留下孤儿行（§4.1 / §5 第 2 条）。
3. 按 docs/25 §12 H2 补 `follow` / `page` 只读接口与 `SSECompatAdapter`（先从 ledger 翻译旧事件名），再做断线 / gap / generation 测试与 v1 SSE 逐字段兼容。
4. 把旧 `messages` 改为投影写入，并决定事件 `payload` 是否携带 `message_id`（去重与兼容投影都需要）。
5. 在真实 Postgres 演练 `downgrade()`，并评估投影从全量重放改增量 fold 的一致性对比测试。

## 7. 自审

- **是否真的跨会话可见**：用例 5 用两个**独立** `SessionLocal()` 会话证明：会话 A 只调钩子（不额外 commit），关闭后新会话 B 读到 2 条事件与 `last_seq==2` 的投影；§4.1 的只读脚本给出同样结果（`B events after A close: 2`、`B projection last_seq: 2`）。这在首版实现下会读到 0 / None，因此是有效回归。
- **commit 失败是否真被吞掉且 session 可继续用**：用例 6 把 `AsyncSession.commit` 换成抛 `RuntimeError`，断言返回 `False`、不抛异常、降级计数 +1，并在同一 session 上执行 `SELECT 1`（成功）后再断言事件/投影为空——证明内部 rollback 生效、没有 `PendingRollbackError`；§4.1 的只读脚本复现 `commit failure returns: False` / `session still usable after failure: True`。
- **是否真的「绝不影响 /chat」**：用例 3 用 monkeypatch 把真实 `ChatLedgerService.record_turn` 换成抛 `RuntimeError`，调用 `record_turn_safely` 时**没有** `pytest.raises`，断言返回 `False`、降级计数 +1、保存点回滚后同 session 仍可查询并 commit——证明写入异常被吞且事务没被污染；用例 4 用真实数据库写入占用 `event_id` 的历史行，证明重复写入被当作「已记录」而非错误。局限也如实说明：这几条是**服务层**注入，没有起完整 HTTP `/chat` 请求做端到端故障注入；主链路正常路径由命令 2 的 `test_chat_contract.py` / `test_chat_stream.py` 回归覆盖，但它们不注入失败。
- **是否证明「失败仍走原流程」**：在服务层证到「不抛 + 事务可用」；由于钩子不抛异常，`answer.py` / `stream.py` 的原有返回与 SSE 分支不会因它改变。没有做端到端故障注入，不夸大。
- **是否改了既有返回值**：没有。`ChatResponse` 字段、`done` payload 字段、SSE 事件序列与文本逐项未动；本次修复只改钩子内部（新增 `commit` 参数与提交/回滚分支），两个调用点一行未改。
- **是否越界**：只改 3 个文件（`ledger_hook.py`、`test_harness_v2_chat_ledger_hook.py`、本 docs）；没有碰 `harness/*`、`models/*`、`alembic/*`、`api/*`、`agents/*`、`answer.py` / `stream.py`、前端、`conftest.py`、`pyproject.toml`、`settings`、`docs/25`–`docs/39`、`docs/41`；没有 git 写操作、没有删除已有文件、没有清理工作区、没有在仓库内建临时文件（§4.1 的核对脚本用 `python -c`，未落盘）。
- **测试是否真实**：6 个 PG 用例全部走真实 Postgres（已 `upgrade head`）；用例 1–4 走 `db_session`，用例 5 用两个独立 `SessionLocal()` 会话，用例 6 用真实事务回滚；无 mock 数据库、无 sqlite、无恒真断言。清理：用例 1–4 / 6 由 `conversation_id` fixture 在 `finally` 里按唯一 `stream_id` 删除两张表行并 commit，用例 5 显式在 `finally` 用独立会话清理并 commit。

---

## 原 docs/41 · Harness v2 H4 第二刀：human_gate / escalation / amend / supersede / ConcurrencyGovernor

> 状态：本刀完成（**纯内存 / 策略级**），**不声称 H4 Phase 完成** · 2026-11-05
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md) §5.2（RunSpec/amend 口径）、§5.5–§5.8（状态机、身份与恢复、并发与 Governor、HumanGate/Escalation）、§7.2（审批流水线）、§11.1 I1/I6/I8/I11、§11.3 失败分类、§12 Phase H4
> 前序：[38 · GraphCompiler + RunEngineCore](38-harness-v2-graph-compiler-and-run-engine.md)

## 1. 定位与边界

本刀是 H4 的**第二刀**：在第一刀的纯内存 `GraphCompiler` + `RunEngineCore` 之上，补上「人」与「治理」两类能力。

- **仍然只做纯内存 / 策略级**：不调用真实 LLM、不读写真实文件、不启动 Docker / 子进程、不连数据库、不发网络请求。
- **审批是注入的纯函数**：`approval_resolver` 是同步 `Callable[[str], ApprovalDecision | None]`，不接 `ApprovalService`、不落库、不等待真实 UI；它只是「按 `node_id` 查询决定」的测试替身。
- **并发仍是顺序调度**：`ConcurrencyGovernor` 落地的是 seat gate 与预算闸门契约；`RunEngineCore` 本刀没有并行调度器，`max_concurrency` 保持第一刀的占位语义。
- **amend 是同一 engine 内的图替换**：没有创建 successor run、没有新 `run_id`、没有 `supersedes` 边；与 docs/25 §5.2「amend 生成新 run」的差异在 §4.3 显式记录。
- **不声称 H4 退出条件达成**：docs/25 §12:833 的「A/B/C 三类图可编译运行；I1–I4、I8、I11 有测试；v1 benchmark 四臂可比」仍只覆盖 I11 的纯内存计数器级证明与部分 I1/I6/I8 形状约束，其余未做。

## 2. 交付物

4 个文件：修改 2 个既有文件、新建 2 个文件；`contracts.py` 未改。

| 文件 | 变更 | 内容 |
|---|---|---|
| `backend/app/harness/run_engine.py` | 修改 | `RunStatus` 增 `needs_human`；新增 `BudgetExceededError`、`ConcurrencyGovernor`；`RunEngineCore` 新增 `approval_resolver` / `governor` 注入、`approve_and_resume()` / `amend()` / `supersede()`、gate/escalation 调度语义、超限失败语义 |
| `backend/app/harness/graph_compiler.py` | 修改 | `CompiledNode` 新增 `can_escalate: bool` 投影字段（引擎不再需要穿透 `agent_node` 读取 escalation 策略；不参与节点序 / `hash` / 比较） |
| `backend/tests/test_harness_v2_run_governance.py` | 新建 | 10 个纯本地用例（无 DB / 无网络 / 无 skip） |
| `docs/41-harness-v2-h4-governance.md` | 新建 | 本文件 |

`contracts.py` 未改：`NodeStatus.NEEDS_HUMAN` / `SUPERSEDED`、`AgentNode.human_gate` / `can_escalate`、`ApprovalDecision` / `ApprovalOutcome` 在 H0 契约里已经存在；本刀只消费它们。`RunSettlement.status` 的 `needs_human` 是**本地 `Literal` 扩展**（`RunStatus` 在 `run_engine.py` 内定义），未触碰契约文件。

## 3. 新增 API

```python
class BudgetExceededError(RuntimeError):
    node_id: str
    resource: str
    used: int
    limit: int

class ConcurrencyGovernor:
    def __init__(self, *, max_parallel: int = 4,
                 global_budget: dict[str, int] | None = None) -> None: ...
    def acquire(self, node_id: str) -> bool: ...
    def release(self, node_id: str) -> None: ...
    def charge(self, node_id: str, usage: dict[str, int]) -> None: ...  # 超限抛 BudgetExceededError
    def snapshot(self) -> dict[str, Any]: ...
    @property
    def max_parallel(self) -> int: ...

class RunEngineCore:
    def __init__(self, graph, *, node_runner, max_concurrency: int = 4,
                 approval_resolver: Callable[[str], ApprovalDecision | None] | None = None,
                 governor: ConcurrencyGovernor | None = None) -> None: ...
    async def approve_and_resume(self, node_id: str,
                                 decision: ApprovalDecision) -> RunSettlement: ...
    async def amend(self, graph: CompiledGraph) -> RunSettlement: ...
    async def supersede(self, reason: str = "superseded") -> RunSettlement: ...
    @property
    def awaiting_human(self) -> frozenset[str]: ...
```

`CompiledNode` 新增字段：

```python
can_escalate: bool
```

## 4. 语义

### 4.1 human_gate

`human_gate=True`（或 `role="human_gate"`）的节点在**执行前**解析审批决定：

1. 先查 `approve_and_resume()` 补入的决定；
2. 再调用注入的 `approval_resolver(node_id)`；
3. 都没有 → 视为无决定。

决定对节点的影响：

| 决定 | `node_runner` 调用 | 节点状态 | Run 结算 | `failure_kind` | 可恢复 |
|---|---|---|---|---|---|
| 无决定 / `None` / `unavailable` | **0 次** | `needs_human` | `needs_human` | `approval_unavailable` | 是（`approve_and_resume`） |
| `allowed-once` | **1 次** | `completed` | 全部完成则 `completed` | `None` | — |
| `rejected` | **0 次** | `failed` | `failed` | `approval_rejected` | 否 |
| `cancelled` | **0 次** | `failed` | `failed` | `user_cancelled` | 否 |

补充语义：

- **零副作用**：无决定 / 拒绝时不会调用 `node_runner`，等待期间下游节点保持 `pending`（不是 `blocked`），因此 `approve_and_resume()` 可以继续；拒绝时节点 `failed`，下游在下一轮调度被标 `blocked`（仍零调用）。
- **gate 自身仍会执行**：`allowed-once` 之后 gate 节点照常走 `node_runner` 一次（这是本刀按任务口径定的测试语义：审批决定 gate 的「执行许可」，不是替代 gate 节点）；审批决定通过 `node_input["approval"]` 传入，供 runner 消费。
- **决定去重与新决定**：同一决定只记一次 `approval/decided`（`_decided_logged`）；`approve_and_resume()` 会**强制**记录新决定，因此 `unavailable` → `allowed-once` 的恢复会留下两条 `approval/decided`，审计上能看到决定变化；重复审批已终态节点记 `approval/ignored`。
- **`approve_and_resume` 的恢复范围**：只把 `needs_human` 节点放回 `pending` 并继续调度；已完成 / 已失败 / 已 superseded 的节点是纯 no-op，绝不重复调用 `node_runner`（I11）。
- **审批被取消**：`ApprovalOutcome.CANCELLED` 按「用户取消本次审批」处理，节点 `failed`、Run `failed` / `user_cancelled`；没有把整个 Run 标成 `cancelled`，因为那会同时禁止后续恢复（本刀选择更保守的失败语义）。

### 4.2 escalation

仅当节点 `can_escalate=True` 时，`node_runner` 返回 `NodeResult(status=NEEDS_HUMAN)` 才被接受：

- 引擎保存该 `NodeResult`，节点状态 `needs_human`，journal 记 `escalation/raised`；
- **停止后续调度**，下游保持 `pending`（零调用），Run 结算 `needs_human` / `approval_unavailable`；
- `approve_and_resume(node_id, allowed-once)`：节点回到 `pending`，清掉旧的 NEEDS_HUMAN 结果与失败标记，**归还一次 attempt**（escalation 不是失败尝试，否则 `max_attempts=1` 时批准后会被预算直接打死），重新执行该节点；成功后下游继续，journal 记 `escalation/resolved`；
- 拒绝：不重跑该节点，节点 `failed`、下游 `blocked`、Run `failed` / `approval_rejected`；
- 非 `can_escalate` 节点返回 NEEDS_HUMAN：沿用第一刀口径，按契约违反处理为 `failed` / `node_failed` + `error.kind=invalid_node_status`，不会获得「等待人类」语义。

### 4.3 amend / supersede

两者都要求已经调用过 `run()`（需要 run 上下文；`approve_and_resume()` 同）。`amend` 拒绝 `cancelled` / `superseded` 的 Run；`supersede` 对已 superseded 的 Run 幂等。

#### amend(graph)

用新 `CompiledGraph` 替换未完成部分，按 `node_id` 决定处置：

| 旧状态 / 位置 | 新图包含 | 处理 |
|---|---|---|
| `completed` | 是 | **保留** `NodeResult` 与 attempts，状态仍 `completed`；不重跑 |
| 非 `completed` | 是 | 状态回到 `pending`，attempts 归零（新图是新的计划）；由新图重新调度 |
| `completed` | 否 | `NodeResult` 保留在结算中（状态 `completed`），追加到当前节点序之后 |
| 非 `completed` | 否 | 状态 `superseded`，生成审计用 `NodeResult(status=SUPERSEDED)`，journal 记 `node/superseded` |

- journal 记 `run/amended`，payload 含 `old_spec_id` / `new_spec_id` / `old_spec_hash` / `new_spec_hash` / `added_nodes` / `removed_nodes` / `retained_nodes` / `reset_nodes` / `superseded_nodes`；
- 替换后继续 `_drive()`，新图中可执行节点会真正执行；完成节点 `node_runner` 计数不变（I11）；
- 清空 `_interrupt_requested`（amend 是显式继续），但**拒绝** `cancelled` / `superseded` 的 Run；
- `RunSettlement` 仍属于同一 `run_id`；`_RunContext.spec_hash` 更新为新图 hash。这是**切片级简化**：docs/25 §5.2 要求 amend 生成 successor run 并保留 `supersedes` 关系，本刀没有创建新 run、没有 supersedes 边，不能宣称满足该条。

#### supersede(reason)

- 把所有未完成节点（`pending` / `blocked` / `needs_human` / `running`）标为 `superseded`，生成 `NodeResult(status=SUPERSEDED)`，**零 `node_runner` 调用**；
- 已完成节点结果原样保留（docs/25 §5.6：保留前驱结果，不删除历史）；
- journal 记逐节点 `node/superseded` 与一条 `run/superseded`；
- Run 结算 `superseded` / `run_superseded`；`resume()` 与 `approve_and_resume()` 都拒绝已 superseded 的 Run；
- 重复调用 `supersede()` 幂等，直接返回当前 settlement；
- 对已经 `completed` 的 Run 调用 `supersede()` 仍会把 Run 结算标成 `superseded`（节点结果保持 `completed`），表示这是人的显式弃用决定。

### 4.4 ConcurrencyGovernor

| 方法 | 语义 |
|---|---|
| `acquire(node_id)` | 未达 `max_parallel` 时占用 seat 返回 `True`；同一节点重复 acquire 幂等；达到上限返回 `False` |
| `release(node_id)` | 释放 seat；未知 / 已释放节点 no-op |
| `charge(node_id, usage)` | **先累加再校验**；任一累计值超预算抛 `BudgetExceededError`（已发生的用量不回滚）；预算 key 支持 `max_tokens` ↔ `tokens`、`max_wall_time_sec` ↔ `wall_time_sec` 的 `max_` 前缀映射，也支持同名 key |
| `snapshot()` | `inflight`、`active_nodes`、`max_parallel`、`usage`、`budget`、`charged_nodes`、`acquired_total`、`released_total` |

引擎注入 `governor` 时：

- 每个节点执行前 `acquire`、执行后（含异常路径）在 `finally` 中 `release`；重试共享同一个 seat；
- `acquire` 返回 `False`（顺序调度下通常意味着外部占满）→ 节点 `blocked`，journal `node/blocked` 的 `reason="governor concurrency limit"`；本刀不实现等待 / 排队；
- `NodeResult.usage` 在结果被接受后 `charge`；`BudgetExceededError` → 该节点改写为合成失败 `budget_exceeded`，下游按 join 规则 `blocked`（零调用），Run 结算 `failed` / `budget_exceeded`；
- **`RunEngineCore` 仍是顺序执行**：`max_parallel=1` 的「同时只有一个节点在跑」是真实计数器结论（同一 `asyncio` 单线程内节点串行），不是并行调度器；真正的 run 内 / provider 级并发留到后续切片。

### 4.5 journal 事件

本刀新增的 journal 类型（都可经 `to_ledger_events()` 翻译为 `StreamKind.RUN` 的 `LedgerEvent`）：

| 类型 | 触发 |
|---|---|
| `approval/asked` | human_gate 缺决定或决定为 `unavailable`，进入等待 |
| `approval/decided` | 首次消费到决定（resolver 或 `approve_and_resume`） |
| `approval/ignored` | 对已终态节点再次补决定（no-op） |
| `escalation/raised` | runner 返回 NEEDS_HUMAN |
| `escalation/resolved` | 等待中的 escalation 被 allowed-once 批准 |
| `run/amended` | amend 完成图替换 |
| `run/superseded` | supersede 整轮弃用 |
| `node/superseded` | 单个未完成节点被 amend 删除或被 supersede |

`approval/asked` / `approval/decided` 等事件按节点角色映射 actor：human_gate → `HUMAN`，applier → `TOOL`，其余 → `AGENT`，run 级 → `SYSTEM`。

## 5. 验证（原样输出与 exit code）

环境：Windows / PowerShell，工作目录 `backend/`。裸 `uv run` 在本沙箱默认缓存目录会报 `os error 5`，每条命令前均设置：

```powershell
$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r7-gov-uv-cache'
```

### 命令 1

```powershell
uv run pytest -q tests/test_harness_v2_run_governance.py -rs
```

原样输出：

```text
..........                                                               [100%]
```

`[exit code: 0]`（10 个用例全 PASSED；`-rs` 无 SKIPPED 汇总行）

### 命令 2（回归：既有 13 用例 + 新增 10 用例 + 契约 21 用例）

```powershell
uv run pytest -q tests/test_harness_v2_run_engine.py tests/test_harness_v2_run_governance.py tests/test_harness_v2_contracts.py
```

原样输出：

```text
............................................                             [100%]
```

`[exit code: 0]`（44 个用例全 PASSED）

### 命令 3

```powershell
uv run ruff check app/harness/run_engine.py app/harness/graph_compiler.py tests/test_harness_v2_run_governance.py
```

原样输出：

```text
All checks passed!
```

`[exit code: 0]`

### 命令 4

```powershell
git status --short
```

原样输出（本文件落盘后执行，未做任何 git 写操作）：

```text
 M README.md
 M backend/app/kb/retrieval.py
 M backend/app/main.py
 M backend/app/models/__init__.py
 M backend/app/services/chat/answer.py
 M backend/app/services/chat/prepare.py
 M backend/app/services/chat/stream.py
 M backend/app/services/chat/types.py
 M docs/00-index.md
 M docs/06-multi-agent.md
?? backend/alembic/versions/a7d3f9c1e5b8_add_knowledge_and_command_tables.py
?? backend/alembic/versions/c4e8b2f6a1d9_add_approval_requests.py
?? backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py
?? backend/app/api/harness_events.py
?? backend/app/harness/
?? backend/app/models/approval.py
?? backend/app/models/knowledge.py
?? backend/app/models/ledger.py
?? backend/app/services/chat/ledger_hook.py
?? backend/tests/fixtures/
?? backend/tests/test_harness_v2_approval_store.py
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
?? backend/tests/test_harness_v2_run_engine.py
?? backend/tests/test_harness_v2_run_governance.py
?? backend/tests/test_harness_v2_sandbox.py
?? backend/tests/test_harness_v2_sse_compat.py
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
```

`[exit code: 0]`

范围自证：`backend/app/harness/` 与 `backend/tests/` 在仓库里仍是未跟踪目录（`??`），所以顶层状态不会逐文件列出本刀修改/新增的路径；本刀新增路径中可直接看到的是 `docs/41-harness-v2-h4-governance.md`。未执行 `git add` / `commit` / `stash` / `clean` / `checkout` / `reset`，未删除任何文件、未清理工作区。

## 6. 自审

1. **零执行与不重复是否用计数器证明？** 是，全部是真实 `node_runner` 调用字典，不是日志断言：
   - human_gate 无决定：`calls == {}`（gate 与下游都 0 次）；
   - human_gate + unavailable：`calls == {}`；`approve_and_resume` 后 `{"gate": 1, "apply": 1}`，journal 依次记下 `unavailable` 与 `allowed-once` 两条决定；
   - allowed-once：`{"gate": 1, "apply": 1}`；
   - rejected：`calls == {}`，下游在 journal 里是 `node/blocked`；
   - `approve_and_resume`：批准前 `{"retrieve": 1}`，批准后 `{"retrieve": 1, "gate": 1, "finish": 1}`，再次批准时调用次数不变，journal 只多一条 `approval/ignored`；
   - escalation：首次 `{"a": 1, "b": 1}`、`c` 为 0；批准后 `{"a": 1, "b": 2, "c": 1}`（b 的第二次调用是批准后的真实重跑）；拒绝路径 `{"a": 1, "b": 1}` 且 `c` 0 次；
   - amend（删除失败节点）：`{"a": 1, "b": 1}` → `{"a": 1, "b": 1, "c": 1}`，a 与 b 均未重跑，b 结算为 `SUPERSEDED`；
   - amend（删除 pending 节点）：中断后 `{"a": 1}`，新图执行 `d` 后 `{"a": 1, "d": 1}`，被删除的 b/c 均为 0 次且结算为 `SUPERSEDED`；
   - supersede：中断后 `{"a": 1, "b": 1}`，supersede 后不变，`c` 始终 0 次；
   - Governor：`observed == [1, 1, 1]`（每次 runner 调用时 `snapshot()["inflight"]` 都是 1，结束后回到 0）；预算超限时 `{"a": 1}`，b 0 次且 `node/blocked`。
2. **既有 13 用例是否仍绿？** 是，命令 2 的 44 个用例全 PASSED（13 + 10 + 21），命令 1 的 10 个新增用例全 PASSED。
3. **是否越界？** 只改 `run_engine.py`、`graph_compiler.py`，只新建测试与 docs/41；未改 `contracts.py`、`tool_pipeline.py`、`sandbox.py`、`ledger*.py`、`knowledge*.py`、`chat_ledger.py`、`command_inbox.py`、`approval_store.py`、`app/models/*`、`alembic/*`、`services/*`、`api/*`、`agents/*`、前端、`conftest.py`、`pyproject.toml`、`docs/25`–`docs/40`、`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`；未做真实 LLM / provider / benchmark 四臂 / orchestrator 改造；未执行任何 git 写操作。
4. **契约是否够用？** 够用，但有需要后续 H0 修订的边界：
   - `RunSettlement.status` 的 `needs_human` 只存在于 `run_engine.py` 的本地 `RunStatus`，未写回契约；
   - `NodeResult` 仍没有 `failure_kind` 字段：节点级失败原因在 synthetic `NodeResult.error` + journal payload，Run 级在 `RunSettlement.failure_kind`（沿用第一刀口径）；
   - `ApprovalDecision.request_id` 与 `ApprovalRequest` 没有在本刀建立关联：`request_id` 只是调用方提供的稳定标识，没有 `approval/asked` 的持久 request 记录；
   - `approval_resolver` 是同步函数；真实 UI/多 worker 审批需要异步等待与持久化，本刀刻意不接；
   - `RunSpec.global_budget` 未自动灌入 `ConcurrencyGovernor`：`CompiledGraph` 不携带 `global_budget`，Governor 必须由调用方显式注入预算；若后续要「图预算即 Governor 预算」，需要给编译产物加字段或由装配层读取 RunSpec；
   - `CompiledNode.can_escalate` 是本刀新增的投影字段，`CompiledGraph.hash` 仍只哈希 `RunSpec`，因此该字段不改变 spec hash。

## 7. 明确未完成（不得宣称 H4 完成）

- 未接真实 `ApprovalService` / 持久审批 / 浏览器 question 卡片；没有跨进程等待、超时、多 worker 去重。
- 未做真正的并行调度、provider 级 `max_inflight_requests`、seat 等待队列；`ConcurrencyGovernor` 只是纯内存契约与顺序调度下的闸门。
- 未做 successor run：`amend` 不创建新 `run_id`、不写 `supersedes` 边、不复制前驱不可变结果到新 run；`supersede` 只在本 engine 内标记。
- 未做 bounded loop / feedback 节点、子 Agent 工具裁剪、`ApplyGate` / `PatchOverlay` / `TestSandbox` 的真实副作用。
- 未做输出 schema 校验、`evidence_policy=required` 强制、stale evidence 缓存失效。
- 未落库：RunJournal / NodeResult / ApprovalDecision / LedgerEvent 只构造对象；未接 `orchestrator` / `supervisor` / Chat subagents / preset 映射。
- 未做 v1 四臂 benchmark 兼容与 `harness_version` 隔离；未提交、未推送。

## 8. 硬不变量 I1–I4 / I8 / I11 覆盖表（H4 退出条件 #2）

> 新增测试：`backend/tests/test_harness_v2_hard_invariants.py`（6 个用例，自成体系）。
> 本文件只新增测试并追加本节，**未改生产代码**。**不声称 H4 Phase 完成**：docs/25 §12:833 的退出条件还有第 3 项「v1 benchmark 四臂可比」未做。

### 8.1 覆盖矩阵

| 不变量 | 测试用例 | 测到什么 | 还有什么没测（诚实边界） |
|---|---|---|---|
| **I1** | `test_i1_frozen_spec_rejects_content_change_and_roundtrips` | 真实 `RunStore.freeze_spec`（Postgres）：同 `spec_id` 同内容幂等返回同一行；同 `spec_id` **不同内容** → `ValueError("spec frozen conflict")`，且冲突后原行未被覆盖；`snapshot_id`/`policy_id` 落在行列、`snapshot_id` 同时在 `frozen_spec`，`RunSpec.model_validate(frozen_spec)` 原样 round-trip；`content_hash == spec_hash(spec)` | 只覆盖 `run_specs` 单表冻结；未覆盖「活动 Snapshot 唯一」与「冻结 Policy 对象」的完整绑定（`RunSpec` 无 policy 字段，policy 只存行列）；未覆盖多 worker 并发下 freeze 的竞态窗口（仅依赖 DB 唯一约束 + 幂等重查路径，未做并发压测） |
| **I2** | `test_i2_messages_rebuild_from_ledger` | 真实 `LedgerStore.append` 写 user/assistant 两条 `session` 流事件，再 `window()` 全量读出交给 `messages_fold`，重放消息的 `event_id`/`seq`/`role`/`content`/`citations`/`changed_files`/`token_usage` 与写入 payload **逐字段一致** | 只证明「messages 兼容投影」可从 ledger 重建；模型请求的完整输入（system prompt / 工具清单 / 上游 NodeResult）未落成可重放事件；`steps`/`todos` 等字段事件 payload 未携带，投影恒为空值（docs/62 已如实标注） |
| **I3** | `test_i3_node_handoff_must_be_schema_validated_node_result` | `build_node_runner`：正路 handler → `COMPLETED` 且 `NodeResult.model_validate` 往返通过；handler 返回**非 dict**（list）与**空 dict** → `FAILED` + `error.kind="schema_invalid"`（不抛），FAILED 交付物本身也满足契约 | 只做默认浅校验（「dict 且非空」）；未接真实 Typed Edge 深层 schema 注册表（必需键 / 类型 / 跨节点 schema 匹配），深层校验由后续切片承担 |
| **I4** | `test_i4_every_evidence_item_carries_path_line_and_hashes` | `build_evidence_pack` 每个 `EvidenceItem` 逐项断言 `citation.path` / `start_line` / `end_line` / `artifact_hash` 与 `content_hash`（64 hex）；`artifact_hash` 等于 hit 的 `content_hash`；缺 hash、缺 path、缺整数行号三种 hit 分别抛 `ValueError` | 只验证 pack 构造侧的字段完整性；未验证「节点实际只能从 EvidencePack 取上下文」的执行链路（需真实 provider / ToolPipeline），也未覆盖 stale 证据缓存失效 |
| **I8** | `test_i8_handler_gets_only_node_and_inputs_and_cannot_escalate` | handler 被调用时 `argc == 2` 且恰为 `(node, inputs)`，`registry` 不在参数面；`NodeProviderSpec` 为 frozen（改 `role` 抛 `FrozenInstanceError`）；未注册 role → `FAILED` + `error.kind="provider_unavailable"`（不抛） | 只是**结构性**参数面 / 数据面隔离，不是运行时沙箱；未覆盖嵌套委派（subagent 深度）、工具白名单强制、跨 role 提权的真实拦截（属 ToolPipeline / ExecutionPolicy） |
| **I11** | `test_i11_resume_does_not_repeat_completed_node_calls` | 4 节点线性图在 `b` 处 `interrupt()` 后 `resume()`：resume 前已执行节点的 `node_runner` 调用计数不增加（`{"a":1,"b":1}` → 只新增 `c`/`d` 各 1 次）；再次 resume 已完成 Run 为纯 no-op（计数与 journal 长度不变） | 只证明纯内存 `RunEngineCore` 的调用计数不重复；未覆盖跨进程 resume、模型调用 / 工具副作用 / 审批决定 / 落盘的真实幂等（需持久化恢复与副作用去重，属后续切片） |

### 8.2 验证（原样输出与 exit code）

环境：Windows / PowerShell，工作目录 `backend/`；每条命令前设置：

```powershell
$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r101-inv-uv-cache'
```

命令 1：

```powershell
uv run pytest -o addopts="" -rs tests/test_harness_v2_hard_invariants.py
```

原样输出：

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 6 items

tests\test_harness_v2_hard_invariants.py ......                          [100%]

============================== 6 passed in 0.47s ==============================
```

`[exit code: 0]`

命令 2（回归：既有 42 用例 + 新增 6 用例）：

```powershell
uv run pytest -o addopts="" -rs tests/test_harness_v2_hard_invariants.py tests/test_harness_v2_run_engine.py tests/test_harness_v2_run_governance.py tests/test_harness_v2_node_providers.py tests/test_harness_v2_run_store.py
```

原样输出：

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 48 items

tests\test_harness_v2_hard_invariants.py ......                          [ 12%]
tests\test_harness_v2_run_engine.py .............                        [ 39%]
tests\test_harness_v2_run_governance.py ..........                       [ 60%]
tests\test_harness_v2_node_providers.py ............                     [ 85%]
tests\test_harness_v2_run_store.py .......                               [100%]

============================== 48 passed in 1.03s ==============================
```

`[exit code: 0]`

命令 3：

```powershell
uv run ruff check tests/test_harness_v2_hard_invariants.py
```

原样输出：

```text
All checks passed!
```

`[exit code: 0]`

### 8.3 边界

- 本节只补「I1–I4 / I8 / I11 有测试」这一条退出条件；**H4 Phase 仍未完成**，缺第 3 项 v1 benchmark 四臂可比。
- 覆盖是**分层的**：I1 / I2 是持久化侧真实 Postgres 往返；I3 / I4 / I8 / I11 是纯内存 / 纯函数级证明。真实 provider、ToolPipeline、跨进程 resume 的运行时保证仍需后续切片。

## 9. 真实 handler 接入（H4 #1 收口）

> 本节由 H4 #1 收口追加，§1–§8 内容未改动。**仍不声称 H4 Phase 完成**。
> 前序：[66 · node providers 适配层](66-harness-v2-node-providers.md)（占位注册表与 runner 骨架）。

### 9.1 交付物

| 文件 | 变更 | 内容 |
|---|---|---|
| `backend/app/harness/real_handlers.py` | 新建 | 四个真实 handler（coder / tester / planner / reviewer）+ coordinator 占位 + `build_real_registry` |
| `backend/app/harness/node_providers.py` | 修改（2 处，无行为变化） | `_make_placeholder_handler` 提升为公开 `make_placeholder_handler`（保留私有别名兼容），默认注册表改用公开名；模块 docstring 补一行指向 `real_handlers` |
| `backend/tests/test_harness_v2_node_providers.py` | 追加 6 个用例（12 → 18） | 真实注册表 / coder 降级 / tester 降级 / reviewer 判定 / A/B/C 三类图 / planner 确定性 |
| `docs/41-harness-v2-h4-governance.md` | 追加本节 | — |

`node_providers.py` 的既有 API（`NodeProviderSpec` / `NodeProviderRegistry` / `build_node_runner` / `default_in_memory_registry` / `run_graph_with_providers`）签名与行为均未改变，占位注册表仍是 5 个占位 handler，既有 12 个用例全部保持通过。

### 9.2 handler 清单与真实 / 降级路径

所有 handler 只接收 `(node, inputs)`、只返回 dict、**不抛异常**（内部 try/except 降级）。因此「检索不到证据」「测试跑不起来」不会被误结算成 `FAILED`；只有 handler 自身真抛异常时 `build_node_runner` 才转 `FAILED`（I8 参数面不变）。

| role | 接的真实组件 | 真实路径 | 降级路径（不抛） | 结算 |
|---|---|---|---|---|
| **coder** | `chat_tool_bridge.run_search_code_via_pipeline`（ToolPipeline 只读 `search_code` 链） | 传入 `db` 时惰性解析 `_search_code_core` → `hybrid_search` → 真实 citations；返回 `{"summary", "citations"?, "result": {"citations", "preview", "query"}}` | 注入 `search_fn` 抛异常 / `output["ok"] is False`（无 core、无索引、pipeline failed）/ 未传 `db` → `{"summary": "no evidence", "result": {"citations": []}}` | `COMPLETED` |
| **tester** | `sandbox.SubprocessSandbox.run_command` | 固定安全命令 `[sys.executable, "-c", "print(1)"]`，`shell=False`、`timeout_s=10`，返回 `{"summary", "result": {"returncode", "duration_s", "enforcement", "timed_out", "ok"}}` | 超时（`timed_out=True`）→ summary 标注超时；`OSError` / 注入 runner 抛异常 → `returncode=-1`、`enforcement="not_applicable"`、summary 含 `degraded` | `COMPLETED` |
| **planner** | 无（确定性策略，**不调 LLM**） | 由 `inputs["run_inputs"]["goal"]` 生成 `["restate goal: <goal>", 5 条固定步骤]`，返回 `{"summary", "result": {"goal", "steps"}}` | 注入 `planner` 抛异常 / 返回空 → 回退默认步骤 | `COMPLETED` |
| **reviewer** | 无（确定性审批策略） | 扫描上游 `NodeResult.citations` / `evidence_pack_ids` 与 `output.result` 同名键，任一非空 → `approve`；返回 `{"summary", "result": {"verdict", "reasons"}}` | 无 upstream / 证据为空 → `reject`；注入 `reviewer` 抛异常 → `reject` | `COMPLETED` |
| **coordinator** | `node_providers.make_placeholder_handler("coordinator")` | 占位（透传 upstream 键名） | — | `COMPLETED` |

`build_real_registry(*, search_fn=None, runner=None, planner=None, reviewer=None)` 注册 5 个 role，schema 沿用 `TurnInput` / `TurnOutput`、`requires_evidence` 沿用既有口径（coder / tester / reviewer 为 `True`），可直接替换进 `run_graph_with_providers(registry=...)`。

两个实现细节（避免「伪造契约字段」）：

1. **citation 升格规则**：`search_code` 原生 citation 只有 `path/start_line/end_line/score`，没有 `snapshot_id` / `artifact_hash`。只有能通过 `CitationRef` 校验的引用才升格为顶层 `citations`（`_split_output` 会拆进 `NodeResult.citations`），其余留在 `output.result.citations`，**不编造**快照与哈希去凑契约。
2. **reviewer 的证据来源**：因此 reviewer 同时读契约字段与 `output.result` 里的 citations / evidence_pack_ids，两种来源任一非空即 approve。

### 9.3 证据

新增 6 个用例与目标的一一对应：

| 需求 | 用例 | 断言要点 |
|---|---|---|
| 注册 5 role + coder 走注入 `search_fn` | `test_real_registry_registers_five_roles_and_coder_calls_search_fn` | `registry.roles()` 恰为 5 role；`calls == ["找 citation 支持"]`（1 次）；`output["result"]["citations"][0]["path"] == "app/x.py"`；`preview == "app/x.py:1-2"`；升格后的 `NodeResult.citations` 路径正确且 `model_validate` 往返通过 |
| coder 失败降级 | `test_coder_degrades_without_raising_when_search_fails_or_missing` | `search_fn` 抛异常 → 输出恰为 `{"summary": "no evidence", "result": {"citations": []}}`；经 runner 结算仍是 **`COMPLETED`**（`error is None`、`citations == []`）；默认路径（无 `db` / 无 core）同样降级 |
| tester 注入 runner / 降级 | `test_tester_uses_injected_runner_and_degrades_on_failure` | 注入 runner 收到的是 `DEFAULT_TEST_COMMAND`（`shell=False` 的 argv 列表）；`returncode == 0`、`duration_s == 0.02`、`enforcement == "partial"`；超时 → `returncode=-1` 且 summary 含 `timed out`；runner 抛异常 → `enforcement="not_applicable"`、summary 含 `degraded` 与异常文本 |
| reviewer approve / reject | `test_reviewer_approves_with_upstream_evidence_and_rejects_without` | 有 citations → `approve`；无 citations 且无 evidence_pack_ids → `reject` + `no upstream citations or evidence_pack_ids`；仅 `evidence_pack_ids` 非空 → `approve`；无 upstream → `reject` |
| A/B/C 三类图跑通 | `test_real_registry_runs_abc_graphs_completed` | `single` / `fixed` / `supervisor` 三张图用 `build_real_registry(...)` + `run_graph_with_providers` 均 `status == "completed"`、节点序分别为 `[coder]` / `[planner, coder, tester, reviewer]` / `[supervisor, worker, reviewer]`、全部节点 `COMPLETED`、reviewer 结论为 `approve` |
| planner 确定性 | `test_planner_is_deterministic_and_degrades_when_hook_fails` | 同输入两次输出完全相等；首步为 `restate goal: <goal>`；注入 hook 抛异常 → 回退默认步骤；注入 hook 生效 → 步骤被替换 |

验证（Windows / PowerShell，工作目录 `backend/`，每条命令前设置）：

```powershell
$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r110-realhandler-uv-cache'
```

命令 1：

```powershell
uv run pytest -o addopts="" -rs tests/test_harness_v2_node_providers.py
```

原样输出：

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 18 items

tests\test_harness_v2_node_providers.py ..................               [100%]

============================= 18 passed in 0.33s ==============================
```

`[exit code: 0]`

命令 2（回归：本文件 18 + run_engine 13 + hard_invariants 6 + tool_bridge 10）：

```powershell
uv run pytest -o addopts="" -rs tests/test_harness_v2_node_providers.py tests/test_harness_v2_run_engine.py tests/test_harness_v2_hard_invariants.py tests/test_harness_v2_tool_bridge.py
```

原样输出：

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 47 items

tests\test_harness_v2_node_providers.py ..................               [ 38%]
tests\test_harness_v2_run_engine.py .............                        [ 65%]
tests\test_harness_v2_hard_invariants.py ......                          [ 78%]
tests\test_harness_v2_tool_bridge.py ..........                          [100%]

============================= 47 passed in 1.63s ==============================
```

`[exit code: 0]`

命令 3：

```powershell
uv run ruff check app/harness/real_handlers.py app/harness/node_providers.py tests/test_harness_v2_node_providers.py
```

原样输出：

```text
All checks passed!
```

`[exit code: 0]`

命令 4（只读，未做任何 git 写操作）：

```powershell
git status --short
```

输出为 100+ 行，全部是本刀之前既有的改动 / 未跟踪项；本刀涉及的路径位于未跟踪目录内，因此在顶层状态里显示为：

```text
?? backend/app/harness/
?? backend/tests/test_harness_v2_node_providers.py
?? docs/41-harness-v2-h4-governance.md
```

`[exit code: 0]`。未执行 `git add` / `commit` / `stash` / `clean` / `checkout` / `reset`，未删除或清理任何文件。

### 9.4 仍缺什么（不得据此宣称 H4 完成）

- **coder 的真实 DB / 索引装配未接**：`make_coder_handler(db=..., index_job_id=..., root=...)` 才会解析 `_search_code_core`；本刀测试只覆盖「注入 `search_fn`」与「无 `db` → 无索引降级」两条路径。装配层（`assembly.py` / `orchestrator`）没有调用 `build_real_registry`，生产 Run 仍走占位注册表。
- **未产 EvidencePack**：`knowledge.build_evidence_pack` 未接入，`evidence_pack_ids` 恒为空；reviewer 的 approve 实际只依赖 citations。`evidence_policy="required"` 仍未强制。
- **tester 未跑真实测试**：只跑固定 `print(1)`，没有 `PatchOverlay` / `TestSandbox(target="patch_overlay")`、没有 pytest 目标、没有失败退出码分类；`enforcement` 恒为 `partial`（`SubprocessSandbox` 不是安全边界，I9 口径不变）。
- **未接真实 LLM**：planner / reviewer 都是确定性策略；没有模型调用、没有 token 计量、没有 `usage` 写入。
- **未做深层 schema 校验**：仍是 `build_node_runner` 的默认浅校验（dict 且非空）；`NodeResult.citations` 之外的 Typed Edge 深层校验不在本刀。
- **未做 A/B/C 的 benchmark 四臂可比**：本节只证明三类预设图能用真实 handler 跑完，不等于 docs/25 §12:833 的退出条件第 3 项。

---

## 原 docs/42 · Harness v2 H4 第三刀：v1 四臂 → RunSpec.preset 映射 + 兼容层（纯函数层）

> 状态：本刀完成（**映射层就绪，未接运行时**），**不声称 H4 Phase 完成** · 2026-11-05
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md) §5.2（RunSpec/AgentNode）、§5.3（GraphCompiler 静态校验）、§5.4（NodeResult）、§5.9（Preset 映射）、§9.1（`run_specs` 表）、§11.2（Benchmark 行）、§12 Phase H4（828–833）

## 1. 定位与边界

本刀是 H4 的**第三刀**：只落地「v1 `agent_mode` → RunSpec（preset + 节点图）」的**纯映射函数层**。

- **纯函数层，不接运行时**：`orchestrator.py` / `supervisor.py` / `api/*` 的现有编排行为**一字未改**；本层为后续「orchestrator 改为 RunSpec provider」准备语言，当前没有任何生产链路调用它。
- **只消费既有契约**：`contracts.py`（`RunPreset` / `AgentNode` / `RunSpec`）与 `graph_compiler.py`（`compile_spec` / `spec_hash`）均未修改，只 `import`；`run_engine.py` 正由并行切片修改，本刀未触碰。
- **v1 兼容边界（binding）**：v1 四臂 `single` / `direct` / `fixed`（别名 `multi`）/ `supervisor` 的现有编排行为不变；映射是纯函数，权威口径取 `backend/tests/fixtures/harness_v2/run_v1_presets.json`。
- **不声称 H4 退出条件达成**：docs/25 §12:833 的「A/B/C 三类图可编译运行；I1–I4、I8、I11 有测试；v1 benchmark 四臂可比」中，本刀只补上「四臂 preset 图可编译」这一块的最小映射证明；orchestrator 切换到 RunSpec provider、真实执行、amend/resume、Governor 等均属后续刀。

## 2. 交付物

恰好 3 个**新建**文件，未修改任何既有文件：

| 文件 | 内容 |
|---|---|
| `backend/app/harness/presets.py` | `PresetMapping` / `map_agent_mode` / `build_run_spec` / `v1_to_v2_run` |
| `backend/tests/test_harness_v2_presets.py` | 38 个纯本地用例（无 DB / 无网络 / 无 skip） |
| `docs/42-harness-v2-preset-mapping.md` | 本文件 |

## 3. 四臂映射表

输入归一化：大小写不敏感、去首尾空白；`multi` 是 `fixed` 的 v1 别名；未知 mode 抛 `ValueError("unknown agent_mode: ...")`。

| v1 `agent_mode` | v2 `RunPreset` | 节点（声明序） | 边 | 说明 |
|---|---|---|---|---|
| `single` | `RunPreset.SINGLE` | `coder` | — | 单 Agent 基线 |
| `direct` | `RunPreset.DIRECT` | `planner`, `coder` | planner → coder | 固定流水线，无 reviewer 返工 |
| `fixed`（别名 `multi`） | `RunPreset.FIXED` | `planner`, `coder`, `tester`, `reviewer` | planner → coder、planner → tester、coder → reviewer、tester → reviewer | join=all 扇入 |
| `supervisor` | `RunPreset.SUPERVISOR` | `supervisor`(coordinator), `worker`(coder 占位), `reviewer` | supervisor → worker、worker → reviewer | coordinator 可委派受限占位 worker（1 个 coder 占位）；动态 fanout 由后续 SubagentProvider 切片展开 |
| `dynamic`（v2 占位，非 v1 臂） | `RunPreset.DYNAMIC` | `planner`（`can_escalate=True`） | — | 受限 DSL（fanout/loop/join 按任务特征生成）属 H6，本映射只是占位 |

节点策略占位口径（所有映射一致）：

- `input_schema="TurnInput"`、`output_schema="TurnOutput"`（占位 schema 名；typed edge 校验属后续切片）；
- `execution_policy="policy-chat"`（占位；真实 ExecutionPolicy 注册表属 H3/后续）；
- `budget={"max_attempts": 1}`、`retry={}`、`join="all"`（除 fixed 的 coder/tester 声明外均为默认 all）；
- `evidence_policy`：coder/tester/reviewer=`required`，planner/supervisor/coordinator=`optional`；
- `allowed_tools` 按角色最小集：coder=`["read_file","write_file"]`、tester=`["run_tests"]`、planner/reviewer/supervisor=`["read_file"]`；
- `human_gate`：全部 `False`（v1 四臂无人工门），因此 `build_run_spec` 产出的 `RunSpec.approval_gates=[]`；
- `can_escalate`：仅 supervisor 的 coordinator 与 dynamic 的 planner 为 `True`。

`build_run_spec` 组装口径：`permission_mode="guarded"`、`knowledge_policy={"source": "harness_v2"}`、`global_budget` 缺省用 docs/25 §5.7 全字段占位（`max_nodes/max_tokens/max_wall_time_sec/max_tool_calls/max_fanout/max_depth`）；组装后以 `RunSpec.model_validate(spec.model_dump(mode="json"))` 往返校验。`run_id` 不在 `RunSpec` 契约字段中（契约只有 `spec_id`），仅做非空校验，供后续 `run_specs` 表冻结行（`spec_id, run_id, ...`，docs/25 §9.1）使用。

**`compile_spec` 兼容性是硬要求**：每个映射都在测试里真实构造 `RunSpec` 并调用 `compile_spec`（`tests/test_harness_v2_presets.py::test_build_run_spec_and_compile_success` 等），不是纸面断言。

## 4. 验证（原样输出与 exit code）

环境：Windows / PowerShell，工作目录 `backend/`。裸 `uv run` 在本沙箱默认缓存目录会报 `os error 5`，每条命令前均设置：

```powershell
$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r9-preset-uv-cache'
```

### 命令 1

```powershell
uv run pytest -q tests/test_harness_v2_presets.py -rs
```

原样输出：

```text
......................................                                   [100%]
```

`exit code: 0`（38 个用例全 PASSED；`-rs` 无 SKIPPED / skip reason 汇总行）

### 命令 2

```powershell
uv run pytest -q tests/test_harness_v2_presets.py tests/test_harness_v2_run_engine.py tests/test_harness_v2_contracts.py
```

原样输出：

```text
........................................................................ [100%]
```

`exit code: 0`（72 个用例全 PASSED：映射 38 + run_engine + 契约回归）

### 命令 3

```powershell
uv run ruff check app/harness/presets.py tests/test_harness_v2_presets.py
```

原样输出：

```text
All checks passed!
```

`exit code: 0`

### 命令 4

```powershell
git status --short
```

原样输出（节选，本刀相关部分；完整输出见本刀报告。未做任何 git 写操作）：

```text
?? backend/app/harness/
?? backend/tests/test_harness_v2_presets.py
```

说明：`backend/app/harness/` 与 `docs/25`–`docs/41`、多个 harness v2 测试文件在此前各刀中即为未跟踪/已修改状态；本刀新增仅 `backend/app/harness/presets.py`（位于未跟踪目录内）、`backend/tests/test_harness_v2_presets.py`、`docs/42-harness-v2-preset-mapping.md` 三个文件。`exit code: 0`。

## 5. 测试覆盖与映射的对应

38 个用例对应任务 6 条要求：

1. **形状**（§6.1）：`test_map_agent_mode_shape[...]`（6 mode）+ `test_map_agent_mode_normalizes_case_and_whitespace`（5 归一化样例）；
2. **未知 mode**（§6.2）：`test_map_agent_mode_unknown_raises`（5 样例，其中 `"multi "` 归一化后合法不抛）+ `test_map_agent_mode_error_message_contains_input`；
3. **build + compile**（§6.3）：`test_build_run_spec_and_compile_success[...]`（6 mode，含拓扑序与有效依赖对断言）+ `test_fixed_join_all_on_reviewer_fanin` + `test_supervisor_worker_is_placeholder_coder`；
4. **spec_hash**（§6.4）：同 mode 两次构建一致；5 个规范 mode 哈希互不相同（`multi` 与 `fixed` 映射产物完全一致，哈希必然相同，故按 5 个规范 mode 断言）；
5. **v1_to_v2_run**（§6.5）：6 mode 返回 `(RunSpec, CompiledGraph)` 且 `graph.hash == spec_hash(spec)` + 身份 kwargs 路由 + 缺 `run_id` 报 `TypeError`；
6. **fixture 一致性**（§6.6）：`run_v1_presets.json` 的全部 preset（含 `aliases`）被映射覆盖、`v1_benchmark_arm` 四臂全部可 build+compile（防漂移）。

## 6. 未做与后续刀

- **未接运行时**：orchestrator / supervisor 切换为 RunSpec provider 属后续刀；本层当前不被任何生产代码调用。
- **占位即占位**：`TurnInput`/`TurnOutput`/`policy-chat`/`knowledge_policy={"source": "harness_v2"}` 均为占位，等 schema 注册表、ExecutionPolicy 注册表、knowledge policy 落地后替换；替换会改变 `spec_hash`，届时需同步 v1 benchmark 口径（docs/25 §11.2：v1 结果不与 `harness_version=v2` 混表）。
- **不属本刀**：`amend/supersede`、human_gate 审批、SubagentProvider 动态 fanout、受限 DSL（H6）、benchmark 重跑。
- v2 preset 映射图未含 retriever 节点（与 docs/25 §5.9 示例口径不同），属占位简化；真实知识节点接入属后续刀。
