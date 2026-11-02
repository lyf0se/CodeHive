# 19 · 答辩演示检查清单

> 版本：v0.1 · 2026-11-02
> 配套：`docs/11-demo-script.md`（演示台词与时间控制）。本清单只解决“别在现场翻车”。

## 1. 演示前一天

- [ ] 代码冻结：`git status` 干净，记录当前 commit
- [ ] `.env` 里 `LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL` 可用，且**不在演示时打开设置页看 Key**
- [ ] `.env` 里 `EMBEDDING_PROVIDER` 与已建索引一致；换过模型要重建索引
- [ ] `examples/sample-python` 与 `examples/sample-java` 都已索引完成（status=completed）
- [ ] 在 Test Lab 各跑一次 pytest / mvn test，确认沙箱可用（subprocess 或 Docker 模式）
- [ ] 准备一个“已索引工作区”和一个“未索引工作区”，现场演示接入时有对比
- [ ] 归档/清理演示用的测试会话，避免历史列表里混入无关内容
- [ ] 录一段 3–5 分钟的备用演示视频；关键页面各截一张图
- [ ] 确认演示机器与投影分辨率（1440×900 或 1920×1080），浏览器缩放 100%

## 2. 演示前 10 分钟

```bash
docker compose ps
curl -s http://127.0.0.1:8000/api/health
curl -s http://127.0.0.1:8000/api/workspaces
```

- [ ] `codehive-postgres` / `codehive-redis` 都是 healthy（5433 / 6380）
- [ ] `/api/health` 返回 `database: up`、`llm_configured: true`
- [ ] `examples/sample-python` 索引状态 completed，Files / Chunks 与预期一致
- [ ] 后端 http://127.0.0.1:8000、前端 http://127.0.0.1:5173 都能打开
- [ ] 浏览器标签只留 CodeHive；关掉通知、微信、邮件
- [ ] 关闭系统自动更新与屏保
- [ ] 试跑一次“接入 → 索引 → 问答 → 引用跳转”最关键的 4 步
- [ ] 试跑一次 Agent Run（分析类），确认 Trace 能打开
- [ ] 试跑一次 diff 审批（变更类），确认“未审批不落盘”
- [ ] 打开 AI 面板的上下文用量，确认不是 0（需要先发一条消息）
- [ ] 如果要用 MCP 演示：设置 → MCP 服务器，确认 playwright / context7 能列出工具
- [ ] 如果要用技能演示：输入 `/`，确认斜杠菜单能弹出技能与详情箭头

## 3. 演示路径勾选（对应 docs/11）

- [ ] 0:00 开场：一句话说清闭环（知识库 → 多智能体 → 沙箱 → 审批）
- [ ] 0:30 接入与索引：本地项目 → 索引状态 pending → running → completed
- [ ] 1:20 Code Explorer：打开文件、大纲跳转、符号
- [ ] 1:40 AI 问答：带 `path:line` 回答，点引用跳回代码
- [ ] 2:20 影响分析：上游调用方 / 下游依赖 / 三态标注
- [ ] 3:00 多智能体分析：Trace 四步（Planner → Retriever → Analyzer → Reviewer）
- [ ] 4:00 变更链路：Coder → Tester → Reviewer → diff 审批
- [ ] 6:00 测试沙箱：pytest / mvn test 的真实输出
- [ ] 7:00 supervisor 委派（可选）：子 Agent 分工
- [ ] 7:40 收尾：实验数据一句话（F 组 12 题 × 3 次全过）

## 4. 现场故障处理

| 症状 | 先做什么 | 兜底 |
|---|---|---|
| 前端白屏 | 硬刷新 `Ctrl+Shift+R`；看终端 `frontend` 是否还在 | 重启 `npm run dev`；仍不行切备用视频 |
| 后端 502 / 接口超时 | 看 `backend` 终端；`curl /api/health` | 重启 uvicorn；数据库没起就 `docker compose up -d` |
| 数据库连接拒绝 | `docker compose ps`，容器是否 exited(255) | `docker compose up -d`，等 healthy 再重启后端 |
| LLM 报错 / 很慢 | 换一个简单问题；看设置里模型是否可用 | 用检索兜底回答（会标注“未配置/回退”），或播放录像 |
| 索引一直 running | 顶栏是否显示进度；等 30 秒 | 切到已索引工作区，跳过接入环节 |
| MCP 工具报错 | 设置里禁用对应服务器 | 不用 MCP，改为展示技能与工具步骤 |
| Agent Run 失败 | 打开 Trace 看失败步骤 | 用历史成功 Run 的截图 |
| 审批弹窗没出现 | 确认是变更类任务且 `requireApproval` 打开 | 用预跑截图讲审批流程 |

## 5. 演示后恢复

```bash
# 还原示例仓库（变更演示之后必做）
git checkout -- examples/

# 重新索引示例项目（前端 Workspaces 页点“重建索引”也可以）
curl -X POST http://127.0.0.1:8000/api/workspaces/<id>/index \
  -H 'Content-Type: application/json' -d '{"force": true}'
```

- [ ] `git status -- examples/` 为空
- [ ] 演示产生的测试会话已归档/删除
- [ ] 如果演示中改过模型/索引策略，恢复原配置并重建索引
- [ ] 把现场发现的问题写进 `docs/13`，不要留在脑子里

## 6. 演示前最后 1 分钟

- [ ] 浏览器停在 Workspaces 页（不要停在设置弹窗）
- [ ] AI 面板关闭，侧栏停在 Explorer
- [ ] 终端窗口最小化
- [ ] 深呼吸，按 docs/11 的时间表开始
