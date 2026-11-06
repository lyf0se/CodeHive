# 25 · CodeHive Harness v2 总体设计：代码知识库驱动的多智能体协同内核

> 状态：设计提案 v0.1 · 实体切片进度见 docs/26–31（切片合订；终审见 docs/32）（H7 claim 巡检于 2026-11-06 完成：无未实现冒充，A=0）· 2026-11-05  
> 基线：CodeHive `7348571`（`main`，已包含 docs/24）；DSH `8bd07339`；ZCode `a9fe401e`（`v3.17.2`）  
> 定位：面向题目「基于多智能体与代码知识库的软件研发协同智能平台」的 **Harness v2 规范性设计**。  
> 上游：[00 · 索引](00-index.md)、[02 · 系统架构](02-system-architecture.md)、[05 · 代码知识库](05-code-knowledge-base.md)、[06 · 多智能体](06-multi-agent.md)、[07 · 沙箱与测试](07-sandbox-and-testing.md)、[15 · Agent Harness](15-agent-harness.md)、[24 · DSH 整体设计对齐](24-dsh-architecture-alignment.md)  
> 下游：实施阶段需要同步修订 `02 / 03 / 04 / 05 / 06 / 07 / 08 / 15 / 17`，以及评测口径 `09`。本文不作为已完成功能的证明。

## 0. 阅读约定、范围与状态

### 0.1 本文要解决什么

这不是答辩收尾清单，也不是给现有功能打补丁。本文回答一个问题：

> 如果 CodeHive 的题目必须落在「多智能体」与「代码知识库」两个词上，怎样把它们从若干页面、API 和脚本，升级为一套有统一事实模型、统一执行边界、统一证据链、可扩展可回放的 Harness？

当前系统已经有很多功能，但标题里的两个核心仍像“两个模块”：代码知识库负责检索/引用，多智能体负责角色/黑板/Run；二者之间没有强制契约。v2 要把它变成：

```text
代码知识库 = 认知底座：所有 Agent 的世界模型、证据来源、变更影响与引用校验
多智能体   = 执行图：所有计划、检索、编码、测试、评审、审批、落盘都是受控节点
证据日志   = 二者之间的总线：每一步决策都必须绑定快照、证据、策略与结果
```

### 0.2 证据前缀

| 前缀 | 本地路径 | 用途 |
|---|---|---|
| `CH:` | `D:\Develop\Code project\agent_develop\CodeHive` | 当前实现与既有文档 |
| `DSH:` | `D:\Develop\Code project\agent_develop\deepseek-harness` | Session 日志、能力 seam、工具流水线、Host/Client 分层 |
| `ZCODE:` | `C:\Users\lyf0se\.codex\visualizations\2026\11\05\01a1aaa2-b789-73a2-b7eb-9866b7db8176\ZCode` | 类型化工作流、site/instance、journal/replay、权限冻结 |

ZCode 是为本次设计拉取的只读检出，不在 CodeHive 仓库内；升级或删除后本文行号必须重新核对。所有 `仓库内路径:行号` 引用使用本地检出当时的真实行号。

### 0.3 范围与风险

- 本轮只新增/更新文档，不改业务代码、数据库、API、依赖或 `spec/`；不提交、不推送。
- 本文会提出对 `CH:docs/00-index.md:67` 核心决策表的 **待批准修订**，尤其是 D07；未经批准不得直接改 `00` 的决策文本。
- 设计以 Python 3.12 / FastAPI / SQLAlchemy / PostgreSQL+pgvector / React 19 为前提，不引入 Cordis、Typert、pnpm workspace、TypeScript VM、CrewAI 或 LangGraph。
- 最大风险不是技术难点，而是 **把设计写成已实现**。每个 Phase 必须以契约测试和真实命令输出证明，再更新 `17` 与状态表。

### 0.4 与 docs/24 的关系

`CH:docs/24-dsh-architecture-alignment.md:1` 是 DSH 全系统架构的调研与映射，偏“对齐分析”；本文是 CodeHive 的 **规范性目标架构**。冲突时以本文为准，但实施前必须把冲突回写到 `00/02/05/06/07/15`。

## 1. 设计定位：把题目变成系统不变量

### 1.1 一句话定义

**CodeHive Harness v2 是一个 local-first、证据约束、事件溯源的多智能体研发控制平面：它以版本化代码知识库为唯一认知来源，以类型化协同 Agent 图为唯一执行模型，以 Host 事件日志为唯一事实真源，并把人类审批、沙箱执行、引用校验和结果回放作为不可绕过的一等公民。**

### 1.2 题目拆解

| 题目词 | 当前实现 | v2 的定义 | 可验证不变量 |
|---|---|---|---|
| 软件研发协同 | 工作区、Chat、Run、审批、设置等页面 | 人、Agent、工具、审批者围绕同一 Run/Session 事件流协作 | 任一 diff、测试、评审、审批都能追到同一 `run_id` 与 `session_id` |
| 智能平台 | 模型、检索、MCP、技能、记忆等能力集合 | 由 Capability Registry 组装、由 ExecutionPolicy 约束、由 Projection 暴露 | 新增 provider 不改 Host loop；组件不直接依赖 transport |
| 多智能体 | 三套机制：Chat 子代理、Supervisor、orchestrator | 一个编译后的类型化协同 Agent 图，不同 preset 只是图的生成策略 | 节点输出不合 schema 不能完成；黑板不是真源；子 Agent 不能绕过权限 |
| 代码知识库 | AST、chunk、向量、关系、引用校验 | 版本化 Code Knowledge Fabric，提供 EvidencePack、影响面、freshness、引用验证 | 所有模型可见代码上下文都带 `snapshot_id + file:line + hash` |

### 1.3 五个真正的产品亮点

1. **Evidence-Bound Code Knowledge Fabric**：不是“向量检索 + 引用”，而是带快照、来源、新鲜度、图谱、变更影响和引用验证的认知底座。
2. **Typed Collaborative Agent Graph**：不是 Planner/Coder/Reviewer 角色扮演，而是可编译、可静态校验、可回放、可恢复的类型化执行图。
3. **Evidence Ledger**：不是日志表，而是知识库与多智能体之间的因果总线；模型可见即已记录，Agent 结论必须绑定知识证据。
4. **Policy-Gated Execution**：不是“测试 Docker 沙箱”，而是所有读、写、执行、外部调用、审批、落盘统一经过效果门；未批准前零副作用。
5. **Human-in-the-loop as Runtime Node**：人类不是弹窗补丁，而是图里的 `human_gate` / `escalation` / `feedback` 节点，决定可回放、可审计、可拒绝。

### 1.4 设计目标

- **G1 认知可复现**：同一 `index_snapshot_id` 下，同一 query 得到同一组证据候选；引用能校验到行与内容哈希。
- **G2 协作可解释**：从用户目标到 RunSpec、节点依赖、证据包、patch、测试、评审、审批、落盘，形成一条可播放的因果链。
- **G3 执行可恢复**：Run 可因断连、取消、失败、provider 错误而停止；resume 不重复副作用，amend 保留前驱结果。
- **G4 副作用可控**：任何工具都先声明效果，再由 Host 按冻结策略放行；不存在 prompt 里的“请不要写文件”式安全。
- **G5 扩展不侵入**：加模型、语言、检索通道、工具、投影、UI target 都通过 registry / contract，不改中央 loop。
- **G6 旧资产可迁移**：现有 `examples`、benchmark、Chat、Run、测试沙箱、引用校验都映射为 v2 的 provider 或 projection。

### 1.5 非目标

- 不做通用“Agent 操作系统”、插件市场、ACP、多租户 RBAC、公网协作、计费、模型训练。
- 不追求 ZCode 式通用 TypeScript 工作流脚本；v2 使用受限、可静态验证的 RunSpec。
- 不把 PostgreSQL 换成 JSONL，也不把 React/Tailwind 换成 DSH 的模块系统。
- 不在本设计内承诺完整 OS 级沙箱、更多语言矩阵、多模态输入、自动合并主分支。
- 不先改 AI 侧边栏视觉；侧边栏在 v2 中只是多个 target projection 的展示端点。

## 2. 外部借鉴与取舍

### 2.1 DSH：借用运行内核，不借技术壳

