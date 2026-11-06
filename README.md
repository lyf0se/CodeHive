# CodeHive

> 基于多智能体与代码知识库的软件研发协同智能平台

CodeHive 是一个 **local-first** 的研发协同平台：接入本地项目或克隆公共仓库，构建 Python / Java 代码知识库，由多智能体完成代码问答、影响分析、修改建议与沙箱测试，全过程可追踪、可审批。

## 核心能力

- **工作区接入**：浏览本地目录、注册工作区、克隆公开 Git 仓库（HTTPS only）
- **代码知识库**：tree-sitter AST 解析、符号图、函数级切块、pgvector 检索（默认纯向量，可选混合 / 重排序）
- **Code Explorer**：文件树 + Monaco + 符号 / 引用面板，引用可跳转
- **带引用问答**：所有结论落到 `file:line`
- **多智能体**：Planner / Retriever / Analyzer / Reviewer + 共享黑板
- **沙箱验证**：pytest / mvn test，真实退出码与输出（subprocess / Docker 两种模式）
- **人工审批**：计划审批；diff 审批在 Phase 2 接入
- **可观测**：Agent Trace、索引统计、运行耗时与引用
- **多供应商模型**：通义千问 / DeepSeek / Kimi / GLM / OpenAI / 硅基流动 / Ollama / 自定义兼容接口，前端可切换并测试连接
- **中英双语界面**：跟随浏览器语言，顶栏一键切换，选择保存在本机

## 技术栈

```text
前端   React 19 · TypeScript · Vite · Tailwind v4 · Monaco · React Flow
后端   Python 3.12 · FastAPI · SQLAlchemy 2 · tree-sitter
存储   PostgreSQL 16 + pgvector
沙箱   Docker（Python / Java）
模型   OpenAI 兼容网关（DeepSeek / Qwen / Ollama）
```

## 快速开始

推荐用一键脚本完成初始化：

```bash
bash scripts/bootstrap.sh
```

然后开两个终端：

```bash
bash scripts/dev-backend.sh
```

```bash
bash scripts/dev-frontend.sh
```

打开 <http://localhost:5173>，在 Workspaces 页面选择 `examples/sample-python` 或
`examples/sample-java`，即可体验完整流程。健康检查：<http://127.0.0.1:8000/api/health>

## 模型配置

模型配置有两种方式，**Settings → AI 模型** 里保存的配置优先于 `.env`：

1. 打开任意工作区的 Settings，选择「对话模型」「向量模型」与可选的「重排序模型」的供应商，
   填入 API Key，先点「测试连接」再保存。
2. 或者直接编辑根目录 `.env`：

```bash
LLM_BASE_URL=https://maas.qianwenaiapi.com/compatible-mode/v1
LLM_API_KEY=sk-...
LLM_MODEL=qwen3.7-plus
EMBEDDING_PROVIDER=qwen
EMBEDDING_MODEL=qwen3.7-text-embedding
EMBEDDING_DIM=1024
```

说明：

- 对话与向量都走 OpenAI 兼容协议，任何 `/chat/completions`、`/embeddings` 端点都能接入；Ollama 不需要 Key。
- 需要按角色分模型时，在 `.env` 设置 `LLM_ROLE_MODELS`（JSON）；未列出的角色使用 `LLM_MODEL`。
  例如 `{"planner":"qwen3.7-plus","coder":"qwen3.7-plus","reviewer":"qwen3.7-plus"}`。
  Settings → AI 模型 会只读展示当前映射。
- 向量列按 `EMBEDDING_DIM` 建表（默认 1024）。换成非 1024 维的模型需要重建数据库表并重新索引。
- 更换向量模型后要在 Settings 里点「重建索引」，否则检索仍使用旧快照的向量。
- 未配置 Key 时系统自动回退到启发式回答与哈希向量，功能可演示但结论质量有限。
- 重排序只在 Settings 里配置并打开开关后生效，Key 留空时复用对话模型的 Key。
  **千问 MaaS 聚合网关没有 `/rerank` 端点**，重排序必须选 DashScope 原生地址
  （`https://dashscope.aliyuncs.com/api/v1/services/rerank/text-rerank/text-rerank`）
  或硅基流动的 OpenAI 兼容 `/rerank`。重排失败会自动降级为原顺序，不会中断检索。

### 手动启动

```bash
docker compose up -d postgres

cd backend
uv sync
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

cd frontend
npm install
npm run dev
```

### 测试与 CI

