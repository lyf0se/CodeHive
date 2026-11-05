# 24 · DeepSeek Harness 整体设计分析与 CodeHive 对齐方案

> 版本：v0.1 · 2026-11-05  
> 对象：`deepseek-harness` 本地检出 `8bd07339`（`package.json` version `0.2.2-alpha.3`，2026-11-03）  
> 基线：`CodeHive` 本地检出 `1362f1d`（`feat/tiered-memory`，2026-11-05）  
> 上游：[02 · 系统架构](02-system-architecture.md)、[03 · 领域模型](03-domain-model.md)、[04 · API 规格](04-api-spec.md)、[15 · Agent Harness](15-agent-harness.md)  
> 下游：[09 · 评测](09-evaluation.md)、[17 · 剩余工作](17-remaining-work.md)、[20 · ThinkRail 设计分析](20-thinkrail-design-notes.md)

## 0. 阅读约定

- 本文中的 **DSH** 指 `D:\Develop\Code project\agent_develop\deepseek-harness`，**CodeHive** 指 `D:\Develop\Code project\agent_develop\CodeHive`。
- 证据引用采用 `仓库内路径:行号`；跨仓库路径分别以 `DSH:` 与 `CH:` 开头。行号来自上文列出的两个本地检出，升级任一仓库后必须重新核对。
- “对齐”指**对齐设计原则、运行模型、所有权与扩展边界**，不是把 Python/FastAPI/React 单体改写成 TypeScript/Cordis/pnpm 多包，也不是直接复制 DSH 源码。
- 本文是设计文档，不修改 `spec/`、业务代码、数据库结构或 API 契约；实施前仍需单独评审迁移版本与兼容策略。

## 1. 结论先行

1. **DSH 的核心不是侧边栏，而是一个可组合的 Agent 操作系统。** 所有产品能力都是插件；`profile → bundle → patch → overlay` 决定装配，`ctx.<key>` 服务、类型化事件与可逆 effect 决定运行时协作（`DSH:docs/architecture.zh.md:7-25`、`DSH:docs/cordis-primer.zh.md:7-13`）。
2. **唯一权威真源是仅追加的 Session 日志。** 模型历史、恢复、fork、transcript、遥测、持久 UI 回放都从日志派生；“模型可见即已记录”是硬约束，实时 token 只是进程内瞬态表现（`DSH:docs/architecture.zh.md:128-136`）。
3. **Agent loop 是薄驱动器，能力通过 seam 插入。** 轮次/步骤负责领取输入、准入消息、调用模型、执行工具；工具前后 waterfall、单调守卫、审批、沙箱、结果规范化和 UI 呈现彼此解耦（`DSH:docs/architecture.zh.md:85-126`、`DSH:docs/tool-execution-pipeline.zh.md:8-31`）。
4. **Host 与 Browser 分层明确。** Host 拥有权威状态、mutation 顺序、访问策略和流生产；Client model 维护可重连投影；Conversation 把同一事件窗口折叠成 Chat、Trajectory 等互不共享最终模型的 target view；Slots 只负责 React 组合（`DSH:docs/subsystems/web-client.zh.md:9-20`、`DSH:docs/subsystems/web-client.zh.md:36-75`）。
5. **CodeHive 已具备不少“功能同构”，但缺少“架构同构”。** 当前有多供应商模型、工具循环、子代理、技能、MCP、Hooks、审批、问答、目标、压缩、fork、导出、引用校验等能力；同时，权威状态仍是 `conversations/messages` 与 JSON 摘要、SSE 是一次性消费事件、审批是进程内 Future、多 Agent Run 与 Chat 分属两套运行模型（`CH:docs/15-agent-harness.md:102-155`、`CH:backend/app/services/chat/stream.py:38-74`）。
6. **最高 ROI 的对齐不是重写 UI，而是引入“事件日志 + 能力注册 + 统一轮次 + 重连投影”。** 先把后端事实模型收敛，再让 AI 侧边栏成为该事实模型的一个可替换 view；否则侧栏只能不断用本地 state 和轮询修补显示差异。
7. **保留 CodeHive 差异化。** local-first、PostgreSQL/pgvector 快照索引、`file:line` 引用校验、多智能体与沙箱测试、答辩可解释性都属于产品价值，不因对齐 DSH 而删除（`CH:docs/02-system-architecture.md:6-14`）。

## 2. DSH 整体设计

### 2.1 产品定义与系统边界

DSH 是“all-plugin Cordis agent harness”：它并不把模型调用、工具、会话、UI、设置、凭据等写死在一个应用内核里，而是让每个能力以插件形式贡献服务、事件和副作用；连 agent loop 本身也可被组合替换（`DSH:README.zh.md:5-9`、`DSH:docs/architecture.zh.md:9-11`）。

其运行边界由五层构成：

```text
启动与组合层
  profile / bundle / cordis.patch.yml / --patch / preset
    ↓ 生成一棵可检查、可覆盖的插件树
运行时能力层
  ctx.llm / ctx.tools / ctx.sessions / ctx.agents / ctx.approval / ctx.sandbox / ...
    ↓ service definition + provider + consumer
Agent 执行层
  inbox → turn → step → prepared call → assistant stream → tool batch → settlement
    ↓ 所有模型可见事实落入 SessionEvent
Host 控制与传输层
  Session Controller / Workspace Controller / Typert Remote / API Gateway / Connection
    ↓ baseline + cursor + increment + control snapshot
Browser 组合层
  Client model → UI adapter → Conversation target snapshot → Slots → React
```

这不是简单的前后端分层：**下半部分不允许成为第二份业务真相**。Host 决定权威状态，Browser 只维护按领域规则合并的本地投影（`DSH:docs/subsystems/web-client.zh.md:36-75`）。

### 2.2 组合模型：profile、bundle、patch

- **profile** 是 Harness home 中的具名组装，列出叠加的组合包，并可有自己的 `cordis.patch.yml`。
- **组合包** 是 Cordis 配置及挂载代码的分发格式；层叠顺序是 profile 中的有序 bundle → 各 bundle patch → home patch → `--patch` overlay；同一 id 的最后写入生效，patch 替换目标条目整个 `config`（`DSH:docs/architecture.zh.md:13-25`）。
- `dsh-base` 提供模型、工具、持久化、沙箱、审批、设置、凭据、遥测等共享层；`web-app`、`headless`、`sdk-app`、`acp-app` 只叠加各自表面；`sdk-minimal` 是显式完整树的例外（`DSH:docs/architecture.zh.md:21-23`）。
- 实际组合可读：`dsh-base` 以一次 `insert` 放置 `session`、`llm`、`agent`、`typert`、`settings`、`credentials`、`authorization` 等基础条目（`DSH:packages/bundle/base/cordis.patch.yml:15-47`）；`web-app` 再叠加 session/workspace controller、webserver、MCP manager、schedule、browser roster 等表面条目（`DSH:packages/bundle/web-app/cordis.patch.yml:36-159`）。
- 行顺序不是启动顺序；激活顺序由 `inject` 声明的服务可用性决定，配置 HMR 与启动器只是协调者（`DSH:packages/bundle/base/cordis.patch.yml:12-13`、`DSH:docs/architecture.zh.md:25-29`）。

**设计含义：** 部署差异、实验能力、第三方扩展不是 `if ... else` 散落在业务函数中，而是一棵可 dump、可覆盖、可审查的声明树。应用入口也统一通过具名 `dsh` profile，而不是让每个 demo、bin 或 SDK 私搭一棵应用树（`DSH:docs/architecture.zh.md:41-47`）。

### 2.3 运行时模型：Cordis 服务、事件、effect

Cordis 的五个概念决定了 DSH 的耦合方式（`DSH:docs/cordis-primer.zh.md:7-13`）：

| 概念 | 含义 | 对架构的作用 |
|---|---|---|
| Plugin | 贡献 Service 的对象，可用 `inject` + `apply(ctx)` | 能力可装卸、可替换 |
| Context | `ctx.<key>` 服务容器 | 消费者按稳定 key 查找，不导入实现 |
| `inject` | 声明服务依赖 | 启动顺序由依赖解析，而非手写编排 |
| Typed event | `emit` / `waterfall` / `parallel` / `serial` / `bail` | 观察、改写、扇出、顺序执行有明确语义 |
| Effect | `ctx.effect()` / `ctx.on()` 注册可撤销副作用 | reload/teardown 能完整收回贡献 |

事件分三个域：持久事实使用 **Session events**；进行中的 Agent 活动使用 `agent/*`；无需导入循环的 seam 策略使用能力事件（`DSH:docs/architecture.zh.md:69-81`）。waterfall 监听器必须调用 `next()` 才能继续委派，否则会截断策略链（`DSH:docs/cordis-primer.zh.md:17-31`）。

### 2.4 能力 seam：Service Definition / Provider / Consumer