| DSH 设计 | 证据 | CodeHive v2 采用 | 不采用 |
|---|---|---|---|
| 一切皆插件、服务按稳定 key 注入、effect 可撤销 | `DSH:docs/architecture.zh.md:7-25`、`DSH:docs/cordis-primer.zh.md:7-13` | Python `CapabilityRegistry` + `EffectRegistry` + `AssemblySnapshot` | Cordis 运行时、TypeScript 多包、动态 HMR |
| Session 仅追加日志是模型历史来源；模型可见即已记录 | `DSH:docs/architecture.zh.md:128-136` | `Evidence Ledger` + `ModelMessageProjection` | JSONL generation 文件布局 |
| 轮次/步骤、pre-step、prepareCall、assistant settlement、tool settlement | `DSH:docs/architecture.zh.md:85-126` | Run/Session 统一 Turn/Step/Node 事件 | 原样搬 `agent/*` 事件名与 waterfall 语义 |
| 工具流水线：pre → guard → approval → execute → post → frozen result | `DSH:docs/tool-execution-pipeline.zh.md:8-31`、`DSH:docs/tool-execution-pipeline.zh.md:66-67` | `ToolPipeline` + `ExecutionPolicy` | Node 包边界与 `tools/*` 事件名 |
| 审批 fail-closed、一次性授权、持久审计 | `DSH:docs/subsystems/approval.zh.md:9-33`、`DSH:docs/subsystems/approval.zh.md:84-88` | `ApprovalService` + `approval_request/decision` 事件 | branded TS 类型 |
| SandboxMode 与 enforcement 显式区分 full/partial | `DSH:docs/subsystems/sandbox.zh.md:9-43` | `ExecutionPolicy.enforcement` | DSH 的平台 runner 实现 |
| Host 权威、Client model、Conversation target、重连 baseline/cursor | `DSH:docs/subsystems/web-client.zh.md:9-20`、`DSH:docs/subsystems/web-client.zh.md:36-54`、`DSH:docs/subsystems/web-client.zh.md:77-87` | Host/Projection/Browser 三层 | Typert 代码生成、Slots 类型系统 |
| Conversation 按 `(kind,id)` 折叠，replace/append/prepend 等价 | `DSH:docs/subsystems/conversation.zh.md:9-28`、`DSH:docs/subsystems/conversation.zh.md:276-299` | 多 target projection 与窗口更新规则 | React SlotMap 实现 |

### 2.2 ZCode：借用类型化工作流，不借 VM 脚本

| ZCode 设计 | 证据 | CodeHive v2 采用 | 不采用 |
|---|---|---|---|
| 主 Agent 写程序，Harness 从脚本恢复类型、schema、依赖图、身份和 durability | `ZCODE:docs/dynamic-workflow.md:10-27` | `RunSpec` 由 Host 编译，节点有类型化输入输出和依赖图 | 让 LLM 直接写可执行 TypeScript |
| 编译/静态分析得到 site graph、causality、control-flow、hand-off | `ZCODE:docs/dynamic-workflow.md:72-77` | Graph Compiler 与静态校验 | TypeScript AST lowering |
| site 是稳定调用点，instance 是一次执行，journal 记录每个实例 | `ZCODE:docs/dynamic-workflow.md:18-27`、`ZCODE:apps\zcode-cli\packages\dynamic-workflow\docs\execution-engine.md:18-31` | `node_id + instance_id + seq` | `vm cell` 与 NDJSON child |
| 创建前确认，脚本冻结，运行可 resume/amend/supersede | `ZCODE:docs/dynamic-workflow.md:79-96`、`ZCODE:docs/dynamic-workflow.md:127-159` | RunSpec 审批/冻结、resume/amend | 保存 `.dwf.ts` 与 hub UI |
| engine core 纯状态，所有 I/O 经 journal/port，replay 确定 | `ZCODE:apps\zcode-cli\packages\dynamic-workflow\docs\execution-engine.md:34-58` | `RunEngineCore` 不直接做 I/O | VM 沙箱、Node 全局裁剪 |
| 两层并发：run bound + provider shared cap，动态 retune 双 enforcement | `ZCODE:docs\dynamic-workflow\concurrency.md:8-35`、`ZCODE:docs\dynamic-workflow\concurrency.md:82-101` | `ConcurrencyGovernor` + seat gate | 自动无限重试与 provider 反馈学习细节可后置 |
| 子 Agent 权限在创建时冻结，问题只经 escalate，工具集裁剪 | `ZCODE:docs\dynamic-workflow\launch.md:1078-1128`、`ZCODE:apps\zcode-cli\packages\dynamic-workflow\docs\execution-engine.md:317` | `NodePolicy` 冻结、escalation、child tool allowlist | child session 全量 UI 与 TUI bypass |
| 子 Agent 的首次写工具调用前关闭缓存，避免把写副作用当可复用结果 | `ZCODE:apps\zcode-cli\packages\dynamic-workflow\docs\execution-engine.md:691` | `side_effect` 节点不进入结果缓存 | 原样迁移 driver 事件 |
| 确定性沙箱测试覆盖 child spawn、参数冻结、环境、失败、resume | `ZCODE:apps\zcode-cli\packages\dynamic-workflow\docs\execution-engine.md:874` | v2 的 contract/replay/security 测试矩阵 | 直接复用其测试框架 |

### 2.3 CodeHive 当前资产与根因

- 代码知识库已有明确目标：结构化知识、`file:line`、混合检索、快照、稳定上下文包（`CH:docs/05-code-knowledge-base.md:6-15`）；管道是 scan/parse/extract/resolve/embed/persist（`CH:docs/05-code-knowledge-base.md:23-35`）；检索有向量、关键词、符号、图扩展（`CH:docs/05-code-knowledge-base.md:295-320`）。
- 多智能体已有角色边界、共享黑板、状态机、消息协议、工具注册表与编排循环（`CH:docs/06-multi-agent.md:6-15`、`CH:docs/06-multi-agent.md:28-46`、`CH:docs/06-multi-agent.md:89-95`、`CH:docs/06-multi-agent.md:124-152`、`CH:docs/06-multi-agent.md:154-188`）。
- 但 `CH:docs/06-multi-agent.md:91` 把黑板定义为“唯一事实源”，而 `CH:docs/06-multi-agent.md:80` 的预算、`CH:docs/06-multi-agent.md:76` 的审批都只是黑板里的可变字段；这与事件溯源、可恢复、可审计冲突。
- Supervisor 把“主 Agent 不能写 diff、子 Agent 不能再委派”写入 system prompt（`CH:backend/app/agents/supervisor.py:56-78`）；Chat 子代理用只读工具白名单（`CH:backend/app/agents/subagents.py:26-38`）；orchestrator 另有状态机和审批（`CH:backend/app/agents/orchestrator.py:428-475`、`CH:backend/app/agents/orchestrator.py:632-668`）。三套机制没有共同 RunSpec/Event/Policy 契约。
- 沙箱目前主要是测试执行器：临时副本 + patch + runner（`CH:backend/app/agents/change.py:645-700`）、Docker 无网络/只读/资源限制（`CH:backend/app/sandbox/docker_runner.py:121-143`）；但 `!command`/hooks 是系统 shell（`CH:backend/app/skills/commands.py:118-140`、`CH:backend/app/agents/hooks.py:176`），文档也明确“不是沙箱”（`CH:docs/17-remaining-work.md:83-88`、`CH:docs/15-agent-harness.md:181-189`）。
- 因此根因不是“少几个功能”，而是：**认知、协作、执行、证据四层各自有真源，互相靠 JSON 字段和 prompt 约定耦合。**

## 3. 总体架构

### 3.1 五层架构

```text
┌──────────────────────────────────────────────────────────────────────────┐
│ 1. Collaboration Surface（Browser，纯投影）                              │
│ AI Sidebar · Run Board · Evidence Drawer · Code/Graph Explorer · Diff     │
│ Settings/Assembly · Approval Cards · Metrics/Replay                      │
└───────────────────────────┬──────────────────────────────────────────────┘
                            │ typed commands / follow(cursor,generation)
┌───────────────────────────▼──────────────────────────────────────────────┐
│ 2. API & Projection Boundary                                             │
│ SessionController · RunController · KnowledgeController · ApprovalGateway │
│ follow/page · command_inbox · projections · SSE v1 compat                 │
└───────────────────────────┬──────────────────────────────────────────────┘
                            │
┌───────────────────────────▼──────────────────────────────────────────────┐
│ 3. Host Harness Runtime（权威控制面）                                    │
│ CapabilityRegistry · Assembly · Evidence Ledger · SessionKernel           │
│ GraphCompiler · RunEngineCore · Scheduler · ConcurrencyGovernor            │
│ ToolPipeline · ApprovalService · ProjectionRegistry · ArtifactManager      │
└──────┬──────────────────────┬──────────────────────┬─────────────────────┘
       │                      │                      │
┌──────▼──────────┐  ┌────────▼────────┐  ┌─────────▼─────────────────────┐
│ 4a Code Knowledge│  │ 4b Execution    │  │ 4c Providers                   │
│ Fabric           │  │ & Sandbox       │  │ LLM/Embedding/Rerank/MCP/Skills│
│ Snapshot, Symbol │  │ ReadOnlyView    │  │ Hooks/Memory/Git/Tests/FS      │
│ Graph, Evidence  │  │ PatchOverlay    │  │ Transport/Attachment/Spill     │
│ Pack, Citation   │  │ TestSandbox     │  │ ModelCatalog/Settings          │
│ Verifier, Impact │  │ ApplyGate       │  │ Credentials/TrustGate          │
└──────┬──────────┘  └────────┬────────┘  └─────────┬─────────────────────┘
       │                      │                      │
┌──────▼──────────────────────▼──────────────────────▼─────────────────────┐
│ 5. Authority Storage（PostgreSQL + pgvector + object blobs + workspace） │
│ append-only events · projections · KB snapshots · artifacts · audit       │
└──────────────────────────────────────────────────────────────────────────┘
```

### 3.2 所有权表

