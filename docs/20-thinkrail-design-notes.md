# 20 · ThinkRail 页面设计分析

> 版本：v0.2 · 2026-11-02
> 对象：JetBrains 开源的 agentic IDE **ThinkRail**（pi coding agent + 轻量工作台）
> 目的：找出对 CodeHive 工作台可借鉴的交互与视觉设计，区分“现在就能做”和“架构级、暂缓”。

## 1. 参考来源

- 仓库与 README：<https://github.com/JetBrains/thinkrail>
- 工作台截图：`.github/readme-assets/workbench-dark.png`、`workbench-light.png`
- 规格图：`.github/readme-assets/specs-dark.png`
- 产品介绍（2026-10-31）：<https://aitoolly.com/zh/ai-news/article/2026-10-31-jetbrains-unveils-thinkrail-on-github-trending-a-lightweight-ide-tailored-for-vibe-coding-with-pi>
- 功能概览：<https://crazycoderslab.com/thinkrail-jetbrains-open-source-agentic-ide-pi-coding-agent-git-worktrees-github-2026>

## 2. ThinkRail 的界面结构

从截图与 README 归纳：

```text
┌ 顶部：PROJECT / WORKSPACE 面包屑 · 分支与 origin 位置 · PR/CI · Publish ─┐
│ 左窄栏  │ Projects 面板        │ Agent 会话 + 编辑器/ Diff        │ Specs + Changes │
│ 图标    │ Default / 任务 worktree │ 用户卡片、思考折叠、步骤、回答  │ 规格树 / 改动列表 │
│        │ Recent activity/Settled│ 底部模型、effort、token/cost    │                 │
└ 底部：终端 / 文档等可切换面板 ────────────────────────────────────────┘
```

具体观察：

- **顶部面包屑**：`PROJECT thinkrail` / `WORKSPACE Add CLI usage...`，右侧显示
  `BRANCH · from origin/main`、workspace-3，以及 PR/CI、Publish/Push/PR 操作。
- **Projects 面板**：`thinkrail` 项目下是 `Default`（主 checkout，main）和多个任务
  worktree（workspace-1/2/3），每个 worktree 有独立分支；`Recent activity` 排序，
  `Settled` 收纳已完成工作区。
- **Agent 会话**：用户请求放在绿色描边的深色卡片里；回答前有 `Thinking N chars`
  可折叠段；回答后是一行紧凑摘要：`6 steps · read ×2, thinking ×2, edit, bash`，
  再下一行是 `4 tool calls · 1 file changed · 6s`。
- **Composer**：底部一行显示模型（`Claude Sonnet 4.5`）、`High` 档位、钥匙图标与历史按钮，
  输入框上方与回答区域有明显分隔。
- **Diff 与评审**：Diff 就在会话旁边；hunk 悬浮操作（撤销、评论）；未修改行折叠为
  `43 unmodified lines`；评论可锚定到文件/Diff 并作为结构化上下文发回会话。
- **Specs**：右侧是 `SPEC.md` 组成的树/图，选中规格在编辑器里只读渲染，Agent 通过
  `spec_*` 工具访问，作为跨会话的长期项目记忆。
- **视觉**：近黑背景（约 `#0b0c0e`）、面板 `#1a1b1e`、1px 细边框、绿色强调色
  （约 `#8ee34a`）；正文与 UI 字号明显大于 CodeHive 现在使用的 10–12px；圆角克制。
- **命令面板**：`⌘K` 或双击 Shift，列出待处理会话、工作区、命令和设置分区。

## 3. CodeHive 已借鉴的部分（2026-11-02）

| ThinkRail 的做法 | CodeHive 的落地 |
|---|---|
| 回答后的紧凑摘要 `steps · tools · files · time` | AI 面板每条回答下方显示 `N 步 · M 类工具 · K 处引用 · 耗时`，数据来自持久化的 step 事件 |
| Composer 底部显示模型与状态 | 输入框底部显示当前模型与上下文占用百分比（点击右上角仪表盘可看明细） |
| 顶部显示分支与改动 | Topbar 增加 `GitBranch + 分支名 + 改动数`，数据复用 SCM 的 git status 查询 |

这些是低风险、不改数据模型的“表面层”改进，已经实现并进入 UI（提交 `d991507`）。

## 4. 交互层：还能继续借鉴的

### 4.1 Diff 选区 → AI 会话（P0，最推荐）

ThinkRail 最强的一环是“在 Diff 上直接评论，评论带着文件和行号回到会话”。
CodeHive 现在有 Monaco 并排 Diff，也有引用 chip，但两者是断开的。

**落地方式：**

