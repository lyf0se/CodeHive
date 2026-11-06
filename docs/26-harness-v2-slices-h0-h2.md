# 26 · Harness v2 切片合订（一）· H0–H2

> 状态：**合订归档** · 2026-11-06 · 只做合并，不改正文
> 覆盖：本文档由原 `docs/26`–`docs/34` 共 9 份逐刀切片文档合并而成。
> **本文档由原 docs/26–docs/34 合并**（原文件已归档删除，正文与验证证据逐字保留在本文件各小节内）。
> 原编号定位：原文中的 `docs/NN` 交叉引用（如「见 docs/30 §8」）**保持原样、未按新编号改写**；请先用下方映射表把原编号定位到本文档的对应小节，再在该小节内按原 `§N` 找段落。
> 合集主题：H0 契约冻结、D07 ADR（Evidence Ledger 升为真源）、H1 知识库不变量 K1–K7 与 EvidencePack 接入、H2 数据表迁移 / Ledger repository / CommandInbox + chat 事件投影

## 合订说明与原文映射

- 「本文件小节」列按本文 `## 原 docs/…` 小节的出现顺序编号（§1 = 首个小节），与原文编号升序一一对应。
- 原文正文中以 `# ` 开头的行均位于代码围栏内，属 shell / Python 注释，不是文档标题。
- 原文指向旧文件名的相对链接（如 `26-harness-v2-h0-contract-freeze.md`）随原文件删除而失效；请用下表定位，不要按链接跳转。
- 原文的「状态」「明确未完成 / 已知限制」等自我限定表述一律保留，不因合订而上调。

| 原编号 | 本文件小节 | 原标题 |
|---|---|---|
| `docs/26` | §1 | Harness v2 Phase H0：契约冻结记录 |
| `docs/27` | §2 | ADR：将 D07 从「共享黑板为真源」升级为「Evidence Ledger 为真源」 |
| `docs/28` | §3 | Harness v2 H1/H2 小步切片验收 |
| `docs/29` | §4 | Harness v2 H2 持久化切片验收 |
| `docs/30` | §5 | Harness v2 H1 知识库不变量切片验收 |
| `docs/31` | §6 | Harness v2 H1 第 2 刀：EvidencePack 接入检索链路（阶段记录） |
| `docs/32` | §7 | Harness v2 H1/H2 第 3 刀：剩余数据表 ORM + Alembic 迁移（阶段记录） |
| `docs/33` | §8 | Harness v2 H2 第 2 刀：Ledger/Projection 持久化 repository 切片 |
| `docs/34` | §9 | Harness v2 H2 第 3 刀：CommandInbox 幂等 + Chat 事件投影服务 |

---

## 原 docs/26 · Harness v2 Phase H0：契约冻结记录

> 状态：**已完成（仅契约层，不接入 runtime）** · 2026-11-05  
> 基线：`CodeHive main 7348571` + 本轮工作区新增 `docs/25-codehive-harness-v2.md`  
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md)  
> 下游：Phase H1 Code Knowledge Fabric、Phase H2 Evidence Ledger 与 Projection Registry

## 1. 本阶段目标

Phase H0 只做一件事：把 `docs/25` 中的核心概念冻结成 **可导入、可 JSON round-trip、可拒绝非法输入、可测试的 Pydantic 数据契约**，同时用 golden fixtures 固定 v1 兼容边界。

本阶段不是 Harness v2 的运行时实现；不接入 FastAPI、数据库、LLM、Docker、前端或旧业务服务。

## 2. 已完成

### 2.1 新增契约包

`backend/app/harness/contracts.py` 定义：

| 契约 | 关键字段 | H0 约束 |
|---|---|---|
| `LedgerEvent` | `event_id`, `stream_id`, `stream_kind`, `seq`, `type`, `actor`, `workspace_id`, `snapshot_id`, `policy_id`, `model_visible`, `payload`, `causation_id`, `correlation_id`, `created_at` | `seq >= 1`；`stream_kind` / `actor` 为闭合枚举；`model_visible` 用 `StrictBool` |
| `QueryPlan` | `query_id`, `intent`, `snapshot_id`, `terms`, `symbol_hints`, `channels`, `graph_depth`, `top_k`, `token_budget`, `freshness`, `untrusted_content_policy` | 至少一个检索通道；`snapshot_id` 必填；strict freshness 绑定快照 |
| `CitationRef` / `EvidenceItem` / `EvidencePack` | `path`, `start_line`, `end_line`, `snapshot_id`, `artifact_hash`, `content_hash`, `source_channel`, `freshness`, `token_estimate`, `unverified_refs`, `injection_warnings` | 引用行区间合法；每个 item 带内容哈希；所有 citation 必须引用 pack 的 `snapshot_id` |
| `AgentNode` / `RunSpec` | 类型化节点、图边、预算、冻结时间、preset、权限模式、审批门、知识策略 | 至少一个节点；`node_id` 唯一；edge/depends_on 指向已声明节点；approval gate 必须指向 `human_gate`；有 `applier` 必须有审批门；`snapshot_id` / `spec_id` / `knowledge_policy` 必填 |
| `NodeResult` | `node_id`, `instance_id`, `run_id`, `status`, `output`, `citations`, `evidence_pack_ids`, `artifacts`, `usage`, `policy_id`, `error` | 状态闭合；输出为 JSON object；时间不倒流；failed/cancelled/superseded 必须带 error 或 artifact 证据 |
| `ToolEffect` / `ResourceLimits` / `ExecutionPolicy` | 效果范围、网络、执行、审批、资源、enforcement | `read_only` 不得带写 scope；非只读或可执行工具必须 `needs_approval=true`；写真实工作区必须 `approval=ask`；高风险 profile 不得 `partial`；`preapproved` 必须显式带 `preapproval_id`；`test` 不得 implicit preapproval |
| `ApprovalRequest` / `ApprovalDecision` | request id、状态、seq、策略、闭合 outcome | 结果仅 `allowed-once / rejected / cancelled / unavailable`；只有 `allowed-once` 的 `allows_execution` 为 True，`unavailable` 不是允许 |

`backend/app/harness/__init__.py` 只导出纯契约，不挂载任何服务。

### 2.2 v1→v2 映射与数据回填规则

H0 只冻结映射约定，不实现 API 或回填。契约 fixture 中记录：

| v1 表面 | v2 映射约定 | H0 边界 |
|---|---|---|
| `POST /workspaces/{id}/chat` | 响应字段保持；H2 ChatSnapshotProjection 提供 assistant content/citations/steps/todos | 不接 projection，不写 `messages` |
| `POST /workspaces/{id}/chat/stream` | 事件名与最小字段见 SSE fixture；H2 SSECompatAdapter 翻译 ledger events | 不改 wire 形状，不实现 adapter |
| `POST /workspaces/{id}/agent-runs` | `agent_mode` 四臂经 `RunSpec.preset` 映射；`fixed` 的 v1 别名是 `multi` | 不重跑 benchmark，不替换编排器 |
| v2 `follow/page` | H2 消费 `stream_id`, `stream_kind`, `seq`, `model_visible`, `causation_id` | H0 不新增端点 |

旧 `messages` / `agent_runs` / `agent_steps` / `tool_calls` / `benchmark_runs` 保留为兼容投影，回填必须标 `source=legacy`，禁止 synthetic events；v1 benchmark 结果不动，v2 结果另以 `harness_version=v2` 隔离。

### 2.3 Golden fixtures

| 文件 | 冻结内容 |
|---|---|
| `backend/tests/fixtures/harness_v2/sse_v1_events.json` | v1 `/chat/stream` 的 `meta / step / todo / approval / question / delta / error / done` 事件名与最小字段，供后续 `SSECompatAdapter` 对齐；测试逐事件断言必填字段 |
| `backend/tests/fixtures/harness_v2/run_v1_presets.json` | `single / direct / fixed(multi) / supervisor` 四臂，明确 v1 benchmark 必须与 `harness_version=v2` 隔离 |
| `backend/tests/fixtures/harness_v2/execution_policy_matrix.json` | `read_only / test / workspace_write / apply` 策略矩阵、`ToolEffect` 高风险效果、四种审批 outcome、v1→v2 API 映射与回填规则；`subprocess=partial`；规则明确 `approval_default=deny`、`docker_missing=fail_closed`、`approval_unavailable=deny`、审批前零副作用 |

### 2.4 聚焦测试

`backend/tests/test_harness_v2_contracts.py` 覆盖：

- 所有契约及子模型（含 `ResourceLimits`）JSON round-trip，且 `model_dump(mode="json")` 与 wire JSON 一致；`LedgerEvent` 显式断言完整 wire 形状（含 UTC `Z`、必填 payload 与 null 可选字段）；
- 三份 golden fixture 文件存在，事件名、最小字段、preset/profile 集合、API 映射与回填规则完整，并由对应契约或显式解析逻辑消费；
- 非法 `seq`、未知 stream/actor/preset/outcome、缺少 `CitationRef.artifact_hash` / `EvidencePack.token_estimate` / `RunSpec.snapshot_id` / `RunSpec.knowledge_policy`、错行号、错误 freshness 等拒绝；
- `EvidencePack` 与 `CitationRef` 的快照绑定，且每个 `EvidenceItem` 带 `content_hash`；
- `RunSpec` 节点唯一性、必填 `edges` / `global_budget`、图边/依赖引用、human approval gate 与 `applier` 审批门；
- `ApprovalRequest` 的 pending/decided 与 `decided_seq` 闭合关系；标识符不静默去空白；
- `NodeResult` 时间顺序与终态必须携带 error/artifact 证据；
- `ToolEffect` / `ExecutionPolicy` 不允许隐含写权限、隐含执行、弱审批、partial 高风险执行或 `preapproved` 缺少显式引用；
- 审批 fail-closed：`rejected / cancelled / unavailable` 均不允许执行，未知 outcome 被拒绝；
- 策略矩阵的 `subprocess=partial`、Docker 缺失 fail-closed、审批前零副作用规则可被测试直接断言。

测试不依赖 PostgreSQL、LLM、网络、Docker 或真实后端服务。

## 3. 明确未完成

- 未建 `ledger_events`、`projection_snapshots`、`command_inbox`、`artifacts` 等数据库表。
- 未实现 GraphCompiler、RunEngineCore、ToolPipeline、ApprovalService、ProjectionRegistry 或 SSECompatAdapter。
- 未改 `backend/app/api/`、`backend/app/services/`、`backend/app/agents/`、前端。
- 未改 `docs/00-index.md` 的 D01–D10 决策表；D07 只形成待批准 ADR，见 `docs/27-harness-v2-d07-adr-proposal.md`。
- 未把契约接入 `backend/app/main.py`，也没有新增 FastAPI 路由。
- 未重跑旧 benchmark，未改变 `harness_version` 或任何既有结果 CSV。
- `docs/25` Phase H0 提及的 fork/compact/export、SSE 审批、AgentRun 四臂、测试沙箱、引用校验中，H0 仅以 SSE、preset、策略矩阵与引用契约覆盖静态形状；真实服务端行为 golden 测试留待 H1–H5 对应集成阶段。

## 4. 验证命令与真实结果

命令均在 `D:\Develop\Code project\agent_develop\CodeHive\backend` 执行。先按要求原样运行裸命令；当前执行沙箱的默认 `uv` 缓存目录为 `C:\Users\lyf0se\AppData\Local\Packages\sandbox.{...}\AC\uv\cache`，两条命令都因临时文件持久化被拒绝（`拒绝访问。 (os error 5)` / `Failed to query Python interpreter`）而退出码 2。随后按父会话允许的单次命令方式设置 `$env:UV_CACHE_DIR = Join-Path $env:LOCALAPPDATA 'Temp\codehive-h0-uv-cache'`（`C:\Users\lyf0se\AppData\Local\Temp\codehive-h0-uv-cache`），再运行同一组命令；该目录写入正常，下面是重试的真实输出。

```powershell
uv run pytest -q tests/test_harness_v2_contracts.py
uv run ruff check app/harness tests/test_harness_v2_contracts.py
```

裸命令结果（未报测试通过）：

```text
bare pytest: WARN ... 拒绝访问。 (os error 5); error: Failed to query Python interpreter
bare_pytest_exit=2
bare ruff:   WARN ... 拒绝访问。 (os error 5); error: Failed to query Python interpreter
bare_ruff_exit=2
```

设置 `UV_CACHE_DIR` 后同一命令的真实结果：

```text
UV_CACHE_DIR=C:\Users\lyf0se\AppData\Local\Temp\codehive-h0-uv-cache
pytest: ..................... [100%]
pytest_exit=0

ruff: All checks passed!
ruff_exit=0
```

`21` 个点表示 21 个 pytest 用例通过；命令的 PowerShell 进程退出码为 0，其中显式打印的 `pytest_exit` / `ruff_exit` 是两条 `uv run` 的真实退出码。

### 4.1 验证过程中的真实偏差与修正

1. 最初契约集已能运行 `15 passed`，但审查式复核发现仅覆盖部分 round-trip，且 `ToolEffect` 允许高风险效果写 `needs_approval=false`、`ExecutionPolicy` 对 `test` 允许 implicit preapproval、SSE fixture 未断言最小字段。
2. 按 TDD 先补测试得到真实红测：`........FFF.FF....F [100%]`，6 项失败，分别指向缺失字段/校验与 `tool_effects` fixture；随后修改契约与 fixture，绿测为 `19 passed, pytest_exit=0`。
3. 继续补入 wire 形状、缺少 `artifact_hash` / `token_estimate` / `knowledge_policy` 等断言，再次真实红测：`.F........F......... [100%]`，2 项失败（UTC `Z` 序列化与 `knowledge_policy` 默认值）；修正后绿测为 `20 passed, pytest_exit=0`。
4. 最后一轮收紧 H0 必填字段、标识符保真、pending/decided 闭合、API 映射与回填规则，并把 profile 名对齐为 `read_only/test/workspace_write/apply`；最终绿测为 `21 passed, pytest_exit=0`，ruff 仍为 `All checks passed!`。
5. 裸命令仍受默认 `uv` 缓存权限限制，退出码 2；设置用户临时 `UV_CACHE_DIR` 后的最终两条命令输出如上，ruff 退出码 0。

以上失败与修正均没有运行数据库、网络、LLM 或 Docker；最终只采用修正后的真实输出。

### 4.2 环境与独立执行会话记录

- `uv --version` 为 `0.13.1`；用户临时 `UV_CACHE_DIR` 下解释器探测输出 `backend\.venv\Scripts\python.exe`、`pydantic 2.14.1`、`pytest 9.2.0`。
- 本执行会话 cwd 为 `D:\Develop\Code project\agent_develop\CodeHive`；`git rev-parse --show-toplevel` 指向同一路径，`git worktree list` 只有这一个主工作区，因此不是 fork/worktree，不需要向父工作区同步文件；父会话观察中的三份既有文档改动仍保留。
- 默认 `uv` 缓存的 `os error 5` 是环境问题，不是产品测试失败；本文同时记录裸命令退出码 2 和缓存重定向后的退出码 0，不把环境探测当作测试通过。

## 5. 风险与已知边界

- 契约是纯数据模型，尚未验证与 PostgreSQL JSONB、Alembic 迁移或真实 API 的编码细节；`content_hash` 只断言非空字符串，不验证算法与源码一致性。
- `ResourceLimits` 与 `ExecutionPolicy` 是策略描述，不代表底层 sandbox provider 已经强制执行；H3 必须补 provider、Docker 缺失与 fail-closed 的真实运行测试。
- `ExecutionPolicy` 目前只校验形状，不解析 `${workspace_root}` 等占位符；占位符解析属于 H3 provider，不应由契约层猜路径。
- `preapproval_id` 只要求非空引用，不校验其指向真实 `ApprovalDecision`；跨对象一致性属于 H3 持久审批服务。
- `RunSpec` 的节点 schema 目前是字符串名，不是实际 Pydantic 类注册表；GraphCompiler 在 H4 负责把名字解析成可校验 schema，并拒绝未知名字。
- `ApprovalRequest` / `ApprovalDecision` 尚未持久化；H3 必须把进程内 Future 替换为持久 request/decision，且保持本契约的 fail-closed 语义。
- `StrictBool` 只解决布尔宽松转换；字符串、整数、枚举和 datetime 仍按 Pydantic v2 标准解析，H1/H2 在 wire boundary 仍需显式验证。`JsonValue` 保证 JSON 子树无损，但不做业务 schema 校验。
- 裸 `uv run` 在当前沙箱默认缓存目录失败；其他环境应能直接运行，审查时如复现 `os error 5`，需使用本文记录的 `UV_CACHE_DIR` 重试，不能把裸失败解释成契约失败。
- H0 的 `query_id` / `pack_id` / `policy_id` / `artifact_hash` 只验证形态，不校验跨对象引用、哈希真实性或 ledger seq 连续性；这些属于 H1–H3 的 provider / state machine 门槛。

## 6. H1 入口条件

进入 H1 `Code Knowledge Fabric v2` 前必须满足：

1. 本文和 `docs/25` 的设计经过评审；**D07 ADR 已批准**，并已同步修订 `docs/00` 与 `docs/06` 的“黑板唯一事实源”表述。
2. H0 契约没有被偷偷改成 ORM / API：新增代码必须继续只做纯数据模型。
3. H1 的 `knowledge_snapshots`、`evidence_packs`、`query_plans` 设计必须与本契约逐字段映射，差异写进迁移说明。
4. v1 SSE 与四臂 benchmark 兼容边界保持；后续 `harness_version=v2` 结果不得混入旧表。
5. 任何验证命令继续记录真实输出与 exit code；不能把“环境可导入 pydantic”写成“测试通过”。

## 7. 结论与门禁

H0 的**契约交付可接收**：已冻结 Harness v2 的最小数据语言，并用聚焦测试证明这些契约能拒绝明显错误、能 JSON round-trip、能承载 v1 兼容边界。不改产品行为、不接入 runtime、不建表、不改 API；数据库、Agent runtime、前端均未改变；`README.md` 与 `docs/00-index.md` 的索引登记是父会话此前完成的文档改动，本阶段未继续修改它们。

按 `docs/25` 的 Phase H0 退出条件，D07 修订已经由父会话明确批准，`docs/27` 已标记为 Accepted，`docs/00-index.md` 的 D07 与 `docs/06` 的黑板表述已同步。因此本阶段结论是：

1. 接收 H0 契约、fixtures、测试与文档；
2. D07 已批准，H0 退出条件满足；
3. H1 已放行，下一步进入 Code Knowledge Fabric v2，不再扩写 H0 契约。

---

## 原 docs/27 · ADR：将 D07 从「共享黑板为真源」升级为「Evidence Ledger 为真源」

> 状态：**已批准（Accepted）** · 2026-11-05  
> 类型：架构决策记录（ADR）  
> 影响决策：`docs/00-index.md` D07  
> 相关：[25 · Harness v2 总体设计](25-codehive-harness-v2.md)、[26 · H0 契约冻结](26-harness-v2-h0-contract-freeze.md)、[06 · 多智能体](06-multi-agent.md)

## 1. 背景

`docs/00-index.md` 的 D07 现行表述是「自研编排器 + 共享黑板，不套 CrewAI」；`docs/06-multi-agent.md` 进一步规定「黑板是唯一事实源」。这在 v1 的固定流水线里足够简单，也便于答辩解释：角色把 plan、context、patch、test report、review、approvals 写进一个结构化对象，循环按状态推进。

Harness v2 要同时满足可恢复、可审计、可并发、可回放、可替换 UI 投影和模型可见即已记录。可变黑板作为真源存在几个结构性问题：

- 黑板字段会随阶段不断覆盖，难以表达同一节点多次返工的 site/instance 身份；
- 审批、工具调用、模型请求、引用校验、patch 落盘等事实很难用单一 JSON 对象无损回放；
- 断线、取消、resume、amend、supersede 需要因果链与 seq，而不是最后一次状态快照；
- Chat、AgentRun、子代理、人类审批目前各自持有状态，黑板无法成为跨运行时的统一真源；
- Browser 轮询黑板投影会产生第二份状态，难以保证与 Host 一致。

DSH 采用仅追加 Session 日志并把模型历史、fork、恢复、遥测、UI 回放都从日志派生（`DSH:docs/architecture.zh.md:128-136`）；ZCode 用 journal 记录每个 site/instance 并据此 resume（`ZCODE:docs/dynamic-workflow.md:18-27`）。CodeHive v2 应吸收这一原则，但不照搬其技术栈。

## 2. 决策提案

**批准后将 D07 修改为：**

> 保留自研编排器；采用 `RunSpec + GraphCompiler + RunEngineCore` 作为类型化协同执行图；采用 append-only `Evidence Ledger` 作为 Session/Run 的唯一事实真源；黑板降级为由事件投影出的阶段缓存/只读快照，不再是权威状态。

同时保留原决策中的「不套 CrewAI / LangGraph」边界，并补充：

- 模型可见即已记录；
- 节点交接必须是 schema 校验后的 `NodeResult`；
- `model_visible=true` 的输入都能从 ledger 重建；
- 高风险副作用在持久审批 `allowed-once` 前为零；
- projection 可删除并从 ledger 重放得到一致快照。

## 3. 动机

| 目标 | 黑板真源的困难 | Ledger 真源的做法 |
|---|---|---|
| 可恢复 | 最后一次状态不能说明哪些副作用已发生 | 每个 call/result/approval 有 seq 与 causation，可 replay |
| 可审计 | 覆盖字段会丢失历史原因 | append-only 事件保留 asked/decided、proposed/applied、verified/unverified |
| 多视图一致 | Chat、Run、Metrics、Evidence Drawer 各读一份缓存 | 同一事件窗口产生多个 target projection |
| 并发/返工 | 相同角色多轮执行容易混淆 | `node_id + instance_id + seq` 稳定标识 |
| 代码知识库绑定 | 证据包作为黑板字段容易被后写覆盖 | `EvidencePack` 作为 artifact 引用并进入事件 |
| 人类协同 | 审批只是 `approvals` 字段 | `HumanGate` 是图节点，审批是持久事件 |

## 4. 影响范围

批准并实施时需要同步：

- `docs/00-index.md`：D07 文本及术语表；
- `docs/06-multi-agent.md`：删除/改写「黑板唯一事实源」，把黑板定义为 `RunStateProjection`；
- `docs/15-agent-harness.md`：Chat tool loop 与 AgentRun 统一事件模型；
- `docs/03-domain-model.md`、`docs/04-api-spec.md`：新增 ledger/projection/command/approval 表与 v2 API；
- `docs/05-code-knowledge-base.md`：`EvidencePack` 成为知识库与 Agent 的唯一合法交接物；
- `docs/07-sandbox-and-testing.md`：副作用策略与 ToolPipeline；
- `docs/09-evaluation.md`：`harness_version=v1/v2` 隔离；
- `docs/17-remaining-work.md`、`README.md`：状态表与已实现/未实现表述。

实施代码影响预计覆盖 `backend/app/agents/orchestrator.py`、`backend/app/agents/supervisor.py`、`backend/app/agents/change.py`、`backend/app/services/chat/*`、`backend/app/api/chat.py`、`backend/app/api/agents.py`、前端 `useChatSession.ts` 与 `AiPanel.tsx`。这些属于 H2–H5，**不在 H0 范围内**。

## 5. 迁移步骤

1. **H0（契约层完成，未接入 runtime）**：冻结 `LedgerEvent`, `EvidencePack`, `RunSpec`, `NodeResult`, `ToolEffect`, `ExecutionPolicy`, `ApprovalRequest/Decision` 数据契约；v1 golden fixtures、四臂 benchmark 隔离、v1→v2 API 映射与 `source=legacy` 回填规则。
2. **H1**：Knowledge Fabric 输出 `EvidencePack`；所有知识引用带 snapshot/path/line/hash。
3. **H2**：建立 `ledger_events` 与 `projection_snapshots`；Chat 先接入，旧 `messages` 由 projector 写入；v1 SSE 由兼容层翻译。
4. **H3**：ToolPipeline 与持久审批；黑板写路径逐步改为事件 append + projection。
5. **H4**：`orchestrator / supervisor / subagents` 改为 RunSpec preset/provider；黑板只读投影，不再允许业务直接 mutate 为真源。
6. **H5**：前端消费 projection；删除轮询拼接与组件内的第二份状态。
7. **H7**：文档与评测迁移；v1/v2 benchmark 分表，旧数字保持不动。

每一步都必须保留旧 API 兼容层；禁止一次性删除 `messages`、`agent_runs`、`agent_steps`、`tool_calls`。

