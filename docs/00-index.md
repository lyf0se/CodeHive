# CodeHive 文档索引

> 项目：基于多智能体与代码知识库的软件研发协同智能平台
> 版本：v0.5
> 更新：2026-11-20
> 状态：Coding Agent Phase 1–4 核心能力与 Harness v2 核心切片已落地，安全审计与代码评审整改完毕，剩余工作见 [17 · 剩余工作清单](17-remaining-work.md)

## 1. 一句话定义

CodeHive 是一个 **local-first** 的研发协同平台：接入本地项目或克隆公共仓库，构建 Python / Java 代码知识库，由多智能体完成代码问答、影响分析、修改建议与沙箱测试，全过程可追踪、可审批。

## 2. 文档地图

| 编号 | 文档 | 回答什么问题 | 主要读者 |
|---|---|---|---|
| 00 | 本文档 | 文档怎么读、核心决策是什么 | 所有人 |
| 01 | [产品需求](01-product-requirements.md) | 做什么、为谁做、验收标准 | 产品 / 答辩 |
| 02 | [系统架构](02-system-architecture.md) | 系统怎么搭、为什么这么选 | 开发 |
| 03 | [领域模型](03-domain-model.md) | 数据怎么落库、状态怎么流转 | 后端 |
| 04 | [API 规格](04-api-spec.md) | 前后端接口契约 | 前端 / 后端 |
| 05 | [代码知识库](05-code-knowledge-base.md) | 代码怎么解析、切块、检索 | 算法 / 后端 |
| 06 | [多智能体](06-multi-agent.md) | Agent 角色、黑板、编排、工具 | 算法 / 后端 |
| 07 | [沙箱与测试](07-sandbox-and-testing.md) | 代码怎么安全执行、测试怎么跑 | 后端 / 安全 |
| 08 | [前端规格](08-frontend-spec.md) | 页面、组件、设计系统 | 前端 |
| 09 | [评测方案](09-evaluation.md) | 实验怎么设计、指标怎么算 | 论文 / 答辩 |
| 10 | [开发路线](10-roadmap.md) | 分几个阶段、每阶段验收什么 | 开发 / 项目管理 |
| 11 | [答辩脚本](11-demo-script.md) | 现场怎么演示、怎么答问 | 答辩 |
| 12 | [风险清单](12-risks.md) | 会怎么死、怎么提前止损 | 所有人 |
| 13 | [开发与运维日志](13-dev-log.md) | 踩过哪些坑、根因与解法 | 维护 / 论文实现章节 |
| 14 | [Agents 与 MCP](14-skills-and-mcp.md) | 技能、`@文件`、MCP 怎么配置与调用 | 使用 / 维护 |
| 15 | [Agent Harness](15-agent-harness.md) | 指令链、工具循环、压缩、子代理怎么设计 | 开发 / 答辩 |
| 16 | [Hooks、记忆与评测](16-hooks-memory-and-agent-eval.md) | 工具钩子、记忆整理、F 组评测怎么做 | 开发 / 论文 |
| 17 | [剩余工作清单](17-remaining-work.md) | 还有哪些没做、按什么顺序做 | 项目管理 / 答辩 |
| 18 | [Rubric 人工抽查](18-rubric-spotcheck.md) | 哪 3 道题要人工复核、证据在哪 | 答辩 / 论文 |
| 19 | [演示检查清单](19-demo-checklist.md) | 演示前中后各检查什么 | 答辩 |
| 20 | [ThinkRail 设计分析](20-thinkrail-design-notes.md) | 别人的工作台设计有哪些可借鉴 | 前端 / 产品 |
| 21 | [分层记忆设计](21-memory-design.md) | 记忆怎么从 4 KB 便签升级为可检索的分层记忆 | 开发 / 论文 |
| 22 | [Superpowers 方法论分析](22-superpowers-analysis.md) | 外部 agent 方法论对多智能体设计有什么可借鉴 | 产品 / 后端 / 论文 |
| 23 | [代码知识图谱借鉴](23-code-graph-borrowings.md) | Graphify / CodeGraph 有哪些可落地的图能力 | 后端 / 算法 / 论文 |
| 24 | [DSH 整体设计对齐](24-dsh-architecture-alignment.md) | DSH 全系统架构怎么映射到 CodeHive AI 侧边栏 | 开发 / 架构 / 答辩 |
| 25 | [Harness v2 总体设计](25-codehive-harness-v2.md) | 代码知识库与多智能体如何组成统一研发内核 | 开发 / 架构 / 论文 |
| 26 | [Harness v2 切片合订（一）· H0–H2](26-harness-v2-slices-h0-h2.md) | H0 契约冻结 → H2 证据账本：契约冻结、D07 ADR、K1–K7 不变量、EvidencePack 接入、数据表与 Ledger repository、chat 事件投影 | 开发 / 架构 |
| 27 | [Harness v2 切片合订（二）· H2–H3](27-harness-v2-slices-h2-h3.md) | ToolPipeline / 审批 / 沙箱执行世界与 ApplyGate、follow-page 与 SSE 兼容、GraphCompiler + RunEngine、并发治理、preset 映射 | 开发 / 架构 / 安全 |
| 28 | [Harness v2 切片合订（三）· H3–H4](28-harness-v2-slices-h3-h4.md) | 测试数据卫生、H5/H6 投影与装配、run 四表迁移、重放与 /chat 端到端、RunStore、SSE 写侧、search_code 工具桥 | 后端 / 前端 / 测试 |
| 29 | [Harness v2 切片合订（四）· H4–H5](29-harness-v2-slices-h4-h5.md) | benchmark v2、apply_patch 写链闭环、/api/v2、前端 trajectory 面板与拆 seats、ModelMessage 投影、run recorder | 后端 / 前端 / 测试 |
| 30 | [Harness v2 切片合订（五）· H5–H7](30-harness-v2-slices-h5-h7.md) | follow header/generation、ImpactGraph、run 状态投影、messages 投影与 writer 切换、SessionClient、node provider | 后端 / 前端 / 开发 |
| 31 | [Harness v2 最终验证（build / e2e / 并发 / SSE / 迁移）](31-harness-v2-final-verification.md) | H5 build+e2e 审计、多 worker 零副作用、v1 SSE 逐字段兼容、增量投影一致性、Alembic 升降级演练 | 前端 / 后端 / 测试 |
| 32 | [Harness v2 完成度终审报告](32-harness-v2-completion-audit.md) | 23 条 Phase 退出条件的完成度审计结论与残留清单 | 开发 / 答辩 |
| 33 | [Coding Agent 架构设计](33-coding-agent-design.md) | Coding Agent 的核心范式、实时图谱、验证闭环、长程上下文与分阶段路线 | 开发 / 架构 |