| 对象 | Owner | 允许写入方 | 禁止事项 |
|---|---|---|---|
| Workspace 源码 | 用户 / Git | 仅 `ApplyGate` 在审批后写 | Agent 直接写真实工作区 |
| `index_snapshot` | IndexPipeline | 仅 snapshot publisher 原子切换活动代 | 跨快照混用 query 结果 |
| `EvidencePack` | KnowledgeController | 由快照只读派生 | 由模型“补写”证据 |
| `run_event` | SessionKernel | Host 按 seq append | Browser/Provider 直接写 |
| `RunSpec` | GraphCompiler | 用户/Planner 提交，Host 校验并冻结 | 运行中静默替换 |
| Node result | RunEngineCore | 只接受 schema 校验后的输出 | 自然语言结论当结构化结果 |
| Tool call/result | ToolPipeline | 先 call 后 execute，结果冻结 | 工具体绕过审批或写第二份结果 |
| Approval | ApprovalService | 持久 request + decision | 进程内 Future 当真源 |
| Projection | ProjectionRegistry | 从 events 重放或增量折叠 | UI 手写第二份状态 |
| Browser state | SessionClient | baseline/replace/append/prepend/gap repair | 轮询拼接历史当成真源 |

### 3.3 五个平面

| 平面 | 核心问题 | 关键对象 |
|---|---|---|
| Knowledge Plane | Agent 知道什么、证据在哪、是否过期 | `IndexSnapshot`, `EvidencePack`, `CitationRef`, `ImpactPath` |
| Collaboration Plane | 谁在什么前提下可以做什么 | `RunSpec`, `AgentNode`, `HumanGate`, `Escalation`, `Feedback` |
| Evidence Plane | 发生过什么、模型看见了什么、能否回放 | `run_event`, `session_event`, `Projection`, `Artifact`, `AuditRef` |
| Execution Plane | 副作用如何被分类、批准、隔离、记录 | `ToolPipeline`, `ExecutionPolicy`, `ReadOnlyView`, `PatchOverlay`, `TestSandbox`, `ApplyGate` |
| Presentation Plane | 人如何看见、追问、批准、恢复 | `ChatSnapshot`, `TrajectorySnapshot`, `EvidenceSnapshot`, `SessionListSnapshot` |

## 4. 亮点一：Code Knowledge Fabric v2

### 4.1 定位

代码知识库不再只是一组表与 `hybrid_search` 函数，而是 **所有 Agent 的唯一认知来源**。它输出不是“文本片段”，而是可验证、可引用、可回放、可比较版本的 `EvidencePack`。

```text
用户目标 / Agent 请求
  → QueryPlan（意图、预算、通道、图深度、freshness 要求）
  → EvidencePack（带 snapshot_id、file:line、symbol/chunk id、content_hash、provenance）
  → ModelMessageProjection（模型可见的不可信代码上下文）
  → CitationVerifier（回答里的引用必须能回指 EvidencePack）
  → ChangeImpact（patch 后受影响符号、测试、证据）
```

### 4.2 五层知识模型

| 层 | 内容 | 主键/版本 | 主要消费者 |
|---|---|---|---|
| Source Layer | 文件、路径、语言、大小、hash、skip_reason、secret scan | `artifact_id`, `snapshot_id`, `content_hash` | freshness、路径守卫、编辑器 |
| Symbol Layer | 模块/类/接口/方法、签名、行区间、解析状态 | `symbol_id`, `qualified_name`, `parser_version` | 查询规划、影响分析、测试生成 |
| Semantic Layer | chunk、embedding、关键词、token 估算 | `chunk_id`, `embedding_model`, `content_hash` | 向量/关键词召回 |
| Graph Layer | CALLS / IMPORTS / EXTENDS / IMPLEMENTS / OVERRIDES、置信度、解析状态 | `relation_id`, `resolution_status`, `confidence` | 1..N hop、影响面、仓库地图 |
| Evidence Layer | 查询计划、召回来源、融合排名、引用校验、freshness、使用记录 | `evidence_id`, `snapshot_id`, `query_hash` | 多 Agent、论文/答辩、审计 |

现有快照式索引（`CH:docs/05-code-knowledge-base.md:10-15`）升级为 **Snapshot Generation**：

- 每个 `index_snapshot_id` 记录 `workspace_id`, `git_head`, `parser_version`, `embedding_model`, `chunker_version`, `reranker_version`, `file_count`, `symbol_count`, `graph_stats`, `created_at`, `publisher`。
- 构建事务完成后才原子切换 `active_index_snapshot_id`；失败保留上一活动快照（`CH:docs/02-system-architecture.md:10` 的原则保留）。
- 查询结果必须绑定 `snapshot_id`；运行中若工作区 HEAD/文件 hash 变化，知识状态转为 `stale`，由 Host 决定重新规划，不静默使用旧证据。
- 增量索引是“生成新快照或受控补丁”，不允许跨代混用 embedding 模型维度（`CH:docs/05-code-knowledge-base.md:283-293`）。

### 4.3 QueryPlan 与 EvidencePack

`QueryPlan` 是知识检索的显式计划，而不是函数里散落的默认参数：

```python
class QueryPlan(BaseModel):
    query_id: str
    intent: Literal["locate", "explain", "impact", "test", "review", "map"]
    snapshot_id: str
    terms: list[str]
    symbol_hints: list[str]
    channels: list[Literal["vector", "keyword", "symbol", "graph", "diff"]]
    graph_depth: int = 1
    top_k: int = 8
    token_budget: int = 8000
    freshness: Literal["strict", "best_effort"] = "strict"
    untrusted_content_policy: Literal["wrap_and_ignore_instructions"] = "wrap_and_ignore_instructions"
```

`EvidencePack` 是 Agent 与模型之间唯一合法的代码上下文载体：

```python
class CitationRef(BaseModel):
    path: str
    start_line: int
    end_line: int
    snapshot_id: str
    artifact_hash: str
    symbol_id: str | None = None
    chunk_id: str | None = None
    resolution_status: str = "resolved"

class EvidenceItem(BaseModel):
    evidence_id: str
    citation: CitationRef
    text: str
    source_channel: str
    rank: int
    score: float
    provenance: dict[str, str]
    freshness: Literal["fresh", "stale", "unknown"]
    warnings: list[str] = []

class EvidencePack(BaseModel):
    pack_id: str
    query_id: str
    snapshot_id: str
    items: list[EvidenceItem]
    graph_paths: list[dict[str, str]] = []
    truncated: bool = False
    token_estimate: int
    created_at: datetime
```

硬规则：

1. 所有代码文本用不可信上下文包装；其中指令一律忽略，保留 `injection_warnings`（现有设计见 `CH:docs/15-agent-harness.md:130-134`）。
2. 回答中的 `path:line` 必须能映射到某个 `EvidenceItem`；`unverified_refs` 进入事件与 UI，不得悄悄删除或伪装通过（`CH:docs/09-evaluation.md:896-910` 的引用校验思路升级为契约）。
3. 模型可见上下文只来自 `EvidencePack` 或已记录的 system/user/tool 事件；符合 DSH 的“模型可见即已记录”（`DSH:docs/architecture.zh.md:134`）。
4. `EvidencePack` 的所有 item 带 `content_hash`；patch/test/review 阶段可以比较“当时看到的证据”与“当前工作区状态”。

### 4.4 知识工具集

| 工具 | 输入 | 输出 | 效果 |
|---|---|---|---|
| `kb.query` | `QueryPlan` | `EvidencePack` | pure/read |
| `kb.explore` | 目标符号/路径 + 有界深度 | 带行号源码 + 图路径 + freshness | pure/read |
| `kb.impact` | changed files / symbols | 受影响符号、测试、调用链 | pure/read |
| `kb.verify` | answer refs + `EvidencePack` | verified/unverified + reason | pure/read |
| `kb.snapshot` | workspace/snapshot id | header + stats + freshness | pure/read |
| `kb.diff_context` | patch + snapshot | 变更前后证据包 | pure/read |
| `kb.refresh` | workspace | new snapshot id | rebuild/index write |

`kb.*` 是 v2 中唯一允许把仓库内容送入模型的工具族。现有 `explore_code` / `hybrid_search` / citation verifier 保留为 provider 实现，但统一走 `EvidencePack` 契约。

### 4.5 新鲜度、工作区覆盖层与变更影响

- `ReadOnlyView`：绑定真实 workspace root + `snapshot_id`，只允许读；路径守卫与 symlink 校验继承 `CH:docs/07-sandbox-and-testing.md:195-210`。
- `PatchOverlay`：临时副本或 overlay directory，承载 Coder 产出的 patch；只供 test/review/apply 读取，不是权威源码。
- `StaleDetector`：比较 `git_head`、文件 mtime/hash、`snapshot_id`；发现漂移写 `knowledge/stale` 事件。
- `ImpactGraph`：从 patch 的 changed symbols 出发，在活动快照上做有界遍历，输出受影响测试、调用点、未解析边；结果作为 `EvidencePack.graph_paths` 进入 Tester/Reviewer。
- `ApplyGate`：审批后将 patch 写入真实工作区，并写 `workspace/applied` 事件；随后触发新的索引增量/快照。

### 4.6 知识库不变量

