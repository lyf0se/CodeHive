<div align="center">
  <img src="frontend/src/assets/agent-mascot-3d.png" alt="CodeHive Agent" width="112" />
  <h1>CodeHive</h1>
  <p><strong>基于多智能体与代码知识库的 Local-First 软件研发协同智能平台</strong></p>
  <p>
    <a href="#核心能力">核心能力</a> ·
    <a href="#系统架构与目录">系统架构</a> ·
    <a href="#快速开始">快速开始</a> ·
    <a href="#模型与环境配置">模型配置</a> ·
    <a href="#测试与评测">测试与评测</a> ·
    <a href="#文档导航">文档导航</a>
  </p>
</div>

---

CodeHive 面向真实工程代码库，提供**本地目录接入与公开 Git 仓库克隆 → Python / Java AST 知识库构建 → 可控 Coding Agent 问答、影响分析与改码验证 → 沙箱测试与全链路可观测**的研发闭环。所有结论优先锚定真实源码 `file:line`，写盘与高风险命令均受信任门、权限预设与 Checkpoint 保护。

## 核心能力

### 1. 研发工作台与代码探索
- **工作区接入**：支持浏览本机磁盘并配合信任白名单接入本地目录（含空目录），或克隆公开 Git 仓库（HTTPS + 私网 DNS/SSRF 防护）。
- **Code Explorer**：懒加载文件树（合入索引状态标记）、Monaco 编辑器、符号大纲与引用跳转、并排/内联 Diff 审查、Git Worktree 隔离管理与底部多标签终端。
- **「石墨 + 琥珀」工作台**：自适应系统深浅双主题（`石墨暗色` / `暖米白浅色`），支持三档字号排版密度与中英双语一键切换。

### 2. 代码知识库与混合检索
- **AST 与代码图谱**：基于 `tree-sitter` 解析 Python / Java 语法结构，产出函数/方法级语义切块、符号定义与三态关系图谱（`resolved` / `ambiguous` / `unresolved`）。
- **检索与重排**：基于 PostgreSQL 16 + `pgvector` HNSW 索引，支持纯向量（`vector`）、混合（`hybrid`）与关键词（`keyword`）检索及可选重排序（DashScope / SiliconFlow 等 OpenAI 兼容 `/rerank`）。
- **影响分析与证据校验**：沿符号图有界遍历定位上下游影响面及推荐测试集合；回答引用的代码片段与路径在落库展示前进行真实存在性校验。

### 3. 三层极简 Coding Agent 内核
- **清晰分层内核**：后端重构为 `app/ai`（多协议网关与模型目录）+ `app/agent`（事件循环、工具管线、扩展与沙箱）+ `app/memory`（分层记忆），无额外消息队列中间件，进程内全异步运行。
- **全过程透明与可回溯**：
  - **DSH 轨迹视图（Trajectory）**：展示每轮请求、模型推理、工具调用参数/结果与耗时统计；
  - **树状会话与无损编辑**：支持查看分支树、一键分支/无损回溯到任意消息节点并保留历史快照，支持异常中断后的状态恢复；
  - **多模态与斜杠生态**：支持截图粘贴/拖拽/选图输入、`/goal` / `/compact` / `/plan` / `/export` 与 `@文件` 上下文注入，兼容 `.codehive/skills` / `.agents/skills`（含 YAML 多行描述解析）、MCP 服务器与动态扩展热重载。
- **只读子代理与测试自愈**：主 Agent 按需委派只读子代理检索代码与 LSP 诊断，结合临时副本 / Worktree 测试运行器完成修复闭环。

### 4. 上下文工程与分层记忆
- **静态前缀缓存与压缩**：分离稳定系统前缀与动态上下文，结合上下文水位线触发跨轮摘要压缩与历史折叠。
- **Core + Archival 记忆**：工作区 `.codehive/memory.md` 常驻核心记忆，PostgreSQL 结构化存储跨会话归档记忆，支持自动提取、检索与定时反思整理。

### 5. 多供应商模型与安全治理
- **统一模型目录**：内置通义千问、DeepSeek、Kimi、GLM、OpenAI、硅基流动、Ollama 及自定义 OpenAI/Anthropic 兼容端点；支持前端热刷新、思考强度切换（`off` ~ `max`）及视觉模型识别。
- **执行安全矩阵**：包含路径防逃逸、符号链接拦截、仓库执行配置信任门（`.codehive` 下的 Hooks/MCP/Skills 默认隔离直至人工授予信任）、`请求批准 / 帮我批准 / 完全访问` 三级权限控制，以及写前文件 Checkpoint 回滚与 `subprocess` / `Docker` 双模式测试沙箱。

---

## 系统架构与目录

### 技术栈

