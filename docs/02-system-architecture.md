# 02 系统架构

> 版本：v0.1 · 2026-10-28
> 上游：01 · 下游：03 / 04 / 05 / 06 / 07 / 10

## 1. 架构原则

1. **Local-first**：默认后端跑在用户本机，直接访问本地工作区；不把“上传整个仓库”作为主路径。
2. **单一语言后端**：Python 承担 API、索引、检索、Agent、沙箱调度，避免 Java / Python 双栈。
3. **快照式索引**：每次索引生成不可变 `index_job_id`，查询只绑定活动快照。
4. **证据优先**：所有 AI 结论必须能落到 `file:line`。
5. **人机协同**：计划、写文件、执行命令、应用 diff 都有审批点。
6. **可替换**：LLM、embedding、rerank、沙箱都可以换实现，不影响主流程。
7. **可观测**：索引、检索、Agent、测试都有结构化记录。

## 2. 总体架构

```text
┌──────────────────────────────────────────────────────────────────┐
│ Browser (localhost:5173)                                         │
│ React 19 + TypeScript + Vite + Tailwind + Monaco + React Flow    │
└───────────────────────────────┬──────────────────────────────────┘
                                │ REST / JSON  (Vite proxy /api)
┌───────────────────────────────▼──────────────────────────────────┐
│ FastAPI (localhost:8000)                                         │
│                                                                  │
│  API 层: fs / workspaces / index / files / chat / agents / tests  │
│  Service 层: workspace / git / index / retrieval / chat / agent   │
│  KB 层: language registry / parsers / chunking / graph / embed    │
│  Agent 层: orchestrator / blackboard / roles / tools / gateway    │
│  Sandbox 层: subprocess runner / docker runner                    │
│  Worker 层: index worker / agent worker                           │
└───────┬───────────────────────┬───────────────────────┬──────────┘
        │                       │                       │
┌───────▼────────┐   ┌──────────▼─────────┐   ┌─────────▼─────────┐
│ PostgreSQL 16  │   │ Redis (optional)   │   │ Docker sandbox    │
│ + pgvector     │   │ 队列 / 缓存         │   │ python / java     │
└────────────────┘   └────────────────────┘   └───────────────────┘
        │
┌───────▼──────────────────────────────────────────────────────────┐
│ Workspace roots (local-first)                                    │
│ D:/Code/...  |  ~/projects/...  |  managed clone directory        │
└──────────────────────────────────────────────────────────────────┘
```

## 3. 组件职责

### 3.1 Web 前端

- 工作区接入：本地目录浏览、Git 克隆、索引进度。
- Code Explorer：文件树 + Monaco + 符号/引用面板。
- AI 助手侧栏：对话、引用、上下文用量、计划审批、diff 裁决。
- Agent Runs：Trace 时间线 + 协作图。
- Tests：测试生成、沙箱执行、输出。
- Metrics：索引统计、检索指标、运行统计。

### 3.2 FastAPI 后端

| 模块 | 职责 |
|---|---|
| `api/` | 路由、参数校验、错误映射、SSE |
| `services/` | 业务编排：工作区、Git、索引、检索、聊天、Agent、测试 |
| `kb/` | 语言插件、解析、切块、关系、embedding、检索 |
| `agents/` | 黑板、编排器、角色、工具、LLM 网关 |
| `sandbox/` | 子进程 / Docker 执行器 |
| `workers/` | 后台索引与 Agent 任务 |
| `models/` | SQLAlchemy ORM |
| `schemas/` | Pydantic 请求 / 响应 |

### 3.3 数据层

- **PostgreSQL + pgvector**：工作区、索引快照、文件、符号、chunk、关系、会话、AgentRun、测试结果。
- **Redis（可选）**：任务队列、检索缓存、SSE 事件。Phase 0 用进程内后台任务，Phase 2 接 arq。
- **文件系统**：工作区源码、克隆目录、临时测试目录。

### 3.4 沙箱

- `subprocess` 模式：开发期快速验证，不做强隔离。
- `docker` 模式：演示 / 论文口径，非 root、无网络、资源受限、源码只读挂载。
- 详见 `07-sandbox-and-testing.md`。

## 4. 部署模式

### 4.1 Local-first（默认，答辩使用）

