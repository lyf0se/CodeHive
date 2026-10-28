# CodeHive

> 基于多智能体与代码知识库的软件研发协同智能平台

CodeHive 是一个 **local-first** 的研发协同平台：接入本地项目或克隆公共仓库，构建 Python / Java 代码知识库，由多智能体完成代码问答、影响分析、修改建议与沙箱测试，全过程可追踪、可审批。

## 核心能力

- **工作区接入**：浏览本地目录、注册工作区、克隆公开 Git 仓库（HTTPS only）
- **代码知识库**：tree-sitter AST 解析、符号图、函数级切块、pgvector 混合检索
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
存储   PostgreSQL 16 + pgvector · Redis（可选）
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

1. 打开任意工作区的 Settings，选择「对话模型」与「向量模型」的供应商，填入 API Key，先点「测试连接」再保存。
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
- 向量列按 `EMBEDDING_DIM` 建表（默认 1024）。换成非 1024 维的模型需要重建数据库表并重新索引。
- 更换向量模型后要在 Settings 里点「重建索引」，否则检索仍使用旧快照的向量。
- 未配置 Key 时系统自动回退到启发式回答与哈希向量，功能可演示但结论质量有限。

### 手动启动

```bash
docker compose up -d postgres redis

cd backend
uv sync
uv run uvicorn app.main:app --reload --host 127.0.0.1 --port 8000

cd frontend
npm install
npm run dev
```

### 添加工作区

1. 点击 “Connect workspace”
2. 选择 “本地项目”，浏览 `WORKSPACE_ROOTS` 下的目录；或选择 “克隆 Git 仓库”
3. 接入后自动排队索引
4. 打开 Code Explorer / AI Workspace / Agent Runs / Test Lab

`WORKSPACE_ROOTS` 是后端允许浏览的根目录白名单，仓库内的 `examples/` 会自动加入。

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

> Compose 将 PostgreSQL 映射到 **5433**、Redis 映射到 **6380**，避免和本机已有服务冲突。

`EMBEDDING_PROVIDER=hash` 是开发用的确定性向量，不需要网络；正式评测切 `openai` 并配置 `bge-m3`。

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

## 示例项目

| 项目 | 语言 | 内容 | 测试 |
|---|---|---|---|
| `examples/sample-python` | Python 3.11+ | 订单服务、折扣策略、内存仓储 | `pytest`（14 passed） |
| `examples/sample-java` | Java 17+ | 订单服务、接口 / 实现、JUnit 5 | `mvn test`（13 passed） |

两个示例都刻意保留了一个并发 ID 缺陷和一个库存补偿缺陷，用于演示影响分析。

## 当前状态

已实现：工作区接入（本地 / Git 克隆）、Python / Java AST 索引、符号图与三态关系解析、
混合检索、带引用问答、Planner → Retriever → Analyzer → Reviewer 分析链路、
Trace 与审批、pytest / Maven 测试沙箱、完整前端（Workspaces / Explorer / Chat /
Runs / Test Lab / Metrics / Settings）。界面提供 GitHub 风格的深色 / 浅色双主题，
默认跟随系统外观，可在顶栏按钮或 Settings → Appearance 中切换。

沙箱的 subprocess 与 Docker 两种模式均已验证：Python 示例 14 passed，Java 示例
13 passed（Docker 内离线 Maven，复用预热命名卷）。本地开发默认 subprocess；答辩前在
`.env` 设 `SANDBOX_MODE=docker` 即可切换到隔离模式。

尚未实现：自动改码与 diff 审批、测试生成、Coder/Tester 返工闭环、benchmark 自动执行。
这些属于 Phase 2–3，界面中会明确标注，不会伪装成已完成。

## 许可

毕设项目，暂未指定开源许可证。
