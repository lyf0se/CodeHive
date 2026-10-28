# 11 答辩演示脚本

> 版本：v0.2 · 2026-10-30
> 目标：8 分钟内证明「代码知识库 + 多智能体 + 沙箱验证 + 人工审批」是一条真实闭环。
>
> **可演示范围**：工作区接入与索引、Code Explorer、带引用问答、影响分析（符号引用）、
> 多智能体分析 Trace、supervisor 委派、pytest / Maven 沙箱、Coder → Tester → Reviewer →
> diff 审批的完整变更链路。测试生成（D 组）尚未实现，不要现场提。

## 1. 演示前 10 分钟检查

```bash
docker compose ps
curl -s http://127.0.0.1:8000/api/health
curl -s http://127.0.0.1:8000/api/ai/config
```

- [ ] `codehive-postgres` / `codehive-redis` 都是 healthy（端口 5433 / 6380）
- [ ] health 返回 `database: up`、`llm_configured: true`
- [ ] `examples/sample-python` 已索引（Files 7 / Chunks 50 左右）
- [ ] `examples/sample-java` 已索引（Files 13 / Chunks 61 左右）
- [ ] Test Lab 里跑过一次 pytest，确认沙箱可用
- [ ] 浏览器缩放 100%，分辨率 1440×900
- [ ] `git status -- examples/` 为空（示例仓库没被上一次演示改脏）
- [ ] 关闭通知与无关标签页

## 2. 演示脚本（8 分钟）

### 0:00–0:30 开场

> “CodeHive 面向真实研发流程：不做通用聊天，而是把代码知识库、多智能体协作、沙箱验证
> 和人工审批串成一条闭环。今天用一个真实项目演示五步：接入、索引、问答、变更、审批。”

### 0:30–1:20 接入与索引

1. Workspaces → **Connect workspace** → 本地项目。
2. 选中 `examples/sample-python`，展示探测到的语言与文件数。
3. **接入并索引**，观察状态从 pending → running → completed。
4. 进 Overview，指出 Files / Symbols / Chunks / Relations 与三态解析率。

讲解：

> “平台是 local-first：后端跑在本机，工作区只是路径注册，不复制文件。索引不是按行切块，
> 而是 tree-sitter 按函数/方法切块，保留签名与所属类；关系解析有 RESOLVED / AMBIGUOUS /
> UNRESOLVED 三态，不把没解析的说成解析了。”

### 1:20–2:20 Code Explorer + 带引用问答

1. 打开 `app/discount.py`，点右侧大纲里的 `best_discount` 跳转。
2. 进 AI Workspace，问：“订单折扣是怎么计算的？引用具体文件。”
3. 回答返回后点引用 chip，跳回代码对应行。

讲解：

> “每条结论都带 file:line，没有证据时会明确说证据不足。检索默认走向量；混合与重排序
> 可以在 Settings 里切换，实验数据在论文第 7 章。”

### 2:20–3:00 影响分析

1. 在 Explorer 里选中 `OrderService.create_order`。
2. 打开引用面板，展示上游调用方与下游依赖，注意 AMBIGUOUS / UNRESOLVED 标注。

讲解：

> “影响分析沿调用关系查上下游。Java 没有类型求解器，接口实现和反射可能解析不到，
> 所以如实标注，并给出覆盖说明。”

### 3:00–4:00 多智能体分析（只读）

1. Agent Runs → New run，任务类型选「代码分析」。
2. 目标：“分析订单创建流程的并发风险，指出需要修改的文件。”
3. 打开 Trace：Planner → Retriever → Analyzer → Reviewer 四个步骤。

讲解：

> “每个角色有独立状态、工具白名单和结构化输出。Reviewer 会给出 pass / revise，
> 并且只允许基于证据驳回。”

### 4:00–5:30 变更任务：Coder → Tester → diff 审批

1. New run，类型选「变更任务」，目标：“修复 OrderRepository.next_id 的并发缺陷。”
2. 先出现 **plan 审批**，点批准。
3. Coder 产出 diff，Tester 在临时副本里跑仓库测试（14 passed）。
4. Reviewer 通过后进入 **diff 审批**，展示 diff、改动文件、测试报告。
5. 点「应用并批准」，指出工作区文件已被修改。
6. 结束前一定要还原：在终端执行 `git checkout -- examples/sample-python`。

讲解：

> “Coder 只产 diff，不碰主目录；Tester 在临时副本里跑真实测试；未审批的 diff 不落盘。
> 这是可审计的变更，不是让模型直接改你的仓库。”

### 5:30–6:20 supervisor：按需委派（可选，视时间）

1. New run，模式选 supervisor，目标用一道跨文件任务。
2. 展示 Trace 里的 `spawn_subagent(coder)` 与工具调用序列。

讲解：