1. 在 `frontend/src/components/code/DiffViewer.tsx` 的 modified editor 上监听
   `onDidChangeCursorSelection`，有选区时在选区附近显示“问 AI”浮动按钮。
2. 把 `path:startLine-endLine`、选中代码（放进 fenced code block）和可选评论预填到
   AI 输入框；用户确认后再发送，不自动占用一次模型调用。
3. 复用现有的 `ChatRequest.path` 字段，让后端按当前文件发现嵌套 `AGENT.md`；
   因为只是预填消息，**不需要改数据库或聊天协议**。
4. 后续升级：hunk 级评论、评论锚点持久化、逐 hunk 接受/撤销。

**验收：** 打开一个有改动的文件 → 选中 3–5 行 → 点“问 AI” → 输入框出现带路径和行号的
引用块 → 发送后回答能引用该文件，且嵌套 `AGENT.md` 生效。

**价值/成本：** 高 / 低–中。它把“看代码”和“问 AI”真正连成闭环，是下一步最值得做的。

### 4.2 上下文 / 指令检查器（P0，论文展示价值高）

ThinkRail 用 Specs 树把“Agent 到底看到了什么”可视化。CodeHive 的差异化在 harness：
`AGENT.md` 继承链、嵌套 override、memory、skills、hooks、检索配置。这些现在大多藏在
设置或日志里，答辩时评委看不见。

**建议展示：**

- 当前生效的指令链：`~/.codehive/AGENT.md` → 项目 `AGENT.md` →
  `.agents/AGENT.md` → `.codehive/AGENT.md` → 当前文件对应的嵌套/override
- 注入的 memory 条目、可用 skills、生效 hooks
- 本轮检索到的文件、token 占用与压缩状态

**数据来源：** 现有 `GET /workspaces/{id}/memory`（条目、注入文本、hooks）、
`GET /workspaces/{id}/skills`、`GET /workspaces/{id}/conversations/{cid}/context`
已经够用，主要是聚合和只读展示，不需要新模型。

**放置位置：** AI 面板顶部“上下文用量”弹窗的扩展，或设置页之外的独立“上下文”抽屉。
建议做成从右侧滑出的面板，和 Specs 一样可以边看边问。

**验收：** 评委能看到“这个项目加载了哪些指令、记忆、技能、hooks”，并能指出某条回答
使用了哪一层指令。

**价值/成本：** 高 / 中。它把“代码知识库 + Agent Harness”从概念变成可指给评委看的东西。

### 4.3 多 Agent 运行标签页（P1）

ThinkRail 用 workspace 标签页并行多个任务。CodeHive 可以把 Agent Run 做成标签页：
每个运行显示状态、改动文件、patch/diff，切换时保留滚动位置和上下文。

- 现有 `AgentRun` 详情页已有运行状态、步骤和“应用改动”，可以抽成标签内容；
- 标签栏放在工作台顶部或 AI 面板内部，支持关闭、固定、按状态排序；
- 与 worktree 不同，这一层不需要改运行目录，只是把已有运行并列展示。

**价值/成本：** 中高 / 中。比单纯的会话历史更符合“多智能体平台”的定位。

### 4.4 可展开的 step trace（P1）

现在回答底部只有 `N 步 · M 类工具`。可以借鉴 ThinkRail 的 `Thinking N chars`，
点开后显示时间线：

- 每次工具调用、参数摘要、耗时、返回条数
- 是否被 hook 阻止、是否触发引用补全
- 子代理的嵌套步骤（如果有）

step 已经随消息落库，主要是前端展示与少量后端字段补充，成本不高，但能让 harness 的
可观测性明显提升。建议和 4.2 的上下文面板共用一套“可展开”容器。

**价值/成本：** 中 / 低–中。

### 4.5 统一命令面板（P2）

ThinkRail 的 `⌘K` 是统一入口。CodeHive 现在 `Ctrl+K` 是代码搜索，可以保留它，
另加 `Ctrl+Shift+P`：

- 新建会话、切换工作区、打开设置
- 运行测试、应用最近一次 Agent diff、重建索引
- 开关侧栏 / 底栏 / AI 面板
- 跳转到最近会话或 Agent Run

纯前端，成本低，适合答辩时展示键盘流。需要注意命令的权限：涉及写文件、应用 diff、
运行测试的命令仍要经过现有的确认弹窗。

**价值/成本：** 中 / 低。

### 4.6 会话分组与“Settled”收纳（P2）

ThinkRail 把工作区分为 `Recent activity` / `Settled`。CodeHive 已有归档，但列表还是平的。
可以分成“进行中 / 已归档”，加 pin 和最近活动时间；归档区再提供恢复与彻底删除。
成本低，界面会更像真实 IDE。