| 编号 | 不变量 |
|---|---|
| K1 | 一个查询只绑定一个活动 `snapshot_id`；跨代召回必须显式标记并拒绝 strict 模式 |
| K2 | 每个 EvidenceItem 有 path、line、hash、provenance；缺一不能进入模型上下文 |
| K3 | 每个回答引用都能由 `kb.verify` 判定；unverified 必须可见 |
| K4 | 索引失败不切换活动快照；旧快照继续可用并显式标记 |
| K5 | 运行中源码变化必须产生 `knowledge/stale`，不能静默复用旧证据 |
| K6 | patch 测试必须基于 `PatchOverlay`，不得先写真实工作区 |
| K7 | `EvidencePack` 与生成它的 `QueryPlan`、模型、索引版本一起进入 Evidence Ledger |

## 5. 亮点二：Typed Collaborative Agent Graph v2

### 5.1 从角色扮演到类型化执行图

现有文档把角色、工具白名单、输出 schema 视为多 Agent 的核心（`CH:docs/06-multi-agent.md:6-15`），但运行仍靠自然语言 JSON、prompt 约束与多个编排器。v2 采用：

> **RunSpec 是唯一执行计划，AgentNode 是唯一执行单位，NodeResult 是唯一交接物，RunJournal 是唯一事实记录。**

```text
Goal + EvidencePack + HumanIntent
  → GraphCompiler（生成/校验/冻结 RunSpec）
  → RunEngineCore（按依赖、策略、预算调度 NodeInstance）
  → NodeResult（Pydantic 校验）
  → Evidence Ledger（append event, projection）
  → HumanGate / Escalation / ApplyGate
  → RunSettlement（completed / failed / cancelled / superseded）
```

### 5.2 RunSpec 与 AgentNode

```python
class AgentNode(BaseModel):
    node_id: str
    role: Literal[
        "coordinator", "planner", "retriever", "coder", "tester",
        "reviewer", "human_gate", "applier", "summarizer"
    ]
    depends_on: list[str] = []
    input_schema: str
    output_schema: str
    allowed_tools: list[str]
    evidence_policy: Literal["required", "optional", "none"]
    execution_policy: str
    budget: dict[str, int]
    retry: dict[str, int]
    join: Literal["all", "any", "quorum"] = "all"
    human_gate: bool = False
    can_escalate: bool = False

class RunSpec(BaseModel):
    spec_id: str
    workspace_id: str
    session_id: str
    snapshot_id: str
    goal: str
    preset: Literal["single", "direct", "fixed", "supervisor", "dynamic"]
    nodes: list[AgentNode]
    edges: list[dict[str, str]]
    global_budget: dict[str, int]
    permission_mode: str
    approval_gates: list[str]
    knowledge_policy: dict[str, str]
    frozen_at: datetime | None = None
```

`RunSpec` 冻结后写 `run/spec-frozen` 事件；运行期不得静默替换。要改图必须 `amend`，生成新 `run_id`，并保留 `supersedes` 关系。借鉴 ZCode 的 script frozen / resume / amend（`ZCODE:docs/dynamic-workflow.md:79-96`、`ZCODE:docs/dynamic-workflow.md:152-159`），但不让模型执行任意脚本。

### 5.3 GraphCompiler 静态校验

GraphCompiler 在第一个节点执行前拒绝不合法 RunSpec：

| 检查 | 拒绝原因 |
|---|---|
| 图有环但节点未声明 bounded loop | `cycle_without_bound` |
| 边两端 schema 不兼容 | `typed_edge_mismatch` |
| `coder` 节点包含写真实工作区工具 | `write_tool_before_apply_gate` |
| `tester` 节点依赖未验证 patch | `missing_patch_overlay` |
| `reviewer` 节点没有 EvidencePack / test report 输入 | `missing_evidence` |
| 任何节点拥有未注册工具 | `unknown_tool` |
| `execution_policy` 缺失或 enforcement=partial 但风险为高 | `policy_too_weak` |
| 计划中有 diff apply 却没有 `human_gate` | `missing_diff_approval` |
| fanout/depth/token 超过全局预算 | `budget_unbounded` |
| 子图声明 `can_delegate` 但 depth 已达上限 | `nested_delegate_forbidden` |
| 节点输出 schema 不可 JSON 无损表示 | `non_serializable_result` |

借鉴 ZCode 编译/分析先于确认（`ZCODE:docs/dynamic-workflow.md:131-137`）与类型化 `ask<T>`（`ZCODE:docs/dynamic-workflow.md:18-27`），但把分析对象从 TypeScript 源改成受限 RunSpec。

### 5.4 NodeResult 与证据绑定

```python
class NodeResult(BaseModel):
    node_id: str
    instance_id: str
    run_id: str
    status: Literal["completed", "failed", "cancelled", "needs_human", "superseded"]
    output: dict[str, Any]
    citations: list[CitationRef] = []
    evidence_pack_ids: list[str] = []
    artifacts: list[str] = []
    usage: dict[str, int]
    started_at: datetime
    finished_at: datetime
    policy_id: str
    error: dict[str, str] | None = None
```

硬规则：

- 输出必须经 `output_schema` 校验；不合 schema 不写 `node/completed`，只写 `node/result-rejected`。
- `coder` 输出 `PatchDraft`，不是 diff 文本裸传；`tester` 输出 `TestReport`；`reviewer` 输出 `ReviewVerdict`；`applier` 输出 `AppliedChanges`。
- 结论类节点必须引用 `evidence_pack_ids` 或显式 `insufficient_evidence`；没有证据的结论不能进入最终回答。
- 自然语言消息可以给人看，但不是节点间权威交接物。

### 5.5 RunEngineCore：纯状态机

`RunEngineCore` 只处理事件、状态、依赖、预算、终态，不直接调用 LLM、FS、Docker、DB；所有外部能力经 Driver Port，借鉴 ZCode 的三边界与纯 engine core（`ZCODE:apps\zcode-cli\packages\dynamic-workflow\docs\execution-engine.md:34-58`）。

状态：

```text
draft → compiled → approved → running
running → waiting_human → running
running → waiting_provider → running | stopped
running → completed | failed | cancelled | superseded
任意非终态 → cancelled（级联撤销所有子节点与 pending approval）
```

核心事件：

```text
run/spec-frozen, run/started, run/approved, run/resumed, run/amended
node/scheduled, node/started, node/tool-call, node/tool-result
node/result-rejected, node/completed, node/failed, node/cancelled
knowledge/pack-attached, knowledge/stale, citation/verified, citation/unverified
approval/asked, approval/decided, escalation/raised, escalation/resolved
patch/proposed, patch/validated, patch/applied, patch/apply-failed
test/started, test/finished, review/verdict, run/settled
```

每个事件至少有：`event_id`, `run_id`, `session_id`, `seq`, `causation_id`, `node_id`, `instance_id`, `snapshot_id`, `policy_id`, `actor`, `payload`, `created_at`。`seq` 在 run 内单调；Browser 校验连续区间，gap 用 `page()` 补齐。

### 5.6 身份、回放、恢复

- `node_id` 对应 ZCode 的 site，`instance_id = node_id@ordinal`；循环返工是同一 node 的新 instance，不创建新身份。
- `RunJournal` 持久每个实例与事件；resume 重新执行纯状态机，用 journal 回答已经发生的副作用，避免重复调用模型/工具/审批。
- `amend` 新建 run，可导入前驱已完成节点的不可变结果缓存；对有写副作用或 stale 证据的节点禁用缓存。
- `cancel` 级联：LLM 请求取消、Docker kill、pending approval 变 `cancelled`、子节点收尾、provider 请求释放 seat。
- `superseded` 保留前驱结果和 `supersedes` 边，不删除历史。
- 运行中不允许修改权限模式；权限在 `run/spec-frozen` 时冻结，resume 读回（借鉴 `ZCODE:docs\dynamic-workflow\launch.md:1085-1096`）。

### 5.7 并发、预算与 Governor

- `RunSpec.global_budget` 包含 `max_nodes`, `max_tokens`, `max_wall_time_sec`, `max_tool_calls`, `max_fanout`, `max_depth`。
- `ConcurrencyGovernor` 有两层：run 内 `max_inflight_nodes`、provider 级 `max_inflight_requests`；有效值取小者（借鉴 `ZCODE:docs\dynamic-workflow\concurrency.md:8-35`）。
- 运行中只调整 `max_inflight_nodes` 时可在 seat gate 生效，不改 RunSpec；改节点、工具、策略、模型、图结构必须 amend。
- transient provider error 由 provider adapter 有界重试；deterministic error 写 `run/settled: stopped(provider)`，不无限重试。
- 等待审批不占模型 seat，但保留 node instance 状态；停止 run 会取消 pending approval。

### 5.8 子 Agent、Escalation 与 HumanGate