```text
用户电脑
├── Browser → localhost:5173
├── FastAPI → localhost:8000（原生进程，直接读 D:/Code）
├── PostgreSQL → Docker (localhost:5433)
├── Redis → Docker (localhost:6380)
└── Sandbox → Docker (按需启动)
```

优点：可以直接浏览、索引、修改本地项目；没有文件上传和挂载映射的复杂性。

### 4.2 Server 模式（可选，未来）

```text
用户 → 远程 Web → 后端容器 → /workspaces 卷
```

只支持 Git clone / ZIP 上传，不支持浏览用户本机目录。若需要本地目录，必须安装本地 agent 做桥接。

**答辩口径**：CodeHive 默认是 local-first；远程部署时降级为 clone / upload 模式。

## 5. 技术选型

| 层 | 选型 | 版本建议 | 说明 |
|---|---|---|---|
| 后端 | Python | 3.12 | 类型、异步、生态 |
| Web 框架 | FastAPI | ≥0.115 | 异步、OpenAPI、SSE |
| ORM | SQLAlchemy | 2.0 async | 关系建模 |
| 迁移 | Alembic | ≥1.13 | 生产迁移 |
| 校验 | Pydantic | v2 | schema |
| DB | PostgreSQL + pgvector | 16 | 关系 + 向量 |
| 解析 | tree-sitter | ≥0.25 | Python / Java grammar |
| 检索 | pgvector + BM25 + RRF | — | 混合检索 |
| 前端 | React + TypeScript + Vite | 19 / 5.x / 6.x | SPA |
| 样式 | Tailwind CSS | v4 | 设计系统 |
| 组件 | Radix UI + 自定义 | — | 可控样式 |
| 代码视图 | Monaco Editor | — | 只读 + diff |
| 图 | React Flow | — | Trace |
| 图表 | Recharts | — | 指标 |
| 数据请求 | TanStack Query | v5 | 缓存 / 轮询 |
| 状态 | Zustand | v5 | UI 状态 |
| 沙箱 | Docker | 29+ | 隔离执行 |
| LLM | OpenAI 兼容 | — | DeepSeek / Qwen / Ollama |

## 6. 核心数据流

### 6.1 工作区接入

```text
用户选择本地目录
→ GET /api/fs/list 浏览
→ POST /api/workspaces/local {path}
→ 路径校验（在 WORKSPACE_ROOTS 内）
→ 探测语言 / manifest / git
→ 写入 workspaces
→ 前端跳转工作区详情
```

Git 克隆：

```text
POST /api/workspaces/clone {git_url, branch}
→ URL 校验（https、公网、无凭据）
→ 创建 workspace(status=cloning)
→ 后台 git clone --depth 1 到 CLONE_ROOT
→ 更新 status=ready
→ 前端轮询
→ 用户点击建索引
```

### 6.2 索引

```text
POST /api/workspaces/{id}/index
→ 创建 index_jobs(status=pending)
→ BackgroundTask 启动 index worker
→ 遍历文件、过滤、语言识别
→ 逐文件解析：symbols / chunks / relations
→ 批量 embedding（content_hash 去重）
→ 事务写入 files / symbols / chunks / relations
→ 校验计数
→ 更新 workspace.active_index_job_id（原子切换）
→ 标记 completed
```

### 6.3 问答

```text
用户提问
→ 取 active_index_job_id
→ 查询改写（可选 LLM）
→ 向量召回 + 关键词召回
→ RRF 融合 + 图扩展
→ 上下文打包
→ LLM 生成（带引用约束）
→ 引用校验
→ 保存 message + citations
→ 返回答案
```

### 6.4 多智能体任务

```text
POST /api/workspaces/{id}/agent-runs
→ 创建 AgentRun + Blackboard
→ Planner 拆解任务
→ [人工审批计划]
→ Retriever 检索上下文
→ Coder 生成 patch
→ Tester 在沙箱跑测试
→ Reviewer 审查
→ 不通过 → Coder 返工（最多 N 轮）
→ [人工审批 diff]
→ 应用变更 / 输出报告
→ 持久化 trace
```

## 7. 目录结构