## 3. 推荐阅读顺序

```text
第一次接触项目:
01 → 02 → 03 → 04 → 10 → 11

实现代码知识库:
05 → 02 → 03

实现多智能体:
06 → 05 → 07

实现前端:
08 → 04 → 02

准备论文与答辩:
09 → 11 → 01

研究外部设计与方法论:
20 → 22 → 23 → 24 → 25 → 26

接手维护 / 找代码入口:
17 → 本文档 §9 代码导航 → 13（踩坑记录）
```

## 4. 核心决策（不可在实现中悄悄改变）

| 编号 | 决策 | 理由 |
|---|---|---|
| D01 | 重写 CodeHive，不复用 AI-DevHub 的 Java 代码 | 技术栈统一为 Python，降低单人维护成本 |
| D02 | 后端 Python 3.12 + FastAPI，前端 React 19 + TypeScript + Vite | 解析 / 检索 / Agent / 沙箱调度在同一语言内 |
| D03 | local-first Web 应用，后端运行在用户本机 | 浏览器不能直接读本地目录，本地后端可以 |
| D04 | 工作区 = 路径注册，不复制文件 | 与 DeepSeek Harness / OpenHands 一致，切换成本低 |
| D05 | Python + Java 一等公民，其他语言后置 | 覆盖主流毕设仓库，避免语言矩阵失控 |
| D06 | 索引使用单活动快照（active_index_job_id） | 查询不跨代混用，实验可复现 |
| D07 | 自研 GraphCompiler/RunEngineCore + append-only Evidence Ledger；黑板降级为事件投影/缓存，不套 CrewAI | 可恢复、可审计、可回放；保留答辩可解释性 |
| D08 | 所有 AI 结论必须带 `file:line` 引用 | 没有引用的结论不作为确定回答 |
| D09 | 写文件、执行命令、合并变更必须人工审批 | 人机协同是题目的一部分，也是安全边界 |
| D10 | 前端按产品级设计，不套管理后台模板 | 答辩第一印象，且不影响后端契约 |

