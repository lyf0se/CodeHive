# 10 开发路线与任务拆解

> 版本：v0.1 · 2026-10-28
> 上游：01 / 02 · 下游：11

> 说明：本文是历史排期。文中 Overview 与 AI Workspace 页面在实现中已合并为
> Code Explorer + AI 助手侧栏；当前状态见 [00-index](00-index.md) §8。

## 1. 总览

```text
Phase 0  设计与骨架            第 1~2 周
Phase 1  工作区 + 代码知识库    第 3~5 周
Phase 2  多智能体 + 问答        第 6~8 周
Phase 3  沙箱 + 编辑 + 审批     第 9~11 周
Phase 4  前端精修 + 端到端      第 12~14 周
Phase 5  实验 + 消融            第 15~17 周
Phase 6  论文 + 答辩            第 18~20 周
```

缓冲：每周留半天处理返工；Phase 4 结束留 3 天缓冲。

## 2. Phase 0：设计与骨架（第 1~2 周）

### 交付

- 12 份 docs。
- 后端 FastAPI 骨架，能启动、能连 DB。
- 前端 React 骨架，能启动、能看到 Workspaces 页面。
- docker-compose：Postgres + pgvector、Redis。
- 示例项目：`examples/sample-python`、`examples/sample-java`。

### 任务

| ID | 任务 | 验收 |
|---|---|---|
| T001 | 目录与配置 | `uv sync` / `npm install` 成功 |
| T002 | 数据库模型 + 建表 | 启动后表存在 |
| T003 | 健康检查 | `GET /api/health` 返回 ok |
| T004 | 路径守卫 | 单测覆盖逃逸场景 |
| T005 | 前端壳 + 设计 tokens | 首页可打开 |
| T006 | docker-compose | `docker compose up -d` 成功 |

### DoD

- `docker compose up -d postgres redis` 后，后端 `/api/health` 返回 `db: ok`。
- 前端 `npm run build` 通过。
- 后端 `pytest` 通过。

## 3. Phase 1：工作区 + 代码知识库（第 3~5 周）

### 交付

- 本地目录浏览与注册。
- Git 克隆（公开 HTTPS）。
- Python / Java 解析、切块、关系、embedding。
- 索引任务与活动快照。
- Code Explorer 文件树 + Monaco。

### 任务

| ID | 任务 | 验收 |
|---|---|---|
| T101 | FS 浏览 API | 只能看 roots 内目录 |
| T102 | 本地工作区注册 | 不复制文件，能探测语言 |
| T103 | Git clone | 公开仓库成功，非法 URL 拒绝 |
| T104 | Python parser | 符号 / 调用 / import 正确 |
| T105 | Java parser | 类 / 方法 / 继承 / 调用正确 |
| T106 | Chunking | 函数级 chunk，带上下文头 |
| T107 | 关系解析 | 三态统计 |
| T108 | Embedding + pgvector | 索引完成，向量可查 |
| T109 | 索引 worker + 快照切换 | 失败不切换旧代 |
| T110 | 文件树 / 文件内容 API | 前端可浏览 |
| T111 | Explorer 页面 | 点击文件加载 Monaco |

### DoD

- 示例 Python / Java 项目索引完成。
- 文件树能看到索引状态。
- 索引失败时旧快照仍可用。

## 4. Phase 2：多智能体 + 问答（第 6~8 周）

### 交付

- 混合检索（向量 + 关键词 + 符号 + 图扩展）。
- 带引用问答。
- 多智能体运行时（Planner / Retriever / Coder / Tester / Reviewer）。
- 共享黑板 + Trace。
- AI Workspace + Agent Runs 页面。

### 任务

| ID | 任务 | 验收 |
|---|---|---|
| T201 | 检索服务 + RRF | 返回 file:line |
| T202 | 上下文打包 | token 预算内 |
| T203 | Chat API | 带 citations |
| T204 | LLM 网关 | OpenAI 兼容 + mock |
| T205 | 黑板 + 消息协议 | 可序列化 / 回放 |
| T206 | Planner / Retriever | 计划 + 上下文包 |
| T207 | Coder / patch | 生成 diff，不落盘 |
| T208 | Reviewer | 驳回触发返工 |
| T209 | Trace 持久化 | 步骤 / 工具 / token |
| T210 | AI Workspace 页面 | 引用可跳转 |
| T211 | Runs / Trace 页面 | 时间线 + 图 |

### DoD

- 问“登录逻辑在哪”返回真实引用。
- 一次 AgentRun 至少 4 个角色步骤。
- Reviewer 驳回一次并成功返工。

## 5. Phase 3：沙箱 + 编辑 + 审批（第 9~11 周）

### 交付