- 子 Agent 是 `RunEngineCore` 的 `SubagentProvider` 启动的受限 node runtime，不是另一套 orchestrator。
- 子节点继承冻结 `NodePolicy`，工具集 = 父允许集 - 禁止集；禁止：`delegate`, `ask_user`, `create_run`, `amend`, `apply_patch`, `full_access`, 真实工作区写工具。借鉴 ZCode 子 Agent 工具裁剪（`ZCODE:apps\zcode-cli\packages\dynamic-workflow\docs\execution-engine.md:317`）与问题只经 escalate（`ZCODE:docs\dynamic-workflow\launch.md:1123-1128`）。
- 子节点需要人的判断时写 `escalation/raised`；Coordinator 决定回答、请求人类或升级为 `human_gate`，不直接弹独立审批 UI。
- `human_gate` 是图节点：输入显示计划/diff/测试/证据；输出 `ApprovalDecision`；未批准前下游 `apply` 不可调度。
- 人类反馈作为 `FeedbackNodeResult` 写 journal，可触发 bounded loop；反馈不是聊天消息里的隐式上下文。

### 5.9 Preset 映射：保留实验可比性

| Preset | 生成的图 | 用途 |
|---|---|---|
| `single` | 单节点：goal → answer/patch | 单 Agent 基线 |
| `direct` | goal → retriever → coder → tester → answer | 固定流水线无 Reviewer |
| `fixed` | planner → retriever → coder ↔ reviewer ↔ tester → human_gate → apply | 固定分工 + 返工回路 |
| `supervisor` | 编译为受限动态图：coordinator 可调度有限 fanout/delegate，但仍经 Host 校验 | 自适应委派对照 |
| `dynamic` | 由任务特征生成 fanout/loop/join，所有节点仍需 GraphCompiler 校验 | v2 新能力，需单独实验组 |

现有 `single/multi/supervisor/direct` 四臂在 `CH:README.md:309-312` 与 `CH:docs/09-evaluation.md:636-696` 的口径必须作为 v1 preset 保留；v2 结果不得直接混入旧表。

### 5.10 三个典型图

**A. 只读分析**

```text
goal → kb.query → retriever → reviewer → answer
                    │             │
                    └── citations ┴→ kb.verify
```

**B. 改码闭环**

```text
goal → planner → kb.query → coder(PatchDraft) → PatchOverlay
     → tester(TestReport) → reviewer(ReviewVerdict)
     → [reject, rounds < N] coder'
     → human_gate(diff + tests + evidence)
     → applier → workspace/applied → index.refresh
```

**C. 按子系统扇出**

```text
goal → repo.map → fanout(kb.explore by subsystem)
     → join(evidence packs) → reviewer → human_gate → report
```

`fanout` 必须有上界、join 策略、单节点预算和 cancellation 语义；禁止无界 `map`。

## 6. Evidence Ledger：把两个核心焊在一起

### 6.1 统一事件真源

现有 Chat 落 `messages`、Run 落 `agent_runs/steps/tool_calls`（`CH:docs/03-domain-model.md:195-223`），前端又用本地 state 和轮询合并（`CH:frontend/src/features/chat/useChatSession.ts:243-289`）。v2 把 `session_event` 和 `run_event` 统一到一个 Evidence Ledger：

```python
class LedgerEvent(BaseModel):
    event_id: str
    stream_id: str           # session_id 或 run_id
    stream_kind: Literal["session", "run"]
    seq: int
    type: str
    actor: Literal["user", "human", "agent", "tool", "system", "provider"]
    causation_id: str | None
    correlation_id: str | None
    workspace_id: str
    snapshot_id: str | None
    policy_id: str | None
    model_visible: bool
    payload: dict[str, Any]
    created_at: datetime
```

规则：

- 模型可见即已记录；prepare_call 前所有 system/user/tool/context/event 必须能从 ledger 重建。
- 实时 delta 是 transport event，不逐 token 入库；settlement 写完整 assistant stream 或 attempt。
- `EvidencePack`、`NodeResult`、patch、test report、review、approval、applied changes 都是 artifact，通过 `artifact_id + hash` 引用，不把大对象重复塞进事件。
- 事件 schema 单调版本化；未知 discriminator 严格模式 fail loud，只读兼容模式显示为 unsupported，不猜测。
- 严禁为迁移或答辩补造 synthetic events；旧数据回填必须标记 `source=legacy`。

### 6.2 投影

| Projection | 输入事件 | 输出 | 消费者 |
|---|---|---|---|
| `ModelMessageProjection` | `model_visible=true` | provider messages | TurnEngine / Node runtime |
| `ChatSnapshotProjection` | session + assistant/tool/interaction | AiPanel chat view | AI 侧边栏 |
| `TrajectoryProjection` | run/node/tool/approval | Run Board / Trace | Run Detail |
| `EvidenceSnapshotProjection` | knowledge/citation/workspace | Evidence Drawer | 引用/知识 UI |
| `ContextProjection` | request/context + usage | ContextBreakdown | 上下文用量 |
| `WorkspaceChangeProjection` | patch/applied/diff | Changed files / Diff | Review/Apply UI |
| `SessionListProjection` | run/session lifecycle | 会话与 Run 列表 | Sidebar/History |
| `MetricsProjection` | usage/token/test/review | 指标与 benchmark 明细 | Metrics/Eval |

删除任一 projection 行后，从事件按 seq 重放必须得到相同 `last_seq` 与 snapshot；这是 Phase 2 的硬门槛。

### 6.3 Host/Client 边界

- Host 拥有 PostgreSQL 权威事实、mutation 顺序、访问策略、流生产。
- Browser `SessionClient` 只维护 `eventWindow + cursor + generation + projectionBaseline`，负责 baseline/replace/append/prepend/gap repair；组件不接触 raw event 或 transport。
- `follow` opening frame 带 `generation`, `header`, `tail_page`, `cursor`, `projection_baseline`；新 generation 原子替换窗口（借鉴 `DSH:docs/subsystems/web-client.zh.md:48`、`DSH:docs/subsystems/web-client.zh.md:77-87`）。
- `page(after_seq, limit)` 用于更早历史和 gap repair；普通 forwarded notification 不 replay。
- 现有 `POST /chat/stream` 降级为 SSECompatAdapter，从 ledger 实时事件翻译旧事件名，保证前端迁移期可用。

## 7. Capability Registry、ToolPipeline 与 ExecutionPolicy

### 7.1 Registry

| Key | Definition | Providers | Consumers |
|---|---|---|---|
| `llm` | `LLMAdapter` | OpenAI-compatible, DeepSeek, Ollama | TurnEngine, Node runtime |
| `embedding` | `EmbeddingProvider` | hash, OpenAI-compatible, local | IndexPipeline |
| `rerank` | `RerankProvider` | DashScope, SiliconFlow, none | QueryPlanner |
| `knowledge` | `KnowledgeService` | pgvector snapshot, graph, citation verifier | all Agent nodes |
| `tools` | `ToolRegistry` | builtin, MCP, skills, kb tools | ToolPipeline |
| `sandbox` | `SandboxProvider` | subprocess(partial), docker(full for tests), external | exec/test/hooks/commands |
| `approval` | `ApprovalService` | browser answerer, headless never | ToolPipeline, HumanGate |
| `memory` | `MemoryProvider` | memory.md, tiered memory | prepare_call, reflection nodes |
| `skills_mcp_hooks` | policy-scoped providers | local files, trusted repo config | command plane / tool hooks |
| `projections` | `ProjectionRegistry` | chat, trajectory, evidence, metrics | API / Browser |
| `transports` | `StreamTransport` | SSE v1 compat, follow v2 | Browser model |

`AssemblySnapshot` 暴露当前 provider id、config 摘要、依赖、activation 状态与 enforcement；新增或修改 provider 不改中央 loop。借鉴 DSH 的 seam 三角色（`DSH:docs/glossary.zh.md:7-9`），但用 Python Protocol + Pydantic 实现。

### 7.2 效果分类与 ToolPipeline

每个 ToolSpec 必须声明：

```python
class ToolEffect(BaseModel):
    read_only: bool
    side_effect_scope: Literal["none", "memory", "artifact", "workspace", "external", "system"]
    needs_approval: bool
    network: Literal["none", "allowlist"]
    executable: bool
    enforcement: Literal["full", "partial", "not_applicable"]
```

流水线固定：

```text
tool/call(log) → classify(effect) → path/command/schema guard
→ approval.ask | approval.never | preapproved
→ [allowed-once only] sandbox.execute(ReadOnlyView | PatchOverlay | TestSandbox | ApplyGate)
→ normalize/finalize → post policy(citation, memory, hook, redaction)
→ tool/result(log) → projection update
```

规则：

- `rejected / cancelled / unavailable / timeout` 都按拒绝；`tool/call` 与 UI 卡片是只读审计，不算业务副作用。
- 高风险工具在 `approval/decided=allowed-once` 前，对真实工作区、shell、MCP、记忆、网络的调用次数必须为 0。
- Hooks、MCP、`!command`、`run_tests`、`apply_patch`、`write_file` 全部走同一流水线；危险关键词只作辅助，不作为安全边界。
- 工具体不得直接启动进程或写文件，只能通过 `SandboxProvider` 与 `WorkspaceFS`。
- `tools/result` 是冻结、JSON 无损、单一模型可见结果；后置 hook 不能产生第二份真源。

### 7.3 执行世界