seam 是完整的可替换能力，三种角色缺一不可：拥有 `ctx.<key>` 与词汇类型的 **Service Definition**、至少一个 **Service Provider**、以及注入该服务的 **Consumer**（`DSH:docs/glossary.zh.md:7-9`）。例如 shell、fs、sandbox、subagent、approval 都通过 seam 组合；替换一个提供方可以把整个执行世界搬到远程沙箱，而不必给每个工具写分支（`DSH:docs/architecture.zh.md:140-146`）。

`scope` 则把工具、提示词段、变量、限制和监听器限定到单个 Agent：只有全局与 agent scope 两层，父子关系由 lineage 数据表达，不通过 scope 继承；同名 scoped 注册遮蔽全局项，restriction 先过滤全局集合再合并 scope-local 项（`DSH:docs/glossary.zh.md:11-21`）。

### 2.5 核心包与职责

DSH 架构文档给出的最小内核是（`DSH:docs/architecture.zh.md:55-65`）：

| 包 | 职责 | `ctx` 键 |
|---|---|---|
| `core/session` | 仅追加 `SessionEvent` 日志与内存存储 | `ctx.sessions` |
| `core/system-prompt` | 提示词片段与工具 schema 组装 | `ctx.systemPrompt` |
| `core/tools` | 作用域工具注册表与执行流水线 | `ctx.tools` |
| `core/agent` | `Agent` 接口、注册表、`agent/*` 事件 | `ctx.agents` |
| `core/agent-loop` | 默认驱动实现 | `ctx.agentLoop` |
| `core/scope` | 按 agent 划分作用域的注册原语 | 库，无 ctx 键 |
| `llm/llm` | 消息/流式词汇与适配器 seam | `ctx.llm` |

仓库目录进一步覆盖 attachment、deliverables、compaction、context、subagent、team、jobs、workflow、todo、plan、goal、schedule、preset、guard、extensions、session-query、feedback、identity、settings、credentials、acp、interaction、boot、sdk、host、client、mcp 等领域（`DSH:AGENTS.md:14-64`）。这说明 DSH 把“产品功能”和“运行底座”统一按可组合包治理，而不是把全部功能塞进一个 service 文件。

### 2.6 轮次与步骤：一次模型请求不是一次聊天

一个 **step** 是一次模型请求加其调用的工具；一个 **turn** 包含零或多个 step，在领取首条输入前打开、在无欠账时关闭（`DSH:docs/architecture.zh.md:85-110`）：

```text
turn/start
  claim inbox input + queued message
  snapshot model selection; assemble prompt + step-admitted tool schemas
  agent/pre-step → reject | enter(messages, startsRequestSeries?)
  step/start → agent/request → prepareCall
  reconcile system/message; append user/message; log request/header + request/context
  derive + freeze model history
  stream prepared call → assistant/message | assistant/attempt
  tool/call → tools/pre-execute → guards → approval → tools/execute
           → tool body → projectContent → tools/post-execute → finalizeContent
           → tools/result → tool/result
  step/end → another request or next-step input? next step : agent/turn-stopping
turn/end
```

关键不变量：

- `prepareCall()` 绑定模型适配器后，才提交 system prompt 与已准入 user messages；任一异步阶段取消都不会提交两者（`DSH:docs/architecture.zh.md:118`）。
- 重试保留模型选择，不重复 assembly / `agent/pre-step`；request series 记录 header/context 变化（`DSH:docs/architecture.zh.md:114-120`）。
- 持久事件包括 `turn/*`、`step/*`、`system/message`、`user/message`、`assistant/message`、`assistant/attempt`、`tool/*`；`agent/assistant-stream` 的 start/chunk/end 是进程本地实时表现，Web follow adapter 是唯一远程消费方（`DSH:docs/architecture.zh.md:110-112`）。
- 模型可见输入必须先成为会话事件；新增模型可见输入必须扩展 `SessionEventMap`，而不是偷偷拼进 provider payload（`DSH:docs/architecture.zh.md:134`）。

### 2.7 会话日志：事实、派生与版本迁移

DSH 的 Session 是仅追加逻辑日志，`deriveMessages()` 从中投影模型历史；`assistant/message` 嵌入产生其组装内容的紧凑 stream，`assistant/attempt` 保存失败、重试、取消和 stream error 等 settlement，但不进入模型历史。fork、恢复、transcript、遥测和持久化都从持久 settlement 派生（`DSH:docs/architecture.zh.md:128-130`）。

持久格式采用明确的 generation：`session.jsonl[.zstd]` 与 `session.vN.jsonl[.zstd]`；`stat/list` 扫描目录选择最高规范 generation，`open` 只 Decode/校验并组合一次构建时静态确定的相邻迁移链；只读 open 不发布后继，写 open 才排他发布版本命名的新文件。已提交 generation 路径绝不重命名、替换或删除（`DSH:docs/architecture.zh.md:130-132`）。

投影 seam 由 `ctx.sessionProjections` 提供：注册单元折叠已提交事件，载体通过 `snapshot()` 读取客户端视图；领域服务持有句柄并提供业务方法，而不是让 UI 自己扫描全量日志（`DSH:docs/architecture.zh.md:136`）。

### 2.8 工具执行流水线与不可变结果

工具执行器处理原始批次、调度、取消、Session 的 `tool/call` 与 `tool/result` 日志；共享流水线依次经过 `tools/pre-execute` waterfall、单调 guard、可选 `ctx.approval`、`tools/execute` waterfall、工具体、`fs/*` 写入意图、`projectContent`、`tools/post-execute`、结果规范化、`finalizeContent`、`tools/result` 同步通知，最后写入单一模型可见结果和 UI 完成卡片（`DSH:docs/tool-execution-pipeline.zh.md:8-31`、`DSH:docs/tool-execution-pipeline.zh.md:66-67`）。

这里有三个重要边界：

- 工具调用先记录 `tool/call` 再执行；拒绝、审批失败和异常也有确定的结果路径。
- 超时、重试、指标等关注点包在 `tools/execute` waterfall；钩子、权限、沙箱等关注点不需要改工具本体。
- `tools/result` 观察的是冻结、可由 JSON 无损表示的权威结果，避免后置钩子产生第二份真源。

### 2.9 审批、沙箱、权限预设

审批是 fail-closed 的一次性授权：结果只有 `allowed-once / rejected / cancelled / unavailable`，`unavailable` 必须拒绝；每个请求获得新 `ApprovalRequestId`，用 `approval/asked` 与 `approval/decided` 审计事件配对（`DSH:docs/subsystems/approval.zh.md:9-29`、`DSH:docs/subsystems/approval.zh.md:84-88`）。按会话策略只有 `ask` 与 `never`；`never` 在服务内部、waterfall 分发前强制拒绝，后注册应答者无法绕过；生效策略来自最后一条 `approval/policy` 事件，回放可重建（`DSH:docs/subsystems/approval.zh.md:31-49`）。

沙箱把文件效果模式定义为 `read-only / workspace-write / danger-full-access`，并显式报告 `full / partial` 执行完整性；逐调用策略携带模式、工作区根、额外写入根与时间戳，消费方只解析一次再决定是否绕过约束（`DSH:docs/subsystems/sandbox.zh.md:9-43`）。权限预设把 sandbox mode 与 approval policy 打包成用户可切换的策略，并通过持久事件表达切换（`DSH:docs/capability-seams.zh.md:738-739`）。

### 2.10 Host 权威状态与 API Gateway

API Gateway 是严格生成的 Remote 协议，而不是手写 REST 集合：Typert 从 Host 签名生成 descriptor、codec、声明合并和 source map；Gateway 拥有 dispatch、取消、logical stream 和允许的 Host event 转发；Connection 拥有 carrier、请求关联、`/api` 信任检查、generation 与 envelope（`DSH:docs/api-gateway.zh.md:86-100`、`DSH:docs/subsystems/web-client.zh.md:28-34`）。

每个 controller 包成对拥有 Host face 与 Client face：Host 拥有权威 mutation 与 stream 生产，Client 维护 identity 稳定、与 React 无关的 model，并明确 baseline、cursor、replacement、resume 规则。Session follow 的首帧带 header、tail page、cursor 和 projection baseline；历史 journal 校验逻辑 `seq` 闭区间；重连以新 opening snapshot 原子替换窗口，`page()` 用于更早历史和 gap repair（`DSH:docs/subsystems/web-client.zh.md:36-75`、`DSH:docs/subsystems/web-client.zh.md:77-87`）。

### 2.11 Web Client：Conversation、Slots 与表现层

Web Client 的依赖方向固定为：`Host 状态 → Remote 传输 → Client model → UI adapter → Conversation/presentation → Slots → React`；presentation component 绝不接收 Cordis `ctx`、transport object 或其他插件实现（`DSH:docs/subsystems/web-client.zh.md:18-20`）。