## 6. 拒绝与替代方案

| 方案 | 结论 | 理由 |
|---|---|---|
| 继续把黑板当唯一真源，只补 revision 日志 | 拒绝 | 仍无法表达副作用因果、resume 与多 projection 一致性 |
| 直接换成 PostgreSQL event sourcing，但保留多套运行模型 | 拒绝 | 没有解决 RunSpec/Policy 不统一，事件会变成另一种日志堆 |
| 采用 LangGraph / CrewAI 接管状态机 | 拒绝 | 与 D07「自研、答辩可解释」冲突，也增加依赖与抽象成本 |
| 照搬 DSH JSONL generation 或 ZCode TypeScript VM | 拒绝 | CodeHive 是 Python/FastAPI/PostgreSQL，借原则不借技术壳 |
| 只改前端去读更多 API | 拒绝 | Browser 不能成为第二份业务真相 |

## 7. 批准记录与实施边界

父会话已于 2026-11-05 批准本 ADR，并同步修改 `docs/00-index.md` D07、术语表与 `docs/06-multi-agent.md` 的黑板表述。批准仅表示架构方向生效，不代表 H2–H5 已实现。

- 在 H2 建立 `ledger_events` 与 projection 前，现有 v1 业务代码仍可继续写黑板；不得提前删除旧路径。
- 在 H3 实现持久审批与 ToolPipeline 前，不得声称副作用已经由 v2 统一拦截。
- 在 H4 完成 RunSpec/RunEngineCore 前，不得把 `orchestrator/supervisor` 删除或改写为 v2 preset。
- 旧 benchmark 与 v1 API 保持兼容；v2 结果必须单独记录 `harness_version=v2`。
- 本文是架构决策记录，不是任何运行时代码已完成的证明。

## 8. 验收条件

批准 D07 后，至少满足：

1. 删除任一 projection 行后，从 ledger 重放得到同样的 `last_seq` 与 snapshot；
2. 同一 Run 的 Chat、Trajectory、Evidence Drawer、导出结果引用同一组 `run_event`；
3. resume 不重复模型调用、工具副作用、审批决定或落盘；
4. `model_visible=true` 的输入能从 ledger 重建 provider payload；
5. v1 benchmark 四臂结果保持原样，v2 结果以 `harness_version=v2` 单独记录；
6. 文档 D07、术语表、状态表与代码行为一致。

## 9. 当前结论

H0 已完成契约冻结，D07 已批准，H1 已放行。当前代码和文档中：

- `docs/00-index.md` 的 D07 已改为 Evidence Ledger 真源；
- `docs/06-multi-agent.md` 已将黑板降级为事件投影/缓存；
- `backend/app/harness/contracts.py` 只是待接入的 H0 数据语言；
- 本文作为后续 H1–H5 改造的架构依据，H2–H5 仍须逐阶段实现与验收。

---

## 原 docs/28 · Harness v2 H1/H2 小步切片验收

> 状态：H1 纯函数切片通过；H2 纯内存 Ledger/Projection 切片通过 · 2026-11-05  
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md)、[26 · H0 契约冻结](26-harness-v2-h0-contract-freeze.md)、[27 · D07 ADR](27-harness-v2-d07-adr-proposal.md)

## 1. 本轮决策与处理

- 父会话已批准 D07 并同步修改 `docs/00-index.md`、`docs/06-multi-agent.md`、`docs/27`；H0 退出条件满足。
- 两次执行会话都未把新文件落到当前工作区，父会话按“不死钻”原则关闭会话并接管实现。后续对子会话只委托更小的可验收切片。
- 本轮不重做 H0 契约讨论，不继续扩 H1/H2 细节；每个切片通过后就停在明确边界。

## 2. H1：Code Knowledge Fabric 纯函数切片

新增 `backend/app/harness/knowledge.py` 与 `backend/tests/test_harness_v2_knowledge.py`：

- `build_query_plan()`：从 query 提取稳定 terms，默认 `vector/keyword/symbol` 通道，strict freshness 绑定 `snapshot_id`。
- `build_evidence_pack()`：把检索 hit 转成 H0 `EvidencePack`；强制 `path/start_line/end_line/artifact_hash`，绑定快照，支持 token budget 截断与 `truncated=True`。
- `verify_answer_refs()`：解析 `path:line` / `path:start-end`，按 EvidencePack citation 范围区分 verified/unverified，并按出现顺序去重。
- 不查数据库、不调 LLM/embedding、不改 `hybrid_search`、不注册 API。

首轮红测暴露两个偏差：给 `slots=True` 的 `RetrievedChunk` 动态加字段失败，以及 `channels=[]` 被误当 `None` 回退默认值；已改为测试 `SimpleNamespace` 夹具和显式区分 `None` / 空列表。

## 3. H2：Ledger/Projection 纯内存切片

新增 `backend/app/harness/ledger.py` 与 `backend/tests/test_harness_v2_ledger.py`：

- `InMemoryLedger.append()`：校验 `event_id` 唯一与 stream 内 seq 连续；拒绝 gap 与重复事件。
- `replace()`：原子替换窗口并提升 generation；要求替换窗口本身 seq 连续、event id 唯一。
- `page()` / `window()`：支持 `after_seq` 分页和只读窗口快照。
- `ProjectionRegistry` / `chat_snapshot_fold`：纯函数重放，验证删除 projection 后从事件重放得到相同状态。
- 无 SQLAlchemy、Alembic、FastAPI、LLM、网络或 Docker 依赖。

首轮红测原因是测试夹具使用 H0 枚举中不存在的 actor `assistant`；按契约改成 `agent`，未放宽 `LedgerEvent.actor` 词汇。

## 4. 验证

在 `backend` 下设置临时 `UV_CACHE_DIR` 后运行：

```powershell
uv run pytest -q tests/test_harness_v2_contracts.py tests/test_harness_v2_knowledge.py tests/test_harness_v2_ledger.py
uv run ruff check app/harness tests/test_harness_v2_contracts.py tests/test_harness_v2_knowledge.py tests/test_harness_v2_ledger.py
```

最终结果：

```text
................................... [100%]
pytest_exit=0
ruff: All checks passed!
ruff_exit=0
```

共 35 个聚焦用例通过。未运行全量 pytest、前端测试或依赖数据库/LLM/Docker 的集成测试。

## 5. 明确未完成

- H1 未改现有检索链路；`EvidencePack` 尚未接入 `prepare_chat` 或 AgentRun。
- H2 未建 `ledger_events` / `projection_snapshots` 表，未写 Alembic migration，未实现 follow/page HTTP 接口。
- 未把 `SSECompatAdapter` 接入旧 `/chat/stream`，未改 `messages` 写入路径，未改前端。
- H3 ToolPipeline / 持久审批，H4 RunEngineCore，H5 UI projection 均未开始。
- 未提交、未推送；工作区保留所有文档与契约改动。

## 6. 下一步

下一刀只做 **H2 持久化切片**：`ledger_events` 与 `projection_snapshots` ORM + 一条 Alembic revision + 存储层聚焦测试；仍不改 Chat/API。完成并验收后，再考虑 `follow/page` 与 SSECompatAdapter。

---

## 原 docs/29 · Harness v2 H2 持久化切片验收

> 状态：H2 持久化切片已验收 · 2026-11-05  
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md)、[26 · H0 契约冻结](26-harness-v2-h0-contract-freeze.md)、[28 · H1/H2 小步切片](28-harness-v2-h1-h2-slices.md)

## 1. 本刀范围

按 docs/28 §6，把 Evidence Ledger 的事件与投影快照落到数据库：ORM 模型 + 一条 Alembic revision + 存储层聚焦测试 + 阶段文档。仍然**不接任何业务**。

依据 docs/25 §6.1（`LedgerEvent` 字段与规则）、§9.1（新增表定义）、§9.3（schema 版本与可重建）；表设计的唯一依据，不重做设计。

交付物恰好 5 个文件：

| 类型 | 路径 |
|---|---|
| 新建 | `backend/app/models/ledger.py` |
| 只追加 | `backend/app/models/__init__.py` |
| 新建 | `backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py` |
| 新建 | `backend/tests/test_harness_v2_ledger_store.py` |
| 新建 | `docs/29-harness-v2-h2-persistence-slice.md` |

## 2. 表设计与字段契约

### `ledger_events`（`LedgerEventRecord`）

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | `Uuid` | 主键，`default=new_uuid` |
| `event_id` | `String` | 非空、唯一（H2 内存层要求 `event_id` 唯一） |
| `stream_id` | `String` | 非空 |
| `stream_kind` | `String` | 非空（H0 `StreamKind` 的字符串值） |
| `seq` | `Integer` | 非空（≥1 由 H0 契约 `Field(ge=1)` 保证） |
| `type` | `String` | 非空 |
| `actor` | `String` | 非空（H0 `Actor` 的字符串值） |
| `workspace_id` | `String` | 非空 |
| `snapshot_id` / `policy_id` / `causation_id` / `correlation_id` | `String` | 可空，对应 H0 的 4 个 `Identifier \| None` |
| `model_visible` | `Boolean` | 非空 |
| `payload` | `JSON` | 非空，H0 `dict[str, JsonValue]` |
| `created_at` | `DateTime(timezone=True)` | 非空，`CreatedAtMixin` 提供 |
| `schema_version` | `Integer` | 非空，默认 1（docs/25 §9.3 事件 schema 单调版本化） |

> **`event_id` 唯一粒度**：H2 内存层 `InMemoryLedger._event_ids: dict[str, set[str]]` 只保证**同一流内** `event_id` 唯一；本切片 DB 的 `uq_ledger_events_event_id` 采用**全局唯一**（跨所有流），约束更强，且全局唯一蕴含流内唯一、不会产生数据冲突。

约束与索引：

- `uq_ledger_events_stream_seq`：`UniqueConstraint(stream_id, seq)`（docs/25 §9.1「唯一 `(stream_id, seq)`」）
- `uq_ledger_events_event_id`：`UniqueConstraint(event_id)`

`uq_ledger_events_stream_seq` 唯一约束在 PG 上自带 `(stream_id, seq)` 索引，已覆盖 `page` 查询；与 `projection_snapshots` 一致，不再加额外索引。

H0 `LedgerEvent` 的 **14 个字段全部有对应列**：`event_id`、`stream_id`、`stream_kind`、`seq`、`type`、`actor`、`workspace_id`、`snapshot_id`、`policy_id`、`model_visible`、`payload`、`causation_id`、`correlation_id`、`created_at`。测试用 `set(H0_FIELDS) == set(LedgerEvent.model_fields)` 锁定该覆盖关系，契约加字段会先让测试失败。持久化额外增加 `id` 与 `schema_version` 两列。

### `projection_snapshots`（`ProjectionSnapshotRecord`）

| 列 | 类型 | 说明 |
|---|---|---|
| `id` | `Uuid` | 主键，`default=new_uuid` |
| `stream_id` / `target` | `String` | 非空 |
| `last_seq` | `Integer` | 非空 |
| `schema_version` | `Integer` | 非空，与事件表一致默认 1 |
| `snapshot` | `JSON` | 非空 |
| `created_at` / `updated_at` | `DateTime(timezone=True)` | `TimestampMixin` 提供 |

约束：`uq_projection_snapshots_stream_target` = `UniqueConstraint(stream_id, target)`（一个流的一个 projection 只有一份快照，可删除重建）。唯一约束已覆盖 `(stream_id, target)` 查询，不再加额外索引。

### 类型红线

两张表**只用跨方言通用类型**：`Uuid`、`String`、`Integer`、`Boolean`、`JSON`、`DateTime(timezone=True)`。没有 `postgresql.JSONB`、`ARRAY`、`VECTOR`、GIN/HNSW 索引，也没有任何外键到现有业务表。测试里有**精确类型**白名单断言（`type(column.type) in portable_types`，可排除 `JSONB` 子类），逐列校验。

### Alembic revision

- 文件：`backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py`
- `revision: str = 'f1c8e3a5d7b2'`
- `down_revision: Union[str, Sequence[str], None] = '34d0bccf9585'`（本刀前唯一 head，链为 `e1b52e27195f` → … → `34d0bccf9585`）
- `upgrade()`：`create_table('ledger_events')` + 两个 `UniqueConstraint` + `create_table('projection_snapshots')` + `UniqueConstraint`
- `downgrade()`：严格逆序 —— 先 `drop_table('projection_snapshots')`，再 `drop_table('ledger_events')`
- 风格与 `34d0bccf9585_add_conversation_goal.py` / `4a6808939039_add_memory_entries_and_jobs.py` 一致

## 3. 测试设计

`backend/tests/test_harness_v2_ledger_store.py` 共 5 个用例，**纯本地 sqlite**，不依赖 `db_session` / `database_ready` / 任何真实数据库连接，也不会被 `pytest.skip`：

- 用 `create_engine("sqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False})`，**只**对这两张表调用 `Table.create(bind=connection)`；不做 `Base.metadata.create_all`（会连带创建含 JSONB/VECTOR 的旧表而在 sqlite 上失败）。
- 真实建表、真实插入、真实 commit、真实触发约束，没有 mock、没有恒真断言、没有跳过。

| # | 用例 | 覆盖 |
|---|---|---|
| 1 | `test_tables_declare_expected_columns_constraints_and_indexes` | 列名集合、两个 `UniqueConstraint`、精确类型白名单（`type(column.type) in portable_types`，排除 `JSONB` 子类） |
| 2 | `test_h0_ledger_event_roundtrips_through_orm_record` | `LedgerEvent.model_dump(mode="json")` 后逐字段比对（含嵌套 `payload`），并重建 `LedgerEvent` 与原对象相等 |
| 3 | `test_duplicate_stream_seq_is_rejected` | `(stream_id, seq)` 重复、`event_id` 全局重复两次插入均真实触发 `IntegrityError` 并 `rollback`，断言表内仍只有 1 行 |
| 4 | `test_projection_snapshot_unique_and_json_roundtrip` | `(stream_id, target)` 唯一 + `snapshot` JSON 往返（含嵌套 dict/list/`None`/float） |
| 5 | `test_alembic_revision_chain_and_callables` | `importlib` 加载 revision 校验 `revision` / `down_revision` / `upgrade` / `downgrade` 可调用；`ScriptDirectory` 校验 `f1c8e3a5d7b2 in script.get_heads()` 与 `head.down_revision == 34d0bccf9585`（唯一 head 另由 `uv run alembic heads` 单独验证）。（历史时点；链已增长，head 见各后续迁移文档） |

**方言注意**：sqlite 的 `DateTime` 不保留 `tzinfo`，测试在回读后 `replace(tzinfo=UTC)` 再与契约时间比对，并在用例里注明；这是 sqlite 方言限制，不是模型缺陷。Postgres 下 `DateTime(timezone=True)` 正常保留时区。

## 4. 验证（原样输出与 exit code）

环境：MSYS bash（`$OS=Windows_NT`），工作目录 `backend/`。裸 `uv run` 在本沙箱默认缓存目录会报 `os error 5`（`Failed to query Python interpreter`）。按 docs/26、docs/28 的既有做法，先把 `UV_CACHE_DIR` 指向 `%TEMP%` 下新建目录。当前环境 `$TEMP=/tmp`（映射 `C:/Users/lyf0se/AppData/Local/Temp`），实际准备命令：

```bash
export UV_CACHE_DIR="$(cygpath -m /tmp)/codehive-h2p-fix-uv-cache" && mkdir -p "$UV_CACHE_DIR"
```

`ops_bash` 每次都是 fresh shell，所以下面每条命令都在同一条 shell 命令里重新 `export` 后再执行；等价于任务给出的核心命令。本轮（fix round 1/5）按同一前置逐条重跑下列 4 条命令，原样输出与 exit code 均为本轮真实结果。

### 命令 1（回归 + 新测试）

规定命令：

```bash
uv run pytest -q tests/test_harness_v2_contracts.py tests/test_harness_v2_knowledge.py tests/test_harness_v2_ledger.py tests/test_harness_v2_ledger_store.py
```

实际执行形式（前置 `export UV_CACHE_DIR=... && mkdir -p ... &&`）。原样输出：

```text
........................................                                 [100%]
```

`exit code: 0`

40 个点 = 原有 35 个聚焦用例 + 本刀 5 个用例，全部通过，输出中无 `s` / `skip` 标记。

### 命令 2（ruff，F3 新范围）

规定命令（本轮按 F3 / M-13 把本刀新建 migration 纳入检查范围）：

```bash
uv run ruff check app/harness app/models/ledger.py app/models/__init__.py alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py tests/test_harness_v2_ledger_store.py
```

原样输出：

```text
All checks passed!
```

`exit code: 0`

migration 未触发任何 ruff 违规，无需额外改动，未使用 `# noqa`。

### 命令 3（revision 链）

规定命令：

```bash
uv run alembic heads
```

原样输出：

```text
f1c8e3a5d7b2 (head)
```

`exit code: 0`

只有一个 head，即新 revision —— **唯一 head 由 `uv run alembic heads` 单独验证**（F5 / M-9 后用例 5 已改为 `NEW_REVISION in script.get_heads()` 柔性断言，不再把 head 钉死在当前 revision）。（历史时点；链已增长，head 见各后续迁移文档。上方命令 3 原样输出为当时真实记录，不改。）`head.down_revision == '34d0bccf9585'` 及 `revision` / `upgrade` / `downgrade` 可调用仍由用例 5 的 `ScriptDirectory` / `importlib` 静态校验覆盖（该测试在命令 1 中真实通过）。四条命令均成功，无需回退到静态兜底。

### 命令 4（逐用例明细，证明 5 个用例仍逐一 PASSED、无 skip）

规定命令：

```bash
uv run pytest -vv tests/test_harness_v2_ledger_store.py
```

原样输出：

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0 -- D:\Develop\Code project\agent_develop\CodeHive\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collecting ... collected 5 items

tests/test_harness_v2_ledger_store.py::test_tables_declare_expected_columns_constraints_and_indexes PASSED [ 20%]
tests/test_harness_v2_ledger_store.py::test_h0_ledger_event_roundtrips_through_orm_record PASSED [ 40%]
tests/test_harness_v2_ledger_store.py::test_duplicate_stream_seq_is_rejected PASSED [ 60%]
tests/test_harness_v2_ledger_store.py::test_projection_snapshot_unique_and_json_roundtrip PASSED [ 80%]
tests/test_harness_v2_ledger_store.py::test_alembic_revision_chain_and_callables PASSED [100%]

============================== 5 passed in 0.31s ==============================
```

`exit code: 0`

## 5. 明确未完成

- 未实现 `follow` / `page` HTTP、SSECompatAdapter，未接任何 API/Router/Service；未改 `backend/app/api/`、`backend/app/services/`、`backend/app/agents/`、前端。
- 未改 `backend/app/harness/` 下任何已有文件（H0/H1/H2 内存层保持已验收状态）。
- 未建 docs/25 §9.1 里其他表（`command_inbox` / `run_specs` / `run_nodes` / `artifacts` / `approval_requests` / `evidence_packs` 等），本刀只建 `ledger_events` 与 `projection_snapshots` 两张。
- `upgrade()` 已通过 `init_db()` → `upgrade_database()` → `backend/app/core/migrations.py:74` 的 `command.upgrade(head)` 在真实 Postgres 执行成功；`alembic_version = f1c8e3a5d7b2`，`ledger_events` / `projection_snapshots` 两表已建（截至 docs/29 时点；当前库已推进至 `e5b0c9d2a7f1`，链见 docs/46）；仅 `downgrade()` 尚未演练，列为下一步。
- 未实现事件写入/读取的 repository/service 层，未实现投影删除后从事件重放重建、也未做重建结果与实时增量一致性校验（docs/25 §9.3「可重建」尚未落地）。
- H3 ToolPipeline / 持久审批、H4 RunEngineCore、H5 UI projection 均未开始。
- 未提交、未推送；未执行任何 git 写操作，工作区保留所有既有改动。
- 本轮（fix round 1/5）仅按独立评审修 F1–F7 共 7 项（精确类型白名单、删除冗余索引、ruff 纳入 migration、`event_id` 唯一行为验证、head 柔性断言、文档说明、评审备案），未新增表 / 未接业务 / 未在真实 Postgres 演练 `upgrade()` / `downgrade()`，范围未扩张。

## 6. 下一步

按 docs/28 §6：本切片验收后，再考虑 `follow/page` 与 SSECompatAdapter。`upgrade()` 已通过 `init_db()` → `upgrade_database()` → `backend/app/core/migrations.py:74` 的 `command.upgrade(head)` 在真实 Postgres 执行成功（`alembic_version = f1c8e3a5d7b2`，`ledger_events` / `projection_snapshots` 两表已建；截至 docs/29 时点，当前库已推进至 `e5b0c9d2a7f1`，链见 docs/46）；仅 `downgrade()` 尚未演练，列为下一步：接入业务前需补存储层 repository、在真实 Postgres 上演练 `downgrade()`，并实现 §9.3 的投影可重建与增量一致性校验。

## 7. 工作区范围自证

在本文件落盘后执行 `git status --short`，原样输出与 exit code 见下方；除工作区原有改动外，本刀只新增/改动 §1 列出的 5 个文件。

命令：

```bash
git status --short
```

原样输出：

```text
 M README.md
 M backend/app/models/__init__.py
 M docs/00-index.md
 M docs/06-multi-agent.md
?? backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py
?? backend/app/harness/
?? backend/app/models/ledger.py
?? backend/tests/fixtures/
?? backend/tests/test_harness_v2_contracts.py
?? backend/tests/test_harness_v2_knowledge.py
?? backend/tests/test_harness_v2_ledger.py
?? backend/tests/test_harness_v2_ledger_store.py
?? docs/25-codehive-harness-v2.md
?? docs/26-harness-v2-h0-contract-freeze.md
?? docs/27-harness-v2-d07-adr-proposal.md
?? docs/28-harness-v2-h1-h2-slices.md
?? docs/29-harness-v2-h2-persistence-slice.md
```

`exit code: 0`

其中 `README.md`、`docs/00-index.md`、`docs/06-multi-agent.md` 的 `M`，以及 `backend/app/harness/`、`backend/tests/fixtures/`、`tests/test_harness_v2_contracts.py`、`tests/test_harness_v2_knowledge.py`、`tests/test_harness_v2_ledger.py`、`docs/25`–`docs/28` 的 `??`，均为工作区**原有**未提交成果。本刀新增/改动恰好 §1 的 5 个文件：

- ` M backend/app/models/__init__.py`
- `?? backend/app/models/ledger.py`
- `?? backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py`
- `?? backend/tests/test_harness_v2_ledger_store.py`
- `?? docs/29-harness-v2-h2-persistence-slice.md`

未出现其它新增文件（`backend/.venv/`、`.pytest_cache/` 被 `.gitignore` 忽略）。全程只执行只读的 `git status --short`，未执行任何 git 写操作。

本轮（fix round 1/5）重新执行 `git status --short`，原样输出与上方完全一致（本轮 4 个被编辑文件均为 `??` 未跟踪文件，内容改动不改变其状态；`backend/app/models/__init__.py` 按裁决保持不动）。本轮实际编辑的文件为 `backend/app/models/ledger.py`、`backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py`、`backend/tests/test_harness_v2_ledger_store.py`、`docs/29-harness-v2-h2-persistence-slice.md` 共 4 个，未新建任何文件；前置 `UV_CACHE_DIR` 指向仓库外 `%TEMP%`，未在仓库内产生新文件。

## 8. 独立评审与裁决

独立评审结论：**Spec 合规 ✅ 通过**；代码质量 **Critical 0 / Important 2 / Minor 14**，建议放行但两项 Important 需修。lead 据此派发本轮（fix round 1/5）精确修复，不重做设计、不扩张范围、不派子代理。

**本轮已修**：I-1（F1，精确类型比较拦住 `JSONB` 子类）、I-2 含 M-2 / M-4（F2，删除与唯一约束重复的 `ix_ledger_events_stream_seq` 索引及 `create_index` / `drop_index`，消除两表取舍矛盾与「§6 疑点」悬空引用）、M-13（F3，ruff 规定命令纳入新建 migration）、M-6（F4，`event_id` 全局唯一真实触发 `IntegrityError`，用例总数仍为 5）、M-9（F5，`get_heads()` 柔性断言）、M-14（F6，DB 全局唯一强于内存层流内唯一的说明），以及结论与裁决备案（F7）。上述 `ix_ledger_events_stream_seq` / `create_index` / `drop_index` 均为「已删除项」，§2 / §3 / §4 不再有其肯定性描述。

**lead 裁决备案（不改代码）**：
- M-1「只追加导出」：按字面保留 `__init__.py` 末尾追加，本轮保持不动（已验收为纯追加）。
- M-5 `String` 不加长度：H0 `Identifier` 无 `max_length`，加长度会破坏无损存取。
- M-3 / M-7 / M-8 / M-10 / M-11 / M-12：记录备案，本轮不修。
- `upgrade()` 已通过 `init_db()` → `upgrade_database()` → `backend/app/core/migrations.py:74` 的 `command.upgrade(head)` 在真实 Postgres 执行成功（`alembic_version = f1c8e3a5d7b2`，`ledger_events` / `projection_snapshots` 两表已建；截至 docs/29 时点，当前库已推进至 `e5b0c9d2a7f1`，链见 docs/46）；仅 `downgrade()` 尚未演练，列为下一步（§5 / §6 已如实记录）。

**本轮 4 条验证命令（在 `backend/` 下，前置 `export UV_CACHE_DIR="$(cygpath -m /tmp)/codehive-h2p-fix-uv-cache" && mkdir -p "$UV_CACHE_DIR"`；逐条原样输出见 §4）**：

| # | 命令 | 原样输出 | exit code |
|---|---|---|---|
| 1 | `uv run pytest -q tests/test_harness_v2_contracts.py tests/test_harness_v2_knowledge.py tests/test_harness_v2_ledger.py tests/test_harness_v2_ledger_store.py` | `........................................                                 [100%]` | 0 |
| 2 | `uv run ruff check app/harness app/models/ledger.py app/models/__init__.py alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py tests/test_harness_v2_ledger_store.py` | `All checks passed!` | 0 |
| 3 | `uv run alembic heads` | `f1c8e3a5d7b2 (head)` | 0 |
| 4 | `uv run pytest -vv tests/test_harness_v2_ledger_store.py` | `5 passed in 0.31s`（逐用例 5 PASSED、无 skip；完整输出见 §4 命令 4） | 0 |

四条命令均 `exit code: 0`；命令 2 已把新建 migration 纳入范围（M-13），未触发 ruff 违规、无需额外改动、未使用 `# noqa`。§5「明确未完成」、§6「下一步」、§7「工作区范围自证」均与本轮修复后的事实保持一致。