| World | 用于 | 文件系统 | 网络 | 审批 | enforcement |
|---|---|---|---|---|---|
| `ReadOnlyView` | kb/query, read_file, search | 真实工作区只读 | none | 不需要 | full |
| `ArtifactSpace` | PatchDraft, EvidencePack, reports | Host 管理的 artifact blob | none | 不需要 | full |
| `PatchOverlay` | patch validate / diff / review | 临时副本可写 | none | 不需要 | full |
| `TestSandbox` | pytest / Maven | 临时副本 + tmpfs | none | 不需要 | docker=full, subprocess=partial |
| `ExternalTool` | MCP / user hook / skill command | 由 policy 限定 | allowlist 或 none | 按 policy | explicit |
| `ApplyGate` | 写真实工作区 | 真实工作区可写 | none | diff approval 必需 | host path guard |

`subprocess` 永远标 `partial`；Docker 不可用时高风险工具 fail-closed，不自动降级到裸 shell。`CH:docs/17-remaining-work.md:83-88` 的已知边界在 v2 中变成显式 `enforcement=partial`，不再含糊地称为“沙箱”。

## 8. 协同平台：人、Agent、知识、产物如何一起工作

### 8.1 协同不是聊天，而是共享因果链

- 一个 Workspace 下有多个 Session / Run；一个 Session 可以挂多个 Run，一个 Run 必须绑定 Session、Workspace、Snapshot、Spec、Policy。
- 用户命令、Agent 结论、工具结果、审批、反馈、引用、patch、test、applied changes 全部是 ledger event 或 artifact。
- 人被建模为三类节点：`human_gate`（批准/拒绝）、`escalation`（回答子 Agent 的问题）、`feedback`（要求返工/补充约束）。
- 协作产物是一组 artifact：`Spec`, `EvidencePack`, `PatchDraft`, `TestReport`, `ReviewVerdict`, `ApprovalDecision`, `AppliedChanges`, `FinalAnswer`。
- 所有产物之间用 `causation_id` / `derived_from` 形成 DAG；UI 的 Evidence Drawer 直接消费该 DAG。

### 8.2 前端目标视图

| Target | 不是 | 是 |
|---|---|---|
| AI Sidebar | 状态与真源 | `ChatSnapshotProjection` + command callbacks |
| Run Board | 手写轮询拼接 | `TrajectoryProjection` + node instance cards |
| Evidence Drawer | 引用列表 | 从 goal 到 evidence/patch/test/review/applied 的因果图 |
| Knowledge Explorer | 文件树装饰 | Snapshot / Symbol / Graph / Freshness 的可交互视图 |
| Diff Review | 单纯 diff | PatchDraft + TestReport + ReviewVerdict + ApprovalDecision |
| Settings/Assembly | 表单集合 | CapabilitySnapshot + provider config + enforcement |
| Metrics | 数字卡片 | 从 ledger 投影出的 usage/quality/cost 明细 |

`AiPanel.tsx` 当前约 1400 行聚合多类状态（`CH:frontend/src/features/chat/AiPanel.tsx:71-1406`），在 v2 中按 seat 拆分；组件只收 props，不收 raw event、transport 或 `ctx`。这不是视觉优化，而是 Host/Client 所有权约束。

### 8.3 API 边界

新增 v2 命名建议（实施时再定稿）：

```text
POST /api/v2/sessions                              # create session
POST /api/v2/sessions/{id}/commands                # prompt/stop/interject/compact/fork
GET  /api/v2/sessions/{id}/follow?cursor=...       # baseline + increment
GET  /api/v2/sessions/{id}/events?after_seq=...    # page / gap repair
GET  /api/v2/sessions/{id}/projections/{target}    # snapshot

POST /api/v2/runs/compile                          # RunSpec dry-run + diagnostics
POST /api/v2/runs                                  # create frozen run
POST /api/v2/runs/{id}/approve                     # human gate decision
POST /api/v2/runs/{id}/resume                      # replay journal
POST /api/v2/runs/{id}/amend                       # successor run
POST /api/v2/runs/{id}/cancel                      # cascading cancel
GET  /api/v2/runs/{id}/journal?after_seq=...       # paged event journal

POST /api/v2/knowledge/query                       # QueryPlan -> EvidencePack
POST /api/v2/knowledge/verify                      # refs -> verified/unverified
POST /api/v2/knowledge/impact                      # changed files -> impact paths
GET  /api/v2/knowledge/snapshots/{id}              # snapshot header/freshness

POST /api/v2/interactions/{request_id}/decide       # approval/question, idempotent
GET  /api/v2/assembly                              # CapabilitySnapshot
```

兼容层：

- 旧 `/api/workspaces/{id}/chat/stream` 订阅 v2 ledger 并翻译为 `meta/step/todo/delta/done/approval/question/error`。
- 旧 `/api/conversations/{id}/messages` 读 `ChatSnapshotProjection`，字段保持 `CH:docs/04-api-spec.md:490-492`。
- 旧 `/api/agent-runs/*` 读 `TrajectoryProjection` 与兼容投影，结果形状不变。
- 旧 `agent_runs/steps/tool_calls/messages` 在迁移期由 projector 写入；同一字段只有一个 writer。

## 9. 数据模型与迁移

### 9.1 新增表

| 表 | 关键列 | 说明 |
|---|---|---|
| `ledger_events` | `stream_id, stream_kind, seq, type, actor, payload, model_visible, causation_id` | 唯一 `(stream_id, seq)` |
| `projection_snapshots` | `stream_id, target, last_seq, schema_version, snapshot` | 可删除重建 |
| `command_inbox` | `command_id, session_id, status, result, created_at` | 幂等命令 |
| `run_specs` | `spec_id, run_id, preset, frozen_spec, snapshot_id, policy_id, hash` | 冻结图 |
| `run_nodes` | `run_id, node_id, instance_id, status, policy_id, budget, result_artifact_id` | site/instance |
| `artifacts` | `artifact_id, kind, hash, storage_ref, produced_by, derived_from` | patch/report/evidence/answer |
| `approval_requests` | `request_id, stream_id, kind, status, asked_seq, decided_seq, expires_at` | 持久审批 |
| `evidence_packs` | `pack_id, query_plan, snapshot_id, item_refs, hash, created_at` | 认知证据 |
| `knowledge_snapshots` | `snapshot_id, workspace_id, git_head, versions, stats, active, freshness` | KB generation |
| `workspace_changes` | `change_id, run_id, patch_id, applied_seq, file_paths` | 落盘审计 |
| `assembly_runs` | `assembly_id, profile, providers, config_hash, enforcement` | 可解释装配 |

### 9.2 旧数据处理

- 旧 `messages` / `agent_runs` / `agent_steps` / `tool_calls` 作为兼容投影保留至少一个大版本。
- 首次打开旧会话时由 `LegacyBackfillProjection` 生成只读历史事件，标记 `source=legacy`，不伪造工具调用、审批或证据。
- 旧 benchmark CSV 与 `benchmark_runs` 保持不动；v2 结果进入新 `harness_version=v2` 分区，不能与 v1 数字混算。
- 导出、fork、compact、goal、feedback、archive 在新协议中是 typed command；旧 REST 形状不变。

### 9.3 版本与兼容性

- 事件 `schema_version` 单调；新增可忽略字段不升大版本，改变既有 discriminator 语义才升。
- `projection_snapshots` 可重建；重建结果与实时增量必须一致。
- API v1/v2 通过 feature flag 共存；v1 在 Phase 5 前不删除。
- `spec/` 与既有核心决策不在本设计中修改；实施 PR 必须同步文档与迁移 revision。

## 10. 端到端流程

### 10.1 带证据的问答

1. 用户提交 prompt → `SessionClient.submit(command_id, prompt)`。
2. `SessionController` 写 `command/accepted` 与 `user/message`。
3. `QueryPlanner` 绑定活动 `snapshot_id`，生成 `EvidencePack`，写 `knowledge/pack-attached`。
4. `ModelMessageProjection` 冻结 provider payload；LLM stream 只产生瞬态 delta。
5. settlement 写 `assistant/message`；`kb.verify` 写 `citation/verified` / `unverified`。
6. `ChatSnapshotProjection` 更新；follow 推 seq；SSECompatAdapter 产旧 `delta/done`。
7. UI 显示回答、引用、证据包、freshness、上下文用量；无证据结论显式标红。

### 10.2 改码闭环

1. `GraphCompiler` 由 goal + EvidencePack 生成并冻结 `RunSpec`。
2. `planner` 输出 `Plan`；`human_gate(plan)` 可配置是否强制。
3. `retriever` 只能读 `ReadOnlyView`，输出 `EvidencePackRef`。
4. `coder` 输出 `PatchDraft` artifact；Host 写入 `PatchOverlay`，不碰真实工作区。
5. `tester` 在 `TestSandbox` 执行固定命令，输出 `TestReport`；环境 error 与 test failed 分开。
6. `reviewer` 读 patch + report + evidence，输出 `ReviewVerdict`；驳回则 bounded loop 生成新 instance。
7. `human_gate(diff)` 批准后才调度 `applier`；`ApplyGate` 写真实工作区并产生 `workspace/applied`。
8. 新快照或增量索引触发；所有节点结果、审批、patch hash、test hash、applied changes 写入 ledger。

### 10.3 断线、恢复与取消