Conversation 引擎把 `SessionEventLikeEntry` 中的持久 event 与 Client-only `assistant/live-chunk` 关联为稳定 `(kind, id)` Context；每个业务包注册 Definition，折叠确定性 State 并可选物化 Node；每个 target 注册 View Definition/Builder，生成自己的 snapshot。Chat 与 Trajectory 可以解释同一事件族，但不共享最终 display model（`DSH:docs/subsystems/conversation.zh.md:9-28`、`DSH:docs/subsystems/conversation.zh.md:56-72`）。

历史窗口更新遵守回放等价性：replace 重建窗口、prepend 只重放受影响 Context、append 只匹配当前输入；Definition 不得在热路径扫描完整事件窗口或所有 Context（`DSH:docs/subsystems/conversation.zh.md:276-288`）。Slots 则以编译期 `SlotMap` + 生命周期 ledger 管理 `single/list/keyed/chain` 与 `root/session-maybe/session` scope；组件只收到推导 props、child renderer、store、inject face 和 locale，永不接收 `ctx`（`DSH:docs/subsystems/slots.zh.md:19-27`、`DSH:docs/subsystems/slots.zh.md:54-89`）。

### 2.12 能力全景

除上述核心，DSH 通过独立包治理：附件、交付物/工作区变更、上下文引用、压缩、子代理、Agent Team、后台 jobs、workflow、todo、plan mode、同会话 goal、宿主级 schedule、preset、guard、extensions、session-query、feedback、settings、credentials、MCP、skill、sandbox、LSP、shell/terminal/SSH、browser/computer use、ACP、SDK、Host、Client、Web 等（`DSH:AGENTS.md:14-64`）。各子系统文档分别定义身份、事件、服务与回放语义，例如 subagent、goal、schedule、deliverables、attachment、MCP、skills、settings、workflow、agent-team（`DSH:docs/subsystems/subagent.zh.md:7`、`DSH:docs/subsystems/goal.zh.md:7`、`DSH:docs/subsystems/schedule.zh.md:8`、`DSH:docs/subsystems/deliverables.zh.md:11`、`DSH:docs/subsystems/attachment.zh.md:11`、`DSH:docs/subsystems/mcp.zh.md:5`、`DSH:docs/subsystems/skills.zh.md:9`、`DSH:docs/subsystems/settings.zh.md:7`、`DSH:docs/subsystems/workflow.zh.md:11`、`DSH:docs/subsystems/agent-team.zh.md:7`）。

**这不是“功能清单越多越好”，而是统一模式：** 每个能力都回答四个问题——权威事实是什么、通过哪个 service/event 暴露、如何回放、哪个 Client target 负责展示。

## 3. CodeHive 现状与差距

### 3.1 当前架构

CodeHive 是 local-first 的 FastAPI + React 应用：Browser 走 REST/JSON 与 SSE，FastAPI 内分 API / Service / KB / Agent / Sandbox / Worker，数据落到 PostgreSQL + pgvector、可选 Redis，工作区直接来自本地文件系统（`CH:docs/02-system-architecture.md:6-44`、`CH:docs/02-system-architecture.md:57-74`）。AI 侧边栏负责对话、引用、上下文用量、计划审批和 diff 裁决（`CH:docs/02-system-architecture.md:48-55`）。

现有 Agent Harness 已实现指令链、技能、MCP、内置工具、子代理、Hooks、记忆、上下文压缩、审批/提问、引用校验、中断、部分回答落库与评测（`CH:docs/15-agent-harness.md:102-155`、`CH:docs/15-agent-harness.md:158-186`）。前端也已演进出会话标签、队列/插话、发送行为、审批模式、计划模式、目标、反馈、上下文分解、改动文件、运行入口等能力（`CH:frontend/src/features/chat/AiPanel.tsx:71-273`、`CH:frontend/src/features/chat/AiPanel.tsx:858-959`）。

### 3.2 对照表

| 维度 | DSH 设计 | CodeHive 当前实现 | 差距性质 |
|---|---|---|---|
| 应用组合 | profile / bundle / patch / overlay，能力按 id 可覆盖（`DSH:docs/architecture.zh.md:13-37`） | FastAPI 模块 + `.env` / Settings 配置；能力多为函数分支（`CH:docs/02-system-architecture.md:57-68`） | 缺少可检查、可替换的能力装配树 |
| 服务边界 | `ctx.<key>` service + typed events + reversible effects（`DSH:docs/cordis-primer.zh.md:7-13`） | `services/chat/*` 与 `agents/*` 直接 import 协作（`CH:backend/app/services/chat/stream.py:17-31`） | 扩展点隐含在调用链中，卸载/覆盖语义不明确 |
| 权威事实 | 仅追加 `SessionEvent`，模型历史从日志派生（`DSH:docs/architecture.zh.md:128-136`） | `conversations` + `messages.content/citations/steps/todos/changed_files/context_stats`，另有 `agent_runs/steps/tool_calls`（`CH:backend/app/models/chat.py:15-60`、`CH:docs/03-domain-model.md:195-223`） | 展示态、执行态与模型历史混在同一实体；无法逐事件回放 |
| 轮次模型 | `turn/step/request/assistant/tool` 全链路事件（`DSH:docs/architecture.zh.md:85-126`） | `chat/stream` 中生成器工具循环 + `done` 后落库；AgentRun 另走编排器/Supervisor（`CH:backend/app/services/chat/tools.py:246-528`、`CH:backend/app/agents/orchestrator.py:388-455`） | Chat 与 Run 是两套生命周期，难以统一 inbox、续跑与投影 |
| 工具流水线 | 调用/结果先落日志，三段 waterfall + guard + approval + sandbox + 冻结结果（`DSH:docs/tool-execution-pipeline.zh.md:8-31`） | `_run_tool_loop` 内直接审批/执行/追加 tool message，产生 `step/todo/approval/question` 事件（`CH:backend/app/services/chat/tools.py:362-528`） | 策略与执行耦合，工具结果不是独立可回放事实 |
| 审批 | 会话级策略、审计事件、branded id、fail-closed（`DSH:docs/subsystems/approval.zh.md:9-33`、`DSH:docs/subsystems/approval.zh.md:84-88`） | 进程内 `_PENDING` dict + Future + 300s 超时，SSE 下发 id，HTTP POST 回填（`CH:backend/app/agents/interactions.py:18-59`、`CH:backend/app/api/chat.py:287-294`） | 多 worker/重启/重连不安全，审批不是持久事实 |
| 沙箱 | `SandboxMode` + 执行完整性 + 逐调用策略（`DSH:docs/subsystems/sandbox.zh.md:9-43`） | Docker/Subprocess runner；`!command`/hooks 仍系统 shell，按现状保留（`CH:docs/17-remaining-work.md:83-88`） | 策略词汇与逐调用证据不足；这是已知边界，不应假装已解决 |
| 传输 | generated Remote + follow/page + baseline/cursor + generation（`DSH:docs/subsystems/web-client.zh.md:28-34`、`DSH:docs/subsystems/web-client.zh.md:77-87`） | 一次性 `POST /chat/stream` SSE；事件名 `meta/step/todo/delta/part/reasoning/approval/question/error/done`（`CH:backend/app/api/chat.py:54-77`、`CH:frontend/src/lib/api.ts:531-545`） | 断线后无 cursor/增量恢复；历史事件不是可重新订阅的数据 |
| Client 状态 | Client model → UI adapter → Conversation snapshot → Slots（`DSH:docs/subsystems/web-client.zh.md:9-20`） | `useChatSession` 持有 messages/pending/interaction/queue，SSE handler 直接 patch React state（`CH:frontend/src/features/chat/useChatSession.ts:75-88`、`CH:frontend/src/features/chat/useChatSession.ts:359-443`） | UI state 与权威事实没有隔离；新增视图需重复拼接逻辑 |
| 重连 | 每类流自定义 replacement/resume，持久 journal 校验 seq（`DSH:docs/subsystems/web-client.zh.md:77-87`） | 活跃 AgentRun 时 4 秒轮询 `api.messages(limit=200)` 合并本地消息（`CH:frontend/src/features/chat/useChatSession.ts:243-289`） | 轮询是补偿手段，不是确定性投影 |
| 组合 UI | Slots、Conversation target、组件不收 `ctx`（`DSH:docs/subsystems/slots.zh.md:19-27`、`DSH:docs/subsystems/slots.zh.md:74-89`） | `AiPanel.tsx` 约 1400 行聚合多个 modal、tabs、history、composer、interaction、context（`CH:frontend/src/features/chat/AiPanel.tsx:705-1398`） | 展示扩展位未声明，功能继续向单文件堆积 |
| 多 Agent | scope/lineage、subagent provider、team DAG、workflow 等统一由 session 与 runtime 管理（`DSH:docs/glossary.zh.md:11-21`、`DSH:docs/subsystems/agent-team.zh.md:7`、`DSH:docs/subsystems/workflow.zh.md:11`） | `orchestrator` 与 `supervisor` 按模式生成 run/steps/tool_calls；Chat 子代理为只读工具（`CH:backend/app/agents/orchestrator.py:388-455`、`CH:backend/app/agents/supervisor.py:238-537`、`CH:docs/15-agent-harness.md:122-126`） | 需要保留可解释的论文机制，但统一到同一事实模型 |
| 引用与知识库 | DSH 有 session/workspace/reference，但无 CodeHive 式快照图谱 | pgvector 快照、符号/关系、`file:line` 引用校验（`CH:docs/02-system-architecture.md:6-14`） | **CodeHive 优势，应保留并成为 CodeHive 专属 seam** |