## 5. 范围总览

### MVP（答辩底线）

```text
本地目录 / 公共 Git 仓库接入
Python + Java 代码索引（符号、关系、chunk、向量）
Code Explorer（文件树 + Monaco + 引用跳转）
带 file:line 引用的项目问答
影响分析（正反向依赖 + 解析状态）
测试生成 + 沙箱执行（pytest / mvn test）
Coordinator / Retriever / Coder / Tester / Reviewer 多智能体
Agent Trace（步骤、工具、耗时、token）
人工审批（计划、diff）
指标页（索引统计、检索指标、运行统计）
```

### P1（加分，不阻塞 MVP）

```text
Code Review（diff 评审）
Agent 主动 clone_repo 工具
ZIP 上传工作区
rerank 模型
增量索引
SSE 实时推送
```

### P2（明确不做或最后做）

```text
TypeScript / Go 等更多语言
Neo4j 多跳图查询
MCP 工具生态
自动合并主分支
多租户 / 复杂 RBAC
Kubernetes 部署
```

## 6. 术语表

| 术语 | 含义 |
|---|---|
| Workspace | 一个被平台接管的项目目录，来源为本地 / Git / ZIP |
| IndexJob | 一次索引构建任务，对应一个不可变快照 |
| Active snapshot | 工作区当前生效的索引代，查询必须绑定它 |
| Symbol | 代码符号：module / class / interface / function / method |
| Chunk | 检索单元，通常是函数 / 方法级代码片段 |
| Relation | 符号间关系：CALLS / IMPORTS / EXTENDS / IMPLEMENTS / OVERRIDES |
| Blackboard | 由 Evidence Ledger 投影出的阶段性只读快照/缓存，不再是权威状态 |
| Evidence Ledger | Session/Run 的仅追加事件真源，模型可见即已记录 |
| RunSpec | 冻结、可编译、可回放的类型化协同 Agent 执行图 |
| EvidencePack | 绑定快照且带 `file:line`/hash 的代码证据包 |
| AgentRun | 一次多智能体任务执行 |
| Trace | AgentRun 的步骤、工具调用、耗时、token 记录 |
| Citation | `file:line` 形式的证据引用 |

## 7. 文档维护规则

1. **文档描述已确认的设计，不描述愿望。** 未实现的能力必须标注 `P1` / `P2` / `未实现`。
2. **接口以 `04-api-spec.md` 为准，表结构以 `03-domain-model.md` 为准。** 代码与文档不一致时，先改文档再改代码，或同一次提交内一起改。
3. **任何范围变化先改 `01` 的范围表，再改 `10` 的排期。**
4. **实验口径变化必须同步 `09`。** 论文里的数字只能来自可复现的 run。
5. 文档版本与代码版本一起打 tag；答辩前冻结 `v1.0`。

## 8. 当前状态