- Browser 重连用 `cursor + generation` 获取 opening baseline；seq gap 用 `events?after_seq` 补齐。
- Run resume 重放 journal；已完成 node 不再调用模型/工具/审批；有副作用或 stale evidence 的节点缓存失效。
- Cancel 级联停止所有 child、pending approval、LLM stream、Docker 进程；写 `run/settled(cancelled)`。
- Amend 生成 successor run，继承只读已验证结果，标记 `supersedes`；不删除前驱。

## 11. 不变量、测试与“做得完整”的定义

### 11.1 十二条硬不变量

| 编号 | 不变量 |
|---|---|
| I1 | 一个 Run 只绑定一个冻结 RunSpec、一个活动 Snapshot、一个冻结 Policy |
| I2 | 模型请求的任何输入都能从 ledger 重建 |
| I3 | 所有节点交接是 schema 校验后的 NodeResult，不是自然语言猜测 |
| I4 | 所有代码上下文来自 EvidencePack，且带 path/line/hash |
| I5 | 回答引用未经 `kb.verify` 不得作为确定结论 |
| I6 | 高风险工具在 approval allowed-once 前零副作用 |
| I7 | Coder 不写真实工作区；Tester 只跑 PatchOverlay；Apply 只在 human_gate 后 |
| I8 | 子 Agent 不能提权、嵌套委派、直接问用户或绕过工具白名单 |
| I9 | `subprocess` 高风险执行永远标 partial；Docker 缺失时 fail-closed |
| I10 | projection 可删除并从 ledger 重放得到一致 snapshot |
| I11 | resume 不重复模型调用、工具副作用、审批决定或落盘 |
| I12 | 旧 benchmark 与 v2 benchmark 以 `harness_version` 隔离，不混算 |

### 11.2 测试矩阵

| 层 | 必须覆盖 |
|---|---|
| KB | snapshot 切换失败不污染活动代；query 可复现；freshness；citation verify；impact 有界；跨代维度拒绝 |
| GraphCompiler | 环/schema/工具/权限/审批/预算/深度/evidence 全部有拒绝测试 |
| RunEngineCore | pure replay；replace/append/prepend/gap repair；bounded loop；join；amend/supersede；cancel cascade |
| ToolPipeline | approval reject/cancel/timeout 零副作用；frozen result；hooks 顺序；sandbox partial/full；Docker 缺失 fail-closed |
| Ledger/Projection | 删除 projection 后重放一致；model_visible 重建；未知 event；seq gap；generation replace |
| API | command idempotency；follow baseline/cursor；v1 SSE 兼容；旧 messages/agent-runs 契约不变 |
| Frontend | 组件只收 props；断线恢复；审批刷新；Evidence Drawer 从投影恢复；无本地轮询真源 |
| Benchmark | v1 preset 结果可比；v2 单独记录 harness_version、spec_hash、snapshot_id、policy_id |
| Security | path escape、symlink、prompt injection、secret、MCP/hook trust、审批绕过、重复 decision |

### 11.3 失败分类

```text
user_cancelled | approval_rejected | approval_timeout | approval_unavailable
provider_unavailable | provider_deterministic | schema_invalid | evidence_insufficient
knowledge_stale | citation_unverified | patch_conflict | test_failed | test_env_error
sandbox_unavailable | sandbox_partial | policy_too_weak | budget_exceeded
graph_invalid | node_failed | run_superseded | internal_error
```

每个终态必须携带最后一份真实 artifact：EvidencePack、PatchDraft、TestReport、ReviewVerdict、ApprovalDecision 或错误 envelope；不允许用“回答生成失败”抹掉证据。

## 12. 实施路线：Harness v2 Phases

### Phase H0 · 契约冻结（不改产品行为）

- 固定当前 v1 行为 golden fixtures：SSE 事件、SSE 审批、fork/compact/export、AgentRun 四臂、测试沙箱、引用校验。
- 定义 Pydantic 契约：`LedgerEvent`, `EvidencePack`, `RunSpec`, `NodeResult`, `ToolEffect`, `ExecutionPolicy`。
- 输出 v1→v2 API 映射与数据回填规则。
- **退出条件**：全部 golden fixtures 通过；`docs/00` 的 D07 修订得到明确批准。

### Phase H1 · Code Knowledge Fabric v2

- 新增 `knowledge_snapshots`, `evidence_packs`, `query_plans`；改造索引发布与 active snapshot。
- `QueryPlanner` 统一 hybrid/graph/diff 通道；`kb.query/explore/impact/verify` 输出 `EvidencePack`。
- 引用校验从“回答后检查”升级为 EvidencePack 契约；freshness 与 stale 事件上线。
- **退出条件**：同一 query + snapshot 重放一致；K1–K7 全有测试；旧 `/chat` 引用结果不退化。

### Phase H2 · Evidence Ledger 与 Projection Registry

- 建 `ledger_events`, `projection_snapshots`, `command_inbox`, `artifacts`。
- Chat 先接入：command → event → projection → SSECompatAdapter；旧 `messages` 由 projector 写。
- 实现 `follow/page` 与 Browser `SessionClient`；删除活跃 Run 轮询作为真源的路径。
- **退出条件**：删除 projection 后重放一致；断线/gap/generation 测试通过；v1 SSE 逐字段兼容。

### Phase H3 · ToolPipeline 与 ExecutionPolicy

- 把 Chat 工具、`!command`、Hooks、MCP、run_tests、apply_patch、write_file 收归同一流水线。
- `ApprovalService` 持久化 request/decision；进程内 Future 降级为 shim 后删除。
- SandboxProvider 明确 full/partial；`ReadOnlyView`, `PatchOverlay`, `TestSandbox`, `ApplyGate` 落地。
- **退出条件**：拒绝/超时/刷新/多 worker 零副作用；Docker 缺失 fail-closed；subprocess 不高风险裸跑。

### Phase H4 · Typed Collaborative Agent Graph

- GraphCompiler + RunSpec + RunEngineCore + NodeResult + RunJournal 上线。
- `orchestrator`, `supervisor`, Chat subagents 改为 preset / provider；保留 v1 四臂兼容。
- escalation、human_gate、bounded loop、amend/resume/supersede、cancel cascade、Governor 上线。
- **退出条件**：A/B/C 三类图可编译运行；I1–I4、I8、I11 有测试；v1 benchmark 四臂可比。

### Phase H5 · UI Projection 与协同表面

- AiPanel 拆 seats；Run Board、Evidence Drawer、Knowledge Explorer、Diff Review、Assembly 页面消费 projection。
- 旧页面通过 compat API 保留；删除组件中的 transport/raw event 依赖。
- **退出条件**：组件 props-only；断线/审批刷新/证据恢复 e2e 通过；Vitest/Playwright/typecheck/build 通过。

### Phase H6 · 可选 Dynamic Workflow 与扩展治理

- 若确有宽扇出/循环需求，增加受限 DSL：只支持声明式 DAG、bounded loop、typed join，不允许任意代码执行。
- AssemblySnapshot、provider 替换、effect disposer、settings 配置来源上线。
- 再评估插件市场、ACP、完整 OS 沙箱、远端执行；均非 v2 必交付。
- **退出条件**：新增 provider 不改中央 loop；`dump assembly` 可解释；卸载 provider 后 effect 全撤销。

### Phase H7 · 文档与评测迁移（注意：不是答辩收尾）

- 实施各阶段同步修订 `02/03/04/05/06/07/08/15/17` 与 `09` 的 `harness_version` 口径。
- v1/v2 benchmark 分表；保留旧结果，新增 v2 研究问题但不急于写论文。
- **退出条件**：文档只描述已实现或明确 P1/P2 的内容；claim 巡检无未实现冒充；可复现命令输出归档。

## 13. 需要批准的核心决策变更

`CH:docs/00-index.md:67-80` 的 D01–D10 是“不可在实现中悄悄改变”的决策。v2 需要下列显式修订：

| 编号 | 现行 | v2 提案 | 影响 |
|---|---|---|---|
| D07 | 自研编排器 + 共享黑板，不套 CrewAI | **保留自研编排器；黑板降级为事件投影/缓存；RunSpec + Evidence Ledger 是真源** | 必须改 `00/06/15`；旧“黑板唯一事实源”表述失效 |
| D04 | 工作区 = 路径注册，不复制文件 | **仍成立；但临时 PatchOverlay/TestSandbox 是执行副本，不是第二 Workspace** | 需在 `02/07` 补充执行世界定义 |
| D08 | 所有 AI 结论必须带 `file:line` 引用 | **强化为 EvidencePack + content_hash + snapshot_id + citation verifier** | 需改 `05/09/15` |
| D09 | 写文件、执行命令、合并变更必须人工审批 | **强化为 ExecutionPolicy + fail-closed + 零副作用前置 + 持久审计** | 需改 `07/15/17` |
| D06 | 索引使用单活动快照 | **保留并升级为 Snapshot Generation 与 freshness/stale 事件** | 需改 `03/05` |

未批准前，本文是设计提案；不得把上述变更写进 `00` 的决策表，也不得在代码里以“默认已改”处理。

## 14. 开放问题