```bash
cd backend && uv run pytest -q                 # 后端测试
cd frontend && npm run typecheck && npm run test && npm run test:e2e && npm run build
python scripts/verify_all.py                   # 端到端检查，需要后端与数据库在运行
```

GitHub Actions（`.github/workflows/ci.yml`）在 push / PR 时跑后端 pytest 与前端
typecheck、Vitest、Playwright、构建；CI 自带 pgvector 服务容器，不需要本地环境。
Vitest 覆盖 Markdown 安全渲染、弹窗、SCM 面板和上下文用量；Playwright 在真实浏览器里
跑工作台、设置、AI 面板与历史（API 用 route mock，不依赖后端）。

### 容器化部署（可选）

```bash
docker compose -f docker-compose.yml -f docker-compose.app.yml up -d --build
```

- 前端：http://localhost:8080（nginx 反代 `/api` 到 backend，SSE 不缓冲）
- 后端：http://localhost:8000
- 工作区根目录挂载在容器内 `/workspaces`；`examples/` 只读挂载
- 需要在容器里接入本地项目时，往 `docker-compose.app.yml` 增加 bind mount

### API Token（可选）

默认不需要登录。要把服务暴露到局域网/容器时，在根目录 `.env` 里设置：

```env
API_TOKEN=一串足够长的随机字符串
```

之后所有 `/api` 请求需要带 `Authorization: Bearer <token>` 或 `X-API-Token`（`/api/health`
与文档除外）。浏览器令牌存在 localStorage，可在「设置 → 通用 → API Token」填写；
没有令牌时接口返回 401，前端会弹窗要求输入。

### 数据库迁移（Alembic）

```bash
cd backend
uv run alembic upgrade head        # 手动升级到最新结构
uv run alembic revision --autogenerate -m "改动说明"
```

后端启动时会自动执行 `alembic upgrade head`：空库直接建全套；已有库按 `alembic_version`
升级；没有版本号的老库会先 stamp 基线（缺少 `messages.steps` 时还会补后续迁移）。
基线包含 pgvector 扩展与 HNSW 索引；HNSW 由原生 SQL 创建，`alembic check` 会通过
`include_object` 跳过它。

### 添加工作区

1. 点击 “Connect workspace”
2. 选择 “本地项目”，浏览 `WORKSPACE_ROOTS` 下的目录；或选择 “克隆 Git 仓库”
3. 接入后自动排队索引
4. 打开 Code Explorer / AI Workspace / Agent Runs / Test Lab

`WORKSPACE_ROOTS` 是后端允许浏览的根目录白名单，仓库内的 `examples/` 会自动加入。

## 跑实验

评测流水线在 `benchmarks/`，只依赖 Python 标准库，通过运行中的后端 HTTP API 执行；
指标定义、数据集格式与首轮结果见 [docs/09-evaluation.md](docs/09-evaluation.md) 第 12 节。

前置条件：

1. PostgreSQL（5433）与后端（127.0.0.1:8000）已启动；
2. 目标工作区已注册，且索引状态为 `completed`；
3. 向量模型已配置（Settings → AI 模型，或 `.env`），可用
   `curl http://127.0.0.1:8000/api/ai/config` 检查。

A：检索与代码定位（`vector` / `hybrid` / `keyword` 三种模式，默认 `vector`）：

```bash
python benchmarks/runner.py retrieval --variant vector --label 2026-10-28-A-vector-demo --final
```

```bash
python benchmarks/runner.py retrieval --workspace examples/sample-java --variant hybrid --label 2026-10-28-A-hybrid-single-demo
```

A + 重排序（需要先在 Settings → AI 模型 → 重排序模型 里配置并打开开关）：

```bash
python benchmarks/runner.py retrieval --variant vector --rerank --label 2026-10-28-A-vector-rerank-demo --final
```

`--workspace` 可以省略，runner 会按 `benchmarks/datasets/retrieval.json` 里的
`workspace` 字段自动解析多个工作区（默认 30 题覆盖 sample-python / sample-java / CodeHive 自身）；
`--top-k` 默认 10。向量召回的 SQL 只按 cosine distance 排序（保住 HNSW
top-k 索引扫描），同分结果在 Python 侧按 `md5(chunk.content)` 稳定排序——
这个并列键与文件路径无关，重复运行结果一致，也不会把 `app/` 排在 `tests/`
前面而抬高指标。
`--final` 会把该 run 在 `benchmarks/results/summary.csv` 里标为论文口径（默认 `audit`）。

论文口径的 label 是 `2026-10-28-A-{vector,hybrid,keyword}-v02`、
`2026-10-28-A-vector-rerank-v02` 与 `2026-10-28-E-analysis-python-tiebreak`，
见 docs/09 第 12.5、13 节；复跑请换新 label，避免覆盖已有结果。