| 模块 | 设计 | 代码 | 备注 |
|---|---|---|---|
| 文档 | ✅ | — | 本套 34 份（00–33）；Harness v2 系列为 25–32，Coding Agent 设计见 [33](33-coding-agent-design.md) |
| 后端 API | ✅ | ✅ | FastAPI + PostgreSQL/pgvector（Redis 已移除：代码零引用） |
| 前端工作台 | ✅ | ✅ | VS Code 式布局、浅/深色、设置弹窗 |
| 工作区接入 | ✅ | ✅ | 本地 + Git 克隆（HTTPS 守卫 + SSRF 防护） |
| 代码索引 | ✅ | ✅ | Python / Java，AST 切块、增量、HNSW top-k |
| 多智能体 | ✅ | ✅ | single / multi / supervisor / direct 四臂 |
| 沙箱测试 | ✅ | ✅ | pytest / Maven，subprocess / Docker（已统一收敛至 `app/harness/{sandbox,test_runner}.py`） |
| 评测 | ✅ | ✅ | A / B / D / E / F 组，结果在 `benchmarks/results` |
| Agent Harness | ✅ | ✅ | 技能、MCP、工具循环、hooks、记忆、子代理 |
| 长期记忆 v2 | ✅ | ✅ | Phase 1–3 已实现（表、提取、检索、工具、API、面板、反思、评测；旧 `AgentRun` episode 已退役）；3 轮扁平/分层对比与 UI 走查完成，见 [21](21-memory-design.md) |
| 安全边界 | ✅ | ✅ | 审计 10/10 修复：仓库执行配置信任门、敏感路径、clone SSRF、部署加固（见 17 §8） |
| 模型配置 | ✅ | ✅ | 供应商 key + 模型目录（类型/上下文/输出上限）+ 全栈 `llm_auth_type`（`api_key` / `oauth` / `none`）与 `llm_role_models` 按角色路由配置，设置 → AI 模型 |
| 用量观测 | ✅ | ✅ | 每轮 token 落库 + `/metrics/usage` 聚合 + 仪表盘卡片；`/api/health` 暴露降级计数 |
| CI 与测试 | ✅ | ✅ | GitHub Actions：ruff + 覆盖率门 + eslint + tsc + vitest + Playwright；后端 1052 / 前端 124（2026-11-06 终局复验） |
| 部署与鉴权 | ✅ | ✅ | 容器化（D2）+ 可选 API Token（D1）+ Alembic 自动迁移（advisory lock） |
| Harness v2 | ◐ | ◐ | H0–H7 核心切片已落地（切片文档 docs/26–32；后端 1000+ 用例、前端 124 + e2e）；Phase 级退出条件 23/23 完全满足、0 部分、0 未做，详见 docs/32 审计。唯一残留：四臂 LLM 质量对比（环境依赖），见 docs/32 |
| Coding Agent 架构 | ✅ | ✅ | Phase 1–4 核心能力已落地（鉴权/角色路由配置、四级编辑、实时热图谱/L1-L2 验证、协同审批/Turn 回滚/Execution Pass@1、Worktree 隔离/容器强隔离开关与未信任强制 Docker/常驻 LSP 及 `lsp_definition` / `lsp_references` 符号导航工具），并完成历史 Runs UI/API、旧 `app/sandbox/` 与 `memory_episode.py` 清理收口，详见 [33](33-coding-agent-design.md) |

图例：✅ 完成 / ◐ 部分完成 / 🚧 进行中 / ⏳ 未开始。未完成项的详细说明与优先级见
[17 · 剩余工作清单](17-remaining-work.md)。

## 9. 代码导航（按职责找文件）

> 只在找不到入口时用；契约以 `04-api-spec.md` 为准，表结构以 `03-domain-model.md` 为准。

| 想做的事 | 从这里开始 |
|---|---|
| 改对话/流式回答 | `backend/app/services/chat_service.py`（门面）→ `app/services/chat/{prepare,stream,tools,persist,answer}.py` |
| 改检索/排序 | `backend/app/kb/retrieval.py`（向量/关键词/符号/图四路 + RRF 融合） |
| 改索引流水线 | `backend/app/services/index_service.py`（解析、切块、嵌入、关系解析、增量） |
| 改 Coding Agent / 工具循环 | `backend/app/services/chat/{prepare,tools,stream,session_runner}.py`、`backend/app/agents/{chat_tools,subagents,diagnostics,lsp_client}.py`、`backend/app/harness/{execution,sandbox,test_runner}.py` |
| 改 LLM 调用/重试 | `backend/app/agents/gateway.py` + `app/ai/http.py`（共享连接池）+ `app/ai/runtime.py`（运行配置） |
| 改模型配置/目录 | `backend/app/services/ai_settings_service.py` + `app/models/ai_settings.py` + `app/ai/model_directory.py` + `app/ai/catalog.py` |
| 改安全边界 | `backend/app/core/security.py`（敏感路径/密钥脱敏/仓库信任标记）、`app/kb/patch.py`（路径规范化） |
| 改用量/健康指标 | `backend/app/services/usage_service.py`、`app/core/metrics.py`、`app/api/{metrics,health}.py` |
| 改启动/迁移/恢复 | `backend/app/main.py`、`app/core/migrations.py`（advisory lock）、`app/services/recovery.py` |
| 改前端对话面板 | `frontend/src/features/chat/AiPanel.tsx` → `MessageList/MessageRow/InteractionCards.tsx`、`useChatSession.ts` |
| 改前端 API 客户端 | `frontend/src/lib/api.ts`（超时 + JSON 守卫）、`lib/sse.ts`（共享 SSE 解析） |
| 改设置页 | `frontend/src/features/settings/*.tsx`（AI 模型 / 模型目录 / 安全与信任 / 记忆） |
| 加后端测试 | `backend/tests/`；用 `db_session`/`workspace` fixture 的文件须按字母序排在 `test_chat_runs.py` 之后 |