### 3.3 当前已有、不要重复造的部分

以下功能已经存在，对齐时应包装成事件/投影，而不是重写：

- 会话列表、标题搜索/分页、重命名、归档、删除、fork、导出、上下文统计、目标、反馈、压缩（`CH:backend/app/api/chat.py:80-252`）。
- 消息分页、重新生成、编辑重发、插话、队列、停止、审批/提问交互（`CH:frontend/src/features/chat/useChatSession.ts:291-622`）。
- 技能、`@file`、`!command`、MCP、Hooks、记忆、引用校验、注入防护（`CH:docs/15-agent-harness.md:102-155`）。
- 引用跳转、上下文环、会话标签、历史弹层、PromptDialog、MessageList、InteractionCards 等前端组件（`CH:frontend/src/features/chat/AiPanel.tsx:705-1398`）。
- Agent Runs 的创建、详情、审批、恢复、应用 diff、取消、PR 草稿/检查/测试/事件（`CH:backend/app/api/agents.py:70-409`）。

### 3.4 主要风险

| 风险 | 当前证据 | 后果 |
|---|---|---|
| 刷新/重连丢失过程语义 | 部分回答仅在中断时落库，`done` 才形成最终 message（`CH:backend/app/services/chat/stream.py:38-74`、`CH:backend/app/services/chat/stream.py:278-314`） | 步骤、工具调用、审批、推理与回答不能按逻辑 seq 复现 |
| 多 worker 审批不可达 | `_PENDING` 是单进程字典（`CH:backend/app/agents/interactions.py:26-35`） | 回填请求可能落到无 Future 的 worker；重启后决策丢失 |
| SSE 一次性消费 | `chat_stream` 直接把 generator 包装成 `StreamingResponse`（`CH:backend/app/api/chat.py:54-77`） | 没有 follow/page/cursor，历史与实时是两条数据源 |
| Chat 与 Run 事实割裂 | Chat 落 `messages`，Run 落 `agent_runs/steps/tool_calls` | 侧栏、Run Detail、Settings 各自拼接，难以形成统一 Session view |
| UI 状态即权威状态 | SSE handler 直接 map 到 `messages`（`CH:frontend/src/features/chat/useChatSession.ts:359-443`），活跃 Run 靠轮询修正 | 新增 Trajectory/Diff/Team 视图会重复实现合并规则 |
| 扩展继续堆积到中央文件 | `AiPanel.tsx` 同时承担 shell、history、tabs、composer、modal、interaction、context | 违反 DSH 的 owner/extension 边界，测试与评审成本上升 |

## 4. 对齐目标与设计原则

### 4.1 目标

把 CodeHive 的 AI 能力从“一组围绕 HTTP 流组织的函数”升级为“一个以会话事件为权威事实、以能力 seam 为扩展边界、以 Client projection 驱动 AI 侧边栏”的系统；同时保持现有 REST/SSE、页面、数据库、评测与答辩能力可用。

### 4.2 原则

1. **事实先行，展示后行**：先定义持久事件，再定义模型历史投影、Client snapshot、React 组件。
2. **模型可见即已记录**：所有进入 provider 请求的 system/user/tool/context/attachment 都能从日志重建。
3. **Host 权威，Client 投影**：PostgreSQL 是权威存储，Browser 只保存可按 generation 替换的窗口。
4. **统一 inbox 与 turn**：Chat 普通问答、Agent Run、goal 续跑、schedule 投递最终都进入同一轮次模型。
5. **工具策略外置**：审批、沙箱、Hooks、结果规范化、引用校验挂在流水线扩展点，不改工具体。
6. **fail-closed**：审批不可用、策略未知、generation 不可解析、会话窗口 gap 未补齐时拒绝或显式降级，不静默放行。
7. **兼容优先**：新增 v2 事件/协议，现有 `conversations/messages` 与 SSE 先作为投影和兼容适配层，不要求一次性大爆炸迁移。
8. **不移植技术壳**：不引入 Cordis、pnpm workspace、TypeScript Host、Typert 代码生成；用 Python Protocol/registry、FastAPI、Pydantic、SQLAlchemy、React Query/Zustand 实现等价边界。
9. **保留产品差异**：快照索引、图谱、`file:line` 引用、多智能体对照实验、沙箱测试均为 CodeHive-first provider。
10. **可验证**：每个阶段都能用现有 pytest、Vitest、Playwright、benchmark runner 与人工轨迹回放验收。

### 4.3 非目标

- 不把 DSH 的 Web UI 视觉、侧边栏布局或多语言字典搬到 CodeHive。
- 不把 PostgreSQL 换成 JSONL 文件，也不把 React/Tailwind 换成 DSH 的 CSS Modules/Slots 实现。
- 不在本设计内承诺完整 OS 级沙箱、插件市场、ACP、Desktop、远程多用户、OAuth、计费或产品遥测。
- 不删除 `orchestrator/supervisor` 的论文可解释机制，也不把 benchmark 结果重新定义成新指标。

## 5. 目标架构

### 5.1 分层图

```text
┌──────────────────────────────────────────────────────────────┐
│ CodeHive Assembly（配置 + 能力注册表）                        │
│ settings.yaml / .env / workspace overrides / feature flags   │
│ registry: llm, retrieval, tools, sandbox, skills, mcp, ...   │
└───────────────────────────┬──────────────────────────────────┘
                            ↓ inject by stable key
┌──────────────────────────────────────────────────────────────┐
│ Host Runtime（FastAPI 进程内，不依赖 Browser 存活）          │
│ SessionLog + SessionController + TurnEngine + Inbox           │
│ ToolPipeline + ApprovalService + SandboxPolicy + Projections  │
│ CodeGraph/Retrieval/Citation/Skills/MCP/Hooks/Memory providers│
└──────────────┬────────────────────────────┬───────────────────┘
               │ append / snapshot          │ commands / decisions
┌──────────────▼──────────────┐  ┌──────────▼───────────────────┐
│ PostgreSQL（权威事实）      │  │ API boundary                  │
│ conversation_events         │◄─┤ REST compat + follow/page     │
│ projections / run ledger    │  │ commands + interaction resolve│
│ existing tables as views    │  │ SSE compat adapter            │
└─────────────────────────────┘  └──────────┬───────────────────┘
                                             ↓
┌──────────────────────────────────────────────────────────────┐
│ Browser Client model（与 React 无关）                         │
│ SessionWindow(events, seq, cursor, generation)                │
│ CommandQueue / InteractionState / ProjectionBaseline           │
└───────────────────────────┬──────────────────────────────────┘
                            ↓ deterministic fold
┌──────────────────────────────────────────────────────────────┐
│ Conversation targets                                         │
│ chat / trajectory / run-detail / diff / context / settings    │
└───────────────────────────┬──────────────────────────────────┘
                            ↓ props only
┌──────────────────────────────────────────────────────────────┐
│ AI Sidebar React surface                                      │
│ AiPanel → MessageList / Composer / InteractionCards / ...     │
└──────────────────────────────────────────────────────────────┘
```

### 5.2 组合层：Python 版“可检查装配树”

新增 `backend/app/runtime/assembly.py`（建议名）：

- `CapabilityRegistry`：以稳定 key 注册 `ServiceDefinition`、provider factory、config schema 与 `inject` 依赖；启动时按依赖拓扑解析，产出 `ResolvedAssembly` 与 dump API。
- `Profile`：命名装配，如 `local-web`、`benchmark`、`headless-eval`；每层是 Python/YAML 可覆盖的 ordered patch，最后写入生效。
- `EffectRegistry`：注册工具、事件监听、投影、SSE adapter 时返回 disposer；测试重载或关闭时逐项撤销。
- `CapabilitySnapshot`：只读暴露当前 provider id、config 摘要、依赖和 activation 状态，供 Settings/诊断页与答辩展示。

与 DSH 的等价关系：profile/bundle/patch ↔ `Profile` layered config；`ctx.<key>` ↔ `CapabilityRegistry`；`ctx.effect/on` ↔ `EffectRegistry`；`dsh --dump-config` ↔ `CapabilitySnapshot` 导出。保留 Python import 与显式实例，不追求运行时热插拔第三方 JS 包。

### 5.3 事实层：`conversation_event` 与投影

新增建议表 `conversation_events`：