**价值/成本：** 中 / 低。

## 5. 架构层：借思路，暂缓

### 5.1 worktree-first 多工作区

ThinkRail 每个任务一个 git worktree、一个独立分支，天然支持并行和 PR 分流。
CodeHive 目前把“工作区”绑定到一个本地根目录，索引、Agent、沙箱都按根目录设计；
引入 worktree 需要改 workspace 模型、索引作用域、运行目录与清理策略。

建议作为论文“未来工作”或后续大版本，不建议在当前阶段硬做。

### 5.2 SPEC.md 规格图

可作为 `AGENT.md + memory` 之外的长期项目记忆，支持 `spec_*` 工具和只读渲染。
需要新的格式、解析、图存储和写入规范，属于独立阶段；短期可用现有
`AGENT.md + .codehive/memory.md` 近似。

### 5.3 PR / CI / Publish 顶栏

ThinkRail 顶栏直接显示 PR、CI 和 Publish。CodeHive 是 local-first，且涉及用户 Git 凭据
与远端权限，暂不照搬；可以保留“分支 + 改动数”，不自动创建 PR。

## 6. 不建议照搬

- ThinkRail 只支持 pi 一个 Agent，CodeHive 的定位是“多 Agent + 知识库 + 沙箱”，
  会话层不必围绕单一 agent 设计。
- ThinkRail 的 Projects/worktree 模型假设所有项目都是 Git 仓库；CodeHive 支持
  本地非 Git 目录，不能强制这一前提。
- 默认遥测与云端 PR 集成不符合 CodeHive 的 local-first 定位。

## 7. 优先级与落地顺序

| 优先级 | 项目 | 价值 | 成本 | 依赖 |
|---|---|---|---|---|
| P0 | Diff 选区 → AI 会话 | 高 | 低–中 | 无，复用现有 Diff/Chat |
| P0 | 上下文 / 指令检查器 | 高 | 中 | 现有 memory/skills/context 接口 |
| P1 | 多 Agent 运行标签页 | 中高 | 中 | AgentRun 详情页 |
| P1 | 可展开 step trace | 中 | 低–中 | 已持久化 steps |
| P2 | 统一命令面板 | 中 | 低 | 无 |
| P2 | 会话分组 / Settled | 中 | 低 | 现有归档接口 |
| 暂缓 | worktree 隔离 | 高 | 高 | workspace/索引/沙箱模型 |
| 暂缓 | SPEC.md 规格图 | 高 | 高 | 新格式与工具 |

**如果只做一项：** Diff 选区 → AI 会话。它把“看代码”和“问 AI”真正连成闭环，复用现有
能力最多，演示效果最直接。

**如果做两项：** 再加“上下文 / 指令检查器”。一个负责“改得对不对”，一个负责
“AI 为什么这么答”，正好覆盖论文里的工程闭环与可解释性。

**之后：** 逐 hunk 接受/撤销 → step trace → 多 Agent 标签页 → 命令面板/分组；
worktree 与 SPEC 图留作展望。

## 8. 与现有能力的映射

| 借鉴点 | 现有可复用 | 需要新增 |
|---|---|---|
| Diff 选区 → AI | `DiffViewer`、`ChatRequest.path`、嵌套 `AGENT.md` | 选区监听、浮动按钮、预填格式 |
| 上下文检查器 | `/memory`、`/skills`、`/instructions`、context stats | 聚合视图、指令链展示 |
| 多 Agent 标签页 | `AgentRun` 详情、patch/diff | 标签状态、关闭/固定 |
| step trace | `messages.steps`、`todos` | 展开 UI、耗时/结果字段 |
| 命令面板 | 现有路由与操作函数 | 命令注册表、快捷键 |
| 会话分组 | 归档/恢复/清理接口 | 分组视图、pin |
| worktree | Git 服务、workspace 模型 | 每任务 worktree 生命周期 |
| SPEC 图 | `AGENT.md`、memory | 规格格式、解析、`spec_*` 工具 |

## 9. 演示脚本建议

如果只演示 3 分钟，按这个顺序：

1. 打开一个已有改动的文件，在 Diff 上选中几行，问 AI “这段改动有什么风险”；
2. 打开“上下文”面板，指出本次回答加载了哪层 `AGENT.md`、哪些 memory/skill；
3. 展开 step trace，说明工具调用、引用校验和耗时。

这三步分别对应“改得对不对”“AI 为什么这么答”“Agent 做了什么”，比单纯展示聊天窗口
更能体现 CodeHive 的 harness 能力。