| 层级 | 核心技术 |
|---|---|
| **前端** | React 19 · TypeScript · Vite · Tailwind CSS v4 · Monaco Editor · Recharts · Zustand · TanStack Query |
| **后端** | Python 3.12 · FastAPI · SQLAlchemy 2（Async）· Alembic · tree-sitter · Pillow · PyYAML |
| **存储与向量** | PostgreSQL 16 + pgvector（HNSW 索引） |
| **沙箱与运行** | 本机受控 `subprocess` / 预热 Python 3.12 & Java 17 Docker 沙箱 |

### 分层架构

```text
┌──────────────────────────────────────────────────────────────────────────┐
│ Browser（localhost:5173）                                                │
│ React 19 · TypeScript · Tailwind v4 · Monaco · Recharts                 │
└────────────────────────────────────┬─────────────────────────────────────┘
                                     │ REST / JSON + SSE
┌────────────────────────────────────▼─────────────────────────────────────┐
│ FastAPI（localhost:8000）                                                │
│                                                                          │
│  API 层      workspaces / fs / index / files / chat / skills / tests     │
│  Service 层  workspace · git · index · chat/* · checkpoint · worktree    │
│  KB 层       tree-sitter（Python/Java）· chunking · graph · retrieval    │
│  Agent 层    loop · tools · extensions · compaction · session · sandbox  │
│  Memory 层   core memory.md · archival pgvector · extract · reflect      │
│  AI 层       multi-protocol gateway · model_directory · credentials      │
└───────────┬────────────────────────┬───────────────────────┬─────────────┘
            │                        │                       │
┌───────────▼──────────┐  ┌──────────▼─────────┐  ┌──────────▼─────────────┐
│ PostgreSQL 16        │  │ Local Workspaces / │  │ Docker Sandbox         │
│ + pgvector（5433）   │  │ Git Worktrees      │  │ （python / java 镜像） │
└──────────────────────┘  └────────────────────┘  └────────────────────────┘
```

### 仓库结构

```text
CodeHive/
├── backend/            FastAPI 后端（api / services / kb / agent / memory / ai / skills / mcp）
├── frontend/           React + TypeScript 工作台（Code Explorer / AI 侧栏 / 轨迹 / 设置）
├── sandbox/            Python / Java 离线测试沙箱镜像定义
├── benchmarks/         A/B/D/E/F/G 检索与 Agent 评测集、运行器与结果汇总
├── examples/           带对照测试的示例仓库（sample-python / sample-java）
├── docs/               核心设计文档（根级 6 份中文文档 + archive/ 归档）
├── scripts/            一键启动、端到端验证与沙箱构建脚本
└── docker-compose.yml  PostgreSQL 16 + pgvector 服务编排
```

---

## 快速开始

### 一键启动（推荐，Windows 原生）

双击 [start-all.bat](scripts/start-all.bat) 或在项目根目录运行，脚本会自动检查并初始化 `.env`、同步依赖、拉起 PostgreSQL 容器（映射至宿主 `5433` 端口避免与本机服务冲突），并在前后端就绪后自动打开 <http://127.0.0.1:5173>：

```bat
scripts\start-all.bat
```

常用参数：

```bat
scripts\start-all.bat --no-open      :: 不自动打开浏览器
scripts\start-all.bat --install      :: 强制同步前后端依赖
scripts\start-all.bat --no-docker    :: 复用已有 PostgreSQL 实例
scripts\start-all.bat --stop         :: 停止后台运行的前后端服务
set BACKEND_PORT=8001 && set FRONTEND_PORT=5174 && scripts\start-all.bat  :: 自定义端口
```

首次启动后，可在工作台直接选择内置示例 `examples/sample-python` 或 `examples/sample-java` 体验完整检索、对话与测试链路。后端健康检查：<http://127.0.0.1:8000/api/health>。

### 手动启动

```bash
# 1. 启动 PostgreSQL 16 + pgvector
docker compose up -d postgres

# 2. 启动后端（启动时自动执行 alembic upgrade head；Windows 建议不加 --reload 以启用异步子进程）
cd backend
uv sync
uv run uvicorn app.main:app --host 127.0.0.1 --port 8000

# 3. 启动前端
cd ../frontend
npm install
npm run dev
```

### 容器化整套部署（可选）

```bash
docker compose -f docker-compose.yml -f docker-compose.app.yml up -d --build
```

- 前端入口：<http://localhost:8080>（Nginx 反代 `/api` 且关闭 SSE 缓冲）
- 后端端口：<http://localhost:8000>
- 如需接入更多宿主目录，可在 `docker-compose.app.yml` 中追加 bind mount。

---

## 模型与环境配置

### 1. 通过前端界面配置（推荐，优先级高于 `.env`）
打开任意工作区右下角或左侧边栏的 **设置 → 模型与服务**：
- 选择或新增对话模型套餐、配置向量模型（Embedding）与可选重排序模型（Rerank）；
- 支持一键「测试连接」后持久化，支持在输入框左下角直接热刷新模型并切换思考强度。

### 2. 通过根目录 `.env` 配置
复制 `.env.example` 为 `.env` 后按需修改：