```text
conversation_events
  id                bigint identity / uuid
  conversation_id   uuid FK
  workspace_id      uuid FK
  turn_id           uuid/null
  step_id           uuid/null
  seq               bigint         -- conversation 内单调递增
  event_type        text           -- 判别联合
  actor             text           -- user/assistant/tool/system/scheduler
  payload           jsonb          -- 已验证 Pydantic model 的 dict
  model_visible     bool           -- 是否参与 derive_model_messages
  created_at        timestamptz
  causation_id      text/null      -- request/approval/tool call 关联
  UNIQUE(conversation_id, seq)
  INDEX(workspace_id, conversation_id, seq)
```

首版事件族：

| 事件族 | 事件 | 作用 |
|---|---|---|
| lifecycle | `turn/start`, `turn/end`, `step/start`, `step/end` | 轮次/步骤边界、统计、UI Location |
| input | `user/message`, `context/injection`, `interjection/accepted` | 模型可见输入与来源 |
| prompt | `system/message`, `request/header`, `request/context` | 模型/配置快照与可重建请求 |
| assistant | `assistant/delta-appended`（可只投影）, `assistant/message`, `assistant/attempt` | 流式表现与 settlement |
| tool | `tool/call`, `tool/result`, `tool/approval-asked`, `tool/approval-decided` | 调用、冻结结果、审批审计 |
| interaction | `question/asked`, `question/answered` | `ask_user` 持久问答 |
| policy | `approval/policy`, `sandbox/policy`, `permission/preset` | 可回放的策略变化 |
| workspace | `workspace/changed`, `deliverable/presented`, `citation/verified` | 改动、交付物、引用证据 |
| run | `run/created`, `run/state-changed`, `subagent/started`, `subagent/settled` | 把 AgentRun 与 Chat 统一到同一 Session |
| summary | `context/compacted`, `memory/updated` | 压缩和记忆的显式事实 |
| terminal | `turn/interrupted`, `error/raised` | 取消、失败与部分回答原因 |

**增量 delta 不进入权威日志作为模型历史**：实时 token 仍走 SSE/WebSocket；在 settlement 时把完整紧凑 stream 写入 `assistant/message`，或在中断时写 `assistant/attempt + turn/interrupted`。这样既满足“实时 UI 增量”，又满足“历史可按 seq 回放”（对应 `DSH:docs/subsystems/conversation.zh.md:70-72`）。

投影建议：

- `ModelMessageProjection`：只折叠 `model_visible=true` 的事件，产出 provider payload；禁止从 `messages.content` 再拼一份。
- `ChatViewProjection`：用户消息、assistant 正文、reasoning、steps、todos、citations、changed files、审批卡片、错误、统计。
- `TrajectoryProjection`：Run Detail / Trace 时间线 / 协作图 / 工具调用树。
- `ContextProjection`：上下文用量、压缩前后、引用与注入来源。
- `SessionListProjection`：标题、更新时间、归档、未读、活跃 turn、run 状态。

现有 `messages` 与 `agent_runs/steps/tool_calls` 在迁移期作为**兼容投影**继续写入：新事件生效后由 projector upsert，旧 API 只读这些投影；待所有读路径迁移后再决定是否停止写入。不要在同一轮里同时让两个写入方改同一字段。

### 5.4 执行层：统一 TurnEngine

新增 `backend/app/runtime/turn_engine.py`（建议名），职责严格收窄：

1. 从 `Inbox` 领取下一条输入、插话或 goal/schedule 续跑请求；创建 `turn/start`。
2. `prepare_call()`：快照模型选择、系统提示词、工具 schema、代码上下文、技能、记忆、引用与附件；写 `request/header` 与 `request/context`。
3. `claim` 阶段由 `pre_step` 策略链决定 `accept / rewrite / reject`；拒绝时关闭不含 step 的 turn。
4. 绑定 LLM adapter，冻结 `ModelMessageProjection`，发起流式请求；实时 chunk 只发布给活连接。
5. settlement 写 `assistant/message` 或 `assistant/attempt`。
6. 工具批次交给 `ToolPipeline`，每个 `tool/call`/`tool/result` 独立持久。
7. 若仍有工具欠账或 inbox 新输入，开下一 step；否则 `turn/end`。

Chat、`AgentRun`、Supervisor、子代理最终映射到同一 `turn` 生命周期；`single/direct/multi/supervisor` 是 **preset**，不是不同内核。`orchestrator` 的 Spec/黑板/返工与 `supervisor` 的工具循环可以保留为 preset 内策略，但结果必须写回统一事件日志。

### 5.5 能力 seam 与工具流水线

在 `backend/app/runtime/capabilities.py`（建议名）定义 Python Protocol + Pydantic contract：

| Seam key | Definition | Provider 示例 | Consumer |
|---|---|---|---|
| `llm` | `LLMAdapter` | OpenAI-compatible、DeepSeek、Ollama | TurnEngine |
| `retrieval` | `RetrievalProvider` | pgvector 快照、hybrid、rerank | prepare_call |
| `citation` | `CitationVerifier` | `file:line` 快照校验 | post-settlement |
| `tools` | `ToolRegistry` | builtin、MCP、skill、subagent | TurnEngine |
| `sandbox` | `SandboxProvider` | subprocess、Docker | shell/test hooks |
| `approval` | `ApprovalService` | Browser answerer、headless never | ToolPipeline |
| `memory` | `MemoryProvider` | memory.md、tiered memory | prepare_call / tools |
| `skills` | `SkillRegistry` | 用户/项目/嵌套 | command plane / tools |
| `projections` | `ProjectionRegistry` | chat、trajectory、context | API / Browser |
| `transports` | `StreamTransport` | SSE compat、WS follow | Browser model |

`ToolPipeline` 顺序固定：

```text
tool/call(log)
 → pre_execute waterfall(hooks, policy, permission preset)
 → monotonic guards(path guard, prompt guard, plan-mode block)
 → approval.request(ask | never, persisted audit, fail-closed)
 → execute waterfall(timeout, retry policy, metrics)
 → tool body + fs/write-intent + sandbox policy
 → project_content(result)
 → post_execute waterfall(citation, memory, hook notes, redaction)
 → normalize/finalize → tools/result(notify) → tool/result(log)
```

`ask_user`、`remember`、MCP 危险调用、`!command`、`apply_patch`、`run_tests` 都通过同一 gate，不再在 `_run_tool_loop` 中分散判断（现状见 `CH:backend/app/services/chat/tools.py:362-528`、`CH:backend/app/services/chat/stream.py:348-383`）。

### 5.6 审批与高危动作

- `ApprovalService.request()` 先写 `tool/approval-asked`，再等待 answerer；决定后写 `tool/approval-decided`。结果采用 `allowed-once / rejected / cancelled / unavailable`，`unavailable` 一律拒绝。
- Browser answerer 通过 `POST /sessions/{id}/interactions/{request_id}` 回填；服务按 `request_id + conversation_id + expected_generation` 查找持久 pending，不再依赖单进程 Future。
- 策略事件 `approval/policy` 由 Host 写入；`never` 在分发前直接拒绝。
- **零副作用前置**：所有高风险工具在 approval decided 为 `allowed-once` 前不得写文件、执行命令、调用 MCP、写记忆或发起外部网络；`tool/call` 日志与 UI 卡片是只读审计，不算业务副作用。
- 取消/超时显式写 `cancelled/unavailable`；迟到答案丢弃，不产生第二次授权。

### 5.7 传输层：兼容 SSE + 新 follow/page

保留 `POST /chat/stream` 为 **SSECompatAdapter**：它订阅 TurnEngine 的实时 event bus，把新事件翻译成现有 `meta/step/todo/delta/part/reasoning/approval/question/error/done`，所以老前端无需一次改完（`CH:backend/app/api/chat.py:54-77`、`CH:frontend/src/lib/api.ts:531-545`）。

新增（建议命名，实施时再定稿）：

```text
GET  /api/sessions/{id}/events?after_seq=&limit=       # 历史 page / gap repair
GET  /api/sessions/{id}/follow?cursor=&generation=     # baseline + increment（SSE 或 WebSocket）
POST /api/sessions/{id}/commands                       # prompt / stop / queue / interject / fork / compact
POST /api/sessions/{id}/interactions/{request_id}      # approval / question decision
GET  /api/sessions/{id}/projections/{target}           # baseline snapshot
GET  /api/sessions/catalog?workspace_id=&q=&limit=     # list projection
```

`follow` opening frame 必须带 `generation`、`header`、当前 tail page、`cursor`、完整 projection baseline；每条事件带 `conversation_id + seq`；Client 校验 seq 连续区间，缺口用 `events?after_seq` 补齐，generation 改变时原子替换窗口（对齐 `DSH:docs/subsystems/web-client.zh.md:48`、`DSH:docs/subsystems/web-client.zh.md:77-87`）。