---

## 原 docs/30 · Harness v2 H1 知识库不变量切片验收

> 状态：**H1 不变量切片通过**（纯 harness 层 K1–K7 可独立验证部分）· 2026-11-05  
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md)、[26 · H0 契约冻结](26-harness-v2-h0-contract-freeze.md)、[28 · H1/H2 小步切片](28-harness-v2-h1-h2-slices.md)、[29 · H2 持久化切片](29-harness-v2-h2-persistence-slice.md)
>
> **本刀定位**：lead 核对后确认 H1/H2 按 Phase 退出条件均未满足，用户选择「先补 H1 缺口」；lead 裁决把「补 H1 缺口」切成两刀。**本刀只做纯 harness 层的 K1–K7 不变量切片，不碰业务代码**；下一刀才做 EvidencePack 接入检索链路。本刀**不声称「H1 Phase 完成 / K1–K7 全部满足」**——只是纯函数 / 纯内存状态机层的策略与事件形状级切片。

## 1. 本刀范围与交付物

按 docs/25 §4.6「知识库不变量」K1–K7 为**唯一验收依据**，并参照 §11.1 的 I2/I4/I5/I10、docs/26 §6「H1 入口条件」与 §5「风险与已知边界」、docs/28 §2/§5 与 docs/29 §5 的已做/未做边界。设计只读，不重做。

交付物**恰好 3 个文件，全部为新建**：

| 类型 | 路径 |
|---|---|
| 新建 | `backend/app/harness/knowledge_invariants.py` |
| 新建 | `backend/tests/test_harness_v2_knowledge_invariants.py` |
| 新建 | `docs/30-harness-v2-h1-invariants-slice.md`（本文件） |

- 不修改任何已有文件，尤其 `backend/app/harness/` 下已验收的 4 个文件（`contracts.py`、`knowledge.py`、`ledger.py`、`__init__.py`）保持原状；与前序 H1/H2 切片一致，**不把新模块加入 `__init__.py` 的 `__all__`**。
- 不新建其它文件；不改 `backend/app/kb/`、`services/`、`api/`、`agents/`、`ai/`、前端、`models/*`、`alembic/*`、`conftest.py`、`pyproject.toml`、`docs/25`–`docs/29`、`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`。
- 不建表、不写 migration、不接数据库、不调 LLM/embedding、不发网络请求、不碰 Docker、不写任何真实文件/目录。
- 不执行任何 git 写操作（`add`/`commit`/`stash`/`clean`/`checkout`/`reset`），不删除任何已有文件。全程只执行只读的 `git status --short`。

`knowledge_invariants.py` **复用** `app.harness.knowledge` 的现有函数（`import`，不改它）：K3 包装 `verify_answer_refs`，K7 用 `approximate_tokens` 估算上下文 token；测试文件复用 `build_query_plan` / `build_evidence_pack` 构造合法 H0 契约对象。并 import H0 `contracts.py` 的 `LedgerEvent` / `QueryPlan` / `EvidencePack` / `EvidenceItem` / `CitationRef` / `Actor` / `StreamKind`。未引入任何新依赖（只用到标准库 `hashlib` / `uuid` / `dataclasses` / `datetime` / `collections.abc` / `typing`）。

## 2. 通用约束（所有组件）

- 全部是纯函数或纯内存状态机，输入/产出都是 H0 契约对象或 `LedgerEvent` 形状 envelope。
- 产出的每个 `LedgerEvent` 都经 `LedgerEvent.model_validate(...)` 构造，测试里再用 `LedgerEvent.model_validate(event.model_dump(mode="json")) == event` 复核形状；`created_at` 均为带 UTC 时区的 `datetime`。
- **只构造对象不写库**：K5 / K7 不调用任何 repository、不建表、不写 `ledger_events`。
- K6 只做策略判定，不创建任何 `PatchOverlay`、不写真实工作区、不执行测试。

## 3. K1–K7 逐条落地与「真实组件边界」

| 编号 | 本刀落地（组件） | 验证级别 | 真实组件边界（尚未落地） |
|---|---|---|---|
| K1 | `SnapshotRegistry`（纯内存）维护 `active_snapshot_id`；`publish()` 成功才切换，`stage()` 只登记候选；`guard_query(plan)` 在 `freshness="strict"` 下拒绝绑定到非活动快照或跨代召回，并显式置 `cross_generation=True` + warning；`best_effort` 放行但仍标记 | 纯内存状态机 / 策略级 | 真实索引器、活动快照存储与快照切换 I/O 未接入；「一个查询只绑定一个活动快照」未接检索链路 |
| K4 | `SnapshotRegistry.index_failed()` 不切换活动快照，保留旧快照并把 `index_healthy=False` / `stale=True`、记录 `failed_snapshot_ids`；`guard_query` 对旧活动快照继续放行并显式标记 `index_degraded` + stale warning | 纯内存状态机 / 策略级 | 真实索引失败事件、旧快照物理可用性、快照回滚未实现 |
| K2 | `validate_model_ready(pack)` 逐项校验 `path` / `start_line` / `end_line` / `artifact_hash` / `content_hash` / `provenance`，缺一即进 `rejected`（含 evidence_id 与缺失字段）；只有合规项进 `ready_items`（模型上下文）；`ensure_model_ready()` 为抛 `ValueError` 的严格入口 | 契约对象字段校验 / 策略级 | 未接真实模型上下文组装；哈希真实性、跨对象引用一致性属 H1/H3 provider（docs/26 §5） |
| K3 | `verify_answer(answer, pack)` 包装 `app.harness.knowledge.verify_answer_refs`，返回 `AnswerVerification(verified: tuple[CitationRef, ...], unverified: tuple[str, ...], warnings)`；unverified 与 warnings **显式暴露、不静默丢弃**；重复引用去重沿用 kb 层既有逻辑 | 纯函数包装 / 策略级 | 未接 `kb.verify` 服务 / API；只复用 H1 纯函数切片 |
| K5 | `SourceFingerprint`（git_head + 文件 hash + 快照代）、`compare_fingerprints()`、`detect_source_drift()`、`guard_evidence_pack()`：before/after 摘要有差异时产出 `type="knowledge/stale"` 的 `LedgerEvent`（`actor=Actor.SYSTEM`、`model_visible=False`、`stream_kind=StreamKind.SESSION`、`payload` 含漂移信息），**只构造对象不写库**；`guard_evidence_pack` 在 stale 时置 `allowed=False` / `pack=None` 拒绝复用旧 EvidencePack | 事件形状级 / 策略级 | 真实 `StaleDetector`（docs/25 §4.5）比较真实 `git_head` / mtime、把事件**真实写入** ledger 依赖 H2 repository 层，docs/29 §5 明确「未实现事件写入/读取的 repository/service 层」，本刀未落地 |
| K6 | `validate_test_target(target, workspace_root=...)` **策略层判定**：只允许 `patch_overlay`，拒绝 `workspace` / 工作区 / 工作区路径 / 盘符路径 / 空目标 / `workspace_root` 前缀，返回 `TestTargetDecision`；`ensure_test_target()` 为抛 `ValueError` 的严格入口 | 策略判定级（**非真实执行**） | 真实 `PatchOverlay` / `TestSandbox` 属于 **H3**；本刀只验证策略判定，不创建 overlay、不写真实工作区、不执行测试 |
| K7 | `build_evidence_ledger_entry(pack, plan, model=..., index_version=...)` 校验「生成它的 QueryPlan」（`query_id` / `snapshot_id` 一致），组装 `type="evidence/pack_recorded"` 的 `LedgerEvent`；`payload` 含 `pack_id` / `query_id` / `snapshot_id` / `model` / `index_version` / `plan` 摘要 / `content_hashes` / `artifact_hashes` / `pack_content_hash`（`hashlib.sha256`）等哈希引用，**只构造对象不写库** | 事件形状级 | 真实写入 Evidence Ledger 依赖 **H2 repository 层，尚未落地**；`evidence_packs` / `query_plans` 表未建（docs/29 §5） |

逐条说明：

- **K1 / K4** 共用 `SnapshotRegistry`。K1 断言 strict 拒绝非活动代并显式标记跨代、strict 拒绝跨代召回而 best_effort 放行仍标记；K4 断言 `index_failed` 后活动快照不变、旧快照仍可服务并带 `index_degraded` 标记、未发布的新代仍被 strict 拒绝。这是纯内存状态机，不读写真实索引/快照。
- **K2** 用 `pytest.mark.parametrize` 覆盖「缺 path / start_line / end_line / artifact_hash / content_hash / provenance 任一项」，均断言 `ready_items == ()` 且 `rejected[0].missing` 含该字段、`ensure_model_ready` 抛 `ValueError`；另有合规 pack 放行用例。为满足「缺一」验证，测试用 `EvidenceItem.model_construct` / `CitationRef.model_construct` 绕过契约层默认校验来构造不合规对象，再交给 `validate_model_ready` 判定。
- **K3** 断言含未验证引用时 `unverified` 一定可见、`ok is False`、`warnings` 非空且含 `unverified`；重复引用只产生 1 个 `verified`。未 mock 掉核心逻辑，直接复用 `verify_answer_refs`。
- **K5** 断言「有漂移（git_head 变化 / 文件 hash 变化）必产生 `knowledge/stale` 事件且形状通过 H0 校验」「无漂移不产生事件」「stale 时 `guard_evidence_pack` 拒绝复用旧 pack（`pack is None`）」。事件 `payload` 含 before/after 摘要、`git_head_changed`、`changed_files`、`drift_count` 等漂移信息。
- **K6** 断言 `patch_overlay` 放行，`workspace` / `worktree` / `D:/repo/app` / `/workspace/app` / `backend\auth` / 空串 / `prod` / `workspace_root` 前缀全部拒绝。文档**如实标注**：真实 `PatchOverlay` / `TestSandbox` 属于 H3，本刀只验证策略判定。
- **K7** 断言 envelope 是 `LedgerEvent` 且可经 `model_validate` 复核，`payload` 含全部必需键与内容哈希引用；错误 plan（`query_id` 不匹配）被拒。**如实标注**：真实写入依赖 H2 repository 层，尚未落地。

## 4. 验证（原样输出与 exit code）

环境：MSYS bash（`$OS=Windows_NT`），工作目录 `backend/`。裸 `uv run` 在本沙箱默认缓存目录可能报 `os error 5`（docs/26 §5、docs/29 §4 已记录）。前置准备命令：

```bash
export UV_CACHE_DIR="$(cygpath -m /tmp)/codehive-h1i-uv-cache" && mkdir -p "$UV_CACHE_DIR"
```

`ops_bash` 每次都是 fresh shell，所以下面每条 `uv run` 命令都在同一条 shell 命令里重新 `export` 后再执行；等价于任务给出的核心命令，前置的 `UV_CACHE_DIR` 指向仓库外 `/tmp`，未在仓库内产生新文件。以下均为本刀最终代码上的**真实运行结果**。

### 命令 1（回归 + 新测试）

规定命令：

```bash
uv run pytest -q tests/test_harness_v2_contracts.py tests/test_harness_v2_knowledge.py tests/test_harness_v2_ledger.py tests/test_harness_v2_ledger_store.py tests/test_harness_v2_knowledge_invariants.py
```

说明：首次运行（修复前）除 66 个点外还有一条 `PytestCollectionWarning: cannot collect test class 'TestTargetDecision' because it has a __init__ constructor`（`exit code: 0`）——`TestTargetDecision` 是决策数据结构而非测试类。已在该 dataclass 上加 `__test__ = False` 消除 pytest 误收集（不引入 pytest 依赖、不改公共 API、不改契约），最终重跑原样输出如下：

```text
..................................................................       [100%]
```

`exit code: 0`

66 个点 = 前序 40 个聚焦用例 + 本刀 26 个用例，全部通过，输出中无 `s` / `skip` 标记，无 warning。

### 命令 2（ruff）

规定命令：

```bash
uv run ruff check app/harness tests/test_harness_v2_knowledge_invariants.py
```

原样输出：

```text
All checks passed!
```

`exit code: 0`

范围含 `app/harness/` 下全部 5 个文件（4 个已验收 + 1 个新建）与本刀新建测试，未触发任何 ruff 违规、无需 `# noqa`。

### 命令 3（逐用例明细，证明 K1–K7 用例逐一 PASSED、无 skip）

规定命令：

```bash
uv run pytest -vv tests/test_harness_v2_knowledge_invariants.py
```

原样输出：

```text
============================= test session starts ==============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0 -- D:\Develop\Code project\agent_develop\CodeHive\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collecting ... collected 26 items

tests/test_harness_v2_knowledge_invariants.py::test_K1_strict_rejects_non_active_snapshot_and_marks_cross_generation PASSED [  3%]
tests/test_harness_v2_knowledge_invariants.py::test_K1_strict_rejects_cross_generation_recall_best_effort_marks_it PASSED [  7%]
tests/test_harness_v2_knowledge_invariants.py::test_K4_index_failure_keeps_old_snapshot_available_and_marks_stale PASSED [ 11%]
tests/test_harness_v2_knowledge_invariants.py::test_K2_compliant_pack_is_model_ready PASSED [ 15%]
tests/test_harness_v2_knowledge_invariants.py::test_K2_rejects_item_missing_any_required_field[path] PASSED [ 19%]
tests/test_harness_v2_knowledge_invariants.py::test_K2_rejects_item_missing_any_required_field[start_line] PASSED [ 23%]
tests/test_harness_v2_knowledge_invariants.py::test_K2_rejects_item_missing_any_required_field[end_line] PASSED [ 26%]
tests/test_harness_v2_knowledge_invariants.py::test_K2_rejects_item_missing_any_required_field[artifact_hash] PASSED [ 30%]
tests/test_harness_v2_knowledge_invariants.py::test_K2_rejects_item_missing_any_required_field[content_hash] PASSED [ 34%]
tests/test_harness_v2_knowledge_invariants.py::test_K2_rejects_item_missing_any_required_field[provenance] PASSED [ 38%]
tests/test_harness_v2_knowledge_invariants.py::test_K3_unverified_refs_are_explicitly_visible PASSED [ 42%]
tests/test_harness_v2_knowledge_invariants.py::test_K3_repeated_citations_are_deduplicated PASSED [ 46%]
tests/test_harness_v2_knowledge_invariants.py::test_K5_drift_emits_knowledge_stale_ledger_event PASSED [ 50%]
tests/test_harness_v2_knowledge_invariants.py::test_K5_no_drift_produces_no_event PASSED [ 53%]
tests/test_harness_v2_knowledge_invariants.py::test_K5_stale_guard_rejects_old_evidence_pack PASSED [ 57%]
tests/test_harness_v2_knowledge_invariants.py::test_K6_only_patch_overlay_is_allowed PASSED [ 61%]
tests/test_harness_v2_knowledge_invariants.py::test_K6_rejects_workspace_and_path_targets[workspace] PASSED [ 65%]
tests/test_harness_v2_knowledge_invariants.py::test_K6_rejects_workspace_and_path_targets[worktree] PASSED [ 69%]
tests/test_harness_v2_knowledge_invariants.py::test_K6_rejects_workspace_and_path_targets[D:/repo/app] PASSED [ 73%]
tests/test_harness_v2_knowledge_invariants.py::test_K6_rejects_workspace_and_path_targets[/workspace/app] PASSED [ 76%]
tests/test_harness_v2_knowledge_invariants.py::test_K6_rejects_workspace_and_path_targets[backend\\auth] PASSED [ 80%]
tests/test_harness_v2_knowledge_invariants.py::test_K6_rejects_workspace_and_path_targets[] PASSED [ 84%]
tests/test_harness_v2_knowledge_invariants.py::test_K6_rejects_workspace_and_path_targets[prod] PASSED [ 88%]
tests/test_harness_v2_knowledge_invariants.py::test_K6_rejects_target_under_workspace_root PASSED [ 92%]
tests/test_harness_v2_knowledge_invariants.py::test_K7_builds_ledger_event_envelope_with_hash_references PASSED [ 96%]
tests/test_harness_v2_knowledge_invariants.py::test_K7_rejects_plan_that_did_not_generate_the_pack PASSED [100%]

============================= 26 passed in 0.18s ==============================
```

`exit code: 0`

26 个用例逐一 `PASSED`，无 `SKIPPED` / `XFAIL` / `ERROR`；按 K1（2）、K2（7，含 6 项缺字段参数化 + 1 合规）、K3（2）、K4（1）、K5（3）、K6（9，含 7 项拒绝参数化）、K7（2）覆盖 K1–K7 每一条。

### 汇总

| # | 命令 | 原样输出 | exit code |
|---|---|---|---|
| 1 | `uv run pytest -q tests/test_harness_v2_contracts.py tests/test_harness_v2_knowledge.py tests/test_harness_v2_ledger.py tests/test_harness_v2_ledger_store.py tests/test_harness_v2_knowledge_invariants.py` | `..................................................................       [100%]` | 0 |
| 2 | `uv run ruff check app/harness tests/test_harness_v2_knowledge_invariants.py` | `All checks passed!` | 0 |
| 3 | `uv run pytest -vv tests/test_harness_v2_knowledge_invariants.py` | `26 passed in 0.18s`（逐用例 26 PASSED、无 skip；完整输出见命令 3） | 0 |

## 5. 工作区范围自证

在本文件落盘后执行只读的 `git status --short`，原样输出与 exit code 如下：

```bash
git status --short
```

原样输出：

```text
 M README.md
 M backend/app/models/__init__.py
 M docs/00-index.md
 M docs/06-multi-agent.md
?? backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py
?? backend/app/harness/
?? backend/app/models/ledger.py
?? backend/tests/fixtures/
?? backend/tests/test_harness_v2_contracts.py
?? backend/tests/test_harness_v2_knowledge.py
?? backend/tests/test_harness_v2_knowledge_invariants.py
?? backend/tests/test_harness_v2_ledger.py
?? backend/tests/test_harness_v2_ledger_store.py
?? docs/25-codehive-harness-v2.md
?? docs/26-harness-v2-h0-contract-freeze.md
?? docs/27-harness-v2-d07-adr-proposal.md
?? docs/28-harness-v2-h1-h2-slices.md
?? docs/29-harness-v2-h2-persistence-slice.md
?? docs/30-harness-v2-h1-invariants-slice.md
```

`exit code: 0`

其中 `README.md`、`docs/00-index.md`、`docs/06-multi-agent.md` 的 `M`，以及 `backend/app/harness/`、`backend/tests/fixtures/`、`backend/app/models/ledger.py`、`f1c8e3a5d7b2_*`、`tests/test_harness_v2_contracts.py`、`tests/test_harness_v2_knowledge.py`、`tests/test_harness_v2_ledger.py`、`tests/test_harness_v2_ledger_store.py`、`docs/25`–`docs/29` 的 `??`，均为工作区**原有**未提交成果（与 docs/29 §7 一致）。本刀新增恰好 3 个文件：

- `?? backend/app/harness/knowledge_invariants.py`（含在 `?? backend/app/harness/` 目录项内）
- `?? backend/tests/test_harness_v2_knowledge_invariants.py`
- `?? docs/30-harness-v2-h1-invariants-slice.md`

`backend/app/harness/` 下已验收的 4 个文件未被改动；`backend/.venv/`、`.pytest_cache/` 被 `.gitignore` 忽略。全程未执行任何 git 写操作、未删除任何文件。

## 6. 明确未完成

- **本刀只是纯 harness 层切片，不声称「H1 Phase 完成 / K1–K7 全部满足」**；K1–K7 的验证级别为「策略 / 事件形状级」，逐条真实组件边界见 §3。
- K5 / K7 的 `LedgerEvent` **只构造对象、不写库**；真实写入依赖 **H2 repository 层，尚未落地**（docs/29 §5 明确「未实现事件写入/读取的 repository/service 层」）。`evidence_packs` / `query_plans` 表未建。
- K6 **只做策略判定**，不创建 overlay、不写真实工作区、不执行测试；真实 `PatchOverlay` / `TestSandbox` 属于 **H3**。
- K3 只包装 `app.harness.knowledge.verify_answer_refs` 纯函数，未接 `kb.verify` 服务 / API；K1 / K4 的 `SnapshotRegistry` 未接真实索引器与活动快照存储。
- **本刀不接入检索链路**：未改 `backend/app/kb/`、`services/`、`api/`、`agents/`、`ai/`、前端任何文件；`EvidencePack` 尚未接入 `prepare_chat` / AgentRun（docs/28 §5 已记录，本刀未推进）。
- 未改 H0 `contracts.py`、`knowledge.py`、`ledger.py`、`__init__.py`、`models/*`、`alembic/*`、`conftest.py`、`pyproject.toml`、`docs/25`–`docs/29`、`README.md` 等任何已有文件。
- 未建表、未写 migration、未接数据库、未调 LLM/embedding、未发网络请求、未碰 Docker；H2 的 `upgrade()` 已通过 `init_db()` → `upgrade_database()` → `backend/app/core/migrations.py:74` 的 `command.upgrade(head)` 在真实 Postgres 执行成功（`alembic_version = f1c8e3a5d7b2`，`ledger_events` / `projection_snapshots` 两表已建；截至 docs/30 时点，当前库已推进至 `e5b0c9d2a7f1`，链见 docs/46），仅 `downgrade()` 尚未演练、列为下一步；未做投影可重建与增量一致性校验（docs/29 §5 / §6）。
- 未运行全量 pytest、前端测试或依赖数据库/LLM/Docker 的集成测试。
- 未提交、未推送；工作区保留所有既有改动。

## 7. 下一步

1. **下一刀（lead 裁决的第二刀）**：把 `EvidencePack` 接入检索链路（`prepare_chat` / AgentRun），仍按 docs/25 §12 的 Phase 退出条件逐条验收；本刀产物作为纯 harness 层可复用组件，不改业务代码。
2. **真实组件补齐**：K5 的 `knowledge/stale` 真实写入、K7 的 Evidence Ledger 真实写入，依赖 H2 repository/service 层与 `evidence_packs` / `query_plans` 表；K6 依赖 H3 `PatchOverlay` / `TestSandbox`；K1 / K4 依赖真实索引器与活动快照存储；K3 依赖 `kb.verify` 服务。
3. 按 docs/29 §6：补存储层 repository，`upgrade()` 已在真实 Postgres 成功执行（历史时点表述见 §6；当前库已推进至 `e5b0c9d2a7f1`，链见 docs/46），仅需演练 `downgrade()`，实现 §9.3 的投影可重建与增量一致性校验，再考虑 `follow/page` 与 SSECompatAdapter。
4. H3 ToolPipeline / 持久审批、H4 RunEngineCore、H5 UI projection 均未开始。