- 测试生成。
- subprocess / Docker 沙箱。
- pytest / mvn test 执行。
- diff 审阅 + 人工审批。
- Tests 页面。

### 任务

| ID | 任务 | 验收 |
|---|---|---|
| T301 | 沙箱接口 + subprocess | 超时 / 退出码 |
| T302 | Python 镜像 | pytest 可跑 |
| T303 | Java 镜像 | mvn test 可跑 |
| T304 | 测试生成 | 生成 pytest / JUnit |
| T305 | 结果解析 | passed / failed / error |
| T306 | 临时工作区 + patch | 不污染主目录 |
| T307 | diff 审批 | 未审批不落盘 |
| T308 | Tests 页面 | 终端输出 |

### DoD

- 示例项目测试真实运行。
- 超时 / 依赖缺失 / 代码失败三种状态可区分。
- 未审批的 diff 不写入主工作区。

## 6. Phase 4：前端精修 + 端到端（第 12~14 周）

### 交付

- 五个核心页面达到演示标准。
- 索引进度、引用跳转、Trace 动画。
- 空 / 加载 / 错误状态。
- 端到端演示脚本跑通。

### 任务

| ID | 任务 | 验收 |
|---|---|---|
| T401 | 设计系统统一 | 无默认组件库痕迹 |
| T402 | Workspaces / Overview | 卡片、进度、快捷入口 |
| T403 | Explorer 精修 | 树、Monaco、符号、引用 |
| T404 | Chat 精修 | 引用 chip、证据面板、审批卡 |
| T405 | Trace 精修 | 节点、边、抽屉、diff |
| T406 | Tests / Metrics | 终端、图表 |
| T407 | 端到端演练 | 5 分钟无白屏 |
| T408 | 性能 | 首屏 < 2s，目录 < 200ms |

### DoD

- 按 `11-demo-script.md` 完整跑 3 次。
- 断网 + 本地模型兜底演练 1 次。

## 7. Phase 5：实验 + 消融（第 15~17 周）

### 交付

- A / D / E 数据集与结果。
- AB-1 / AB-3 消融。
- 失败案例 5~10 个。
- 结果表 + 图。

### 任务

| ID | 任务 | 验收 |
|---|---|---|
| T501 | 标注 A 数据集 | 30 题，双人校验 |
| T502 | 标注 D 数据集 | 20 题 |
| T503 | E 任务集 | 10~15 题 |
| T504 | 跑基线 | 单 Agent |
| T505 | 跑多 Agent | 同条件 |
| T506 | 消融 | AB-1 / AB-3 |
| T507 | 失败分析 | 分类 + 案例 |
| T508 | 导出表格 | CSV / Markdown |

### DoD

- 每个数字都有 run_label 和配置。
- 失败案例不少于 5 个，且有原因分析。

## 8. Phase 6：论文 + 答辩（第 18~20 周）

### 交付

- 论文初稿 / 终稿。
- 答辩 PPT。
- 演示视频（录屏）。
- 代码冻结 tag。

### 任务

| ID | 任务 | 验收 |
|---|---|---|
| T601 | 论文第 1~3 章 | 背景 / 技术 / 需求 |
| T602 | 论文第 4~6 章 | 设计 / 实现 |
| T603 | 论文第 7 章 | 实验 |
| T604 | 论文第 8 章 | 总结 / 展望 |
| T605 | PPT | 15~20 页 |
| T606 | 演示视频 | 5 分钟 |
| T607 | 答辩演练 | 3 次 |

### DoD

- 论文查重通过。
- 演示视频可在断网环境播放。
- 代码 tag `v1.0-thesis`。

## 9. 每周节奏

```text
周一  计划本周 3 个任务
周二~周四  开发 + 自测
周五  演示当前进度 + 更新文档 + 记录风险
周日  补实验 / 写论文片段
```

## 10. 任务优先级规则

1. 阻塞演示主线的任务优先。
2. 没有验收标准的任务不开工。
3. 超过 2 天没有进展的任务拆分或降级。
4. P1 功能不得阻塞 MVP。
5. 每周五检查：本周是否产生可演示的增量。

## 11. 里程碑检查

| 时间点 | 必须达到 |
|---|---|
| 第 2 周末 | 骨架能启动，示例项目能打开 |
| 第 5 周末 | Python / Java 索引完成，Explorer 可浏览 |
| 第 8 周末 | 带引用问答 + 多 Agent Trace |
| 第 11 周末 | 沙箱测试 + diff 审批 |
| 第 14 周末 | 端到端演示跑通 |
| 第 17 周末 | 实验表齐全 |
| 第 20 周末 | 论文 + 答辩材料 |

未达到时的降级顺序：

```text
Code Review → 影响分析 → 图扩展 → Java → 前端动画
```

**多智能体、代码知识库、沙箱测试三项不降级。**