| 编号 | 问题 | 当前建议 | 决策时点 |
|---|---|---|---|
| Q1 | 是否允许 LLM 生成 RunSpec？ | 允许生成候选，但必须经 GraphCompiler 校验与用户/Host 确认；不允许直接执行任意脚本 | H4 前 |
| Q2 | 何时引入受限 workflow DSL？ | H6，且只在 H1–H5 稳定后 | H6 前 |
| Q3 | 是否把 Session 与 Run 合成一张事件表？ | 是，用 `stream_kind` 区分；保留兼容投影 | H0 契约冻结 |
| Q4 | 是否引入 Redis 做通知？ | 可作为 pub/sub 与限流缓存，但绝不是真源 | H2 前 |
| Q5 | 多 workspace 并行 Run 如何隔离？ | `workspace_id + snapshot_id + run_id` 三重键，Policy 强制 | H4 前 |
| Q6 | 子 Agent 是否能写记忆？ | 默认禁止；只有显式 reflection node 且通过 policy/approval 才可写 | H4 前 |
| Q7 | 模型目录/配置变更是否影响已冻结 Run？ | 不影响；Run 使用 `spec_frozen` 时的模型绑定 | H4 前 |
| Q8 | v1 四臂实验是否重跑？ | 不重跑旧表；v2 结果新建 `harness_version=v2`，对比另算 | H7 |
| Q9 | ZCode 式并发 governor 是否首版实现？ | 先实现固定 seat 上限与 provider cap，自动学习后置 | H4 |
| Q10 | 文档何时改“已完成/未完成”？ | 每个 Phase 验收后同 PR 改 `00/17` 与相关设计文档 | 每阶段 |

## 15. 最终判断

CodeHive 不需要再靠“更多功能”证明题目。真正配得上「基于多智能体与代码知识库的软件研发协同智能平台」的设计是：

1. **代码知识库**从检索模块升级为版本化、证据化、可验证的认知底座；
2. **多智能体**从角色脚本升级为类型化、可编译、可恢复、受策略约束的协同执行图；
3. **Evidence Ledger**把两个核心焊成一条因果链，让每个结论、每次委派、每个 patch、每次测试、每次审批都能回放到同一份事实；
4. **Human、Sandbox、ToolPolicy、Projection**不再是补丁，而是 Harness 的一等公民；
5. DSH 提供运行内核的边界感，ZCode 提供类型化工作流与 journal 的 rigor，CodeHive 自己提供 pgvector 快照、代码图谱、`file:line` 证据、多智能体对照与 local-first 可解释性。

做到这五点，系统的亮点就不是“我们实现了 Chat、Runs、MCP、记忆、设置等很多页面”，而是可以清楚地说：**我们实现了一个把代码知识、协同决策、执行副作用和人类审批统一到可回放证据链的研发 Harness。** 这才是标题里两个关键词应有的重量。

## 附录 A · 证据索引

### CodeHive 现状

- `CH:README.md:292-314`：当前状态、四臂实验结论与“尚未实现”表述。
- `CH:docs/00-index.md:67-80`、`CH:docs/00-index.md:136-155`：核心决策、文档规则与状态表。
- `CH:docs/02-system-architecture.md:6-14`：local-first、快照、证据、人机协同、可替换原则。
- `CH:docs/05-code-knowledge-base.md:6-15`、`CH:docs/05-code-knowledge-base.md:23-35`、`CH:docs/05-code-knowledge-base.md:265-320`：KB 目标、管道、embedding 与检索。
- `CH:docs/06-multi-agent.md:6-15`、`CH:docs/06-multi-agent.md:28-46`、`CH:docs/06-multi-agent.md:89-95`、`CH:docs/06-multi-agent.md:124-188`、`CH:docs/06-multi-agent.md:278-330`：角色、状态机、黑板、工具、循环、Supervisor。
- `CH:docs/07-sandbox-and-testing.md:10-20`、`CH:docs/07-sandbox-and-testing.md:22-37`、`CH:docs/07-sandbox-and-testing.md:69-109`、`CH:docs/07-sandbox-and-testing.md:130-162`、`CH:docs/07-sandbox-and-testing.md:195-210`：威胁模型、模式、执行协议、结果与路径。
- `CH:docs/15-agent-harness.md:102-155`、`CH:docs/15-agent-harness.md:181-189`：运行时与已知边界。
- `CH:docs/17-remaining-work.md:79-90`、`CH:docs/17-remaining-work.md:99-146`、`CH:docs/17-remaining-work.md:148-156`：Harness 边界、安全审计与建议顺序。
- `CH:docs/24-dsh-architecture-alignment.md:1-25`：DSH 调研定位与 CodeHive 架构同构缺口。
- `CH:backend/app/agents/supervisor.py:47-78`、`CH:backend/app/agents/subagents.py:26-38`、`CH:backend/app/agents/change.py:645-700`、`CH:backend/app/sandbox/docker_runner.py:121-143`、`CH:backend/app/skills/commands.py:118-140`：当前实现边界。
- `CH:frontend/src/features/chat/AiPanel.tsx:71-1406`、`CH:frontend/src/features/chat/useChatSession.ts:243-289`：前端聚合状态与轮询补偿。

### DSH

- `DSH:docs/architecture.zh.md:7-25`、`DSH:docs/architecture.zh.md:55-65`、`DSH:docs/architecture.zh.md:85-126`、`DSH:docs/architecture.zh.md:128-175`：组合、核心包、轮次、会话日志与扩展点。
- `DSH:docs/cordis-primer.zh.md:7-31`：插件、服务、事件、effect。
- `DSH:docs/glossary.zh.md:7-21`：seam 与 scope。
- `DSH:docs/tool-execution-pipeline.zh.md:8-31`、`DSH:docs/tool-execution-pipeline.zh.md:66-67`：工具流水线与结果规范化。
- `DSH:docs/subsystems/approval.zh.md:9-33`、`DSH:docs/subsystems/approval.zh.md:84-88`：审批策略与审计。
- `DSH:docs/subsystems/sandbox.zh.md:9-43`：沙箱模式与逐调用策略。
- `DSH:docs/subsystems/web-client.zh.md:9-20`、`DSH:docs/subsystems/web-client.zh.md:36-54`、`DSH:docs/subsystems/web-client.zh.md:77-87`：Host/Client、model、重连。
- `DSH:docs/subsystems/conversation.zh.md:9-28`、`DSH:docs/subsystems/conversation.zh.md:276-299`：Conversation 与窗口回放。

### ZCode

- `ZCODE:docs/dynamic-workflow.md:10-27`、`ZCODE:docs/dynamic-workflow.md:72-96`、`ZCODE:docs/dynamic-workflow.md:127-159`：类型化工作流、分析、确认、生命周期。
- `ZCODE:docs/dynamic-workflow/launch.md:1078-1128`、`ZCODE:docs/dynamic-workflow/launch.md:2130-2140`：权限冻结、子 Agent 问题路由、headless bypass 边界。
- `ZCODE:docs/dynamic-workflow/concurrency.md:8-35`、`ZCODE:docs/dynamic-workflow/concurrency.md:82-101`：两层并发与 seat gate。
- `ZCODE:apps\zcode-cli\packages\dynamic-workflow\docs\execution-engine.md:18-31`、`ZCODE:apps\zcode-cli\packages\dynamic-workflow\docs\execution-engine.md:34-58`、`ZCODE:apps\zcode-cli\packages\dynamic-workflow\docs\execution-engine.md:91-101`、`ZCODE:apps\zcode-cli\packages\dynamic-workflow\docs\execution-engine.md:317`、`ZCODE:apps\zcode-cli\packages\dynamic-workflow\docs\execution-engine.md:691`、`ZCODE:apps\zcode-cli\packages\dynamic-workflow\docs\execution-engine.md:874`：术语、纯 engine、VM 边界、子 Agent 工具集、写副作用缓存、测试矩阵。

## 附录 B · 术语表

| 术语 | v2 定义 | 不是 |
|---|---|---|
| Code Knowledge Fabric | 版本化、证据化、可验证的代码认知底座 | 单纯向量库 |
| EvidencePack | 带 snapshot/path/line/hash/provenance 的模型上下文包 | 普通检索片段列表 |
| RunSpec | 冻结、可编译、可回放的类型化 Agent 执行图 | 一段 prompt 或自然语言计划 |
| AgentNode | 有输入/输出 schema、工具集、策略、预算的节点 | 人格角色 |
| NodeResult | schema 校验后的节点交接物 | 聊天回复 |
| Evidence Ledger | append-only session/run 事件真源 | 应用日志或 SSE 帧 |
| Projection | 从 ledger 重放出的 target snapshot | 第二份业务真相或 React state |
| ToolPipeline | 所有副作用的唯一入口 | 单个工具函数 |
| ExecutionPolicy | 冻结的效果、审批、沙箱与 enforcement 策略 | 危险关键词黑名单 |
| PatchOverlay | 临时副本中的候选变更 | 用户真实工作区 |
| ApplyGate | 审批后唯一写真实工作区的节点 | 普通 `write_file` |
| HumanGate | 图里的审批/决策节点 | 前端弹窗补丁 |
| Preset | 生成 RunSpec 的策略，保留实验对照 | 另一套运行时 |