> “主 Agent 自己不做所有事：它规划、委派、验收。子 Agent 只返回摘要，不能再开子 Agent，
> 工具调用和委派次数都有硬上限。”

### 6:20–7:20 测试沙箱

1. Test Lab → Run tests（Python 示例 14 passed，Java 示例 13 passed）。
2. 展示退出码、stdout 尾部、解析后的 passed / failed。
3. 可选：输入一个不存在的测试目标，展示参数校验拒绝。

讲解：

> “命令由后端固定，客户端只提交语言和目标。沙箱非 root、默认断网、CPU 与内存受限。”

### 7:20–8:00 收尾

> “四件事：知识库解决找得到，多智能体解决改得对，沙箱解决验得真，审批解决敢合并。
> 实验上，检索侧纯向量在 30 题上 MRR 0.93，重排序把 Top-1 从 0.87 提到 0.93；
> 变更加上 Reviewer 后的收益与成本，正文里有完整对比，包括没有增益的负面结果。”

## 3. 备用方案

### 3.1 LLM 不可用

- Settings → AI 模型切到 Ollama（本地），或直接演示检索与引用（不依赖生成）。
- 话术：“当前用本地检索模式，定位与引用不受影响；生成式回答用录屏补。”

### 3.2 沙箱不可用

- 用 Test Lab 里的历史运行记录（真实输出与退出码）。
- 话术：“沙箱依赖 Docker，现场没启动；这是刚才真实运行的输出。”

### 3.3 索引太慢 / 演示现场紧张

- 提前索引好 Java 与 Python 两个工作区，现场只演示“已索引”的浏览与检索。
- 需要演示索引进度时，用 CodeHive 自身（102 文件）之外的小仓库。

### 3.4 断网

- 播放录屏。录屏必须包含：接入、索引、问答、变更审批、测试。

## 4. 常见问题与回答

**Q：这和 Cursor / Copilot 有什么区别？**
> Cursor 是 IDE 内的补全与对话；CodeHive 是项目级平台，强调知识库、多智能体协作、
> 沙箱验证与审批闭环，不替代 IDE。

**Q：多智能体是不是噱头？**
> 有单 Agent 与固定流水线的对照实验，同一任务集、同一模型、同一索引快照。结论不
> 全是正面的：固定流水线在多项指标上更好，Reviewer 在部分任务上会拖慢收敛。
> 论文如实报告，并给出归因。

**Q：知识库和 grep 有什么区别？**
> grep 是字面匹配；这里做 AST 切块、符号图、向量检索与图扩展，“登录逻辑在哪”能沿调用
> 关系找到入口，而不只是命中关键词。

**Q：关系解析不准怎么办？**
> 三态标注 + 覆盖说明 + 失败案例。影响分析只承诺“候选影响点 + 依据”。

**Q：代码会不会泄露？**
> 默认 local-first，代码不出本机；只有调用外部 LLM 时发送检索到的片段，可切本地 Ollama。
> 索引会过滤 `.env`、密钥与证书。

**Q：测试通过就代表代码对吗？**
> 不代表。测试通过是必要条件，还有 Reviewer 与人工 diff 审批。

**Q：为什么只支持 Python 和 Java？**
> 两种语言能覆盖主流毕设仓库，且解析、关系、测试、沙箱都能做深。语言插件是开放的。

## 5. 演示数据重置

```bash
# 还原示例仓库（变更演示后必做）
git checkout -- examples/

# 重新索引某个工作区（前端 Workspaces 页点“重建索引”也可以）
curl -X POST http://127.0.0.1:8000/api/workspaces/<id>/index \
  -H 'Content-Type: application/json' -d '{"force": true}'
```

不要执行 `docker compose down -v`：会清空数据库与已建索引。演示前建议保留一个已索引的
Java 工作区和一个未索引的 Python 工作区。

## 6. 时间控制

| 段落 | 目标时间 | 超时动作 |
|---|---:|---|
| 开场 | 30s | 直接进接入 |
| 接入与索引 | 50s | 用预索引工作区 |
| Explorer + 问答 | 60s | 跳过符号点击 |
| 影响分析 | 40s | 只讲结果 |
| 分析 Trace | 60s | 只讲两个节点 |
| 变更 + diff 审批 | 90s | 用预跑截图 |
| supervisor | 50s | 直接跳过（可选项） |
| 测试沙箱 | 60s | 用历史记录 |
| 收尾 | 40s | 一句话 |

## 7. 答辩 PPT 建议结构

1. 题目与问题（1 页）
2. 相关工作与不足（1 页）
3. 系统目标与闭环（1 页）
4. 总体架构（1 页）
5. 代码知识库（2 页）
6. 多智能体与 supervisor（2 页）
7. 沙箱与审批（1 页）
8. 实验设计（1 页）
9. 实验结果（2 页，含负面结果）
10. 演示截图（1 页）
11. 总结与展望（1 页）
