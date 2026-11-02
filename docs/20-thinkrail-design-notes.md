# 20 · ThinkRail 页面设计分析

> 版本：v0.1 · 2026-11-02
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

这些是低风险、不改数据模型的“表面层”改进，已经实现并进入 UI。

## 4. 值得做但需要架构改动的部分（暂缓）

1. **每个任务独立 git worktree**
   - 价值最大：多任务并行、互不污染、PR 分流。
   - 代价：CodeHive 目前把“工作区”绑定到一个本地根目录，索引、Agent、沙箱都按根目录
     设计；引入 worktree 需要改 workspace 模型、索引作用域、运行目录与清理策略。
2. **Living specs（SPEC.md 图）**
   - 可作为 AGENT.md / memory 之外的“长期项目记忆”，支持 `spec_*` 工具。
   - 代价：需要新增解析、图存储、只读渲染与写入规范；短期可先用
     `AGENT.md + .codehive/memory.md` 近似。
3. **Diff hunk 评论回流到会话**
   - ThinkRail 的评论会成为结构化上下文，这是评审闭环的关键。
   - CodeHive 已有 Monaco 并排 diff 与引用 chip，下一步可以给选区加“发送到 AI”按钮，
     把 `path:line + 选中内容 + 评论` 作为用户消息，属于中等改动。
4. **命令面板统一入口**
   - CodeHive 现在 `Ctrl+K` 是代码搜索、`Ctrl+P` 是快速打开；可以扩展成
     “会话 / 工作区 / 设置 / 命令”的统一面板。
5. **字号与留白**
   - ThinkRail 的 UI 字号更大、行距更松。CodeHive 的工作台信息密度高但偏小，
     可以在不改布局的前提下把正文从 10–11px 提到 12–13px，代价是需要逐页回归。

## 5. 不建议照搬

- ThinkRail 只支持 pi 一个 Agent，CodeHive 的定位是“多 Agent + 知识库 + 沙箱”，
  会话层不必围绕单一 agent 设计。
- ThinkRail 的 Projects/worktree 模型假设所有项目都是 Git 仓库；CodeHive 支持
  本地非 Git 目录，不能强制这一前提。
- 默认遥测与云端 PR 集成不符合 CodeHive 的 local-first 定位。

## 6. 下一步建议

优先级从高到低：

1. **Diff 选区评论 → 会话上下文**（可与现有 `@file`、引用 chip 组合）
2. **命令面板统一入口**（会话、工作区、设置、常用动作）
3. **正文/侧栏字号整体上调 1–2px** 并做一次页面回归
4. **Worktree 隔离**（较大工程，适合作为后续阶段或论文展望）
5. **SPEC.md 规格图**（可作为 AGENT.md 的扩展，单独设计格式）