命令与决策是幂等 HTTP 调用：携带 client-generated `command_id` / `request_id`，重复提交返回同一结果，不重复启动 turn 或工具。

### 5.8 Browser Client model 与 AI 侧栏

新增 `frontend/src/features/chat/session/`（建议名）：

- `SessionClient`：与 React 无关，持有 `eventWindow`、cursor、generation、pending commands、interaction state、projection baseline；负责 baseline/replace/append/prepend/gap repair。
- `conversationDefinitions.ts`：每种业务节点一个 `match/update` 定义，使用稳定 `(kind, id)`，按 seq 折叠 State；定义不得扫描全窗口。
- `targets/chat.ts`：生成 `ChatSnapshot`，字段覆盖当前 `UiMessage`、steps、todos、citations、changedFiles、context、interactions、run links。
- `targets/trajectory.ts`、`targets/context.ts`、`targets/sessionList.ts`：分别供 Run Detail、ContextBreakdown、历史面板消费，互不共享最终 display model。
- `useSessionProjection()` / `useChatSnapshot()`：只把 snapshot 与 command callback 暴露给 React；组件不接触 transport object、event bus 或 raw `ctx`。

`AiPanel.tsx` 逐步拆成 shell / header / session-tabs / history / message-list / composer / interaction / context / settings-actions 等 seat 组件；不引入 DSH 的 SlotMap 类型系统，但采用相同规则：**组件只接收 props，扩展通过显式 registry 与 child slot props 注册，owner 负责生命周期**。

AI 侧边栏最终的职责只剩：

1. 选择当前 Workspace / Session / target view；
2. 渲染 `ChatSnapshot` 与交互卡片；
3. 把用户输入、停止、编辑、重新生成、审批、提问、fork、compact 等转成 typed command；
4. 展示引用、diff、上下文、错误与 run 链接；
5. 不保存第二份执行真相、不自己推断轮次状态、不轮询拼接历史。

### 5.9 能力映射：DSH → CodeHive

| DSH 概念 | CodeHive 目标实现 | 保留的 CodeHive 特性 |
|---|---|---|
| Cordis Context | `CapabilityRegistry` + explicit dependency resolution | Python/FastAPI 进程模型 |
| Profile/Bundle/Patch | `Profile` + ordered YAML/Python overrides + `CapabilitySnapshot` | `.env` / Settings UI / local-first defaults |
| SessionEvent | `conversation_events` + Pydantic discriminated union | PostgreSQL/pgvector 事务与查询 |
| `deriveMessages()` | `ModelMessageProjection` | 快照检索上下文、引用校验 |
| `ctx.tools` | `ToolRegistry` / `ToolPipeline` | builtin、MCP、skills、explore_code |
| `ctx.approval` | `ApprovalService` +持久 interaction | 现有审批模式与 UI 卡片 |
| `ctx.sandbox` | `SandboxProvider` / `SandboxPolicy` | subprocess + Docker runner |
| `ctx.subagents` / team | TurnEngine preset + run/subagent events | 黑板、Spec、单/多/Supervisor 对照 |
| `ctx.goals` / schedule | goal/schedule inbox events | 当前 conversation goal、benchmark runner |
| `ctx.sessionProjections` | `ProjectionRegistry` | 上下文统计、改动文件、Run Detail |
| API Gateway / follow | REST commands + `follow/page` | 现有 SSE compat、API token |
| Client model | `SessionClient` | React Query/Zustand 已有 store |
| Conversation targets | chat / trajectory / context / session-list builders | AiPanel、MessageList、ContextBreakdown |
| Slots | 显式 React seat registry + props-only component | Tailwind、现有设计系统/i18n |

## 6. 端到端数据流

### 6.1 用户提问

1. AI 侧栏调用 `SessionClient.submit({ type: 'prompt', text, references, model, approval_mode, command_id })`。
2. `POST /sessions/{id}/commands` 校验 workspace、token、command id 幂等；`Inbox.append()` 写持久输入并返回 `accepted`。
3. TurnEngine 领取输入，写 `turn/start` → `request/header` → `request/context` → `user/message` / `context/injection`。
4. prepare_call 从 `ModelMessageProjection` 冻结 provider payload，绑定 LLM adapter；实时 delta 只走 active transport。
5. settlement 写 `assistant/message` 或 `assistant/attempt`；引用校验写 `citation/verified`；上下文统计写 `context/stats`；最终写 `turn/end`。
6. projector 更新 `messages`、`ChatViewProjection`；follow 把 seq 增量发给 Browser；SSECompatAdapter 同时产生老 `delta/done`。
7. `SessionClient` 按 seq 折叠；`ChatSnapshot` 更新；`MessageList/Composer` 只按 props 渲染。

### 6.2 工具调用与审批

1. 模型产生 tool call → Host 先写 `tool/call`，UI 立即显示 pending card。
2. pre_execute waterfall 执行 hooks、plan-mode 与权限预设；monotonic guards 可拒绝。
3. 需要审批时 `ApprovalService` 写 `tool/approval-asked`，follow 发交互卡片；**工具体未执行**。
4. 用户决定 → Host 写 `tool/approval-decided`；只有 `allowed-once` 才进入 execute。
5. 工具结果经 post_execute、引用/记忆/redaction、normalize/finalize 后写 `tool/result`；模型只看到这份单一结果。
6. 拒绝、取消、超时、unavailable 都写确定性结果事件，UI 与后续模型历史从同一事实派生。

### 6.3 刷新、重连与分页

1. Browser `follow` 收到 opening baseline（header + tail page + cursor + projection snapshot）并原子替换窗口。
2. 实时 append 只折叠当前 input；发现 seq gap 时暂缓应用后续事件，用 `events?after_seq` 补齐。
3. 用户向前翻页时 prepend 更早 page，只重放受影响的 `(kind, id)` Context；已有 keyed Node value 不被无意义替换。
4. 刷新后不依赖本地 `streaming` 临时消息：所有已 settlement 的 assistant、tool、approval、error 都从事件恢复；仅 active-generation 的瞬态 chunk 可以丢弃。
5. 活跃 AgentRun 的 4 秒轮询在 follow/projection 稳定后移除，保留为 feature flag 下的 fallback 一个发布周期。

## 7. 数据与 API 迁移设计

### 7.1 数据库

新增迁移（建议一个 revision 内完成，便于回滚）：

- `conversation_events`、唯一 `(conversation_id, seq)` 与 workspace/seq 索引。
- `conversation_projections`（或按 target 分表）：`conversation_id`, `target`, `last_seq`, `schema_version`, `snapshot jsonb`, `updated_at`。
- `session_commands`：`command_id`, `conversation_id`, `status`, `result`, `created_at`，用于幂等。
- `interaction_requests`：`request_id`, `conversation_id`, `kind`, `status`, `asked_seq`, `decided_seq`, `expires_at`, `decision`。
- `conversations` 增加 `event_head_seq`、`active_turn_id`、`generation`、`last_generation_at`；旧字段保留。

不删除 `messages`、`agent_runs`、`agent_steps`、`tool_calls`；先双读/兼容写，后按读路径收敛。

### 7.2 回填与兼容

- 新会话直接写事件；旧会话在首次打开时由 `BackfillProjector` 从 `messages` / `agent_runs` 生成只读历史 events，标记 `source=legacy`，并创建当前 projection baseline。
- `GET /api/conversations/{id}/messages` 继续返回兼容视图；内部改为读 `ChatViewProjection`，字段保持 `CH:docs/04-api-spec.md:490` 的契约。
- `POST /api/workspaces/{id}/chat/stream` 继续工作；内部订阅 TurnEngine，并翻译事件；新增 `X-CodeHive-Protocol: v2` 或 query opt-in 供新前端切换到 follow/page。
- `POST /api/chat/interactions/{id}` 保留一个周期，内部转到新 `/sessions/{id}/interactions/{request_id}`；旧进程内 `_PENDING` 在全部流量切走后删除。
- 导出、fork、compact、goal、feedback、archive 等命令在新协议中以事件为输入；旧 REST 结果形状不变。

### 7.3 版本规则

- 事件 `schema_version` 单调；新增可安全忽略字段不升大版本，改变既有 discriminator 语义才升版本。
- 每条事件 payload 由 Pydantic discriminated model 校验；未知 type 在严格模式 fail loud，在只读兼容模式投影为 `unsupported` 卡片并保留原文，不猜测。
- projection 可重建：删除 projection 行后，从 `conversation_events` 按 seq 重放必须得到同样的 `last_seq` 与 snapshot；这是回归测试硬门槛。

## 8. 分阶段实施

### Phase 0 · 基线与契约冻结（不改产品行为）

- 固定本文所引源码版本；补齐现有 SSE 事件的 golden fixtures、审批超时/拒绝、断线部分回答、Run 轮询合并、SSE 重放等回归测试。
- 定义 `conversation_events` Pydantic 模型、seq/cursor/generation 规则与 `command_id` 幂等语义。
- 输出当前 API 到新 command 的映射清单；不改动任何现有响应形状。

