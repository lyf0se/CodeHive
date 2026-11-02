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
- [ ] **F3 · 拆分大文件**：`chat_service.py` 1179 行、`SettingsDialog.tsx` 1007 行、
  `supervisor.py` 957 行。

## 7. 建议顺序

1. **B（本文档这一轮）** → 成本最低，答辩前必须先对齐
2. **A1 / A2** → 答辩刚需
3. **C1 / C3 / C4** → 产品完成度最明显的缺口
4. **D1 / D2 / D3** → 只在要部署或局域网演示时需要
5. **C7** → 论文创新点，至少完成 Phase 1；Phase 2 / 3 按剩余时间取舍
6. **A3 / A4、D4 / D5、E、F** → 按剩余时间取舍
7. **C8** → 图能力是论文差异化点；先 M1+M2，M3/M4 视剩余时间
