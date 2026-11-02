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
- [ ] **B4 · 全量命名巡检**：检查 docs 里仍在提旧页面/旧接口（如 Overview、AI Workspace、
  `.agent/`、`AGENTS.md`）。

## 3. 功能缺口

- [ ] **C1 · 技能删除/改名/编辑**：后端补 `DELETE /skills/{name}`、`PATCH /skills/{name}`，
  设置 → 技能 增加对应按钮；用户级技能只读。
- [ ] **C2 · MCP 编辑与审批开关**：设置里支持修改已有服务器，并暴露 `requireApproval`。
- [ ] **C3 · 会话管理**：重命名、搜索、分页（会话列表 50 条、消息 200 条目前是硬上限）。
- [ ] **C4 · 聊天重新生成/编辑重发**：对最后一条回答重新生成；编辑用户消息后重发。
- [ ] **C5 · 编辑器保存/应用 diff**：当前 `CodeViewer` 是只读；可复用 Agent patch 能力做保存。
- [ ] **C6 · 全局记忆整理**：`~/.codehive/memory.md` 目前只能手工维护。

## 4. 工程化

- [ ] **D1 · 鉴权**：本地之外访问需要 token 或反向代理 basic auth；CORS 仍只放行 localhost。
- [ ] **D2 · 应用 Dockerfile**：目前只有 `sandbox/python`、`sandbox/java` 和数据库 compose。
- [ ] **D3 · Alembic**：替换启动时的 `_LIGHT_MIGRATIONS` 幂等 ALTER。
- [ ] **D4 · Monaco 拆包**：代码页 chunk 3.69 MB（`elk` 另有 1.48 MB），把 Monaco 拆成按需加载。
- [ ] **D5 · Playwright e2e**：现在只有 19 个 Vitest 组件测试，没有真实浏览器流程。
- [ ] **D6 · 请求日志**：加 request id、单请求耗时；指标页之外便于排障。

## 5. Harness 已知边界

- [ ] **E1 · 工具步骤持久化**：刷新后 step 事件不恢复，可落库或从消息重建。
- [ ] **E2 · 轮次与嵌套**：工具循环固定 3 轮、子代理固定 4 轮且不支持嵌套。
- [ ] **E3 · 命令沙箱**：`!command` 与 hooks 走系统 shell，只做危险命令拦截。
- [ ] **E4 · 压缩范围**：上下文压缩只压对话消息，不压工具结果/技能正文。
- [ ] **E5 · 归档清理**：归档会话没有保留期或自动清理策略。

## 6. 死代码与结构

- [ ] **F1 · 索引 worker**：`backend/app/workers/index_worker.py` 未被引用，删除或接回调度。
- [ ] **F2 · Overview 接口**：`GET /metrics/overview` 与 `api.overview` 仍在，但 Overview 页面已删；
  决定恢复入口还是删除接口。
- [ ] **F3 · 拆分大文件**：`chat_service.py` 1179 行、`SettingsDialog.tsx` 1007 行、
  `supervisor.py` 957 行。

## 7. 建议顺序

1. **B（本文档这一轮）** → 成本最低，答辩前必须先对齐
2. **A1 / A2** → 答辩刚需
3. **C1 / C3 / C4** → 产品完成度最明显的缺口
4. **D1 / D2 / D3** → 只在要部署或局域网演示时需要
5. **A3 / A4、D4 / D5、E、F** → 按剩余时间取舍
