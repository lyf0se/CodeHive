# 17 · 剩余工作清单

> 版本：v0.1 · 2026-11-02
> 范围：**不含论文写作**。依据 `docs/10-roadmap.md`、`docs/12-risks.md` 与当前代码审计整理。
> 用法：完成一项就把 `[ ]` 改成 `[x]` 并补日期；新增项写进对应分类，不要另起清单。

## 0. 图例

- `[ ]` 未开始
- `[~]` 进行中
- `[x]` 已完成（补日期）

## 1. 答辩与实验收尾

- [ ] **A1 · rubric 人工抽查**：按 [18 · Rubric 人工抽查清单](18-rubric-spotcheck.md) 核对
  `jv-hard-002`、`py-hard-001`、`jv-hard-001` × 三个臂，结果填进
  `benchmarks/results/human_spotcheck.csv`，再回写 `agent_review.csv` 的 note。
- [ ] **A2 · 演示演练**：按 [19 · 答辩演示检查清单](19-demo-checklist.md) 与 `docs/11`
  完整跑 3 次，再加 1 次断网/本地模型兜底；记录每次卡点与耗时（目标 8 分钟内、无白屏）。
- [ ] **A3 · E 组样本量决策**：16 题、每臂 2 次是否扩到 30 题/每臂 3 次；
  结论写进 `docs/12` 的“仍未决”。
- [ ] **A4 · D/E 组补重复**：D 组目前 20×2、E 组 16×2；补到每臂 3 次后可给出均值与方差。

## 2. 文档一致性

- [x] **B1 · `docs/00` 状态表与文档地图**（2026-11-02）：Phase 0 的旧状态已更新，
  补上 14/15/16/17 四份文档。
- [x] **B2 · `docs/11` 演示脚本**（2026-11-02）：删除“测试生成未实现”，
  Overview / AI Workspace 等已删除页面改成当前界面名称。
- [x] **B3 · `docs/13` 旧结论**（2026-11-02）：更新 T304、索引 worker 等过时描述。
- [x] **B4 · 全量命名巡检**（2026-11-02）：修正 `docs/02` 的 AI Workspace/Overview 旧页面名，
  `docs/10` 加历史排期说明；`docs/13` 中的旧目录名属于历史记录，保留。

## 3. 功能缺口

- [x] **C1 · 技能删除/改名/编辑**（2026-11-02）：`PATCH/DELETE /skills/{name}` + 设置里编辑/删除，
  用户级技能只读。
- [x] **C2 · MCP 编辑与审批开关**（2026-11-02）：`PATCH /mcp/servers/{name}`（env 留空保留），
  设置里可编辑并切换“调用需确认”。
- [x] **C3 · 会话管理**（2026-11-02）：`PATCH /conversations/{id}` 重命名；列表支持 `q/limit/offset`，
  历史面板加搜索与“加载更多”；消息列表仍是 200 条上限。
- [x] **C4 · 聊天重新生成/编辑重发**（2026-11-02）：`regenerate` 复用最后一条用户消息并替换尾部回答；
  `edit_message_id` 更新用户消息并删除其后的消息，前端消息列表同步截断。
- [x] **C5 · 编辑器可编辑并保存**（2026-11-02）：Monaco 可编辑，Ctrl+S / 保存按钮写回磁盘；
  `PUT /file` 复用路径守卫并拒绝 `.env`、二进制与超大内容。
- [x] **C5b · 应用 Agent diff**（2026-11-02）：`POST /agent-runs/{id}/apply` 把未落盘的 patch 写回工作区；
  Run 详情提供“应用改动”确认弹窗，已落盘的文件可跳到编辑器对比。
- [x] **C6 · 全局记忆整理**（2026-11-02）：`consolidate_all` 同时整理项目与全局记忆；
  `/memory` 与 `POST /memory/consolidate` 都返回两边结果。
- [x] **C7 · 分层记忆 v2**（Phase 1–3 完成，对比首轮 2026-11-02）：见
  [21 · 分层记忆设计](21-memory-design.md)。已完成记忆表、自动提取、检索注入、工具与 CRUD API、
  “设置 → 记忆”面板、反思（合并/冲突/衰减/提升）、AgentRun episode、3 道记忆题与
  `benchmarks/memory_eval.py`；真实 LLM 记忆题 3/3 通过，扁平 vs 分层 3 轮对比
  flat 0.7778 / stability 0.6667、tiered 1.0000 / 1.0000；设置 → 记忆的列表、分页、新建、
  来源跳转已完成 UI 走查。