E：端到端分析任务：

```bash
# E v0.3：真实改码任务，三臂对照（auto 自动批准 plan/diff，跑完自动还原工作区）
python benchmarks/runner.py agent --tasks benchmarks/datasets/agent_tasks.json --agent-mode single --label 2026-10-29-E-single-demo --final
python benchmarks/runner.py agent --tasks benchmarks/datasets/agent_tasks.json --agent-mode multi --reviewer off --label 2026-10-29-E-multi-noreview-demo --final
python benchmarks/runner.py agent --tasks benchmarks/datasets/agent_tasks.json --agent-mode multi --reviewer on --label 2026-10-29-E-multi-demo --final
python benchmarks/runner.py agent --tasks benchmarks/datasets/agent_tasks.json --agent-mode supervisor --label 2026-10-29-E-supervisor-demo --final
```

`--approve auto|manual` 控制是否自动批准 plan / diff gate；`--reviewer on|off` 对应
AB-3 的「有/无 Reviewer」两臂；`--agent-mode supervisor` 走主 Agent + 按需委派子 Agent
的工具调用循环（工具调用 / 委派次数会写进结果 CSV）。agent 实验只允许 `examples/*`，runner 会拒绝仓库根；
每题开始与结束都会检查并还原工作区。

跑完后在同目录 `agent_review.csv` 里按 [benchmarks/rubrics/agent_rubric.md](benchmarks/rubrics/agent_rubric.md)
打分（四个维度，分数不能留空），再运行：

```bash
python benchmarks/score.py benchmarks/results/2026-10-28-E-multi-demo
```

分数没填完会直接报错；`--review` 可以指向另一份已填好的 CSV，方便先做副本演练。

产物：

- `benchmarks/results/<run_label>/`：逐题 / 逐任务明细、汇总 CSV 与可直接贴进论文的 Markdown；
- `benchmarks/results/summary.csv`：跨 run 汇总，按 `(suite, run_label)` 覆盖；
- `benchmark_runs` 表新增一行（suite=`A`/`E`），记录 `run_label`、`index_job_id`、模型与指标。

## 目录结构

```text
CodeHive/
├── backend/        FastAPI 后端
├── frontend/       React 前端
├── sandbox/        Python / Java 沙箱镜像
├── benchmarks/     评测数据集与结果
├── examples/       示例项目
├── docs/           设计文档（从 00-index.md 开始读）
├── scripts/        启动 / 初始化脚本
└── docker-compose.yml
```

## 配置

复制 `.env.example` 为 `.env`，按需修改：

```env
DATABASE_URL=postgresql+asyncpg://codehive:codehive@localhost:5433/codehive
WORKSPACE_ROOTS=D:/Develop;D:/Code;D:/Projects
WORKSPACE_MODE=local
EMBEDDING_PROVIDER=hash
LLM_API_KEY=
```

> Compose 将 PostgreSQL 映射到 **5433**，避免和本机已有服务冲突。

`EMBEDDING_PROVIDER=hash` 是开发用的确定性向量，不需要网络；正式评测切 `openai` 并配置 `bge-m3`。

`MEMORY_V2_ENABLED` / `MEMORY_AUTO_EXTRACT_ENABLED` 控制分层记忆；默认开启，
出问题可关闭回退到纯 `memory.md`。

## 文档

从 [docs/00-index.md](docs/00-index.md) 开始。核心文档：

- [产品需求](docs/01-product-requirements.md)
- [系统架构](docs/02-system-architecture.md)
- [领域模型](docs/03-domain-model.md)
- [API 规格](docs/04-api-spec.md)
- [代码知识库](docs/05-code-knowledge-base.md)
- [多智能体](docs/06-multi-agent.md)
- [沙箱与测试](docs/07-sandbox-and-testing.md)
- [前端规格](docs/08-frontend-spec.md)
- [评测方案](docs/09-evaluation.md)
- [开发路线](docs/10-roadmap.md)
- [答辩脚本](docs/11-demo-script.md)
- [风险清单](docs/12-risks.md)
- [Agent Harness](docs/15-agent-harness.md)
- [Hooks、记忆与评测](docs/16-hooks-memory-and-agent-eval.md)
- [剩余工作清单](docs/17-remaining-work.md)
- [Rubric 人工抽查](docs/18-rubric-spotcheck.md)
- [演示检查清单](docs/19-demo-checklist.md)
- [ThinkRail 设计分析](docs/20-thinkrail-design-notes.md)
- [分层记忆设计](docs/21-memory-design.md)
- [Superpowers 方法论分析](docs/22-superpowers-analysis.md)
- [DSH 整体设计对齐](docs/24-dsh-architecture-alignment.md)