**验收**：后端 `uv run pytest -q`、前端 `npm run typecheck && npm run test` 通过；golden fixtures 覆盖全部现有 SSE 事件名，且与旧实现输出逐字段一致。

### Phase 1 · 事件日志与投影（最高 ROI）

- 建表；TurnEngine 先只接管普通 Chat；写 lifecycle/input/prompt/assistant/tool/interaction/citation/context 事件。
- 实现 `ModelMessageProjection`、`ChatViewProjection`、`SessionListProjection`；旧 `messages` 表由 projector 写入。
- `SSECompatAdapter` 从新事件生成旧 SSE；`follow/page` 提供只读 baseline 和增量，前端仍可走旧流。

**验收**：同一会话从事件重放得到的 model messages 与旧 `prepare_chat` payload 一致；刷新/重开后步骤、todo、引用、改动文件、审批结果不丢失；断线后按 cursor 补齐 gap；旧 `/chat/stream` 响应兼容。

### Phase 2 · 统一工具流水线与持久审批

- 把 `_run_tool_loop`、命令展开、MCP、remember、ask_user 的审批/执行/结果逻辑迁移到 `ToolPipeline`。
- `ApprovalService` 落 `interaction_requests` 与 `approval-asked/decided`；删除进程内 Future 作为真源，保留 shim。
- 引入 `SandboxPolicy` 词汇与逐调用策略证据；不扩大现有系统 shell 权限，`!command`/hooks 的已知边界仍显式披露。

**验收**：拒绝/超时/刷新/多 worker 回填都不会产生工具副作用；每个工具调用有且只有一个冻结 `tool/result`；Hooks、plan-mode、路径守卫、引用校验结果与旧行为等价；fail-closed 有聚焦测试。

### Phase 3 · Client model 与 Conversation targets

- 实现 `SessionClient`、`conversationDefinitions`、chat/context/session-list targets；`useChatSession` 从 transport/state 聚合器退化为 snapshot + command adapter。
- `AiPanel` 按 seat 拆分；新建组件不接收 raw event/SSE handler，只接收 props 与 command callback。
- 用 follow/projection 替换活跃 Run 的 4 秒轮询；保留开关回退一个周期。

**验收**：replace、append、prepend、gap repair、generation 替换五类测试与完整窗口回放等价；重复 delta 保持同一业务 key；组件测试断言用户可见行为而非 React hook 内部；Vitest/Playwright 通过。

### Phase 4 · Chat / Run / Subagent / Goal 统一

- `orchestrator`、`supervisor`、子代理、AgentRun 状态机改为 TurnEngine preset；Run 事件写入同一 conversation log。
- trajectory target 接管 Run Detail / Trace / 协作图；Chat target 与 Trajectory target 解释同一事件族但保持独立 snapshot。
- goal/schedule/interjection 统一进入 Inbox；保留 `single/direct/multi/supervisor` 对照实验参数与指标。

**验收**：E/F 组 benchmark 的 run ledger、patch、tests、citations、轨迹字段与旧口径可比；同一 Run 从 Chat、Run Detail、导出三处看到的 step/tool/state 一致；fork 后事件窗口与 projection 可独立重建。

### Phase 5 · Assembly 与扩展治理（可选）

- `CapabilityRegistry`、Profile layered config、`CapabilitySnapshot` 与 EffectRegistry 上线；Settings 展示当前 provider/配置来源。
- 新增能力必须同时提交 Definition、Provider、Consumer、事件契约、projection 与测试；禁止在中央 loop 加专用 `if`。
- 再评估是否引入插件市场、外部插件进程、ACP、完整 OS 沙箱；这些不是本次对齐的交付条件。

**验收**：`dump assembly` 输出可解释树；替换 LLM/retrieval/sandbox provider 不改 TurnEngine；卸载 provider 后相关 effect 全部撤销；文档与配置目录同步。

## 9. AI 侧边栏的具体对齐清单

| 侧栏能力 | 当前落点 | 对齐后 owner | 用户可见变化 |
|---|---|---|---|
| 会话列表 / 标签 / 历史 / 搜索 | `AiPanel` + `useChatSession`（`CH:frontend/src/features/chat/AiPanel.tsx:783-858`、`CH:frontend/src/features/chat/AiPanel.tsx:858-898`） | `SessionListProjection` + `SessionClient` | 刷新后标签、活跃状态、未读与当前 generation 一致 |
| 消息 / 流式回答 | SSE `onDelta/onDone` 直接改 messages（`CH:frontend/src/features/chat/useChatSession.ts:385-443`） | `ChatViewProjection` + `assistant/message` settlement | 重连后同一回答、步骤、引用、改动文件可复现 |
| 步骤 / todo / reasoning | `onStep/onTodo/onPart/onReasoning` 直接 patch（`CH:frontend/src/features/chat/useChatSession.ts:370-418`） | Conversation Definitions | 不同 target 可复用事件而不共享 display model |
| 审批 / 提问 | `interaction` state + 进程内 Future（`CH:frontend/src/features/chat/useChatSession.ts:563-591`、`CH:backend/app/agents/interactions.py:26-59`） | `ApprovalService` + interaction events | 刷新、超时、多 worker 后状态仍确定；批准前零副作用 |
| 上下文用量 | `GET /context` + `ContextBreakdown`（`CH:frontend/src/features/chat/AiPanel.tsx:401-403`、`CH:frontend/src/features/chat/AiPanel.tsx:1295-1296`） | `ContextProjection` | 用量随 request/context 回放，而不是最后一次响应快照 |
| 引用与改动文件 | done payload + MessageList（`CH:backend/app/services/chat/stream.py:305-314`） | `citation/verified` + `workspace/changed` events | Chat、Run Detail、Diff 共享证据链 |
| Agent Run 入口 | `AiPanel` mutation 创建 run 并打开会话（`CH:frontend/src/features/chat/AiPanel.tsx:487-501`） | typed command + Inbox | 普通提问与 Run 使用同一轮次/停止/续跑语义 |
| 设置 / 模型 | `openSettings("ai")`（`CH:frontend/src/features/chat/AiPanel.tsx:195`） | Assembly Snapshot + Settings controller | 当前 provider/config 来源可解释、可 dump |
| 发送队列 / 插话 | Zustand queue + `interject`（`CH:frontend/src/features/chat/useChatSession.ts:482-547`） | Inbox events + command idempotency | 排队、插话、重试有持久因果，不依赖本地队列猜测 |
| 压缩 / 导出 / fork / goal | REST 命令散落在 `AiPanel`（`CH:frontend/src/features/chat/AiPanel.tsx:198-239`、`CH:backend/app/api/chat.py:137-216`） | typed commands + projections | 命令结果可回放，导出基于同一事件窗口 |

## 10. 测试、验收与回归口径

### 10.1 自动化命令

当前项目已有命令（`CH:README.md:96-107`、`CH:frontend/package.json:6-14`）：

```bash
cd backend && uv run pytest -q
cd frontend && npm run typecheck && npm run test && npm run test:e2e && npm run build
python scripts/verify_all.py
```

新增建议测试组：

- `backend/tests/test_session_events.py`：seq 连续、schema 校验、未知事件、幂等命令、projection 重放等价。
- `backend/tests/test_turn_engine.py`：prepare/cancel、zero-step turn、重试保留模型选择、工具欠账续跑、inbox 插话。
- `backend/tests/test_tool_pipeline.py`：approval fail-closed、拒绝/取消/超时零副作用、冻结结果、hooks/waterfall 顺序、沙箱策略证据。
- `backend/tests/test_follow_protocol.py`：baseline、cursor、generation、page gap repair、幂等 decision、迟到答案。
- `frontend/src/features/chat/session/*.test.ts`：replace/append/prepend/gap repair、重复 delta 折叠、target snapshot 隔离。
- `frontend/src/features/chat/*.test.tsx`：组件只消费 props、用户可见行为、审批前无执行入口、刷新后恢复。
- `e2e/workbench.spec.ts` 增补：断线重连、审批刷新、历史分页、Run 与 Chat 一致性（可继续使用 route mock）。
- `benchmarks/`：F 组轨迹与 E 组 run ledger 做迁移前后字段级 diff，避免架构改造偷换评测口径。

### 10.2 每阶段硬门槛

1. **模型历史等价**：同一输入在旧实现与 `ModelMessageProjection` 下产生的 provider payload 语义一致；差异必须有显式事件与评审记录。
2. **回放等价**：完整窗口 replace、尾部 append、更早 prepend、gap repair 得到的 ChatSnapshot 与一次性重放一致。
3. **零副作用前置**：所有 approval-gated 工具在 decided 前无文件写、shell、MCP、记忆、网络调用；测试用 fake provider 断言调用次数为 0。
4. **重连确定性**：刷新或断网后不出现重复工具结果、重复回答、幽灵 streaming message、错序步骤。
5. **兼容不回退**：旧 `/chat/stream`、`/messages`、导出、fork、Agent Run API 在各阶段保持契约；老前端至少可用到 Phase 3 结束。
6. **证据不造假**：引用、changed files、tests、audit history 必须来自真实事件；禁止为迁移补写“看起来合理”的 synthetic events。
7. **答辩可解释**：能现场展示一条 prompt 从 command → turn → events → projection → sidebar 的完整链路，并能 `dump assembly`。