- [~] **C8 · 代码图查询与图情报**（方案见 [23 · 代码知识图谱借鉴](23-code-graph-borrowings.md)）：
  M1–M4 已完成（2026-11-02）：调用点/provenance/sites、import 两遍解析、新鲜度检查、
  `explore_code` 单工具、仓库地图（子系统/god nodes/入口点/导入环）、`/map` 接口与 Code Map 页面、
  受影响测试服务与 change 流水线收窄、Run Detail 展示；后端 355 项与前端 34 项测试通过。
  剩余：前端 SymbolPane 调用点展示、F 组与新增 G 组基准对比、M5 可选报告/wiki/理由节点。

## 4. 工程化

- [x] **D1 · 鉴权**（2026-11-02）：可选 `API_TOKEN` 中间件（Bearer / X-API-Token），health 与文档公开；
  前端令牌存 localStorage，401 时弹窗输入；设置 → 通用 可保存/清除。默认为空，不改变本地体验。
- [x] **D2 · 应用 Dockerfile**（2026-11-02）：`backend/Dockerfile`、`frontend/Dockerfile`（nginx 反代 /api）
  与 `docker-compose.app.yml`；未在本机构建镜像。
- [x] **D3 · Alembic**（2026-11-02）：基线迁移 `e1b52e27195f`（pgvector + HNSW）与 steps/todos 迁移
  `769b34eef868`，`alembic check` 通过；启动已改为自动 `upgrade head`。
- [x] **D3b · 切换启动迁移**（2026-11-02）：`init_db` 改走 `app/core/migrations.py`；空库直接建全套，
  无版本号的老库先 stamp 基线/head 再升级。空库与“基线库去掉版本表”两条路径均实测通过。
- [x] **D4 · Monaco 拆包**（2026-11-02）：CodeViewer/DiffViewer 改为 React.lazy；
  代码页 chunk 3.69 MB → 6.76 KB，Monaco 移到首次打开文件时才加载的 CodeViewer chunk。
- [x] **D5 · Playwright e2e**（2026-11-02）：新增 `e2e/workbench.spec.ts` 两条用例（工作台/设置、
  AI 面板/历史），API 用 route mock，不依赖后端；CI 安装 chromium 并执行。
- [x] **D6 · 请求日志**（2026-11-02）：`X-Request-ID` 透传/生成，慢请求与 4xx/5xx 用 INFO，
  其余降为 DEBUG；响应头带 request id。

## 5. Harness 已知边界

- [x] **E1 · 工具步骤持久化**（2026-11-02）：`messages.steps/todos` 随回答落库，
  重新打开会话时前端恢复步骤与任务清单。
- [~] **E2 · 轮次与嵌套**（2026-11-02）：轮次改为配置项（默认 4）；嵌套子代理仍不支持，
  作为安全边界保留。
- [x] **E3 · 命令沙箱**（2026-11-02，决定保留现状）：`!command`/hooks 仍用系统 shell，但有工作区 cwd、
  超时、环境变量过滤、危险命令拦截与前端确认；完整沙箱不在本轮范围。
- [x] **E4 · 压缩范围**（2026-11-02，确认无需扩展）：工具结果不进入历史，技能正文属于系统提示，
  压缩对话消息已经覆盖实际上下文增长来源。
- [x] **E5 · 归档清理**（2026-11-02）：`DELETE /conversations/archived?older_than_days=30` + 设置里的
  “清理 30 天前”按钮；默认保留 30 天。

## 6. 死代码与结构

- [x] **F1 · 索引 worker**（2026-11-02）：确认无引用，删除 `backend/app/workers/`；索引继续走 BackgroundTasks。
- [x] **F2 · Overview 接口**（2026-11-02）：确认 `api.overview` 仍被 MetricsPage 使用，保留，不是死代码。
- [~] **F3 · 拆分大文件**：`chat_service.py` 已完成拆分（144 行门面 + `app/services/chat/` 6 模块，
  AST 证明纯移动，2026-11-04）；`AiPanel.tsx`、`supervisor.py`、`SettingsDialog.tsx` 待处理。

## 8. 安全审计与代码评审修复（2026-11-04 追加）

依据 `security-audit` run-1（10 项发现）与 CODE-REVIEW.md（CR-01..CR-20）：

- [x] **S1 · 审计 10/10 修复**（2026-11-04）：key 泄露、记忆注入、敏感路径、补丁规范化、
  symlink 解引用、clone SSRF、hooks/MCP/skills 信任门（`WORKSPACE_EXEC_CONFIG` +
  按工作区信任开关）、部署加固；`REMEDIATION.md` 有逐项 commit 对照。
- [x] **S2 · 仓库 AGENT.md 纳入信任门 + 根 compose 加固**（2026-11-04）。
- [x] **S3 · 性能组 CR-03/04/05/06/07**（2026-11-04）：HNSW top-k 保序、embedding 分页补算
  （`stats.embedding_missing`）、索引批量写（每文件 flush + executemany）、四处 to_thread。