```text
CodeHive/
├── backend/
│   ├── app/
│   │   ├── main.py
│   │   ├── core/          config, db, logging, events, security
│   │   ├── models/        SQLAlchemy ORM
│   │   ├── schemas/       Pydantic
│   │   ├── api/           routers
│   │   ├── services/      business services
│   │   ├── kb/            language plugins, chunking, retrieval
│   │   ├── agents/        orchestrator, blackboard, roles, tools
│   │   ├── sandbox/       runners
│   │   └── workers/       background jobs
│   ├── tests/
│   └── pyproject.toml
├── frontend/
│   ├── src/
│   │   ├── app/           router / providers
│   │   ├── components/    ui / layout / code / agents / charts
│   │   ├── features/      workspaces / explorer / chat / runs / tests / metrics
│   │   ├── lib/           api / types / utils
│   │   └── styles/        tokens / globals
│   └── package.json
├── sandbox/
│   ├── python/Dockerfile
│   ├── java/Dockerfile
│   └── runner/
├── benchmarks/
├── examples/
├── docs/
├── scripts/
├── docker-compose.yml
└── README.md
```

## 8. 关键设计决策（ADR）

| 编号 | 决策 | 备选 | 选择理由 | 代价 |
|---|---|---|---|---|
| ADR-01 | Python 单体后端 | Java 业务层 + Python AI 服务 | 单人维护成本最低，解析/检索/Agent 同语言 | 没有 Java 生态的强类型 |
| ADR-02 | Local-first | 纯云端 | 能直接索引本地项目，演示稳定 | 远程部署需降级 |
| ADR-03 | 工作区路径注册 | 上传整个仓库 | 快、不复制、和 DSH/OpenHands 一致 | 需要路径边界安全 |
| ADR-04 | 快照式索引 | 增量覆盖同一张表 | 查询不跨代，实验可复现 | 存储翻倍，需要清理旧代 |
| ADR-05 | 自研编排器 + 黑板 | CrewAI / LangGraph | 机制可解释，便于论文 | 需要自己实现调度与容错 |
| ADR-06 | 语言插件 | 每语言一套管道 | 扩展成本低 | 插件接口要设计好 |
| ADR-07 | pgvector | Milvus / Chroma | 少一个中间件，事务一致 | 超大规模性能有限 |
| ADR-08 | 轮询 + SSE 可选 | 全 WebSocket | 实现简单，调试容易 | 实时性略差 |

## 9. 失败与降级

| 失败 | 表现 | 降级 |
|---|---|---|
| PostgreSQL 不可用 | 健康检查红色 | 前端提示启动 `docker compose up -d` |
| LLM API 不可用 | 问答失败 | 返回检索结果 + “模型不可用”；可切 Ollama |
| Embedding API 不可用 | 索引失败 | 切 hash embedding（仅开发） |
| Git 克隆失败 | workspace.status=error | 显示 stderr 摘要，允许重试 |
| 沙箱不可用 | 测试失败 | 明确标记“沙箱不可用”，不伪装成功 |
| 索引中断 | job=failed | 保留上一活动快照，不切换 |
| 语言不支持 | 文件跳过 | 文件树标记“未索引（语言不支持）” |

## 10. 安全边界

1. **路径**：所有文件操作走 `resolve_within(root, path)`，拒绝逃逸。
2. **Git**：只允许 https、公网、无凭据 URL。
3. **索引**：跳过 `.env`、密钥、证书、二进制、超大文件。
4. **工具**：Agent 只能调用白名单工具；写文件 / 执行命令需审批。
5. **沙箱**：非 root、默认无网络、CPU / 内存 / 超时限制、源码只读。
6. **输出**：stdout / stderr 截断，避免日志爆炸。
7. **数据**：不把工作区源码上传到第三方，除非用户配置了外部 LLM；文档中明确说明。

## 11. 性能预算

| 场景 | 预算 |
|---|---|
| 文件树 API | 200ms / 目录 |
| 文件内容 API | 300ms / 1MB |
| 检索 | 2s（不含 rerank） |
| LLM 问答 | 10~30s |
| 索引 1 万文件 | 10 分钟 |
| Agent 单任务 | 2~5 分钟 |

## 12. 后续扩展点

- 增量索引：按 `content_hash` 复用 embedding。
- 多语言：新增 `LanguagePlugin`。
- 图数据库：把 `relations` 同步到 Neo4j，仅用于可视化 / 多跳。
- 工具生态：MCP 适配层。
- 远程模式：本地 agent 桥接 + 容器工作区。