## 8 真实组件级补测（K1–K7，2026-11-06）

> 定位：§3 / §6 已如实标注 K1–K7 的「真实组件边界」。本节**只补测试**，把其中可安全落地的部分从「策略级 / 事件形状级」推进到**真实组件级**；不改 `knowledge_invariants.py` / `index_service.py` / `citations.py` / `models/*` / `alembic/*` / `services/*` 等任何实现文件，也不新建文档。**仍不声称 H1 Phase 完成**。

新增文件（仅此一个测试文件；文档追加在本节）：

| 类型 | 路径 |
|---|---|
| 新建 | `backend/tests/test_harness_v2_knowledge_invariants_real.py`（7 用例） |

真实 DB 用例沿用 `test_harness_v2_ledger_repository.py` 的 session loop 约定（`loop_scope="session"`），每个用例用唯一 workspace / snapshot_id / stream_id，结束时清理自己写入的行，不污染开发库。真实链路逐条：

| 编号 | 本文件新增的真实链路 | 真实到哪里 | 还有什么没真实 |
|---|---|---|---|
| K1 | 真实 `knowledge_snapshots` 表插入 active / 非 active 两行；按 `active=True` 行读出 snapshot_id 构造 `SnapshotRegistry`；用非 active 行驱动的 `QueryPlan` 断言 strict 拒绝跨代（`cross_generation=True`），active 行放行 | **真实 PG 表行驱动** `SnapshotRegistry` | `SnapshotRegistry` 本身仍是纯内存状态机、**没有 DB loader**；「从 DB 装载」= 读出真实 active 行再注入，不是 registry 直连数据库 |
| K2 | 用 `build_evidence_pack` **真构造** `EvidencePack`（非 `model_construct`）：断言 `content_hash` 等于真实内容 sha256、`citation.artifact_hash` 来自 hit，`validate_model_ready` 放行；另断言真实构造器对缺 `path` 的 hit 直接 `ValueError` | **真实构造对象 + 真实 hash** | 未接真实模型上下文组装 |
| K3 | 真实 `kb.citations.verify_references`（真实 `RepoFile` 行、真实路径/行数）与 `verify_answer`（内部 `verify_answer_refs`）对**同一 answer** 断言 unverified 集合一致（`missing.java:1`、`backend/auth/service.py:300` 两边都未核实），verified 都只 1 条 | **真实 `verify_references` + 真实 DB RepoFile** | 未接 `kb.verify` 服务 / API；仅比对纯函数路径 |
| K4 | 真实调用 `index_service.run_index_job(job_id)`：workspace root 缺失时 `_index_workspace` 第一行抛 `RuntimeError`，走真实「索引失败」`except` 分支；断言 `IndexJob.status=FAILED`、`error_message` 含 `workspace root is missing`、`Workspace.active_index_job_id` **仍指向旧 job**（未被切换）、`Workspace.status="ready"`，且旧 job 的 `RepoFile` 行仍可读 | **真实 `run_index_job` 失败分支 + 真实 `Workspace.active_index_job_id` DB 行为** | 只触发了「root 缺失」这一最安全失败分支，未模拟解析 / embedding 阶段部分写入后的失败；`SnapshotRegistry` 未接入该真实切换（K4 的真实断言用 `Workspace.active_index_job_id` 字段本身） |
| K5 | 真实 `tmp_path` 写真实文件、真实 `hashlib.sha256` 计算文件 hash：内容不变 → `detect_source_drift` 返回 `None`；真实改写文件 → hash 变化 → 产出 `knowledge/stale` 事件且 `changed_files == [path]`；`guard_evidence_pack` 拒绝复用旧 pack | **真实文件 hash** | `knowledge/stale` 事件仍未真实写库（K5 只到 detect；真实写库路径由 K7 的 `LedgerStore.append` 证明可行，但 K5 未接） |
| K6 | 真实 `tmp_path` 建真实子目录 / 真实文件，`validate_test_target` 对 `str(tmp_path)` / 真实子目录 / 真实文件全部拒绝、`ensure_test_target` 抛 `ValueError`；`workspace_root` 前缀拒绝；`patch_overlay` 放行 | **真实 `tmp_path` 路径判定** | 仍是**策略判定级**；真实 `PatchOverlay` / `TestSandbox` 属 H3，本刀不创建 overlay、不执行测试 |
| K7 | `build_evidence_ledger_entry` 产出的事件经真实 `LedgerStore.append` 写入 `ledger_events`，`commit` 后用 `window` 读回，逐 H0 字段（除 `created_at` 做时区归一）相等，并断言 `payload` 的 `pack_id` / `query_id` / `snapshot_id` / `model` / `index_version` / `content_hashes` 读回一致 | **真实写 `ledger_events` 并读回逐字段相等** | 未建 `evidence_packs` / `query_plans` 表专有落库；envelope 自带 payload 已可追溯，但独立 pack/plan 表仍无 |

### 8.1 验证（原样输出与 exit code）

环境：Windows pwsh，工作目录 `backend/`，各命令前设 `$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r100-kreal-uv-cache'`（仓库外缓存，未在仓库产生文件）。

命令 1（本文件 7 用例）：

```text
tests\test_harness_v2_knowledge_invariants_real.py .......               [100%]
============================== 7 passed in 1.81s ==============================
exit code: 0
```

命令 2（回归：本文件 + 既有 26 用例 + ledger repository 7 用例）：

```text
collected 40 items
tests\test_harness_v2_knowledge_invariants_real.py .......               [ 17%]
tests\test_harness_v2_knowledge_invariants.py .......................... [ 82%]
tests\test_harness_v2_ledger_repository.py .......                       [100%]
============================= 40 passed in 8.25s ==============================
exit code: 0
```

`40 passed = 7（本文件）+ 26（既有策略级）+ 7（ledger repository）`，无 skip、无 xfail。

命令 3（ruff）：

```text
All checks passed!
exit code: 0
```

命令 4（`git status --short`）：本刀新增仅 `?? backend/tests/test_harness_v2_knowledge_invariants_real.py`（在 `git status` 里单独可见），另追加本 §8 到 `docs/30`（`docs/30` 全文原本即 `??` 未跟踪）。其余 `M` / `??` 均为工作区既有未提交成果，与本刀无关；未执行任何 git 写操作、未删除任何文件。

### 8.2 自审

- 仅新增 `backend/tests/test_harness_v2_knowledge_invariants_real.py` 一个测试文件，并向既有 `docs/30` 追加本节；未新建任何文档。
- 未改 `knowledge_invariants.py`、`index_service.py`、`citations.py`、`models/*`、`alembic/*`、`services/*`、`api/*`、`agents/*`、前端、`conftest.py`、`pyproject.toml`、其它 docs、README、00-index。
- 真实程度见上表：K1/K3/K4/K7 已接真实 DB / 真实 `run_index_job` / 真实写库；K2/K5/K6 已改用真实构造对象 / 真实文件 hash / 真实 `tmp_path`。**不声称 H1 Phase 全面完成**：K1 的 registry 仍纯内存、K4 只覆盖一种真实失败分支、K5 stale 事件未真实写库、K6 仍策略级。

---

## 原 docs/31 · Harness v2 H1 第 2 刀：EvidencePack 接入检索链路（阶段记录）

> 状态：本刀完成（**接入 + 可执行 golden**），**不声称 H1 Phase 完成** · 2026-11-05
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md) §4.6 / §9.1 / §11.2 / §12、[28 · H1/H2 小步切片](28-harness-v2-h1-h2-slices.md) §5、[29 · H2 持久化切片](29-harness-v2-h2-persistence-slice.md) §5/§6/§8、[30 · H1 不变量切片](30-harness-v2-h1-invariants-slice.md) §6/§7

## 1. 定位与边界

lead 核对确认 H0 完成、H1/H2 按 docs/25 §12 的 Phase 退出条件未满足；用户选「先补 H1 缺口」，lead 裁决切成两刀。第 1 刀（`knowledge_invariants.py` + 26 用例 + docs/30，66 点全绿）已验收。**本刀是第 2 刀：把 `EvidencePack` 接入现有检索链路**。

H1 的 Phase 退出条件（docs/25 §12:812）是「同一 query + snapshot 重放一致；K1–K7 全有测试；旧 `/chat` 引用结果不退化」。本刀**只做「接入」这一刀**：

- 不声称「H1 Phase 完成」；
- 不声称「旧 `/chat` 引用结果不退化已完全端到端证明」——本刀给出的是**既有字段值不变 + 可执行纯函数 golden 对比**（R9 口径），不是对真实 `/chat` 流量的端到端回放证明。

设计只读，不重做；所有改动严格落在 lead 的 R1–R10 裁决内。

## 2. 交付物

**A 组：恰好 5 个既有文件（白名单 R1）**

| 文件 | 改动 |
|---|---|
| `backend/app/kb/retrieval.py` | `RetrievedChunk` 增 `content_hash: str = ""`；`_select_columns()` 末尾增选 `Chunk.content_hash`；`to_dict()` **不含** `content_hash`（保持 agent-run step payload 可观察形状不变）；新增 `_row_content_hash()` 兼容旧形状行；`_stable_vector_order` 用 `row[-1]` 读 distance；构造 `RetrievedChunk` 时写入 `content_hash` |
| `backend/app/services/chat/types.py` | `PreparedChat` 增 `evidence_pack: EvidencePack \| None = None`（默认 None，向后兼容） |
| `backend/app/services/chat/prepare.py` | 新增 `_fallback_artifact_hash()` / `_build_chat_evidence_pack()`；在 `citations` 构造之后用 `build_query_plan` + `build_evidence_pack` 构造 pack 并存入 `PreparedChat`；`active_index_job_id is None` 时不构造 `"None"` 假快照 |
| `backend/app/services/chat/answer.py` | 在 `verify_references` 之后追加并存 `verify_answer_refs(content, pack)` 计算；debug-only 校验自带 try/except，异常不影响 `/chat` |
| `backend/app/services/chat/stream.py` | 同上（落库临界区内同样自带保护）；SSE `done` payload 抽成纯函数 `_done_payload()`，既有字段值不变 |

**B 组：2 个新建文件**

| 文件 | 内容 |
|---|---|
| `backend/tests/test_harness_v2_evidence_adapter.py` | 13 个纯函数 / 桩用例，不请求 `db_session` / `workspace`，无 DB 也真实 pass；含生产 9 列行布局、`done` 纯函数字段集合、rerank-only 退化等用例 |
| `docs/31-harness-v2-h1-evidence-adapter-slice.md` | 本文件 |

**C 组：附带文档事实修正（精确 5 处，未改其它内容）**

- `docs/29` §5：把「未在真实 Postgres 上执行 `upgrade()`……DDL 未对真实库运行」改为已成功执行的事实。
- `docs/29` §6：把「在真实 Postgres 上演练 `upgrade()` / `downgrade()`」改为 `upgrade()` 已成功、仅 `downgrade()` 列为下一步。
- `docs/29` §8：把「⚠️ `upgrade()` / `downgrade()` 未在真实 Postgres 演练」改为同一事实。
- `docs/30` §6：把「未在真实 Postgres 演练 H2 的 `upgrade()` / `downgrade()`」改为同一事实。
- `docs/30` §7 第 3 条（fix round 1/5，lead 授权，第 5 处）：把「在真实 Postgres 上演练 `upgrade()` / `downgrade()`」改为「`upgrade()` 已在真实 Postgres 成功执行，仅需演练 `downgrade()`」。

目标事实（lead 第一手核实）：`upgrade()` 已通过 `init_db()` → `upgrade_database()` → `backend/app/core/migrations.py:74` 的 `command.upgrade(head)` 在真实 Postgres 执行成功；`alembic_version = f1c8e3a5d7b2`，`ledger_events` / `projection_snapshots` 两表已建；**仅 `downgrade()` 尚未演练**，列为下一步。两份文档的 §4 验证输出等历史记录**未改动**（那是当时的真实输出，保留）。

边界说明：`docs/29` §7 的 fix round 1/5 历史备案（「未在真实 Postgres 演练 `upgrade()` / `downgrade()`」，属当时真实记录）**故意保持原样**；`docs/30` 仅改 §7 第 3 条那一行，§4 / §5 历史记录与其余内容均未动。

## 3. R1–R10 裁决落地逐条

| 裁决 | 落地方式 |
|---|---|
| **R1** | 恰好改 5 个既有文件：`kb/retrieval.py`、`services/chat/types.py`、`services/chat/prepare.py`、`services/chat/answer.py`、`services/chat/stream.py`。未改任何其它既有文件（含 `kb/citations.py`、`schemas/chat.py`、`persist.py`、`agents/chat_tools.py`、`orchestrator.py`、`api/files.py`、前端、`app/harness/*`、`app/models/*`、`alembic/*`、`tests/conftest.py`、`pyproject.toml`、5 份既有 harness_v2 测试、`test_citations.py` 等既有测试、`docs/25`–`docs/28`、README）。 |
| **R2** | `verify_answer_refs` 与 `verify_references` **并存不替换**：`answer.py` 在 `check = await verify_references(...)` 之后追加 `if prepared.evidence_pack is not None: verify_answer_refs(content, pack)`；`stream.py` 同样在 `verify_references` 之后追加。结果**只记 `logger.debug` 计数**，不写回 `ChatResponse` / `done`。该 debug-only 校验在两侧都自带 `try/except Exception`（fix round 1/5，F1），异常绝不冒泡到 `/chat` 或 stream 落库临界区。`ChatResponse.unverified_refs = check.unverified`、`done["unverified_refs"] = check.unverified` 原样保留；`Citation` / `ChatResponse` / `MessageOut` schema、`Message.citations` 落库形状均未改。 |
| **R3** | `pack_context(hits)`、`SYSTEM_PROMPT`、`wrap_untrusted` / `scan_untrusted`、`messages` 组装、`parts` / `context` 全部原样。pack 构造插在 `citations` 之后、`parts` 之前，不进入 prompt 上下文。 |
| **R4** | `hybrid_search` 签名、默认 `mode="vector"`、返回类型、`if mode ...` SQL 分支逻辑均未改；其它 9 处调用点未动（含 `prepare.py` 自身共 10 处）；agent-run `attach_citation_check` 未碰；工具循环二次检索 `extra_citations` **明确排除并写入「不做」**。 |
| **R5** | `snapshot_id = str(workspace.active_index_job_id)`（`prepare.py`）；`query_id` / `pack_id` 用 `sha256(f"{snapshot_id}:{question}")[:16]` 派生，保证同一 query + snapshot 重放得到同一标识；**未新建** `knowledge_snapshots` / `evidence_packs` / `query_plans` 表，K1/K4 只绑定现有活动代。 |
| **R6** | 未引入 feature flag；未建表、未写 migration；`ChatResponse` / SSE wire 形状与既有字段值不变。 |
| **R7** | `artifact_hash` 取 `Chunk.content_hash`（`models/index.py:137`）：`_select_columns()` 增选该列，`RetrievedChunk` 增 `content_hash: str = ""`；`to_dict()` **不新增** `content_hash`（fix round 1/5，F5：agent-run step payload 形状不变）。**不 500 的多重保护**：① `build_evidence_pack(..., artifact_hash_resolver=_fallback_artifact_hash)`，缺/空 hash 时用与 `kb/chunking.py:23` 同构的 `sha256(正文)` 兜底；② `_build_chat_evidence_pack()` 整段 `try/except Exception` 降级为 `None`（异常时保留原有 `citations` 与 `messages`，`PreparedChat.evidence_pack=None`，`/chat` 不抛 500）；③ `answer.py` / `stream.py` 只在 `evidence_pack is not None` 时才调用校验，且校验自身再套 `try/except`（F1）；④ `active_index_job_id is None` 时不构造假快照（F4）。测试 `test_empty_hash_hit_is_covered_by_resolver_and_pack_never_raises` 覆盖「空 hash hit」与「异常降级为无 pack」两条路径。 |
| **R8** | `sources` 中 rerank 追加的 `"rerank"` 被 `_source_channel` 保留基础通道、忽略 rerank；**仅当 `sources` 只剩 `rerank` 时退化为 `vector`**：**接受**，不改 `sources` 语义、不加适配层；用 `test_rerank_source_degrades_to_vector_per_r8` 与 `test_rerank_only_source_falls_back_to_vector_per_r8` 分别锁定（见 §7）。 |
| **R9** | ① 既有字段（`citations`、`unverified_refs`、SSE 事件名与 `SSE_MINIMUM_FIELDS`）值不变；② 新增纯函数 golden：`test_verify_answer_refs_matches_verify_references_unverified_set` 用固定 hits（2 个 `RetrievedChunk`）+ 固定 answer + `_FakeSession` 桩，断言 `verify_answer_refs` 与 `verify_references` 的 `unverified` 集合一致（并断言列表相同）。验证命令带 `-rs`，输出无 SKIPPED / skip reason 汇总行（见 §4）。 |
| **R10** | 第 1 刀产物 `knowledge_invariants.py` 本刀**不改、不强制接入**；`app/harness/*` 全部保持原状（只在业务代码里 `import` 既有 `app.harness.contracts` / `app.harness.knowledge`）。 |

**关于 `retrieval.py` 的两处机械适配（如实标注，非 SQL 分支逻辑改动）**：`_select_columns()` 增选 `Chunk.content_hash` 后，行从 7 列基础列变为 8 列，`add_columns` 追加的 distance/kw_score 由 `row[7]` 变为 `row[8]`。为保持**生产排序语义不变**（仍按 distance 升序）且**既有桩测试**（`test_retrieval_modes.py` 的 7/8 列桩行）不破，`_stable_vector_order` 改用 `row[-1]`（最后一列永远是 distance/kw_score，对 8 列桩行与 9 列真实行等价），并新增 `_row_content_hash(row)` 用 `len(row) > 7` + `isinstance(value, str)` 守卫读取 `row[7]`，对不含该列的桩行返回 `""`。`row[0..6]` 的既有语义、`_fuse`、`_rerank_hits`、`pack_context` 全部未变。

### 3.1 fix round 1/5（独立评审：Spec ✅ / Important 3 / Minor 若干）

| 项 | 落地方式 |
|---|---|
| **F1**（Important-1） | `answer.py` 与 `stream.py` 的 `verify_answer_refs` 调用各自套 `try/except Exception`，异常只记 `logger.debug(..., exc_info=True)`；`stream.py` 保留在 `async with SessionLocal()` 的落库 `try` 内，但异常被就地捕获，不会触发 `chat.persist_failed` / 丢整轮助手消息。`ChatResponse.unverified_refs` / `done["unverified_refs"]` 仍取 `check.unverified`。 |
| **F2**（Important-2） | 选**抽取纯函数**方案：`stream.py` 新增 `_done_payload(*, ...) -> dict[str, Any]`，真实路径 `yield "done", _done_payload(...)`；测试改为调用该纯函数并断言 `set(SSE_MINIMUM_FIELDS["done"]).issubset(payload)` 且 `payload["unverified_refs"] is unverified_refs`，不再手写 `done` 字典自证。 |
| **F3**（Important-3） | 新增 4 条纯函数用例锁定生产 9 列布局：vector 行 `row[7]=content_hash`、`row[8]=distance` 排序；keyword 行末列 `kw_score` 仍取 `row[7]`；旧 7 / 8 列桩返回 `""`；同 distance 按 `md5(content)` 稳定排序。 |
| **F4**（Minor-4） | `prepare.py` 在 `active_index_job_id is None` 时直接 `evidence_pack = None`，不构造指向字面量 `"None"` 的假快照；`str(...)` 口径未改。 |
| **F5**（Minor-1） | `RetrievedChunk.to_dict()` 删除 `content_hash` 键（属性保留）；用例改为断言「属性存在」且「`to_dict()` 不含该键」，锁住 agent-run step payload 形状。 |
| **F6**（Minor-6） | 新增 `sources=["rerank"]` → `source_channel == "vector"` 用例；原 `["vector", "rerank"]` 用例保留，验证「保留基础通道、忽略 rerank」。§3 R8 / §7 措辞同步修正。 |
| **F7**（Minor-7/8） | 「其它 10 处调用点」改为「其它 9 处（含 `prepare.py` 自身共 10 处）」；`done` 位置引用改为最终代码的 `stream.py:323-331` 调用点 + `stream.py:334-354` 纯函数（原 `305-314` 已过时）。 |
| **F8**（文档第 5 处，lead 授权） | `docs/30` §7 第 3 条仅一行：`upgrade()` 改为「已在真实 Postgres 成功执行」，仅保留 `downgrade()` 演练；§4 / §5 历史记录未动。 |
| **F9**（备案，不修） | 见 §5「deferred Minor」。 |

## 4. 验证（原样输出与 exit code）

环境：MSYS bash（`$OS=Windows_NT`），工作目录 `backend/`。裸 `uv run` 在本沙箱默认缓存目录会报 `os error 5`；每条命令都在同一条 shell 命令里重新执行前置：

```bash
export UV_CACHE_DIR="$(cygpath -m /tmp)/codehive-h1a-fix-uv-cache" && mkdir -p "$UV_CACHE_DIR"
```

以下为 **fix round 1/5 后的复跑输出**（替换初次交付时的输出）。

### 命令 1（回归 + 新测试，带 `-rs`）

```bash
uv run pytest -q -rs tests/test_harness_v2_contracts.py tests/test_harness_v2_knowledge.py tests/test_harness_v2_ledger.py tests/test_harness_v2_ledger_store.py tests/test_harness_v2_knowledge_invariants.py tests/test_harness_v2_evidence_adapter.py tests/test_citations.py tests/test_retrieval.py tests/test_retrieval_modes.py tests/test_agent_citations.py tests/test_chat_stream.py tests/test_chat_contract.py
```

原样输出：

```text
........................................................................ [ 63%]
.........................................                                [100%]
```

`exit code: 0`

说明：113 个点全为 `.`，无 `F` / `E` / `s`；`-rs` 未产生任何 skip reason 汇总行，输出中无 `SKIPPED`。113 = 原 108 + 本轮新增 5 条用例（F3 的 4 条 9 列布局 + F6 的 1 条 rerank-only）。

### 命令 2（ruff）

```bash
uv run ruff check app/kb/retrieval.py app/services/chat/types.py app/services/chat/prepare.py app/services/chat/answer.py app/services/chat/stream.py tests/test_harness_v2_evidence_adapter.py
```

原样输出：

```text
All checks passed!
```

`exit code: 0`

### 命令 3（新用例逐一 PASSED）

```bash
uv run pytest -vv tests/test_harness_v2_evidence_adapter.py
```

原样输出：

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0 -- D:\Develop\Code project\agent_develop\CodeHive\backend\.venv\Scripts\python.exe
cachedir: .pytest_cache
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collecting ... collected 13 items

tests/test_harness_v2_evidence_adapter.py::test_retrieved_chunks_with_hash_build_valid_evidence_pack PASSED [  7%]
tests/test_harness_v2_evidence_adapter.py::test_retrieved_chunk_keeps_content_hash_attribute_out_of_to_dict PASSED [ 15%]
tests/test_harness_v2_evidence_adapter.py::test_rerank_source_degrades_to_vector_per_r8 PASSED [ 23%]
tests/test_harness_v2_evidence_adapter.py::test_rerank_only_source_falls_back_to_vector_per_r8 PASSED [ 30%]
tests/test_harness_v2_evidence_adapter.py::test_nine_column_vector_row_reads_hash_at_index_7_and_sorts_by_index_8 PASSED [ 38%]
tests/test_harness_v2_evidence_adapter.py::test_nine_column_keyword_row_reads_hash_at_index_7_not_last_column PASSED [ 46%]
tests/test_harness_v2_evidence_adapter.py::test_legacy_seven_and_eight_column_rows_have_no_content_hash PASSED [ 53%]
tests/test_harness_v2_evidence_adapter.py::test_stable_vector_order_tie_breaks_on_md5_content PASSED [ 61%]
tests/test_harness_v2_evidence_adapter.py::test_empty_hash_hit_is_covered_by_resolver_and_pack_never_raises PASSED [ 69%]
tests/test_harness_v2_evidence_adapter.py::test_chat_pack_binds_active_snapshot_and_query_plan PASSED [ 76%]
tests/test_harness_v2_evidence_adapter.py::test_verify_answer_refs_matches_verify_references_unverified_set PASSED [ 84%]
tests/test_harness_v2_evidence_adapter.py::test_prepared_chat_with_pack_keeps_sse_minimum_fields PASSED [ 92%]
tests/test_harness_v2_evidence_adapter.py::test_cross_snapshot_retrieved_chunk_is_rejected PASSED [100%]