- [x] **S4 · 健壮组 CR-08/10/11**（2026-11-04）：共享 AsyncClient + 429 退避 + JSON 守卫、
  启动僵尸回收（`services/recovery.py`）、运行取消（`POST /agent-runs/{id}/cancel` +
  change 迭代检查点 + chat 断连/取消部分落库）。
- [x] **S5 · 质量组 CR-17/19/16-lite**（2026-11-04）：后端 ruff + 覆盖率门（CI）、
  前端 eslint flat config + CI lint 门、api.ts 60s 超时 + JSON 守卫、
  `CODEHIVE_REQUIRE_DB=1` 让 CI 的 DB 不可用从 skip 变 fail。
- [x] **S6 · 新功能：模型目录**（2026-11-04）：`ai_model_entries` 表（迁移 c7d1e5a93b42）、
  填 key 拉取远端模型列表（OpenAI /models、Ollama /api/tags）、按模型登记
  类型/上下文长度/输出上限；消费点：会话用量统计用真实窗口、默认 max_tokens 被目录上限收紧、
  `AIConfig` 携带元数据。设置 → AI 模型 有目录 UI（拉取弹窗 + 行编辑）。
- [x] **S7 · CR-02 统一双管道**（2026-11-04）：非流式 `/chat` 复用 `_run_tool_loop`
  （仅 `approval_mode="full"`，工具步骤随消息落库），消除流式/非流式回答质量漂移。
- [x] **S8 · CR-13 配置清理**（2026-11-04）：删除死配置 `redis_url`（compose/CI/README 同步）、
  workspace/clone/worktree 默认路径平台无关、`.env` 优先级确认为 local-first 正确设计并记录原因。
- [x] **S9 · CR-09 token 记账（后端）**（2026-11-04）：工具循环与非流式路径的
  `tokens_in/tokens_out` 累计进 `context_stats` 并经 `/conversations/{id}/context` 暴露。
- [x] **S10 · CR-15 迁移并发保护**（2026-11-04）：启动迁移用 Postgres 会话级
  advisory lock 串行化，多 worker 同时启动不再竞态。
- [x] **S11 · CR-14 AI 配置多 worker 同步**（2026-11-04）：`ensure_current` 按 TTL
  抽查 ai_settings 单例行版本，发现其他 worker 的保存立即重载（chat 两个端点 + 运行启动接入）。

- [x] **S12 · CR-18 消息游标分页（后端）**（2026-11-04）：
  `GET /conversations/{id}/messages?limit=&before=`，游标为消息 id 解析
  `(created_at, id)` 元组比较（同秒写入不跳漏/不重复）；无游标返回最新一页。
  前端“加载更早”按钮随后接入。
- [x] **S14 · CR-16 测试隔离加固**（2026-11-04）：session 级 autouse fixture
  在整轮测试前快照 `ai_settings` 单例行、结束后按需整行还原（独立临时引擎 +
  raw SQL，避开 session-loop 连接）；曾发生过的"测试把真实 LLM key 覆盖成假值"
  事故由此类污染被系统性挡住（已用故意污染测试实证还原生效）。
- [x] **S13 · 部署加固（D 组部分）**（2026-11-04）：后端镜像加 HEALTHCHECK（curl /api/health，
  start-period 90s 覆盖冷启动迁移），compose 里前端改为 `depends_on: service_healthy`。

- [x] **S15 · CR-20 文档索引**（2026-11-04）：`docs/00` 更新为 v0.5——
  状态表对齐实现（Redis 已移除、509/74 测试、新增模型配置/用量观测/安全边界行），
  新增 §9「代码导航（按职责找文件）」与"接手维护"阅读顺序。
剩余：CR-12（异常治理）、CR-16（nested-transaction 测试隔离完整版）、
CR-18 前端（AiPanel 拆分 + 消息分页 UI + SSE 统一）、CR-20（文档索引）、
容器非 root 用户（需要真实镜像回归后再做）、评测面板增强、增量索引、多模态输入。

## 7. 建议顺序

1. **B（本文档这一轮）** → 成本最低，答辩前必须先对齐
2. **A1 / A2** → 答辩刚需
3. **C1 / C3 / C4** → 产品完成度最明显的缺口
4. **D1 / D2 / D3** → 只在要部署或局域网演示时需要
5. **C7** → 论文创新点，至少完成 Phase 1；Phase 2 / 3 按剩余时间取舍
6. **A3 / A4、D4 / D5、E、F** → 按剩余时间取舍
7. **C8** → 图能力是论文差异化点；先 M1+M2，M3/M4 视剩余时间