### Harness v2（docs/25–32）

- [Harness v2 总体设计](docs/25-codehive-harness-v2.md)
- [切片合订（一）H0–H2：契约冻结 / D07 ADR / 不变量 / EvidencePack / 数据表 / Ledger repository](docs/26-harness-v2-slices-h0-h2.md)
- [切片合订（二）H2–H3：ToolPipeline / 审批 / 沙箱 / follow-page / GraphCompiler / 并发治理](docs/27-harness-v2-slices-h2-h3.md)
- [切片合订（三）H3–H4：测试卫生 / 投影端点 / 装配治理 / run 四表 / 重放 e2e / 工具桥](docs/28-harness-v2-slices-h3-h4.md)
- [切片合订（四）H4–H5：benchmark v2 / 写链闭环 / api/v2 / 前端 trajectory / ModelMessage 投影](docs/29-harness-v2-slices-h4-h5.md)
- [切片合订（五）H5–H7：follow header / ImpactGraph / messages 投影 / SessionClient / node provider](docs/30-harness-v2-slices-h5-h7.md)
- [最终验证：build + Playwright e2e / 多 worker 零副作用 / v1 SSE 逐字段 / 增量投影 / Alembic 演练](docs/31-harness-v2-final-verification.md)
- [Harness v2 完成度终审报告（23 条 Phase 退出条件）](docs/32-harness-v2-completion-audit.md)

## 示例项目

| 项目 | 语言 | 内容 | 测试 |
|---|---|---|---|
| `examples/sample-python` | Python 3.11+ | 订单服务、折扣策略、内存仓储 | `pytest`（14 passed） |
| `examples/sample-java` | Java 17+ | 订单服务、接口 / 实现、JUnit 5 | `mvn test`（13 passed） |

两个示例都刻意保留了一个并发 ID 缺陷和一个库存补偿缺陷，用于演示影响分析。

## 当前状态

已实现：工作区接入（本地 / Git 克隆）、Python / Java AST 索引、符号图与三态关系解析、
检索（默认纯向量，可切混合 / 关键词）与可选的 DashScope / BGE 重排序、带引用问答、
Planner → Retriever → Analyzer → Reviewer 分析链路、**Coder → Tester → Reviewer 返工
回路与 diff 审批**（未审批不落盘）、**supervisor 模式**（主 Agent 按需委派子 Agent）、
**测试生成**（为符号生成 pytest / JUnit 测试并在临时副本里执行）、
**影响分析**（沿符号图有界遍历，返回上下游与未解析边）、
Trace 与审批、pytest / Maven 测试沙箱、A/B/D/E 评测流水线（`benchmarks/runner.py`）、
完整前端（Workspaces / Explorer / Chat / Runs / Test Lab / Metrics / Settings）。
界面提供 GitHub 风格的深色 / 浅色双主题，默认跟随系统外观，可在顶栏按钮或
Settings → Appearance 中切换。

沙箱的 subprocess 与 Docker 两种模式均已验证：Python 示例 14 passed，Java 示例
13 passed（Docker 内离线 Maven，复用预热命名卷）。本地开发默认 subprocess；答辩前在
`.env` 设 `SANDBOX_MODE=docker` 即可切换到隔离模式。

实验（16 道真实改码任务，四臂）：单 Agent 0.75、固定流水线无 Reviewer 0.9375、
固定流水线带 Reviewer 0.875、supervisor 0.8125；supervisor 的 tokens 是单 Agent 的
3.9 倍。结论是「固定分工足够、自适应委派当前不划算」，详见 `docs/09-evaluation.md`
第 16 节，包括负面结果与失败分类。

Harness v2 切片进度见 docs/26–32；各阶段未实现项见对应文档『明确未完成』节。Phase 级完成度与残留项见 [docs/32 审计](docs/32-harness-v2-completion-audit.md)（23/23 完全满足）。

尚未实现：v1 功能无已知未实现项（更大规模的实验复核除外）；Harness v2 残留见 [docs/32 审计](docs/32-harness-v2-completion-audit.md)（Phase 级退出条件 23/23 完全满足；唯一残留是四臂 LLM 编排质量对比——环境依赖，本仓无可用 LLM 评测环境，管级可比与真实检索指标均已实证）。

## 许可

毕设项目，暂未指定开源许可证。