============================= 13 passed in 0.42s ==============================
```

`exit code: 0`

13 个用例逐一 PASSED，无 skip。

### 命令 4：`git status --short` 范围自证

在本文件落盘后执行只读的 `git status --short`（未执行任何 git 写操作）：

```bash
git status --short
```

原样输出：

```text
 M README.md
 M backend/app/kb/retrieval.py
 M backend/app/models/__init__.py
 M backend/app/services/chat/answer.py
 M backend/app/services/chat/prepare.py
 M backend/app/services/chat/stream.py
 M backend/app/services/chat/types.py
 M docs/00-index.md
 M docs/06-multi-agent.md
?? backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py
?? backend/app/harness/
?? backend/app/models/ledger.py
?? backend/tests/fixtures/
?? backend/tests/test_harness_v2_contracts.py
?? backend/tests/test_harness_v2_evidence_adapter.py
?? backend/tests/test_harness_v2_knowledge.py
?? backend/tests/test_harness_v2_knowledge_invariants.py
?? backend/tests/test_harness_v2_ledger.py
?? backend/tests/test_harness_v2_ledger_store.py
?? docs/25-codehive-harness-v2.md
?? docs/26-harness-v2-h0-contract-freeze.md
?? docs/27-harness-v2-d07-adr-proposal.md
?? docs/28-harness-v2-h1-h2-slices.md
?? docs/29-harness-v2-h2-persistence-slice.md
?? docs/30-harness-v2-h1-invariants-slice.md
?? docs/31-harness-v2-h1-evidence-adapter-slice.md
```

`exit code: 0`

范围自证：` M` 中属于本刀的恰好 5 个既有文件（`backend/app/kb/retrieval.py`、`backend/app/services/chat/{types,prepare,answer,stream}.py`）；新增的 `??` 恰好 2 个（测试与 docs/31）。`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`、`backend/app/models/__init__.py`，以及 `backend/app/harness/`、`backend/tests/fixtures/`、5 份既有 harness_v2 测试、`docs/25`–`docs/31` 的 `??`，均为工作区**原有**未提交成果。`docs/29` / `docs/30` / `docs/31` 与新增测试本就是 `??` 未跟踪文件，C 组的 5 处文字修正与 fix round 1/5 的代码/测试改动都不改变其 `git status` 状态（fix round 未新增任何路径）。全程未删除任何文件、未执行 `git add` / `commit` / `stash` / `clean` / `checkout` / `reset`、未清理工作区。

## 5. 明确未完成

- **不声称「H1 Phase 完成」**。docs/25 §12:812 的三项退出条件中，「同一 query + snapshot 重放一致」与「K1–K7 全有测试」本刀只做了**绑定现有活动代**与**纯函数 golden**，未做端到端重放/全量不变量覆盖；「旧 `/chat` 引用结果不退化」只按 R9 口径做了既有字段值核对 + 纯函数 golden，**不是对真实 `/chat` 流量的端到端证明**。
- 未建表、未写 migration、未落库；`evidence_packs` / `query_plans` / `knowledge_snapshots` 表未建；`EvidencePack` 未写入 Evidence Ledger（依赖 H2 repository/service 层，尚未落地）。
- 未改 `hybrid_search` 签名 / 默认 `mode` / 其它 9 处调用点（含 `prepare.py` 自身共 10 处）；未纳入工具循环二次检索 `extra_citations`；未动 agent-run `attach_citation_check`。
- 未改 `SYSTEM_PROMPT` / `pack_context` / `wrap_untrusted` / `scan_untrusted` / `messages` 组装；未改 `Citation` / `ChatResponse` / `MessageOut` / `Message.citations` schema；`ChatResponse.unverified_refs` 与 SSE `done.unverified_refs` 的值与语义保持原样。
- 未替换 `verify_references`；`verify_answer_refs` 的结果目前只进 `logger.debug`，未进入任何响应字段、未进入 ledger。
- 第 1 刀产物 `knowledge_invariants.py` 未接入；`app/harness/*` 全部保持原状。
- `downgrade()` 尚未在真实 Postgres 演练（C 组事实修正已如实列为下一步）。
- **deferred Minor（lead 裁决：本轮不修，备案）**：
  - `_fallback_artifact_hash` 用 `getattr`、不支持 dict 形状 hit（真实 hit 是 `RetrievedChunk`，不触发）；
  - `build_query_plan` 的 `intent` / `channels` 当前只作 envelope 记录，与 `mode="vector"` 不一致，未来落 ledger 前需对齐；
  - `_build_chat_evidence_pack` 的 `except Exception` 过宽，需在 health 观察 `chat.evidence_pack_failed` 指标。
- 未提交、未推送；未执行任何 git 写操作、未删除任何文件、未清理工作区。

## 6. 下一步

1. **端到端重放验证**：固定 query + snapshot 真实跑 `/chat`（非流式 + SSE），逐字段比对 `citations` / `unverified_refs` / `done` 与重放结果，补齐「同一 query + snapshot 重放一致」的实证。
2. **K1–K7 全量真实组件**：把 `knowledge_invariants.py` 的策略/事件形状级能力接入真实索引器、活动快照存储与 H2 repository；`knowledge/stale`、`evidence/pack_recorded` 真实写入 ledger。
3. **按 docs/29 §6**：在真实 Postgres 上演练 `downgrade()`、补存储层 repository、实现 §9.3 投影可重建与增量一致性校验，再考虑 `follow/page` 与 SSECompatAdapter。
4. **工具循环 / agent-run**：评估把 `EvidencePack` 扩展到 `extra_citations` 二次检索与 `attach_citation_check`（本刀明确排除）。
5. H3 ToolPipeline / H4 RunEngineCore / H5 UI projection 按 docs/25 §12 后续 Phase 推进。

## 7. R8 与已知边界标注

- **R8（sources 退化）**：`_rerank_hits` 会给重排后的 hit 追加 `"rerank"` 到 `sources`；`app/harness/knowledge.py::_source_channel` 只识别 `{"vector", "keyword", "symbol", "graph", "diff"}`：存在基础通道时保留基础通道、忽略 `rerank`；**仅当 `sources` 只剩 `rerank` 时退化为 `"vector"`**。本刀**接受**该退化，不改 `sources` 语义、不加适配层；`test_rerank_source_degrades_to_vector_per_r8`（`["vector","rerank"]`）与 `test_rerank_only_source_falls_back_to_vector_per_r8`（`["rerank"]`）分别锁定。后续若要保留 `rerank` 通道语义，需改 `app/harness/*`（本刀 R10 禁止）。
- **pack 为空 / 异常降级**：任一 hit 的 `path` 为空、`start_line` / `end_line` 非整数、跨 snapshot、`token_budget` 非法、`top_k` 越界等，都会由 `_build_chat_evidence_pack()` 捕获并降级为 `evidence_pack=None`；此时 `/chat` 照常产生原有 `citations` 与 `messages`，只是不做并存校验。降级会记 `metrics.record("chat.evidence_pack_failed")` 并打 warning 日志。
- **golden 的边界**：`test_verify_answer_refs_matches_verify_references_unverified_set` 是**纯函数级**对比（`_FakeSession` 提供 `RepoFile.path` / `line_count`，`root=None`），刻意选取了 `verify_references` 与 `verify_answer_refs` 语义重合的输入（整文件覆盖的 hit 行范围 == 假 session 的 `line_count`）。两者在其它输入下本就存在语义差异（例如 `verify_references` 支持 workspace 文件回退、`verify_answer_refs` 要求引用落在 pack citation 范围内），本刀**不消除**这些差异。
- **§4 的 `meta` / `done` 字段集合检查**：`meta` 直接取 `_stream_answer` 的真实首个事件（首个 yield 前不触 DB）；`done` 落库分支需要真实 DB 会话，故 fix round 1/5 把 payload 构造抽成纯函数 `stream.py:334-354`，真实路径在 `stream.py:323-331` 调用它；测试直接调用 `_done_payload()` 并断言 `SSE_MINIMUM_FIELDS["done"]` 子集——字段集合由生产代码动态保证，但仍是桩级检查，不是完整 SSE 流回放。

---

## 原 docs/32 · Harness v2 H1/H2 第 3 刀：剩余数据表 ORM + Alembic 迁移（阶段记录）

> 状态：本刀完成（**5 张表的 ORM + 单条迁移 + 静态一致性校验 + sqlite 内存库往返**），**不声称 H1/H2 Phase 完成** · 2026-11-05
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md) §4.6 / §6.1 / §9.1 / §12、[28 · H1/H2 小步切片](28-harness-v2-h1-h2-slices.md)、[29 · H2 持久化切片](29-harness-v2-h2-persistence-slice.md)、[30 · H1 不变量切片](30-harness-v2-h1-invariants-slice.md)、[31 · H1 EvidencePack 接入](31-harness-v2-h1-evidence-adapter-slice.md)

## 1. 定位与边界

docs/25 §9.1 规划了 11 张新表。H2 第 1 刀已建其中 2 张（`ledger_events`、`projection_snapshots`，revision `f1c8e3a5d7b2`，见 docs/29）。**本刀补齐 H1/H2 剩余的 5 张**：

| 表 | 归属 | 本刀 |
|---|---|---|
| `knowledge_snapshots` | H1 知识库代 | ✅ 本刀 |
| `query_plans` | H1 QueryPlan 冻结 | ✅ 本刀 |
| `evidence_packs` | H1 认知证据 | ✅ 本刀 |
| `command_inbox` | H2 幂等命令 | ✅ 本刀 |
| `artifacts` | H2 产物引用 | ✅ 本刀 |
| `run_specs` / `run_nodes` | H4 RunEngineCore | ❌ 不在本刀 |
| `approval_requests` / `workspace_changes` / `assembly_runs` | H3/H4/H5 | ❌ 不在本刀 |

边界：

- **只做表结构 + 迁移文件**。不接 repository / service 层，不写 ledger，不做 `knowledge/stale` 等事件落库；`app/harness/*`、业务代码、API、前端一行未改。
- **不执行 `alembic upgrade`**：真实库结构保持 `f1c8e3a5d7b2`，5 张新表尚未在真实 Postgres 创建。本刀的证据是 ORM metadata 静态断言、迁移文件 AST 一致性断言、sqlite 内存库真实建表，以及 `alembic ... --sql` 离线 DDL 编译（不连库）。
  - 2026-11-06 更新：该升级已由后续切片经 `database_ready` 完成（`alembic current = e5b0c9d2a7f1`，见 docs/46）。
- **不声称 H1/H2 Phase 完成**：docs/25 §12 的 Phase 退出条件（同一 query + snapshot 重放一致、K1–K7 全有测试、旧 `/chat` 不退化）都还没满足。
- 未执行任何 git 写操作，未删除任何既有文件，未清理工作区；未改 `backend/app/models/ledger.py`、`ledger_events` / `projection_snapshots`、`docs/25`–`docs/31`、`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`、`tests/conftest.py`、`pyproject.toml`、`alembic/env.py`。

## 2. 交付物（恰好 5 个文件）

| # | 类型 | 路径 | 说明 |
|---|---|---|---|
| 1 | 新建 | `backend/app/models/knowledge.py` | 5 个 ORM 模型：`KnowledgeSnapshot` / `QueryPlanRecord` / `EvidencePackRecord` / `CommandInboxRecord` / `ArtifactRecord` |
| 2 | **只追加** | `backend/app/models/__init__.py` | 追加 1 条 `from app.models.knowledge import (...)` 与 `__all__` 末尾 5 个名字；既有 42 行内容逐字未改 |
| 3 | 新建 | `backend/alembic/versions/a7d3f9c1e5b8_add_knowledge_and_command_tables.py` | 单条 revision，`down_revision = 'f1c8e3a5d7b2'` |
| 4 | 新建 | `backend/tests/test_harness_v2_knowledge_tables.py` | 15 个用例，纯本地、无 DB 依赖、无 skip |
| 5 | 新建 | `docs/32-harness-v2-knowledge-and-command-tables.md` | 本文件 |

## 3. 表结构契约（与 ORM / 迁移逐列一致）

通用规则：

- `Base` 来自 `app.core.db`；`new_uuid` / `CreatedAtMixin` / `TimestampMixin` 来自 `app.models.base`。
- **只用跨方言类型**：`Uuid` / `String` / `Integer` / `Boolean` / `JSON` / `DateTime(timezone=True)`。没有 JSONB / ARRAY / VECTOR / GIN / 原生 SQL 默认值，因此 sqlite 也能建表（测试第 13–15 条即依赖这一点）。
- **不加外键**（含 `workspaces.id`）：`workspace_id` 只作 `Mapped[uuid.UUID | None]` 裸 UUID，避免本刀把一个尚不存在的 repository 层约束写死。
- JSON 列只存版本号、计数、引用与哈希等**小对象**；大对象（patch / report / evidence 正文 / answer）一律走 `artifacts.artifact_id + content_hash` 引用（docs/25:540、§6.1）。
- 主键统一 `id UUID`，Python 侧 `default=new_uuid`；`created_at` / `updated_at` 由混入提供，`server_default=now()`（SQLAlchemy 在 sqlite 上编译为 `CURRENT_TIMESTAMP`）。
- 幂等/业务键都建**具名唯一约束**；查询路径建具名索引。

### 3.1 `knowledge_snapshots`（`KnowledgeSnapshot`，`Base, TimestampMixin`）

| 列 | 类型 | 可空 | 默认 | 说明 |
|---|---|---|---|---|
| `id` | `Uuid` | 否 | `new_uuid` | 主键 |
| `snapshot_id` | `String` | 否 | — | 业务键，跨流水线引用（K1/K4/K7） |
| `workspace_id` | `Uuid` | **是** | — | 无外键 |
| `git_head` | `String` | **是** | — | 快照对应 git 提交 |
| `versions` | `JSON` | 否 | `dict` | chunker / embedding_model / index 版本 |
| `stats` | `JSON` | 否 | `dict` | 文件数 / 块数等计数 |
| `active` | `Boolean` | 否 | `False` | 是否为活动代（K4：索引失败不切换） |
| `freshness` | `String(16)` | 否 | `"fresh"` | `fresh` / `stale` / `unknown`（K5） |
| `updated_at` | `DateTime(tz)` | 否 | `now()` | 混入 |
| `created_at` | `DateTime(tz)` | 否 | `now()` | 混入 |

约束与索引：`uq_knowledge_snapshots_snapshot_id UNIQUE (snapshot_id)`；`ix_knowledge_snapshots_workspace_active (workspace_id, active)`。

### 3.2 `query_plans`（`QueryPlanRecord`，`Base, CreatedAtMixin`）

| 列 | 类型 | 可空 | 默认 | 说明 |
|---|---|---|---|---|
| `id` | `Uuid` | 否 | `new_uuid` | 主键 |
| `query_id` | `String` | 否 | — | 业务键；同一 query 重放复用 |
| `intent` | `String(16)` | 否 | — | `QueryIntent` 六值（locate/explain/impact/test/review/map） |
| `snapshot_id` | `String` | 否 | — | K1：一个查询只绑一个活动代 |
| `plan` | `JSON` | 否 | — | 冻结的 `QueryPlan`（`model_dump(mode="json")`） |
| `created_at` | `DateTime(tz)` | 否 | `now()` | 混入 |

约束与索引：`uq_query_plans_query_id UNIQUE (query_id)`；`ix_query_plans_snapshot (snapshot_id, created_at)`。

### 3.3 `evidence_packs`（`EvidencePackRecord`，`Base, CreatedAtMixin`）

| 列 | 类型 | 可空 | 默认 | 说明 |
|---|---|---|---|---|
| `id` | `Uuid` | 否 | `new_uuid` | 主键 |
| `pack_id` | `String` | 否 | — | 业务键 |
| `query_id` | `String` | 否 | — | 生成它的 QueryPlan |
| `snapshot_id` | `String` | 否 | — | 与 plan 同代（K1） |
| `query_plan` | `JSON` | 否 | — | 冻结的 plan 摘要 |
| `item_refs` | `JSON` | 否 | `list` | **只存引用/哈希**，不存大对象 |
| `content_hash` | `String(64)` | 否 | — | pack 整体 sha256 |
| `token_estimate` | `Integer` | 否 | `0` | 上下文占用量估算 |
| `created_at` | `DateTime(tz)` | 否 | `now()` | 混入 |

约束与索引：`uq_evidence_packs_pack_id UNIQUE (pack_id)`；`ix_evidence_packs_snapshot (snapshot_id, created_at)`；`ix_evidence_packs_query (query_id)`。

### 3.4 `command_inbox`（`CommandInboxRecord`，`Base, CreatedAtMixin`）

| 列 | 类型 | 可空 | 默认 | 说明 |
|---|---|---|---|---|
| `id` | `Uuid` | 否 | `new_uuid` | 主键 |
| `command_id` | `String` | 否 | — | **幂等键**；重投递命中即返回旧结果 |
| `session_id` | `String` | 否 | — | 目标 stream |
| `kind` | `String(32)` | 否 | `""` | prompt/stop/interject/compact/fork 等 |
| `status` | `String(16)` | 否 | `"pending"` | pending/running/done/failed/cancelled |
| `result` | `JSON` | **是** | — | 命令结果摘要，未完成时 NULL |
| `created_at` | `DateTime(tz)` | 否 | `now()` | 混入 |

约束与索引：`uq_command_inbox_command_id UNIQUE (command_id)`；`ix_command_inbox_session_status (session_id, status, created_at)`。

### 3.5 `artifacts`（`ArtifactRecord`，`Base, CreatedAtMixin`）

| 列 | 类型 | 可空 | 默认 | 说明 |
|---|---|---|---|---|
| `id` | `Uuid` | 否 | `new_uuid` | 主键 |
| `artifact_id` | `String` | 否 | — | 业务键；事件里只引用它 + hash |
| `kind` | `String(32)` | 否 | — | patch/report/evidence/answer 等 |
| `content_hash` | `String(64)` | 否 | — | 内容 sha256 |
| `storage_ref` | `String` | **是** | — | 存储位置（可以是对象键/相对路径） |
| `produced_by` | `String` | **是** | — | run / node / agent 标识 |
| `derived_from` | `JSON` | 否 | `list` | 上游 artifact_id 列表 |
| `size_bytes` | `Integer` | **是** | — | 大对象大小 |
| `created_at` | `DateTime(tz)` | 否 | `now()` | 混入 |

约束与索引：`uq_artifacts_artifact_id UNIQUE (artifact_id)`；`ix_artifacts_kind (kind, created_at)`。

### 3.6 关于 `knowledge_snapshots` 的列序（重要，非笔误）

`TimestampMixin` 自带 `updated_at`，`created_at` 由它的父类 `CreatedAtMixin` 继承而来；SQLAlchemy declarative 按 **MRO 正序**收集混入列，所以 `TimestampMixin` 子类的真实列序恒为 `... updated_at, created_at`（同一模式在既有 `projection_snapshots` 上也成立：当前 metadata 顺序是 `updated_at, created_at`，而 `f1c8e3a5d7b2` 迁移里手写成 `created_at, updated_at`）。

本刀按「与 ORM metadata 逐列一致」的要求，**迁移里照实写 `updated_at` 在前、`created_at` 在后**，并在迁移源码上加了注释；测试 `test_migration_matches_orm_metadata_column_by_column` 会按元组顺序逐列比对，任何一侧改动都会失败。docs/25 §9.1 表格里的字段叙述顺序不含混入列，与此不冲突。

## 4. 验证（原样输出与 exit code）

环境说明：与 docs/30 / docs/31 的 MSYS bash 不同，本刀在 **Windows PowerShell 7（`pwsh`）** 下执行（本机 `bash` 是 WSL，没有 `cygpath`，且无法直接使用仓库里的 Windows venv）。裸 `uv run` 在本沙箱会报 `os error 5`，因此在**同一条 pwsh 命令**里先设置仓库外的缓存目录：

```powershell
$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r1-chain-uv-cache'; New-Item -ItemType Directory -Force -Path $env:UV_CACHE_DIR | Out-Null
```

工作目录：`backend/`。以下均为**本刀修正后的最终代码**上的真实运行结果。

### 命令 1（`test_harness_v2_ledger_store.py` 回归）

```powershell
uv run pytest -q tests/test_harness_v2_ledger_store.py
```

原样输出：

```text
.....                                                                    [100%]
```

`exit code: 0`

说明：`pyproject.toml` 的 `addopts = "-q"` 与命令行再给的 `-q` 叠加成 `-qq`，pytest 不打印 `N passed` 汇总行；上面输出即 5 条用例全部通过。为拿到准确计数，去掉多余的 `-q` 重跑同一文件（`addopts` 仍生效）：

```powershell
uv run pytest tests/test_harness_v2_ledger_store.py
```

```text
.....                                                                    [100%]
5 passed in 0.30s
```

`exit code: 0`（**5 passed, 0 failed**）

### 命令 2（全量 harness 回归）

```powershell
uv run pytest -q tests/test_harness_v2_contracts.py tests/test_harness_v2_knowledge.py tests/test_harness_v2_ledger.py tests/test_harness_v2_ledger_store.py tests/test_harness_v2_knowledge_invariants.py tests/test_harness_v2_evidence_adapter.py tests/test_harness_v2_knowledge_tables.py tests/test_harness_v2_ledger_repository.py tests/test_harness_v2_chat_ledger.py
```

> `test_harness_v2_ledger_repository.py` 与 `test_harness_v2_chat_ledger.py` 在工作区中已存在（并行切片产物），本刀按委派要求一并纳入回归；未出现 collection 错误。

原样输出：

```text
........................................................................ [ 66%]
.....................................                                    [100%]
```

`exit code: 0`

同样因 `-qq` 无汇总行；去掉多余的 `-q` 重跑同一组文件：

```text
........................................................................ [ 66%]
.....................................                                    [100%]
109 passed in 1.31s
```

`exit code: 0`（**109 passed, 0 failed**）

### 4.1 已授权的跨切片修正（lead 裁决）

**原断言及其缺陷。** H2 第 1 刀的 `backend/tests/test_harness_v2_ledger_store.py` 用

```python
assert NEW_REVISION in script.get_heads()      # NEW_REVISION = 'f1c8e3a5d7b2'
```

来证明「本切片的新 revision 已进入 Alembic 链」。该写法把「新 rev 必须是当前 head」写死：**每新增一条迁移，旧 rev 就不再是 head，这条断言必然误红**。本刀新增 `a7d3f9c1e5b8` 后它已实际失败：

```text
E       AssertionError: assert 'f1c8e3a5d7b2' in ['a7d3f9c1e5b8']
tests\test_harness_v2_ledger_store.py:298: AssertionError
```

若不修正，后续**每一个**迁移切片都会重复误红。这不是迁移代码的问题，而是断言口径与「迁移链会持续增长」这一事实冲突。

**lead 裁决。** 断言必须与「谁是 head」完全脱钩；同时**禁止**用 `get_heads()[0].down_revision == PREVIOUS_REVISION` 之类的写法——它仍然绑定「当前 head 的父节点」，下一刀还会红。

**现有断言（本刀修正后）。**

```python
# 与「谁是 head」脱钩：断言新 rev 存在于迁移链且父节点正确，新增后续迁移不应使本测试失败。
revisions = {revision.revision: revision for revision in script.walk_revisions()}
assert NEW_REVISION in revisions
assert revisions[NEW_REVISION].down_revision == PREVIOUS_REVISION
```

语义：新 revision 只要**存在于迁移链**且 **`down_revision` 指向预期的上一刀**即通过；后续迁移接在它之上、使它不再是 head 时，测试仍绿。该文件其余断言（`importlib` 加载迁移、`module.revision`、`module.down_revision`、`upgrade`/`downgrade` 可调用、`script.get_revision(NEW_REVISION)`）全部保留。

**同口径预防性加固。** `backend/tests/test_harness_v2_knowledge_tables.py` 原实现先取 `script.get_heads()`，再沿各 head 回溯求并集；虽未要求「新 rev 是 head」，但仍读取 `heads`。本刀统一改成相同的 `walk_revisions()` 链存在性 + `down_revision` 校验（`NEW_REVISION = 'a7d3f9c1e5b8'`、`PREVIOUS_REVISION = 'f1c8e3a5d7b2'`），两个迁移切片的测试从此共用同一口径。

**性质与边界。** 这是 lead 授权的**必要修正**，不属于本刀新增功能；只改测试断言，**未改**任何迁移文件、`revision` id 或迁移链，也未执行 `alembic upgrade` / `downgrade`。

**后续约定。** 新增迁移时必须把 `down_revision` 指向**当时的唯一 head**，否则会产生两条 head（`alembic heads` 会列出多条；`walk_revisions()` 仍能通过，但链已分叉）。因此每个迁移切片都必须在 `backend/` 下跑一次 `uv run alembic heads`，确认只有一条 head。

### 命令 3（ruff）

```powershell
uv run ruff check tests/test_harness_v2_ledger_store.py tests/test_harness_v2_knowledge_tables.py
```

原样输出：

```text
All checks passed!
```

`exit code: 0`。ruff 只检查本刀改动的两个测试文件（两个文件之外未动）。

### 命令 4（alembic heads）

```powershell
uv run alembic heads
```

原样输出：

```text
a7d3f9c1e5b8 (head)
```

`exit code: 0`。只有一条 head，即本刀新 rev（`f1c8e3a5d7b2` 已成为它的 parent）。

### 命令 5（`git status --short`，只读）

```powershell
git status --short
```

原样输出（在仓库根目录执行）：

```text
 M README.md
 M backend/app/kb/retrieval.py
 M backend/app/models/__init__.py
 M backend/app/services/chat/answer.py
 M backend/app/services/chat/prepare.py
 M backend/app/services/chat/stream.py
 M backend/app/services/chat/types.py
 M docs/00-index.md
 M docs/06-multi-agent.md
?? backend/alembic/versions/a7d3f9c1e5b8_add_knowledge_and_command_tables.py
?? backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py
?? backend/app/harness/
?? backend/app/models/knowledge.py
?? backend/app/models/ledger.py
?? backend/tests/fixtures/
?? backend/tests/test_harness_v2_chat_ledger.py
?? backend/tests/test_harness_v2_contracts.py
?? backend/tests/test_harness_v2_evidence_adapter.py
?? backend/tests/test_harness_v2_knowledge.py
?? backend/tests/test_harness_v2_knowledge_invariants.py
?? backend/tests/test_harness_v2_knowledge_tables.py
?? backend/tests/test_harness_v2_ledger.py
?? backend/tests/test_harness_v2_ledger_repository.py
?? backend/tests/test_harness_v2_ledger_store.py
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
```

`exit code: 0`

范围自证：docs/32 原切片**新增恰好 5 个路径**——`?? backend/alembic/versions/a7d3f9c1e5b8_...py`、`?? backend/app/models/knowledge.py`、`?? backend/tests/test_harness_v2_knowledge_tables.py`、`?? docs/32-...md`，加上 ` M backend/app/models/__init__.py`（只追加）。本次「迁移链断言加固」是 lead 授权的跨切片修正，**只改 3 个文件**：`backend/tests/test_harness_v2_ledger_store.py`（1 处断言 + 1 行中文注释）、`backend/tests/test_harness_v2_knowledge_tables.py`（同口径断言）、`docs/32-...md`（本节记录）；未新增、未删除任何文件，未改任何迁移。其余 ` M` / `??` 都是工作区里**原有**的未提交成果（H0/H1/H2 前序切片与并行切片）：`test_harness_v2_ledger_repository.py`、`test_harness_v2_chat_ledger.py`、`docs/33`、`docs/34` 均非本刀创建；`docs/00-index.md`、`README.md`、`docs/06-multi-agent.md` 的修改同样与本刀无关。全程未 `git add` / `commit` / `stash` / `clean` / `checkout` / `reset`，未删除任何文件。

### 4.2 附加证据：迁移 DDL 离线编译（不连库、不改库）

用 Alembic offline 模式把 `upgrade()` / `downgrade()` 编译成 Postgres DDL，验证语法与对象名（不会执行）：

```powershell
uv run alembic upgrade f1c8e3a5d7b2:head --sql
```

节选（完整输出含 5 张 `CREATE TABLE` + 6 条 `CREATE INDEX` + `UPDATE alembic_version`）：

```text
INFO  [alembic.runtime.migration] Running upgrade f1c8e3a5d7b2 -> a7d3f9c1e5b8, add knowledge and command tables
CREATE TABLE knowledge_snapshots (
    id UUID NOT NULL,
    snapshot_id VARCHAR NOT NULL,
    workspace_id UUID,
    git_head VARCHAR,
    versions JSON NOT NULL,
    stats JSON NOT NULL,
    active BOOLEAN NOT NULL,
    freshness VARCHAR(16) NOT NULL,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_knowledge_snapshots_snapshot_id UNIQUE (snapshot_id)
);
...
UPDATE alembic_version SET version_num='a7d3f9c1e5b8' WHERE alembic_version.version_num = 'f1c8e3a5d7b2';
```

```powershell
uv run alembic downgrade head:f1c8e3a5d7b2 --sql
```

节选（严格逆序：`DROP INDEX` 紧邻对应 `DROP TABLE` 之前）：

```text
DROP INDEX ix_artifacts_kind;
DROP TABLE artifacts;
DROP INDEX ix_command_inbox_session_status;
DROP TABLE command_inbox;
DROP INDEX ix_evidence_packs_query;
DROP INDEX ix_evidence_packs_snapshot;
DROP TABLE evidence_packs;
DROP INDEX ix_query_plans_snapshot;
DROP TABLE query_plans;
DROP INDEX ix_knowledge_snapshots_workspace_active;
DROP TABLE knowledge_snapshots;
UPDATE alembic_version SET version_num='f1c8e3a5d7b2' WHERE alembic_version.version_num = 'a7d3f9c1e5b8';
```

两条命令 `exit code: 0`。这是**编译验证**，不是真实执行；真实库仍是 `f1c8e3a5d7b2`（截至 docs/32 时点；当前库已推进至 `e5b0c9d2a7f1`，见 docs/46）。

补充交叉验证：把 5 张 ORM 表用 `sqlalchemy.schema.CreateTable` / `CreateIndex` 按 Postgres 方言直接编译，得到的 DDL 与上面 `alembic upgrade --sql` 的输出**逐对象一致**（仅缩进/空白差异）——包括列序、`NOT NULL`、`DEFAULT now()`、约束名与索引名。这比测试第 9/10 条的 AST 比对再强一层。

## 5. 测试内容（15 个用例，全部真实 pass、无 skip）

| # | 用例 | 断言点 |
|---|---|---|
| 1 | `test_declared_columns_match_contract` | 5 张表的列名集合与**列序**逐一对齐契约 |
| 2 | `test_unique_constraints_are_named_and_complete` | 5 个具名唯一约束（从 `Table.constraints` 取，逐表恰好 1 个） |
| 3 | `test_every_column_nullability_matches_contract` | 逐列可空性（`snapshot_id` 非空、`git_head` 可空、`result` 可空等全量 41 列） |
| 4 | `test_only_cross_dialect_column_types_are_used` | 精确类型白名单 `type(col.type) in (Uuid, String, Integer, Boolean, JSON, DateTime)` |
| 5 | `test_column_types_lengths_and_timezone_match_contract` | 逐列类型 + `String` 长度（16/32/64）+ `DateTime.timezone is True` |
| 6 | `test_indexes_match_contract` | 6 条索引的名称、列序、`unique=False` |
| 7 | `test_models_package_exports_new_records` | `app.models.__all__` 与属性导出指向同一类（锁住「只追加」生效） |
| 8 | `test_migration_revision_is_chained_and_callable` | `importlib` 加载迁移：`revision` / `down_revision` / `branch_labels`；`upgrade` / `downgrade` 可调用；新 rev 在迁移链上且 parent 正确 |
| 9 | `test_migration_matches_orm_metadata_column_by_column` | **AST 解析** `upgrade()`：表名、列名、类型、长度、可空性、`server_default`、唯一约束名与 ORM metadata 完全相等（含列序） |
| 10 | `test_migration_indexes_match_orm_metadata` | 迁移 `create_index` 与 `Table.indexes` 的名称/表/列/unique 完全相等 |
| 11 | `test_migration_orders_tables_then_their_indexes_and_reverses_on_downgrade` | 5 张表按契约顺序创建；每条索引紧跟所属表；`downgrade()` 恰为 `upgrade()` 的严格逆序 |
| 12 | `test_migration_source_mentions_every_table_and_column` | 迁移正文出现全部表名与列名（字符串级兜底） |
| 13 | `test_rows_roundtrip_through_sqlite` | `sqlite://` + `StaticPool` 只建这 5 张表；各插 1 行、commit、**换 Session 回读**，断言 UUID、JSON（plan/item_refs/derived_from/result）、字符串长度列、时间戳往返 |
| 14 | `test_column_defaults_apply_on_insert` | 列默认值真实生效：`versions/stats={}`、`active=False`、`freshness="fresh"`、`item_refs=[]`、`token_estimate=0`、`kind=""`、`status="pending"`、`derived_from=[]`，可空列回读为 `None` |
| 15 | `test_unique_keys_reject_duplicates` | 5 个唯一键各触发一次 `IntegrityError`（回滚后表内仍只有 1 行，且异常信息含对应列名） |

单独运行本文件的真实结果：

```text
...............                                                          [100%]
```

`exit code: 0`（15 passed；`-rs` 未产生任何 skip 汇总行）。第 9/10 条用 `ast` 解析迁移源码而非字符串匹配，所以列序、可空性、`server_default`、约束名是**结构化比对**；仍属静态校验，未连 Postgres 做 `compare_metadata` / autogenerate 对比（见 §7）。

## 6. 明确未完成 / 已知边界

1. **未执行 `alembic upgrade`**：真实 Postgres 仍是 `f1c8e3a5d7b2`，5 张新表尚未创建；`alembic_version` 未推进。上线前需由后续刀（或 lead 授权的部署动作）真实执行 `upgrade()` 并核对 5 张表。
   - 2026-11-06 更新：该升级已由后续切片经 `database_ready` 完成（`alembic current = e5b0c9d2a7f1`，见 docs/46）。
2. **`downgrade()` 未在真实库演练**：只做了 offline SQL 编译与语句顺序断言。
3. **未接 repository / service 层**：`knowledge_snapshots` / `evidence_packs` / `query_plans` 还没有读写代码；docs/31 里 `prepare.py` 构造的 `EvidencePack` 仍未落库，K7 的「真实写入」继续待办。
4. **`command_inbox` 只有表**：幂等命令的「命中即返回旧结果」逻辑尚未实现。
5. **`artifacts` 只有表**：没有产物登记服务、没有存储后端约定（`storage_ref` 的具体格式未定）。
6. **未建** `run_specs` / `run_nodes`（H4）、`approval_requests` / `workspace_changes` / `assembly_runs`（H3/H4/H5）。
7. **head 断言误红已修复**：上一刀 `test_harness_v2_ledger_store.py:298` 的过时 head 断言已按 lead 授权改成与 head 脱钩的链断言（见 §4.1）；命令 1 为 5 passed、命令 2 为 109 passed，均 **0 failed**。
8. 未提交、未推送；未执行任何 git 写操作。

## 7. 自审

**越界检查**

- 原切片新增/修改恰好 5 个文件；`backend/app/models/__init__.py` 只在 import 区追加 1 条、`__all__` 末尾追加 5 个名字，既有行逐字保留（测试第 7 条锁住导出）。本次「迁移链断言加固」只改 3 个文件（两个测试 + 本文件），未新增文件。
- 未改 `backend/app/models/ledger.py`、`ledger_events` / `projection_snapshots` 及其迁移；未改 `app/harness/*`、业务代码、API、前端、`conftest.py`、`pyproject.toml`、`alembic/env.py`、`docs/25`–`docs/31`、`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`。
- 未建其它表；未写 repository/service；未执行 `alembic upgrade`；未执行 git 写操作；未删除既有文件（本刀中途生成的临时日志 `backend/cmd1.log` 已自行清理，且删前核对了绝对路径）。

**测试真实性**

- 15 条用例全部真实执行、全部 pass，无 `skip` / `xfail` / `pytest.mark.skip`；不使用 `db_session` / `workspace` fixture，不需要 Postgres、网络或 LLM（导入 `app.models` 只注册 metadata，不建连接）。
- `IntegrityError` 是用真实重复插入触发的，不是 mock 断言；往返测试**换 Session 回读**，避免 identity map 直接命中内存对象。

**已知弱校验（如实标注）**

- ORM ↔ 迁移一致性是 **AST 静态比对**（比任务允许的「字符串级」更强），但没有连真实 Postgres 做 `compare_metadata` / autogenerate 对比，因此不能证明 PG 上的实际列类型/默认值与 ORM 完全一致（例如 `JSON` 在 PG 上落成 `json` 而非 `jsonb`，这是刻意的跨方言选择）。
- sqlite 建表通过只证明 DDL 在 sqlite 方言下可执行；`now()` 默认值在 sqlite 上由 SQLAlchemy 编译为 `CURRENT_TIMESTAMP`，与 PG 行为不同但语义等价。
- 索引只验证「存在且列序正确」，未验证真实 PG 上的执行计划。

## 8. 下一步

1. 真实 Postgres 上执行 `alembic upgrade head`，核对 5 张表的列/约束/索引与 ORM 一致；随后演练 `downgrade()`。
   - 2026-11-06 更新：该升级已由后续切片经 `database_ready` 完成（`alembic current = e5b0c9d2a7f1`，见 docs/46）。
2. H2 repository 层：`KnowledgeSnapshotRepository` / `QueryPlanRepository` / `EvidencePackRepository` / `CommandInboxRepository` / `ArtifactRepository`，把 docs/31 的 `EvidencePack` 真正落库并写 `evidence/pack_recorded` 事件（K7）。
3. `command_inbox` 幂等执行器：`submit(command_id, ...)` 命中即返回旧结果。
4. H4：`run_specs` / `run_nodes` 表与 RunEngineCore 一起推进；`approval_requests` / `workspace_changes` / `assembly_runs` 按 Phase 排队。

---

## 原 docs/33 · Harness v2 H2 第 2 刀：Ledger/Projection 持久化 repository 切片

> 状态：本切片完成（真实 Postgres 读写 + 删除后重放重建一致性），**不声称 H2 Phase 完成**；规定的多文件回归命令 2 有 1 个失败来自并行切片新增 Alembic head 导致的外部断言，详见 §4 命令 2 / §5 · 2026-11-05
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md) §6.1 / §6.2 / §6.3 / §9.1 / §9.3、[28 · H1/H2 小步切片](28-harness-v2-h1-h2-slices.md) §6、[29 · H2 持久化切片](29-harness-v2-h2-persistence-slice.md) §5 / §6 / §8

## 1. 定位与边界

docs/29 已把 `ledger_events` / `projection_snapshots` 与 Alembic revision 落到真实 Postgres，但其 §5 明确列出未完成项：

- 未实现事件写入/读取的 repository/service 层；
- 未实现投影删除后从事件重放重建，也未做重建结果与实时增量的一致性校验（docs/25 §9.3「可重建」尚未落地）。

**本刀只补这两项**：新增一个纯持久化适配层 `LedgerStore`，用真实 `AsyncSession` 读写上述两张表，并实现 §9.3 的「删除后可重建 + 重建结果与增量一致」硬门槛。

边界（严格不做）：

- 不接 FastAPI / Router / Service，不写 SSE / `SSECompatAdapter`，不实现 `follow` / `page` HTTP，不实现 `CommandInbox`（另刀）。
- 不改 `backend/app/harness/ledger.py`、`contracts.py`、`app/models/*`、`alembic/*`、业务/API/前端、`tests/conftest.py`、`pyproject.toml`、`docs/25`–`docs/32`。
- 不建新表、不写 migration、不加索引；表结构与 §9.1 / docs/29 保持一致。
- 不声称 H2 Phase 完成，不声称实时增量链路（follow + SSE）已落地。

## 2. 交付物（恰好 3 个新建文件）

| 类型 | 路径 | 内容 |
|---|---|---|
| 新建 | `backend/app/harness/ledger_store.py` | `LedgerStore` 持久化适配层（9 个公开 async 方法 + 3 个模块级私有 helper） |
| 新建 | `backend/tests/test_harness_v2_ledger_repository.py` | 7 个真实 Postgres 用例，唯一 stream_id + 用例内清理 |
| 新建 | `docs/33-harness-v2-ledger-repository.md` | 本文件 |

本刀未修改任何既有文件（§7 有 `git status --short` 全量输出；其中的 `M` / `??` 均为工作区原有或其它并行切片的未提交成果）。

## 3. API 与实现要点

### 3.1 API 清单

| 方法 | 行为 |
|---|---|
| `__init__(session: AsyncSession)` | 注入 session，不持有引擎、不管理生命周期 |
| `async append(event: LedgerEvent) -> LedgerEvent` | 写入 `ledger_events`；校验 `event_id` 全局唯一、同 stream `seq == 当前最大 seq + 1`；返回由持久行重建的 `LedgerEvent` |
| `async page(stream_id, after_seq=0, limit=50) -> list[LedgerEvent]` | `seq > after_seq` 的第一页，按 seq 升序；`after_seq < 0` 或 `limit < 1` 抛 `ValueError`（与 `InMemoryLedger.page` 一致） |
| `async latest_seq(stream_id) -> int` | 当前最大 seq，无事件返回 0 |
| `async window(stream_id) -> list[LedgerEvent]` | 该 stream 全量事件，按 seq 升序 |
| `async put_projection(stream_id, target, *, last_seq, snapshot, schema_version=1) -> None` | 按 `(stream_id, target)` upsert；存在则更新 `last_seq` / `snapshot` / `schema_version` |
| `async get_projection(stream_id, target) -> dict \| None` | 返回 `{"last_seq", "schema_version", "snapshot"}` 或 `None` |
| `async delete_projection(stream_id, target) -> None` | 删除该 projection 快照行，不存在时为空操作 |
| `async rebuild_projection(stream_id, target, registry) -> dict` | 全量重放 `registry.replay(target, window)`，删除旧快照并写入新快照，返回新快照 dict |
| `async verify_projection_consistency(stream_id, target, registry) -> bool` | 重放结果与已存快照一致且 `last_seq == head_seq` 时返回 True |

模块级私有 helper：`_to_event(record)`（持久行 → H0 合同）、`_ensure_aware(value)`（UTC 补齐）、`_json_normalized(value)`（JSON 规范化比较）。

### 3.2 关键实现取舍

**事务边界。** 所有方法都不 commit（`rebuild_projection` / `put_projection` 也一样），由调用方控制事务。`SessionLocal` 关闭了 `autoflush`，若写后不 flush，同一 session 内的后续 `select(max(seq))` / `select(projection)` 看不到刚写的行——`append` 与 `put_projection` 因此显式 `await session.flush()`（只 flush，不提交）。测试里为了证明「跨请求可见」显式 `await db_session.commit()`。

**`append` 的校验顺序与错误翻译。** 先查 `event_id` 是否存在（`select(LedgerEventRecord.id) ... limit(1)`），命中抛 `LedgerSequenceError("duplicate event_id: ...")`；再用 `select(func.max(LedgerEventRecord.seq)).where(stream_id == ...)` 取最大 seq，要求 `event.seq == max + 1`，否则抛 `LedgerSequenceError("seq gap for ...: expected N, got M")`（措辞与 `InMemoryLedger` 对齐）。写入包在 `session.begin_nested()` 保存点内；若并发写入撞上 `uq_ledger_events_event_id` / `uq_ledger_events_stream_seq`，`IntegrityError` 被翻译成 `LedgerSequenceError`，保存点回滚不破坏调用方外层事务（预查覆盖常规路径，保存点只兜并发竞态）。

**`put_projection` 的 upsert。** 先 `select` 现有行：不存在则 `add` 新行，存在则改三个字段；随后 `flush` 保证同一 session 内再次 `put` / `get` 看到最新值。并发写同一 `(stream_id, target)` 不在本切片重试，需调用方按 stream 序列化——单写者约定与 docs/25 §6.3「Host 拥有 mutation 顺序」一致。

**`rebuild_projection` 的顺序。** 先 `registry.replay(target, window)`，成功后才 `delete_projection` + `put_projection`。这样未知 target（`ProjectionRegistry.replay` 抛 `KeyError`）或 fold 异常时旧快照不会被删掉；成功路径与「删除后重放重建」等价。`last_seq` 取 `events[-1].seq`，空 stream 为 0。

**`verify_projection_consistency`。** 读取已存快照，重放全量事件，先比对 `last_seq == head_seq`，再用 `_json_normalized`（`json.dumps(..., sort_keys=True, default=str)`）比对快照。规范化是为了吸收 JSON 往返的无害差异（例如 fold 产出 tuple、落库后读回 list）；对于 chat fold 这类纯 JSON 结构，等价于直接 `==`。

**`_to_event` 的字段与时间。** 持久行的 14 个 H0 字段一一还原；`created_at` 使用记录值（写入时显式写入，而非依赖 server default），asyncpg 返回 tz-aware，naive 值按 UTC 补齐。行上的 `schema_version` 属于持久化兼容字段，H0 合同无此字段，不进入重建结果。

**类型红线未触碰。** 没有新增数据库类型 / JSONB / ARRAY / VECTOR；SQL 全为 SQLAlchemy 2.0 风格（`select` / `func` / `await session.execute|scalar|scalars`），没有 legacy `Query`。

### 3.3 测试设计（7 个真实 PG 用例）

`tests/test_harness_v2_ledger_repository.py` 使用 `db_session` 夹具（真实 Postgres），模块级 `pytestmark = pytest.mark.asyncio(loop_scope="session")` 与夹具 loop 作用域对齐。每个用例通过 `stream_id` 夹具拿到唯一 `stream-<uuid4>`，`finally` 中按该 stream 删除两张表的行并 commit。

| # | 用例 | 覆盖 |
|---|---|---|
| 1 | `test_append_writes_contiguous_seq_and_pages` | 顺序 append seq=1..3；`latest_seq()==3`；`page(after_seq=1)` 返回 seq 2,3；`limit` 生效；`after_seq` 超过 head 返回空；表内恰好 3 行 |
| 2 | `test_append_rejects_seq_gap_and_duplicate_event_id` | 空 stream 直接 append seq=3 抛 `LedgerSequenceError("seq gap")` 且不落行；重复 `event_id`（seq 合法）抛 `duplicate event_id`；失败后事务仍可用，后续合法 append 成功 |
| 3 | `test_window_roundtrips_all_h0_fields` | `window` 返回全部 3 条且 seq 升序；逐字段比较 `model_dump(mode="json")`（含嵌套 dict/list/None/bool 的 payload、`causation_id` / `correlation_id`）；`created_at` 统一 `astimezone(UTC)` 后相等 |
| 4 | `test_put_projection_roundtrip_and_upsert` | 未写入时 `get_projection() is None`；put 后往返值完全相等（含嵌套快照）；重复 put 是 upsert——只有 1 行、`last_seq` / `schema_version` / `snapshot` 更新 |
| 5 | `test_rebuild_projection_matches_full_replay` | 先 append 3 条事件，put 一份错误快照；`verify_projection_consistency` 为 False；`rebuild_projection` 返回值 == `registry.replay(target, window)`，落库快照 == 重放结果且 `last_seq == 3`，仍只有 1 行；重建后 `verify_projection_consistency` 为 True |
| 6 | `test_delete_projection_removes_row` | put 后可见；`delete_projection` 后 `get_projection` 为 None 且行数为 0；再次删除（不存在）为空操作 |
| 7 | `test_rebuild_unknown_target_keeps_old_snapshot` | 未知 target 时 `rebuild_projection` 抛 `KeyError("unknown projection target")`，旧快照（`last_seq` / `snapshot`）原样保留且仍只有 1 行——锁定「先重放、后删除」的顺序保证 |

## 4. 验证（原样输出与 exit code）

环境：Windows + `pwsh`，工作目录 `backend/`。裸 `uv run` 在本沙箱默认缓存目录会报 `os error 5`，按 docs/26 / docs/28 / docs/29 的既有做法把 `UV_CACHE_DIR` 指向仓库外临时目录；`pwsh` 每次调用都是新进程，所以每条命令都在同一条命令里先设置环境变量。实际前置：

```powershell
$env:UV_CACHE_DIR = "C:\Users\lyf0se\AppData\Local\Temp\codehive-r1-store-uv-cache"
```

### 命令 1（本刀新测试，带 `-rs`）

```powershell
uv run pytest -q tests/test_harness_v2_ledger_repository.py -rs
```

原样输出：

```text
.......                                                                  [100%]
```

`exit code: 0`

7 个用例全部通过；`-rs` 未打印任何 `SKIPPED` / skip reason 行，**本环境真实 Postgres 可用，无 skip**。`pyproject.toml` 的 `addopts = "-q"` 叠加命令行 `-q` 后为 `-qq`，因此只有进度点、没有 `7 passed` 汇总行；逐用例明细可由 dots 数（7）与 §3.3 的 7 个用例一一对应。`db_session` 夹具走 `database_ready` → `init_db()` → Alembic `upgrade head`，本轮未触发 `pytest.skip`。

### 命令 2（7 个 harness v2 聚焦文件回归）

```powershell
uv run pytest -q tests/test_harness_v2_contracts.py tests/test_harness_v2_knowledge.py tests/test_harness_v2_ledger.py tests/test_harness_v2_ledger_store.py tests/test_harness_v2_knowledge_invariants.py tests/test_harness_v2_evidence_adapter.py tests/test_harness_v2_ledger_repository.py
```

原样输出（**本轮 1 failed，失败不在本刀文件内**，原因见下；以下为记录时点的真实输出，若后续切片修复 head 断言，该命令应恢复全绿）：

```text
.......................................F................................ [ 83%]
..............                                                           [100%]
================================== FAILURES ===================================
__________________ test_alembic_revision_chain_and_callables __________________

    def test_alembic_revision_chain_and_callables() -> None:
        revision_path = VERSIONS_DIR / f"{NEW_REVISION}_add_ledger_persistence.py"
        assert revision_path.is_file()

        spec = importlib.util.spec_from_file_location("h2_ledger_revision", revision_path)
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        assert module.revision == NEW_REVISION
        assert isinstance(module.revision, str) and module.revision
        assert module.down_revision == PREVIOUS_REVISION
        assert callable(module.upgrade)
        assert callable(module.downgrade)

        config = Config(str(BACKEND_DIR / "alembic.ini"))
        config.set_main_option("script_location", str(BACKEND_DIR / "alembic"))
        script = ScriptDirectory.from_config(config)
>       assert NEW_REVISION in script.get_heads()
E       AssertionError: assert 'f1c8e3a5d7b2' in ['a7d3f9c1e5b8']
E        +  where ['a7d3f9c1e5b8'] = get_heads()
E        +    where get_heads = <alembic.script.base.ScriptDirectory object at 0x0000024BEDD41880>.get_heads

tests\test_harness_v2_ledger_store.py:298: AssertionError
=========================== short test summary info ===========================
FAILED tests/test_harness_v2_ledger_store.py::test_alembic_revision_chain_and_callables
```

`exit code: 1`

**失败归因（如实记录）**：本轮执行期间，另一并行切片新增了 `backend/alembic/versions/a7d3f9c1e5b8_add_knowledge_and_command_tables.py`（`down_revision = 'f1c8e3a5d7b2'`，文件时间 23:04），使 `f1c8e3a5d7b2` 不再是唯一 head。`backend/tests/test_harness_v2_ledger_store.py::test_alembic_revision_chain_and_callables` 的 `NEW_REVISION in script.get_heads()` 断言因此失败。该文件属于 docs/29 切片，**不在本刀 3 个交付物白名单内，本刀未修改它**；本刀新增的 `ledger_store.py` 与 7 个新用例均不涉及 Alembic head 断言，失败与它们无关（对照验证见 §4.1）。此冲突已同步 lead，需由新增迁移的切片更新其 head 断言。

### 4.1 对照验证（排除受新 Alembic head 影响的外部用例）

为证明本刀文件不引入回归，去掉 `test_harness_v2_ledger_store.py`（其 5 个用例中仅上述 head 断言失败，其余 4 个仍通过）后重跑其余 6 个文件：

```powershell
uv run pytest -q tests/test_harness_v2_contracts.py tests/test_harness_v2_knowledge.py tests/test_harness_v2_ledger.py tests/test_harness_v2_knowledge_invariants.py tests/test_harness_v2_evidence_adapter.py tests/test_harness_v2_ledger_repository.py
```

原样输出：

```text
........................................................................ [ 88%]
.........                                                                [100%]
```

`exit code: 0`

72 + 9 = 81 个用例全部通过，即「既有 74 个（35 + 26 + 13，不含 ledger_store 的 5 个）+ 本刀 7 个」。

### 命令 3（ruff，仅本刀两个 `.py`）

```powershell
uv run ruff check app/harness/ledger_store.py tests/test_harness_v2_ledger_repository.py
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
 M backend/app/models/__init__.py
 M backend/app/services/chat/answer.py
 M backend/app/services/chat/prepare.py
 M backend/app/services/chat/stream.py
 M backend/app/services/chat/types.py
 M docs/00-index.md
 M docs/06-multi-agent.md
?? backend/alembic/versions/a7d3f9c1e5b8_add_knowledge_and_command_tables.py
?? backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py
?? backend/app/harness/
?? backend/app/models/knowledge.py
?? backend/app/models/ledger.py
?? backend/tests/fixtures/
?? backend/tests/test_harness_v2_contracts.py
?? backend/tests/test_harness_v2_evidence_adapter.py
?? backend/tests/test_harness_v2_knowledge.py
?? backend/tests/test_harness_v2_knowledge_invariants.py
?? backend/tests/test_harness_v2_knowledge_tables.py
?? backend/tests/test_harness_v2_ledger.py
?? backend/tests/test_harness_v2_ledger_repository.py
?? backend/tests/test_harness_v2_ledger_store.py
?? docs/25-codehive-harness-v2.md
?? docs/26-harness-v2-h0-contract-freeze.md
?? docs/27-harness-v2-d07-adr-proposal.md
?? docs/28-harness-v2-h1-h2-slices.md
?? docs/29-harness-v2-h2-persistence-slice.md
?? docs/30-harness-v2-h1-invariants-slice.md
?? docs/31-harness-v2-h1-evidence-adapter-slice.md
?? docs/33-harness-v2-ledger-repository.md
```

`exit code: 0`

本刀新增的 3 个文件对应：`backend/app/harness/ledger_store.py`（显示为未跟踪目录 `backend/app/harness/` 的一分子）、`backend/tests/test_harness_v2_ledger_repository.py`、`docs/33-harness-v2-ledger-repository.md`。其余 `M` / `??` 均为工作区**原有**或其它并行切片的未提交成果，本刀未改动。全程只执行只读的 `git status --short`，未执行任何 git 写操作。

### 4.2 测试数据清理核对（附加只读检查，不属规定的 4 条命令）

用例结束时按唯一 `stream_id` 删除该 stream 的事件与投影行并 commit。测试跑完后用一次性脚本（放在仓库外 `%TEMP%`，未在仓库内落盘）统计：

```text
leftover_events=0 leftover_projections=0
```

`exit code: 0`，即开发库中没有残留的测试 stream 行。

## 5. 明确未完成

- 未实现 `follow` / `page` HTTP、`SSECompatAdapter`、`CommandInbox`；未接任何 API/Router/Service；未改 `backend/app/api/`、`backend/app/services/`、`backend/app/agents/`、前端。
- 未改 `backend/app/harness/` 下任何**已有**文件（`ledger.py` / `contracts.py` / `knowledge*.py` 保持已验收状态），本刀只新增 `ledger_store.py`。
- 未改 `app/models/*`、`alembic/*`、`tests/conftest.py`、`pyproject.toml`、`docs/25`–`docs/32`。
- 未实现「实时增量 + 持久化快照」双写链路：本刀只证明「删除快照后全量重放可重建且与期望一致」；实时增量写入由后续 projector 切片负责，未声称已覆盖 §6.2 全部 8 个 projection。
- `LedgerStore` 未接事务重试 / 并发冲突重试；`put_projection` 的并发写依赖调用方按 stream 序列化。
- 未建 docs/25 §9.1 的其它表（`command_inbox` / `run_specs` / `run_nodes` / `artifacts` / `approval_requests` / `evidence_packs` / `knowledge_snapshots` / `workspace_changes` / `assembly_runs`）。
- 未演练 Alembic `downgrade()`（docs/29 已列为下一步）。
- **跨切片已知失败（非本刀引入）**：并行切片新增 `a7d3f9c1e5b8_add_knowledge_and_command_tables.py` 后，已验收的 `backend/tests/test_harness_v2_ledger_store.py::test_alembic_revision_chain_and_callables` 的 `f1c8e3a5d7b2 in script.get_heads()` 断言失败（见 §4 命令 2）。该文件不属本刀白名单，本刀未修改，已同步 lead；需由新增迁移的切片更新 head 断言或调整链（已由 docs/32 §4.1 授权修复闭环）。本刀 7 个新用例与对照的 81 个用例均通过（§4.1）。
- H3 ToolPipeline / 持久审批、H4 RunEngineCore、H5 UI projection 均未开始。
- 未提交、未推送；未执行任何 git 写操作。

## 6. 下一步

按 docs/28 §6 / docs/29 §6：本刀补齐 repository 层后，下一步是 `follow/page` 与 `SSECompatAdapter`（先只读、再接线），随后把 `LedgerStore` 接入业务写入路径（会话 / Run 的事件生产），并补 projector 的实时增量写入与 §9.3 的「增量结果 == 全量重放」在真实链路上的对比测试。接入业务前仍需在真实 Postgres 演练 `downgrade()`。

## 7. 工作区范围自证

§4 命令 4 的 `git status --short` 原样输出已列出全部改动。本刀**只新增**以下 3 个文件，未修改任何既有文件：

- `backend/app/harness/ledger_store.py`
- `backend/tests/test_harness_v2_ledger_repository.py`
- `docs/33-harness-v2-ledger-repository.md`

自审结论：

- **真实 DB 写入**：7 个用例全部走 `db_session`（真实 Postgres，`database_ready` 已执行 `init_db()` / `upgrade head`），没有 mock、没有 sqlite 替代、没有恒真断言。
- **测试数据清理**：每个用例使用 `f"stream-{uuid4().hex}"` 唯一 stream_id，`stream_id` 夹具在 `finally` 中删除该 stream 的 `ledger_events` 与 `projection_snapshots` 行并 commit；§4.2 核对残留为 0。
- **未越界**：没有 git 写操作、没有删除任何已有文件、没有清理工作区、没有改 §1 边界外的文件；`UV_CACHE_DIR` 指向仓库外临时目录，未在仓库内产生缓存文件。并行切片的新迁移导致 `test_harness_v2_ledger_store.py` head 断言失败一事已如实记录（§4 命令 2、§5），本刀未代改他人文件。

---

## 原 docs/34 · Harness v2 H2 第 3 刀：CommandInbox 幂等 + Chat 事件投影服务

> 状态：本切片完成（`command_inbox` 真实 Postgres 幂等读写 + 一轮问答 2 条 session 事件 + `chat` 投影重建一致性），**不声称 H2 Phase 完成**；`follow` / `page`、`SSECompatAdapter` 与 `/chat` 业务接线属于后续切片 · 2026-11-05
> 上游：[25 · Harness v2 总体设计](25-codehive-harness-v2.md) §6.1（统一事件真源）、§6.2（投影表）、§9.1（`command_inbox` 定义）、§12 H2（Evidence Ledger 与 Projection Registry）；[28 · H1/H2 小步切片](28-harness-v2-h1-h2-slices.md) §6；[29 · H2 持久化切片](29-harness-v2-h2-persistence-slice.md)；[33 · Ledger/Projection repository 切片](33-harness-v2-ledger-repository.md)

## 1. 定位与边界

docs/25 §12 H2 的主链路是 `command → event → projection → SSECompatAdapter`。docs/29 已建 `ledger_events` / `projection_snapshots` / `command_inbox` 等表，docs/33 已补 `LedgerStore`（事件与投影的持久化 repository）。本刀补中间两块**纯服务层**：

1. `CommandInboxStore`：`command_inbox` 的幂等登记与状态流转（同一 `command_id` 重投递不得二次执行）；
2. `ChatLedgerService` + `chat_turn_events`：把一轮问答落成 2 条 session 事件，并把 `chat` 投影刷新到当前 head；投影删除后可从事件全量重放重建（docs/25 §9.3 硬门槛）。

边界（严格不做）：

- 不接 FastAPI / Router / Service，不写 SSE / `SSECompatAdapter`，不实现 `follow` / `page` HTTP，不把本模块接进 `/chat` 业务写入路径（下一刀）。
- 不改 `backend/app/models/*`（`CommandInboxRecord` 已存在）、`alembic/*`、`backend/app/services/*`、`api/*`、`agents/*`、前端。
- 不改 `backend/app/harness/` 下任何**已有**文件（`ledger.py` / `ledger_store.py` / `contracts.py` / `knowledge*.py` 保持已验收状态），只新增 `command_inbox.py` / `chat_ledger.py`。
- 不改 `tests/conftest.py`、`pyproject.toml`、`docs/25`–`docs/33`、`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`；不读、不碰并行切片正在写的 `docs/32`。
- 不声称 H2 Phase 完成，不声称实时 follow / SSE 链路已落地。

## 2. 交付物（恰好 4 个新建文件）

| 类型 | 路径 | 内容 |
|---|---|---|
| 新建 | `backend/app/harness/command_inbox.py` | `CommandInboxStore`（4 个公开 async 方法 + 1 个模块级 helper） |
| 新建 | `backend/app/harness/chat_ledger.py` | `chat_turn_events` / `chat_projection_target` / `ChatLedgerService` / `evidence_event` 转发 |
| 新建 | `backend/tests/test_harness_v2_chat_ledger.py` | 8 个真实 Postgres 用例，唯一 `session_id` + 用例内清理三张表 |
| 新建 | `docs/34-harness-v2-command-inbox-and-chat-ledger.md` | 本文件 |

本刀未修改任何既有文件（§4 命令 4 的 `git status --short` 有全量输出；其中的 `M` / `??` 均为工作区原有或其它并行切片的未提交成果）。

## 3. API 与实现要点

### 3.1 `command_inbox.py`

| 方法 | 行为 |
|---|---|
| `__init__(session: AsyncSession)` | 注入 session，不持有引擎、不管理生命周期 |
| `async submit(command_id, session_id, *, kind="", payload=None) -> str` | 幂等登记：已存在返回既有 `status` 且不新建；不存在插入 `status="pending"` 并返回 `"pending"` |
| `async get(command_id) -> dict \| None` | 返回 `{"command_id","session_id","kind","status","result"}` 或 `None` |
| `async mark(command_id, status, *, result=None) -> None` | 更新 `status`；`result` 非 None 时整体替换；命令不存在抛 `KeyError` |
| `async list_pending(session_id, *, limit=50) -> list[dict]` | 该 session 下 `status="pending"` 的行，按 `created_at` 升序（同值以 `id` 兜底），视图同 `get`；`limit < 1` 抛 `ValueError` |

模块级 helper：`_to_dict(record)` 把持久行还原成统一视图；常量 `PENDING = "pending"`。

**幂等的两段式实现。** 常规路径先按 `command_id` 查一次，命中直接返回既有 `status`（不新建、不覆盖 payload）。插入包在 `session.begin_nested()` 保存点内：并发重投递在预检之后、插入之前插队时，数据库唯一约束 `uq_command_inbox_command_id` 会让 flush 抛 `IntegrityError`；此时保存点回滚（不破坏调用方外层事务），再读一次既有行返回其 status。若回读仍为空（不是并发重投递导致的冲突），原样 `raise`，不吞异常。

**`payload` 的落点（读模型后的决定）。** `CommandInboxRecord` 的列是 `command_id / session_id / kind / status / result`，**没有独立 `payload` 列**；本刀不改模型，因此 `submit(payload=...)` 把 payload 暂存为 `result={"payload": {...}}`，由 `get` / `list_pending` 原样带出。`mark(..., result=...)` 提供新结果时整体替换 `result`；`mark(..., result=None)` 只改状态、保留既有 `result`，避免命令尚未产出结果时抹掉 submit 阶段暂存的 payload。该取舍已写进模块与 `submit` 的 docstring。

**事务约定。** 所有方法都不 commit；`SessionLocal` 关闭了 autoflush，写方法内部显式 `await session.flush()`，保证同一 session 内随后 `select` 能看到刚写的行。测试里为证明跨事务可见性显式 `await db_session.commit()`。

**`list_pending` 的确定性。** `created_at` 来自 `server_default=func.now()`，同一事务内多行会得到同一时间戳；因此排序追加 `id` 作为 tie-break，保证同一 session 内结果稳定。

### 3.2 `chat_ledger.py`

| 名称 | 行为 |
|---|---|
| `CHAT_TARGET = "chat"` | 与 `chat_snapshot_fold` 注册名对齐的常量 |
| `chat_projection_target() -> str` | 返回 `"chat"` |
| `chat_turn_events(...) -> list[LedgerEvent]` | 构造一轮问答的 2 条 `StreamKind.SESSION` 事件（纯函数，不写库） |
| `ChatLedgerService(store, registry)` | 薄服务：写事件 + 全量重放刷新 `chat` 投影；构造时若 registry 未注册 `chat` 则用公共 `chat_snapshot_fold` 补注册 |
| `async record_turn(...) -> {"last_seq", "event_ids"}` | 续写 2 条事件并把投影刷新到当前 head |
| `async rebuild(session_id) -> dict` | 转发 `store.rebuild_projection(session_id, "chat", registry)` |
| `evidence_event(pack, plan, *, model="", index_version="")` | 只转发 `build_evidence_ledger_entry`（K7），不重复实现证据事件组装 |

**事件形状。** 两条事件 `seq` 分别为 `seq_start` / `seq_start + 1`，`event_id` 默认 `f"{session_id}:{seq}"`（可由 `user_event_id` / `assistant_event_id` 覆盖）；`stream_id=session_id`、`stream_kind=SESSION`、`workspace_id` / `snapshot_id` / `policy_id` 由参数透传，`model_visible=True`；`payload` 只放 `{"text": question}` / `{"text": answer}` 这类轻量字段，不塞 EvidencePack 等大对象（docs/25 §6.1：大对象走 `artifact_id + hash` 引用）。一轮问答的两条事件共享同一个 `created_at`（传入值或当前 UTC）。

**为什么投影用全量重放。** `record_turn` 在 append 后执行 `registry.replay("chat", await store.window(session_id))`，再 `put_projection`。这保证「实时写入」与「删除后重建」走的是同一套 fold + 同一段事件，**按构造**满足 docs/25 §9.3 的一致性要求，不维护第二套增量 fold。代价是每轮 O(N) 重放；后续 projector 切片若改增量，必须补「增量结果 == 全量重放」的对比测试。

**序号续写与单写者。** `record_turn` 从 `store.latest_seq(session_id) + 1` 取起点；同一 session 的并发 turn 未做重试/加锁，需调用方按 stream 序列化（与 docs/25 §6.3「Host 拥有 mutation 顺序」、docs/33 的 `put_projection` 单写者约定一致）。

### 3.3 测试设计（8 个真实 PG 用例）

`tests/test_harness_v2_chat_ledger.py` 使用 `db_session` 夹具（真实 Postgres），模块级 `pytestmark = pytest.mark.asyncio(loop_scope="session")` 与夹具 loop 作用域对齐。每个用例通过 `session_id` 夹具拿到唯一 `session-<uuid4>`；`finally` 中按该 `session_id` 删除 `ledger_events` / `projection_snapshots` / `command_inbox` 三张表的行并 commit（用例创建的 `command_inbox` 行都以同一 `session_id` 登记，一把清理即可全覆盖）。

| # | 用例 | 覆盖 |
|---|---|---|
| 1 | `test_submit_is_idempotent_and_get_reads_back` | 同 `command_id` 连提两次只 1 行、第二次返回既有 status 且 payload 不被覆盖；`get` 五字段往返、未知 id 返回 None；`mark` 完成后再重投递返回 `"completed"` 而非重置 |
| 2 | `test_submit_recovers_from_integrity_error_race` | 用 monkeypatch 让第一次预检返回 None，强制走「插入撞唯一约束 → 保存点回滚 → 回读既有行」分支；验证只 1 行、session 事务仍可继续 commit（同一 session 内模拟竞态，**不是**双连接真并发压测） |
| 3 | `test_mark_and_list_pending` | `mark` 更新 status/result；`list_pending` 只返回 2 条 pending 且按 `created_at` 升序、`limit` 生效、`limit=0` 抛 `ValueError`；未知命令 `mark` 抛 `KeyError` |
| 4 | `test_chat_turn_events_shape` | 2 条事件 `LedgerEvent.model_validate` 回环通过；seq 3/4 连续；`event_id` 默认与覆盖；actor/type/stream_kind/model_visible/snapshot/policy/created_at 正确；`chat_projection_target()=="chat"`；`seq_start=0` 抛 `ValueError` |
| 5 | `test_record_turn_writes_events_and_chat_projection` | 空 registry 自动注册 `chat`；`window` 正好 2 条；`get_projection` 的 `last_seq==2` 且 `snapshot["messages"]` 为 2 条、type/text 正确 |
| 6 | `test_record_turn_continues_seq_across_turns` | 第二次 turn 续写 3/4，`last_seq==4`、messages 4 条；`verify_projection_consistency` 为 True |
| 7 | `test_rebuild_matches_projection_after_delete` | 两轮后删除投影行（确认为 None），`service.rebuild` 后 `last_seq` / `snapshot` 与删除前逐字段相等，返回值 == 落库快照，`verify_projection_consistency` 为 True |
| 8 | `test_ledger_store_rejects_seq_gap_and_duplicate_event_id` | 空 stream 直接 append seq=3 抛 `LedgerSequenceError("seq gap")` 且不落行；重复 `event_id`（seq 合法）抛 `duplicate event_id`；失败后事务未被污染（复用已验收的 `LedgerStore` 行为） |

## 4. 验证（原样输出与 exit code）

环境：Windows + `pwsh`，工作目录 `backend/`。裸 `uv run` 在本沙箱默认缓存目录会报 `os error 5`，按 docs/26 / docs/28 / docs/29 / docs/33 的既有做法把 `UV_CACHE_DIR` 指向仓库外临时目录；`pwsh` 每次调用都是新进程，所以每条命令都在同一条命令里先设置环境变量。实际前置：

```powershell
$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r1-cmd-uv-cache'
```

### 命令 1（本刀新测试，带 `-rs`）

```powershell
uv run pytest -q tests/test_harness_v2_chat_ledger.py -rs
```

原样输出：

```text
........                                                                 [100%]
```

`exit code: 0`

8 个用例全部通过；`-rs` 未打印任何 `SKIPPED` / skip reason 行，**本环境真实 Postgres 可用，无 skip**。`pyproject.toml` 的 `addopts = "-q"` 叠加命令行 `-q` 后为 `-qq`，因此只有进度点、没有 `8 passed` 汇总行；逐用例明细由 dots 数（8）与 §3.3 的 8 个用例一一对应。`db_session` 夹具走 `database_ready` → `init_db()` → Alembic `upgrade head`，本轮未触发 `pytest.skip`。

### 命令 2（三文件聚焦回归）

```powershell
uv run pytest -q tests/test_harness_v2_ledger_repository.py tests/test_harness_v2_chat_ledger.py tests/test_harness_v2_ledger.py
```

原样输出：

```text
....................                                                     [100%]
```

`exit code: 0`

20 个用例 = docs/33 的 7 个 repository 用例 + 本刀 8 个新用例 + docs/25 阶段既有 `test_harness_v2_ledger.py` 的 5 个纯内存用例，全部通过。

### 命令 3（ruff，仅本刀两个 `.py` 与测试文件）

```powershell
uv run ruff check app/harness/command_inbox.py app/harness/chat_ledger.py tests/test_harness_v2_chat_ledger.py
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
 M backend/app/models/__init__.py
 M backend/app/services/chat/answer.py
 M backend/app/services/chat/prepare.py
 M backend/app/services/chat/stream.py
 M backend/app/services/chat/types.py
 M docs/00-index.md
 M docs/06-multi-agent.md
?? backend/alembic/versions/a7d3f9c1e5b8_add_knowledge_and_command_tables.py
?? backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py
?? backend/app/harness/
?? backend/app/models/knowledge.py
?? backend/app/models/ledger.py
?? backend/tests/fixtures/
?? backend/tests/test_harness_v2_chat_ledger.py
?? backend/tests/test_harness_v2_contracts.py
?? backend/tests/test_harness_v2_evidence_adapter.py
?? backend/tests/test_harness_v2_knowledge.py
?? backend/tests/test_harness_v2_knowledge_invariants.py
?? backend/tests/test_harness_v2_knowledge_tables.py
?? backend/tests/test_harness_v2_ledger.py
?? backend/tests/test_harness_v2_ledger_repository.py
?? backend/tests/test_harness_v2_ledger_store.py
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
```

`exit code: 0`

本刀新增的 4 个文件对应：`backend/app/harness/command_inbox.py` 与 `backend/app/harness/chat_ledger.py`（显示为未跟踪目录 `backend/app/harness/` 的一分子）、`backend/tests/test_harness_v2_chat_ledger.py`、`docs/34-harness-v2-command-inbox-and-chat-ledger.md`。其余 `M` / `??` 均为工作区**原有**或其它并行切片的未提交成果（含并行切片新建的 `docs/32` 与 `a7d3f9c1e5b8_add_knowledge_and_command_tables.py`，本刀未读写、未改动）。

### 4.1 测试数据清理核对（附加只读检查，不属规定的 4 条命令）

用例结束时按唯一 `session_id` 删除三张表的行并 commit。测试跑完后用一次性脚本（放在仓库外 `%TEMP%`，未在仓库内落盘）统计：

```text
leftover_events=0 leftover_projections=0 leftover_commands=0
```

`exit code: 0`，即开发库中没有本刀测试残留的 `session-%` / `cmd-%` 行。

## 5. 明确未完成

- 未实现 `follow` / `page` HTTP、`SSECompatAdapter`；未接任何 API/Router/Service；未把 `ChatLedgerService` 接进 `/chat` 业务路径，也未让旧 `messages` 表由 projector 写入。
- 未实现 `command/accepted` 事件、command → event 的 `causation_id` / `correlation_id` 自动接线；`CommandInboxStore` 目前只是幂等登记与状态流转，不是完整的 SessionController。
- `ChatLedgerService` 假设单写者：同一 session 的并发 turn 未加锁 / 未重试，`latest_seq + 1` 的竞态会由 `LedgerStore.append` 拒绝（`LedgerSequenceError`），需调用方按 session 序列化。
- 投影目前每轮全量重放（O(N)），未做增量 fold；若后续改增量，必须补「增量结果 == 全量重放」的一致性测试。
- `payload` 因模型无独立列而暂存在 `result={"payload": ...}`；`mark(result=...)` 会整体替换，调用方需自行合并 payload（已在 docstring 说明）。
- `evidence_event` 只是对 `build_evidence_ledger_entry` 的转发，未接 `EvidencePackRecord` / `artifacts` 的真实写入。
- 并发竞态只在同一 session 内用 monkeypatch 模拟预检失败路径，**未做**双连接真并发压测。
- 未建 / 未改 docs/25 §9.1 的其它表；未演练 Alembic `downgrade()`。
- H3 ToolPipeline / 持久审批、H4 RunEngineCore、H5 UI projection 均未开始。
- **未声称 H2 Phase 完成**（docs/25 §12 H2 的退出条件还差 follow/page、断线/gap/generation、v1 SSE 逐字段兼容）。
- 未提交、未推送；未执行任何 git 写操作。

## 6. 下一步

按 docs/25 §12 H2 / docs/28 §6：在本刀之上做 `follow` / `page` 只读接口与 `SSECompatAdapter`（先读后写），再把 `CommandInboxStore` + `ChatLedgerService` 接进 `/chat` 写入路径（command → 2 条事件 → projection），随后补断线 / gap / generation 测试与 v1 SSE 逐字段兼容对照。接入业务前仍需在真实 Postgres 演练 `downgrade()`，并决定投影是否从全量重放改为增量 fold（需保留一致性对比测试）。

## 7. 自审

- **真实 DB 写入**：8 个用例全部走 `db_session`（真实 Postgres，`database_ready` 已执行 `init_db()` / `upgrade head`），写入后显式 `commit` 再读回；没有 mock 数据库、没有 sqlite 替代、没有恒真断言。唯一使用 monkeypatch 的地方是让第一次 `_get_record` 返回 None 以覆盖并发兜底分支，数据库仍是真实 PG。
- **测试数据清理**：每个用例唯一 `session-<uuid4>`，`command_id` 为 `cmd-<uuid4>`；`session_id` 夹具在 `finally` 删除 `ledger_events` / `projection_snapshots` / `command_inbox` 中该 session 的行并 commit；§4.1 只读核对三张表残留均为 0。
- **重建一致性是否真的验到**：验到。§3.3 用例 7 先删除投影行并确认 `get_projection` 为 None，再 `service.rebuild`，逐字段比较删除前后 `last_seq` / `snapshot` 相等，且 `verify_projection_consistency` 为 True；同时用例 6 在实时写入路径上直接验证 `verify_projection_consistency` 为 True，说明「实时全量重放」与「删除后重建」两条路径一致。
- **未越界**：只新建 4 个白名单文件；没有 git 写操作、没有删除任何已有文件、没有清理工作区；没有读 / 碰 `docs/32`；`UV_CACHE_DIR` 指向仓库外临时目录，未在仓库内产生缓存文件。

---

## 附：H0 golden 真实行为补全（Round 9 立节 / Round 10 收口）

> 状态：**5 项全部真实驱动（5/5）；H0 #1「全部 golden fixtures 通过」在下列 stub/结构边界内成立** · 2026-11-06
> 边界：Round 9 新增 3 份行为 fixture；Round 10 新增 2 份结构性 fixture（测试沙箱 / 四臂），只追加/修订本节；未改产品实现、未新建文档。
> 上游：§1（原 docs/26）§2.3 fixture 清单与 §3「仅静态形状」的缺口说明。

### 附.1 背景

§1 §3 原文把 H0 的边界写死为「fork/compact/export、SSE 审批、AgentRun 四臂、测试沙箱、引用校验中，H0 仅以 SSE、preset、策略矩阵与引用契约覆盖静态形状；真实服务端行为 golden 测试留待 H1–H5 对应集成阶段」。Round 9 把其中 **fork/compact/export、SSE 审批、引用校验** 三项从「静态形状」升级为「真实服务端行为 golden」；Round 10 再补齐 **测试沙箱** 与 **AgentRun 四臂** 两项（**结构性** golden）。至此 5 项全部由真实实现驱动：fixture 不再只描述字段名，而是由真实服务函数、真实 SSE 生成器、真实 Postgres、真实 subprocess 与真实四臂调度链逐字段断言。

### 附.2 新增 fixture 清单与冻结来源

| 文件 | 冻结内容 | 真实来源（`文件:行号`） | 消费测试 |
|---|---|---|---|
| `backend/tests/fixtures/harness_v2/fork_compact_export.json` | fork / compact / export 的端点（方法、路径、状态码、响应模型）、请求体可空性、响应字段集合、标题前缀与截断语义、被复制/被重置的消息与会话字段、compact 的 `too_short` 与摘要分支、export 的 md/json 形状与 `Content-Disposition`、错误码 | `backend/app/services/chat/fork.py:18`、`backend/app/services/chat/extras.py:48`、`backend/app/services/chat/extras.py:92`、`backend/app/api/chat.py:137`、`backend/app/api/chat.py:148`、`backend/app/api/chat.py:204`、`backend/app/schemas/chat.py:56`、`backend/app/core/errors.py:36` | `test_fork_route_response_shape_and_state_copy`、`test_fork_route_truncates_through_message_inclusive`、`test_fork_route_errors_match_golden_envelope`、`test_compact_route_too_short_keeps_state`、`test_compact_route_freezes_summary_and_transcript_tail`、`test_compact_route_empty_model_summary_is_502`、`test_export_route_markdown_and_json_shapes`、`test_export_with_goal_line_and_missing_conversation`、`test_routes_match_golden_endpoints` |
| `backend/tests/fixtures/harness_v2/sse_approval_events.json` | SSE 帧格式、`approval` 事件必填字段（`id`/`tool`/`args`/`server`）与 id 形态、三种审批模式下「安全/危险命令」的必问矩阵、拒绝/放行/免审批的事件序列、`approval` 必须早于收尾 `step` 与 `done`、决策协议（`POST .../interactions/{id}`）、超时与「未知/已决策返回 False」、审批前零副作用 | `backend/app/services/chat/stream.py:442`、`backend/app/services/chat/stream.py:457`、`backend/app/services/chat/stream.py:48`、`backend/app/agents/interactions.py:29`、`backend/app/agents/interactions.py:39`、`backend/app/agents/interactions.py:50`、`backend/app/api/chat.py:287`、`backend/app/api/chat.py:37`、`backend/app/harness/sse_compat.py:67`、`backend/app/harness/sse_ingest.py:56` | `test_sse_frame_is_single_line_json`、`test_sse_approval_mode_matrix_matches_golden`、`test_sse_approval_denied_is_fail_closed_without_side_effects`、`test_sse_approval_none_decision_is_also_denied`、`test_sse_approval_approved_runs_command_exactly_once`、`test_sse_approval_skipped_in_full_mode`、`test_interaction_decision_protocol_is_fail_closed`、`test_sse_approval_precedes_done_in_full_stream` |
| `backend/tests/fixtures/harness_v2/citation_verification.json` | `verify_references` 判定矩阵 15 条（索引内/越界/起始行 <1/行数 0/路径缺失/裸文件名/子目录相对路径/重复引用/URL/倒序区间/扩展名白名单/工作区回退三态/混合顺序）、`rewrite_citations` 补全矩阵 7 条（唯一后缀、歧义保留、完整路径不动、工作区补全、`./` 前缀、无行号不改、无引用）、可接受/拒绝路径形态与行号边界规则 | `backend/app/kb/citations.py:28`、`backend/app/kb/citations.py:57`、`backend/app/kb/citations.py:84`、`backend/app/kb/citations.py:126`、`backend/app/kb/citations.py:164`、`backend/app/kb/citations.py:183`、`docs/26-harness-v2-slices-h0-h2.md:689`（原 docs/30 §K3） | `test_citation_verification_golden_matrix`（15 参数）、`test_citation_rewrite_golden`（7 参数）、`test_citation_verification_against_real_repo_rows` |
| `backend/tests/fixtures/harness_v2/test_sandbox_command_result.json` | **结构性**：`CommandResult` 字段顺序与类型（`returncode:int`/`stdout:str`/`stderr:str`/`duration_s:float`/`enforcement:Enforcement`/`timed_out:bool`）、`ok` 派生属性、`Enforcement` 三值枚举、`SubprocessSandbox` 的 `name` 与 `availability`（`full=false`/`partial=true`/`enforcement=partial`）、成功与超时两条真实执行路径的判定值（超时 `timed_out=true` + `returncode=-1` + `stderr` 兜底文案） | `backend/app/harness/contracts.py:83`、`backend/app/harness/sandbox.py:121`、`backend/app/harness/sandbox.py:177`、`backend/app/harness/sandbox.py:222`、`backend/app/harness/sandbox.py:312`、`backend/app/harness/sandbox.py:322` | `test_command_result_contract_matches_golden`、`test_subprocess_sandbox_availability_matches_golden`、`test_subprocess_sandbox_success_matches_golden`、`test_subprocess_sandbox_timeout_matches_golden` |
| `backend/tests/fixtures/harness_v2/run_four_arms_structural.json` | **结构性**：四臂（`single`/`direct`/`fixed`/`supervisor`）经 `run_all_arms` 的每臂 `node_count`、`node_ids`（有序）、`status`、`preset`、`compiled`，以及 `compare_arms` 四项 checks（`same_harness_version`/`all_compiled`/`all_settled`/`distinct_spec_hashes`）；显式声明不冻结 `duration_ms`/`spec_hash` | `backend/app/harness/benchmark_arms.py:58`、`backend/app/harness/benchmark_arms.py:86`、`backend/app/harness/benchmark_arms.py:220`、`backend/app/harness/benchmark_arms.py:254`、`backend/app/harness/presets.py:278`、`backend/app/harness/graph_compiler.py:274`、`backend/app/harness/node_providers.py:348` | `test_four_arms_structural_golden_matches_real_run` |

5 份 fixture（3 份行为 + 2 份结构）合计只新增文件、未改任何既有 fixture；字段名与判定值均来自上表实现，而非设计稿转抄。Round 10 首次实跑时，`test_command_result_contract_matches_golden` 立即发现 fixture 漏写了 `Enforcement.NOT_APPLICABLE`（实现有 `full`/`partial`/`not_applicable` 三值），修正的是 fixture 而不是断言——这本身就是「断言由真实实现驱动」的证据。

### 附.3 覆盖矩阵

| H0 项 | 本刀状态 | 真实驱动方式 | 仍缺什么 |
|---|---|---|---|
| fork / compact / export | **已冻结** | 真实 Postgres（`db_session`）；直接调用路由函数 `fork_conversation_route` / `compact_conversation_route` / `export_conversation_route` 与服务函数，逐字段比对 fixture | `purge_archived`、`goal`/`feedback` 未纳入（不属本项三项能力） |
| SSE 审批 | **已冻结** | 真实异步生成器 `_expand_commands_stream` 与 `stream_answer`；在收到 `approval` 后经 `interactions.resolve` 真实回传决定 | 未覆盖 MCP 工具的审批（`server` 非 `skill`）与多命令并行审批 |
| 引用校验 | **已冻结** | `verify_references` + `rewrite_citations` 真实函数；同一矩阵在真实 `files` 行（`IndexJob` + `RepoFile`）上复跑并比对 | `MAX_VERIFY_BYTES`(2MB) 与路径逃逸仅写进规则，未构造超限文件用例 |
| AgentRun 四臂 | **已冻结（结构性）** | 真实驱动 `app.harness.benchmark_arms.run_all_arms`（默认注册表 `build_real_registry`：coder 无索引 fail-closed 降级、tester 只跑无副作用命令），逐字段比对每臂 `node_count` / 有序 `node_ids` / `status` / `preset` / `compiled`；`compare_arms` 四项 checks 全绿。实测表：`single` → 1 节点 `[coder]`、`direct` → 2 节点 `[planner, coder]`、`fixed` → 4 节点 `[planner, coder, tester, reviewer]`、`supervisor` → 3 节点 `[supervisor, worker, reviewer]`，四臂均 `completed`、preset 同名 | 真实 LLM 文本与召回质量（`mrr`/`top1`）不在冻结范围；`duration_ms`/`spec_hash` 每次运行可能不同，不冻结。只证调度层结构可编译/可运行/可区分，**不证质量可比** |
| 测试沙箱 | **已冻结** | 真实 `SubprocessSandbox.run_command`（argv 列表、`shell=False`）：成功路径 `[sys.executable, "-c", "print(1)"]`；超时路径 `sleep(30)` + `timeout_s=0.2`。用 `dataclasses.fields` + `get_type_hints` 对 `CommandResult` 逐字段比对类型，并断言超时映射 `timed_out=true`/`returncode=-1` | `DockerSandbox` 需真实 Docker，本仓环境未覆盖；命令输出内容与 `duration_s` 数值不冻结 |

**结论（上调到 5/5）**：5 项全部由真实实现驱动（3 项行为 golden + 2 项结构性 golden）。H0 #1「全部 golden fixtures 通过」在**明确的 stub/结构边界**内成立：

- 行为项（fork/compact/export、SSE 审批、引用校验）：断言来自真实 PG、真实路由函数、真实 SSE 生成器与真实引用校验函数；但 LLM 摘要文本、`!command` 的 shell 输出仍是测试桩，冻结的是**形状与状态机**，不是模型输出文本；
- 结构项（测试沙箱、AgentRun 四臂）：冻结字段/类型/超时语义与调度层图结构；真实 LLM 文本、召回质量（`mrr`/`top1`）与真实 Docker 行为均**不在冻结范围**，也不被声称。

### 附.4 真实驱动与清理

- **fork / compact / export**：全部走 `db_session`（真实本地 Postgres）；`Conversation` / `Message` 用唯一标题与显式递增 `created_at` 构造，避免同事务 `server_default` 产生相同时间戳导致排序歧义。LLM（compact）与 `!command` 的 shell（SSE）按既有测试手法打桩，它们不是本 fixture 的被测对象；`interactions`、事务、ORM、路由函数、`AppError` 信封均为真实实现。
- **SSE 审批**：`stream_answer` 是真实异步生成器，测试逐事件 `anext`，在 `approval` 事件上用真实 `interactions.resolve` 回传决定；`_expand_commands_stream` 的 `run_command` 被替换为记录调用的桩，用来断言「拒绝/未决策/审批前」调用次数为 0、放行时恰好 1 次。
- **引用校验**：15+7 条矩阵用 `_FakeSession`（照 `tests/test_citations.py` 既有手法，只实现 `execute().all()`）驱动真实 `verify_references`；另有 1 个用例在真实 PG 写入 `IndexJob` + `RepoFile` 后复跑同一矩阵，断言「假 session 与真库结果一致」。
- **测试沙箱（Round 10）**：真实 `SubprocessSandbox` 在本机跑两条命令（成功 `python -c "print(1)"`、超时 `python -c "time.sleep(30)"` + `timeout_s=0.2`）；断言对象是 `CommandResult` 的字段/类型/判定值，不是命令的业务输出。`duration_s` 每次不同，只断言 `>=0`（超时用例另断言 `<30`，证明超时点收敛）。
- **四臂（Round 10）**：真实驱动 `run_all_arms` 一次（默认注册表 = `build_real_registry`；无索引 fail-closed、tester 只跑固定无副作用命令），四臂各自走 `map_agent_mode → build_run_spec → compile_spec → run_graph_with_providers`；`duration_ms`/`spec_hash` 因每次运行不同只做健全性断言，不进入 golden。
- **清理**：每个用例用唯一会话 id，`finally` 中按 id 删除 `messages` / `conversations`；唯一写 ledger 的完整流用例另按 `stream_id`（= 会话 id）与 `event_id LIKE '<id>:%'` 删除 `ledger_events` / `projection_snapshots`，不做全表删除。引用校验的真库用例在 `finally` 删除自己写入的 `files` / `index_jobs` 行。Round 10 的两项不写库（沙箱只跑子进程；四臂不注入 store/session，`recorded=False`），无需清理。

### 附.5 验证命令与真实输出

命令均在 `D:\Develop\Code project\agent_develop\CodeHive\backend` 执行；`$env:UV_CACHE_DIR` 指向仓库外 `%TEMP%\codehive-r120-golden-uv-cache`。

命令 1（新测试）：

```powershell
uv run pytest -o addopts="" -rs tests/test_harness_v2_h0_golden_behavior.py
```

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 41 items

tests\test_harness_v2_h0_golden_behavior.py ............................ [ 68%]
.............                                                            [100%]

============================= 41 passed in 1.31s ==============================
```

`exit code: 0`；汇总行 `41 passed`，无 `SKIPPED` / skip reason 行。

命令 2（回归：新测试 + H0 契约 + chat 契约 + 引用）：

```powershell
uv run pytest -o addopts="" -rs tests/test_harness_v2_h0_golden_behavior.py tests/test_harness_v2_contracts.py tests/test_chat_contract.py tests/test_citations.py
```

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 82 items

tests\test_harness_v2_h0_golden_behavior.py ............................ [ 34%]
.............                                                            [ 50%]
tests\test_harness_v2_contracts.py .....................                 [ 75%]
tests\test_chat_contract.py ......                                       [ 82%]
tests\test_citations.py ..............                                   [100%]

============================= 82 passed in 4.07s ==============================
```

`exit code: 0`；汇总行 `82 passed`，无 skip。

命令 3（ruff 新测试）：

```powershell
uv run ruff check tests/test_harness_v2_h0_golden_behavior.py
```

```text
All checks passed!
```

`exit code: 0`。

命令 4（只读 `git status --short`，原样摘要）：本刀新增路径恰好 4 个——`?? backend/tests/test_harness_v2_h0_golden_behavior.py`、以及 `?? backend/tests/fixtures/` 目录下新增的 3 个 JSON（该目录整体本就是未跟踪目录，`git status` 只显示 `?? backend/tests/fixtures/`）。`backend/tests/test_harness_v2_contracts.py` 与 `docs/26-harness-v2-slices-h0-h2.md` 本已是 `??` 未跟踪文件，内容改动不改变其状态。`git status` 中其余 `M` / `??` 均为工作区**原有**或并行切片的未提交成果；其中 ` M backend/tests/test_chat_contract.py` 的文件时间早于本刀（2026-11-05 23:xx），**非本刀改动**。全程未执行 `git add` / `commit` / `stash` / `clean` / `checkout` / `reset`，未删除任何文件。

### 附.5.1 测试数据清理核对（附加只读检查，不属规定的 4 条命令）

测试跑完后用一次性脚本（放在仓库外 `%TEMP%`，未在仓库内落盘）只读统计：

```text
leftover_conversations=0 orphan_messages=0
```

`exit code: 0`，即开发库里没有本刀用例留下的会话/孤儿消息行（`golden-%`、`分叉 ·%`、`导出会话`、`目标会话`、`修复登录缺陷` 与 `memory-test-%` 均为 0）。

### 附.5.2 Round 10 收口验证（原样输出与 exit code）

命令均在 `D:\Develop\Code project\agent_develop\CodeHive\backend` 执行；`$env:UV_CACHE_DIR` 指向仓库外 `%TEMP%\codehive-r130-h0rest-uv-cache`。

命令 1（H0 golden + H0 契约）：

```powershell
uv run pytest -o addopts="" -rs tests/test_harness_v2_h0_golden_behavior.py tests/test_harness_v2_contracts.py
```

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 67 items

tests\test_harness_v2_h0_golden_behavior.py ............................ [ 41%]
..................                                                       [ 68%]
tests\test_harness_v2_contracts.py .....................                 [100%]

============================= 67 passed in 1.63s ==============================
```

`exit code: 0`；汇总行 `67 passed`，无 `SKIPPED` / skip reason 行。其中 golden 行为文件 46 个用例（Round 9 的 41 + Round 10 的 5），H0 契约 21 个用例。

首次实跑为 `1 failed, 66 passed`，失败点是 fixture 的 `Enforcement` 枚举少了 `not_applicable`（实现为 `full`/`partial`/`not_applicable`）；修正 fixture 后复跑全绿，断言本身未放宽。

命令 2（ruff）：

```powershell
uv run ruff check tests/test_harness_v2_h0_golden_behavior.py tests/test_harness_v2_contracts.py
```

```text
All checks passed!
```

`exit code: 0`。

命令 3（只读 `git status --short`，摘要）：本刀没有新增顶层路径——两份新 fixture 位于本就未跟踪的 `backend/tests/fixtures/` 目录内（`git status` 只显示 `?? backend/tests/fixtures/`）；`backend/tests/test_harness_v2_h0_golden_behavior.py`、`backend/tests/test_harness_v2_contracts.py`、`docs/26-harness-v2-slices-h0-h2.md`、`docs/32-harness-v2-completion-audit.md` 本已是 `??` 未跟踪文件；`README.md`、`docs/00-index.md` 本已是 ` M`。`git status` 中其余 `M` / `??` 均为工作区原有或并行切片的未提交成果。全程未执行 `git add` / `commit` / `stash` / `clean` / `checkout` / `reset`，未删除任何文件。

### 附.6 唯一一处既有测试改动

`backend/tests/test_harness_v2_contracts.py::test_golden_fixture_files_exist` 用 `==` 精确枚举 fixture 文件名。Round 9 新增 3 份后把期望集合从 3 扩到 6；Round 10 再新增 2 份后从 6 扩到 8，仅改集合与注释，其余断言一字未动。保留 `==` 精确集合（而非 `<=` 子集）仍能拦住「意外多出 fixture 却没测试消费」的情况。

### 附.7 自审与明确未完成

- **未改产品实现**：`backend/app/**` 零改动；diff 只有 1 个新测试文件、5 个新 fixture（Round 9 三份 + Round 10 两份）、1 处既有测试断言、以及 docs/26 与 docs/32 的文本。
- **未新建文档**：本节追加在本文件末尾，未创建任何新 doc。
- **未声称超出证据的完成度**：H0 #1 的 5 项已全部由真实实现驱动（见附.3），但 `AgentRun 四臂` 是**结构性** golden、测试沙箱是**执行边界** golden；真实 LLM 文本/质量与 `mrr`/`top1` 不在冻结范围，Docker 行为未覆盖。
- **golden 的可信度边界**：fork/compact/export 的断言来自真实 PG 与真实路由函数，但 LLM 摘要内容与 `!command` 输出被桩替身固定；因此 fixture 冻结的是**形状与状态机**，不是模型输出文本。引用校验在真库与假 session 上一致，但 `MAX_VERIFY_BYTES` 与路径逃逸只做了规则记录、未构造用例。沙箱与四臂的断言分别来自真实 subprocess 与真实调度链，但不冻结 `duration_s`/`duration_ms`/`spec_hash` 等运行期数值。
- **测试数据清理**：见附.4；未做全表删除，也未触碰其它用例/其它切片的数据。