```env
DATABASE_URL=postgresql+asyncpg://codehive:codehive@localhost:5433/codehive
WORKSPACE_ROOTS=D:/Develop;D:/Projects   # 允许访问的工作区根目录，留空时支持通过弹窗管理信任根目录
WORKSPACE_MODE=local
WORKSPACE_EXEC_CONFIG=deny               # 仓库内置 hooks/mcp/skills 默认隔离，trusted 后放行

LLM_BASE_URL=https://api.deepseek.com/v1
LLM_API_KEY=sk-...
LLM_MODEL=deepseek-chat
EMBEDDING_PROVIDER=hash                  # 离线开发默认 hash，正式语义检索可切 openai/qwen 等
EMBEDDING_DIM=1024                       # 更换非 1024 维模型需重建表并重新索引

MEMORY_V2_ENABLED=true
MEMORY_AUTO_EXTRACT_ENABLED=true
SANDBOX_MODE=subprocess                  # 本地默认 subprocess；隔离演示可设为 docker
API_TOKEN=                               # 暴露至局域网时务必设置强随机 Token
```

> 说明：更换向量模型后请在设置中执行「重建索引」；若开启 `API_TOKEN`，前端会在遇到 `401` 时弹窗引导输入并在本机保存凭证。

---

## 测试与评测

### 自动化测试与构建

```bash
# 后端单元测试
cd backend && uv run pytest -q

# 前端类型检查、单测、E2E、代码规范与生产构建
cd frontend && npm run typecheck && npm run test && npm run test:e2e && npm run lint && npm run build

# 全链路端到端校验（需后端与数据库已运行）
python scripts/verify_all.py
```

### 内置示例仓库

| 示例目录 | 语言 | 内容 | 自带测试 |
|---|---|---|---|
| `examples/sample-python` | Python 3.11+ | 订单服务、折扣策略与内存仓储 | `pytest`（14 passed） |
| `examples/sample-java` | Java 17+ | 订单服务、接口/实现与 JUnit 5 | `mvn test`（13 passed） |

两个示例仓库中均保留了受控缺陷，用于演示符号图影响分析与多步修复流程。

### 实验评测（`benchmarks/`）

`benchmarks/` 仅依赖 Python 标准库调用后端 API 复现检索与改码对照实验（详尽口径与数据见 [docs/评测与证据.md](docs/评测与证据.md)）：

```bash
# A 组：检索对比（vector / hybrid / keyword，可选 --rerank）
python benchmarks/runner.py retrieval --variant vector --label 2026-10-28-A-vector-demo --final

# E 组：真实改码任务对比（single / multi / supervisor，跑完自动还原示例工作区）
python benchmarks/runner.py agent --tasks benchmarks/datasets/agent_tasks.json --agent-mode multi --reviewer off --label 2026-10-29-E-multi-noreview-demo --final
```

在 16 道真实改码任务四臂对照实验中：单 Agent 为 `0.75`、固定流水线无 Reviewer 为 `0.9375`、固定流水线带 Reviewer 为 `0.875`、`supervisor` 模式为 `0.8125`（Token 消耗约为单 Agent 的 3.9 倍），验证了**确定性流水线 + 受控只读子代理**在工程性价比上的优势。

---

## 文档导航

从 [docs/文档索引.md](docs/文档索引.md) 开始阅读。`docs/` 根目录精简保留 6 份核心中文文档，阶段演进与审计清单归档于 `docs/archive/`：

| 文档 | 说明 |
|---|---|
| [docs/文档索引.md](docs/文档索引.md) | 文档总地图、模块当前状态与最新前后端代码导航 |
| [docs/系统设计.md](docs/系统设计.md) | 核心系统设计说明：总体架构、代码知识库、Agent 内核、上下文与记忆、安全模型、API 与边界 |
| [docs/评测与证据.md](docs/评测与证据.md) | 评测数据集定义、实验结果汇总与 Rubric 人工抽查清单 |
| [docs/交付与答辩.md](docs/交付与答辩.md) | 开发路线、风险评估、剩余边界与答辩演示脚本/检查清单 |
| [docs/开发日志.md](docs/开发日志.md) | 开发与运维过程中典型问题、根因及修复记录 |
| [docs/外部调研.md](docs/外部调研.md) | ThinkRail、Superpowers、代码图谱及 DSH 架构借鉴分析 |
| [docs/archive/README.md](docs/archive/README.md) | 已收口的演进清单、重构基线与全栈安全审计归档 |

---

## 已知边界与许可

- **已知边界**：详见 [docs/系统设计.md §14](docs/系统设计.md#14-已知边界与规划) 与 [docs/交付与答辩.md](docs/交付与答辩.md)（如 ZIP 上传工作区未开放、多语言 AST 当前重点支持 Python 与 Java 等）。
- **许可说明**：毕业设计 / 研究型工程项目，暂未指定开源许可证。