### 10.3 性能与容量

- 实时 append 热路径只处理当前事件与命中 Context，不扫描全量 conversation 或 React messages；对应 DSH 的 O(当前 input) 纪律（`DSH:docs/subsystems/conversation.zh.md:276-288`）。
- projection baseline 分页读取，tail page 可配置默认 50–200；更早历史按需 `page()`。
- delta 不逐 token 写库；settlement 写一次完整 assistant stream；长输出使用 spill/附件表，避免 `jsonb` 膨胀。
- 事件表按 `(workspace_id, conversation_id, seq)` 索引；归档/清理以 conversation 为单位并保留 audit 导出。
- follow 的 generation 与 cursor 必须可观测；禁止用无限轮询掩盖丢事件。

## 11. 风险、开放问题与决策建议

| 编号 | 问题 | 建议 | 影响 |
|---|---|---|---|
| Q1 | 是否把 PostgreSQL 改为 JSONL 日志？ | **否**；用 `conversation_events` 表获得事务、索引、workspace 隔离和现有运维能力 | 保留 CodeHive 架构与答辩叙事 |
| Q2 | 是否立刻删除旧 `messages` 与 SSE？ | **否**；旧 API 作为兼容投影，Phase 3 后再评估 | 降低迁移风险 |
| Q3 | `assistant/delta` 是否逐条入库？ | **否**；实时 delta 只走 transport，settlement 写完整 stream | 避免写放大，同时保证可回放 |
| Q4 | `orchestrator/supervisor` 是否废弃？ | **否**；降为 TurnEngine preset，保留实验对照与黑板机制 | 保护论文/评测资产 |
| Q5 | 多 worker 如何交付审批？ | 持久 `interaction_requests` + follow event + 幂等 decision；必要时用 Redis pub/sub 只做通知，不做真源 | 解决进程内 Future 风险 |
| Q6 | 新协议选 SSE 还是 WebSocket？ | 首版 follow 可用 SSE + cursor；命令/决策用 REST；需要 scoped waterfall/双向事件时再评估 WebSocket | 最小改造，保留 DSH 的 baseline/replay 语义 |
| Q7 | 是否实现 DSH 式插件热更新？ | 暂缓；先做启动时 Registry + Effect disposer，足够测试与配置覆盖 | 避免引入运行时复杂度 |
| Q8 | 嵌套子代理、完整 OS 沙箱是否纳入？ | 不纳入本对齐；保留为已知边界（`CH:docs/17-remaining-work.md:83-88`） | 防止范围失控 |
| Q9 | 新事件与旧 `messages.steps/todos` 谁是真源？ | 事件是真源，旧字段是 projection；同一阶段只有一个 writer | 避免双写冲突 |
| Q10 | 文档与代码何时同步？ | 每阶段实施 PR 同步更新 `04-api-spec.md`、`03-domain-model.md`、`15-agent-harness.md` 与本文；本文不作为未实现功能的完成证明 | 避免“设计写完后伪通过” |

## 12. 最终建议

先做 **Phase 0–2**：事件日志、投影、统一工具流水线、持久审批、SSE 兼容层。它们解决的是“事实不可复现、审批不安全、刷新丢过程、Chat/Run 割裂”这些根因；只改 AI 侧边栏无法解决这些问题。

Phase 3 再重构前端 Client model 与 AiPanel seats，使侧边栏从一个 1400 行聚合器变成 `ChatSnapshot` 的表现层。Phase 4–5 才处理 Run/Subagent/Goal 统一与 Assembly 治理。整个过程中保留 CodeHive 的 local-first、pgvector 快照、`file:line` 证据、多智能体实验与沙箱测试，这些是应当讲清楚的产品差异，而不是 DSH 对齐时要抹掉的部分。

## 附录 A · 证据索引

### DSH 设计文献

- `DSH:README.zh.md:5-15`：产品定义、all-plugin 与开发者预览状态。
- `DSH:docs/architecture.zh.md:7-25`：Cordis、profile/bundle/patch 组合模型。
- `DSH:docs/architecture.zh.md:41-65`：应用启动、桌面应用、核心包。
- `DSH:docs/architecture.zh.md:69-126`：事件域、轮次/步骤流程与内核不变量。
- `DSH:docs/architecture.zh.md:128-175`：Session 日志、投影 seam、能力 seam、新行为归属。
- `DSH:docs/cordis-primer.zh.md:7-31`：五个核心概念与事件分发模式。
- `DSH:docs/glossary.zh.md:7-32`：seam、scope、lineage、goal、人类命令术语。
- `DSH:docs/tool-execution-pipeline.zh.md:8-67`：工具流水线图与结果规范化。
- `DSH:docs/subsystems/approval.zh.md:9-88`：审批标识、策略、请求、fail-closed 审计。
- `DSH:docs/subsystems/sandbox.zh.md:9-43`：沙箱模式、执行完整性、逐调用策略。
- `DSH:docs/subsystems/web-client.zh.md:5-100`：Host/Client 分层、model、Conversation、Slots、重连、包边界。
- `DSH:docs/subsystems/conversation.zh.md:9-28`、`56-72`、`276-299`：Conversation 数据模型、可回放事件、窗口更新与验证。
- `DSH:docs/subsystems/slots.zh.md:19-89`：Slot 声明、生命周期、cardinality/scope、组件输入。
- `DSH:docs/api-gateway.zh.md:86-116`：Typert/Gateway/Connection 角色与生成流水线。
- `DSH:packages/bundle/base/cordis.patch.yml:15-160`、`DSH:packages/bundle/web-app/cordis.patch.yml:36-220`：实际组合包条目示例。

### CodeHive 现状证据

- `CH:docs/02-system-architecture.md:6-75`：架构原则、总体架构与组件职责。
- `CH:docs/15-agent-harness.md:102-155`：运行时设计、实现映射、交付状态与边界。
- `CH:docs/17-remaining-work.md:79-90`：Harness 已知边界。
- `CH:docs/03-domain-model.md:195-223`、`CH:backend/app/models/chat.py:15-60`：会话、消息、Run 实体。
- `CH:docs/04-api-spec.md:363-494`、`CH:backend/app/api/chat.py:37-294`：问答、SSE、会话与交互 API。
- `CH:backend/app/services/chat/stream.py:38-130`、`270-314`：流式包装、部分回答、meta/persisted/done。
- `CH:backend/app/services/chat/tools.py:246-528`、`564-640`：工具循环、审批、提问、子代理、策略函数。
- `CH:backend/app/agents/interactions.py:18-59`：进程内 pending interaction。
- `CH:frontend/src/lib/api.ts:58-118`、`531-545`：SSE handler 契约与事件分派。
- `CH:frontend/src/features/chat/useChatSession.ts:75-88`、`243-289`、`291-475`、`482-622`：前端状态、轮询、流处理、命令与交互。
- `CH:frontend/src/features/chat/AiPanel.tsx:71-273`、`705-1398`：侧栏 props/状态、渲染结构与命令入口。
- `CH:README.md:96-107`、`CH:frontend/package.json:6-14`：现有测试命令。

## 附录 B · 术语对照

| DSH | CodeHive 目标术语 | 不要混淆 |
|---|---|---|
| Session | Conversation / Session 事件流 | 不是 Browser 的 `localStorage` session |
| Turn | 一次用户意图到无欠账的持久轮次 | 不是一条 assistant 消息 |
| Step | 一次模型请求 + 工具批次 | 不是 orchestrator 的 plan step |
| SessionEvent | `conversation_event` | 不是 SSE frame |
| Projection | 按 target 折叠出的 `last_seq + snapshot` | 不是原始数据库视图或 React state |
| Assistant live chunk | 进程内瞬态 stream delta | 不是持久模型历史 |
| `assistant/message` / `assistant/attempt` | settlement 事件 | 不是逐 token 日志 |
| Tool call / result | `tool/call` / `tool/result` 事件 | 不是 UI step 卡片 |
| Approval | `ApprovalService` + 持久 audit | 不是进程内 Future |
| Capability seam | Definition + Provider + Consumer | 不是单个 Python Protocol |
| Client model | `SessionClient` 与 projection store | 不是 React Query cache |
| Conversation target | chat / trajectory / context / session-list builder | 不是 Slots 组件本身 |
| Slot / seat | 显式 React 扩展位 + props | 不是直接把 `ctx`/transport 传给组件 |
| Profile | 命名能力装配 | 不是用户账号 profile |
