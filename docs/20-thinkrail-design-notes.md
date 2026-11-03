# 20 · ThinkRail 页面设计分析

> 版本：v0.3 · 2026-11-02
> 对象：JetBrains 开源的 agentic IDE **ThinkRail**（pi coding agent + 轻量工作台）
> 目的：找出对 CodeHive 工作台可借鉴的交互与视觉设计，区分“现在就能做”和“架构级、暂缓”。
> v0.3 增补：按 2880×1800 原图重新核对三张截图，补充“视觉 / 布局 / 对话呈现”层（§10），
> 新增页面级落地项与更新后的优先级（§11–§12）。

## 1. 参考来源

- 仓库与 README：<https://github.com/JetBrains/thinkrail>
- 工作台截图：`.github/readme-assets/workbench-dark.png`、`workbench-light.png`
- 规格图：`.github/readme-assets/specs-dark.png`
- 截图核对：以上三张均为 2880×1800，2026-11-02 从 `main` 分支拉取；§10 的字号、层级与控件观察以原图为准。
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

**状态（2026-11-02）：已实现。** `DiffViewer` 在 modified 侧有选区时显示“问 AI”
浮动按钮，点击把 `path:startLine-endLine` + fenced code block 预填到 AI 输入框并
自动打开面板；不自动发送。选区超过 4,000 字符会截断，语言取自当前 diff 文件。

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

**状态（2026-11-02）：已实现。** `Ctrl+Shift+P` 打开统一命令面板，支持新建 AI 会话、
打开设置/文档/测试沙箱、重建索引、应用最近一次 Agent Diff（带确认）、切换侧栏/底栏/
AI 面板、切换主题，以及跳转最近会话、最近运行和切换工作区；支持 ↑↓ 选择、Enter 执行、
Esc 关闭，输入框实时过滤。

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
- **四栏固定工作台**：ThinkRail 的 Projects / 会话 / 编辑器 / Specs 四栏适合
  worktree 并行；CodeHive 是单工作区 + 卡片式工作台，全面照搬会牺牲编辑区宽度，
  也会与现有 `docs/08` 的布局决策冲突。只在需要时增加“评审布局”（§10.1）。
- **绿色强调色与近黑主题**：ThinkRail 的绿色是它的品牌记忆点；CodeHive 的
  GitHub Primer 蓝 + mint 已经有稳定的语义分工（蓝=交互，mint=成功），不必换色。
  借它的“克制”即可，不借它的色相（§10.7）。
- **自定义主题 JSON、字体回退、Geist 字体**：属于桌面 IDE 的个性化能力，
  CodeHive 的深/浅双主题 + JetBrains Mono 已够用；把预算放在可读性与演示模式上。
- **Electron 桌面打包、安装器、自动更新、遥测**：与当前 Web + local-first 的
  交付方式无关，不进入本阶段。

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

> 上表保留 v0.2 的判断。v0.3 新增项的优先级见 §11–§12；两者冲突时以 §12 为准。

**如果只做一项：** 语义字号 / 可读性（§10.2）。§4.1 的 Diff 选区 → AI 已完成；
两项及以上、以及 v0.3 新增项的顺序，统一见 §12。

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
| 计划条 | `messages.todos` | 顶部固定条、进度、展开/折叠 |
| 本轮改动文件 | AgentRun 的 `patch.files`、`messages.steps` | 汇总 `changed_files`、跳转 diff |
| 注意力收件箱 | conversations / runs / tests / index jobs | 聚合查询、红点、空态列表 |
| 会话标签 | 现有 conversations 列表 | 标签条、未读点、草稿保持 |
| 只读文档视图 | `docs/*.md`、`AGENT.md`、memory | 只读渲染、Source 切换 |
| 文件树 git 标记 | `gitStatus` | 路径→状态映射、目录聚合 |
| 演示模式 | 布局状态 + CSS zoom | 顶栏开关、快捷键、持久化 |

## 9. 演示脚本建议

如果只演示 3 分钟，按这个顺序：

1. 打开一个已有改动的文件，在 Diff 上选中几行，问 AI “这段改动有什么风险”；
2. 打开“上下文”面板，指出本次回答加载了哪层 `AGENT.md`、哪些 memory/skill；
3. 展开 step trace，说明工具调用、引用校验和耗时。

这三步分别对应“改得对不对”“AI 为什么这么答”“Agent 做了什么”，比单纯展示聊天窗口
更能体现 CodeHive 的 harness 能力。v0.3 的 3–5 分钟扩展脚本见 §12.2。

## 10. 视觉与布局补充（v0.3）

§2 记录的是“有什么”，这一节记录“为什么看起来是那样”，以及哪些能直接搬。
以下观察均来自 2880×1800 原图。

### 10.1 Agent 会话是主列，不是侧栏

截图是四栏：Projects / Agent 会话 / 编辑器或 Diff / Specs+Changes。Agent 会话与
编辑器大致等宽（各约 1/4），每栏有自己的标签头和操作。CodeHive 是“编辑器为主 +
360px AI 侧栏”，问答够用，但多轮任务、长回答、计划与步骤展示会显得窄。

**建议：不改默认布局，增加一个 Focus / 评审布局。** 隐藏侧栏与底栏，AI 面板
520–640px，主区显示当前改动文件的 Diff；`Esc` 或再点一次恢复。答辩时“对话 + Diff”
同屏，不用来回跳。

- 落点：`AppShell` 增加 `layoutMode: "default" | "review"`；`AiPanel` 宽度预设；
  主区复用 `CodeExplorerPage` 的 diff 查询。
- 验收：从 AI 面板点“评审布局”→ 左对话、右 Diff，会话与滚动位置不丢；退出恢复原布局。
- 价值/成本：高 / 中。

**状态（2026-11-02）：已实现。** AI 面板标题栏新增评审布局按钮：隐藏侧栏与底栏、
AI 面板 520–560px、主区自动切到当前或第一个改动文件的 Diff；`Esc` 或再点一次退出，
恢复进入前的布局与路由。会话、计划条、工作区改动条保持可见。

### 10.2 可读性基准：ThinkRail 比 CodeHive 大 1–2px

截图是 2880×1800、按 2× DPR 折算，UI 正文约 13–14 CSS px，代码约 12.5–13 CSS px。
CodeHive 目前 8–12px 占绝对多数：
8px×2、8.5px×8、9px×31、9.5px×33、10px×59、10.5px×55、11px×72、11.5px×19、12px×23
（`grep -rho 'text-\[[0-9.]*px\]'` 统计）。投影到 1080p 或 4:3 时，9–10px 基本不可读。

**建议分三层，不是全站 +2px：**

| 层级 | 现在 | 建议 | 用途 |
|---|---|---|---|
| 正文 / 对话 | 12px | 13px，行高 1.7–1.8 | 回答、文件内容、表单 |
| 次级说明 | 10.5px | 11.5px | 列表副标题、提示 |
| mono label / 键帽 | 9–10px | 10–10.5px | 面板标题、快捷键 |
| 代码 | 12.5px | 13px（可设置 12–16） | Monaco、Diff |

落地：在 `styles/index.css` 定义 `--text-ui` / `--text-meta` / `--text-micro` /
`--text-code`，新增 `.text-ui` 等 utility；先替换高频的 `text-[10px]` / `text-[11px]`，
不要求一次改完。

**答辩演示模式（P0）：** 顶栏加一个“投影”开关，`data-presentation="true"` 时把根缩放
提高 10–15%，隐藏状态栏次要信息、收紧面板留白；不改数据与路由。短期可用
`#root { zoom: 1.12 }` + 隐藏部分 `.mono-label` 实现，长期再走语义字号。Monaco 已开
`automaticLayout`，缩放后需触发一次 `resize`。

- 验收：1280×720 投影下，回答正文、引用 chip、步骤摘要无需凑近可读；开关不引起
  Monaco 错位。
- 价值/成本：高 / 低（演示模式）–中（语义字号）。

**状态（2026-11-02）：演示模式与语义字号均已实现。** 顶栏 `Presentation` 图标 +
`Ctrl+Alt+P`（macOS `⌘⌥P`）切换，状态写 `localStorage` 并在首屏内联脚本里恢复；
`<html data-presentation="true">` 时 `#root` 以 `1/1.12` 尺寸布局再
`transform: scale(1.12)`，工作台整体放大但铺满视口（`zoom` 只缩放内容、不缩放根节点
自身盒子，右侧会留白，所以最终改用 `transform`）；`data-presentation-hide` 隐藏状态栏
向量模型、搜索键帽、输入框提示等次要信息；Monaco / React Flow 通过 `resize` 事件
重新适配。单测与 Playwright `toggles presentation mode and persists it` 覆盖切换、
持久化与 `aria-pressed`。

语义字号：`@theme` 新增 `--text-ui: 12px` / `--text-meta: 11px` /
`--text-micro: 10px` / `--text-tiny: 9px` / `--text-code: 12.5px`，高频
`text-[12px]` / `text-[11px]` / `text-[10px]` / `text-[9px]` / `text-[8.5px]`
已替换为 `text-ui` / `text-meta` / `text-micro` / `text-tiny`。设置 → 外观提供
`紧凑 / 标准 / 舒适` 三档（11/10/9/8.5、12/11/10/9、13/11.5/10.5/9.5），并通过
根字号 13/16/17px 同步缩放 rem 组件，默认紧凑；AI 面板在紧凑档仍使用标准 token，
保证对话可读性；Monaco 随档位 12/12.5/13、行高 20/21/22。初版只放大固定 px 到
13/11.5/10.5/9.5，实机反馈整体偏大且与标题反差明显，因此改为档位化并默认紧凑。
设置 → 外观另有独立“代码字号”滑杆（12–16px、0.5 步进），默认勾选“跟随界面字号”；
取消后覆盖值写入 `localStorage`，Monaco 与 Diff 的行高按字号 ×1.68 计算，设置页
提供一行代码预览。

### 10.3 每栏自带标题与操作

ThinkRail 每个 pane 都有自己的标签头：Projects 有 `+ / ×`，会话列有标签 + 固定/分屏/更多，
编辑器有文件标签 + `Split | Inline`，Specs 有 `+ / ×`，Changes 有 `List | Tree`。
CodeHive 的全局 Topbar 承担了太多开关（侧栏/底栏/AI/搜索/索引/分支），面板内部的操作
又散落在各处。

**建议：** 抽一个 `PaneHeader`（标题、计数、右侧 1–3 个图标按钮、可选 segmented），
先用于 `SidePanel` / `AiPanel` / `BottomPanel` / 未来的 Changes 面板；Topbar 只保留
全局导航与布局开关。segmented 统一 24px 高、1px 边框、选中 `bg-white/[0.06]`，
替代现在大小不一的文字按钮（Files/Outline 已是这个形态）。

如果后续增加 Changes / Context / Specs 等多个右侧面板，不要在 Topbar 继续堆图标；
学 ThinkRail 在右边缘放一条 40px 的工具轨，点击切换右侧面板，面板头只负责当前面板
的局部操作。这样左侧是“项目工具”，右侧是“评审/上下文工具”，职责不混。

- 价值/成本：中 / 低。

**状态（2026-11-03）：PaneHeader 已落地。** 新增 `components/ui/PaneHeader.tsx`，统一
面板标题栏：36px 高、1px 下边框、标题 / 计数 / 可选 segmented / 右侧图标按钮；
`SidePanel`（文件 / 大纲）、`AiPanel`（上下文 / 评审 / 历史 / 设置 / 新建 / 关闭）、
`BottomPanel`（测试输出）、`CodeExplorerPage` 的主区标题栏与 Diff 评论抽屉都已改用。
segmented 统一 24px 高、1px 边框、选中
`bg-white/[0.06]`；图标按钮共用 `PaneHeaderButton`，`title` 与 `aria-label` 可分离
（评审按钮的提示随状态变化，无障碍名保持“评审布局”）。后续面板操作优先放进
PaneHeader，不再继续堆到 Topbar。

**状态（2026-11-03）：圆角 / 数字细节已处理。** `.panel` 从 14px 统一到 12px，与
工作台面板的 `rounded-xl` 对齐；`.font-mono` 与 `.mono-label` 加
`font-variant-numeric: tabular-nums`，统计、耗时、行号和计数刷新时不再左右跳动。

### 10.4 对话呈现：整宽用户卡、无气泡回答、折叠步骤

截图里用户消息是**整宽、绿色描边、绿色调填充的卡片**，不是右对齐气泡；助手回答直接
落在背景上，没有气泡。长 prompt 不会被压成窄条，回答与步骤的层级也更清楚。

CodeHive 现在是右对齐气泡（`max-w-[88%]`）+ 左侧助手文本。AI 面板只有 360px 时，
长 prompt 的可用宽度约 300px，阅读体验差。

**建议：**

- AI 面板里的用户消息改成整宽卡片：左侧 2px accent 边、顶部 `You` 小标签、右上角编辑；
- 助手保持无气泡，引用 chip 与步骤摘要放在回答下方，形成“卡片 → 回答 → 证据”的节奏；
- `Thinking N chars` / `N steps · read ×2, thinking ×2, edit, bash` 默认折叠成一行，
  点开再显示 chip / 时间线（与 §4.4 共用容器），不要把每个 step 都铺成 chip；
- 页脚摘要加 `files changed`（本轮改动文件数；聊天取提问前后的工作区快照，
  agent 运行可取 `patch.files`，纯问答可为 0），
  对齐 ThinkRail 的 `4 tool calls · 1 file changed · 6s`。

**验收：** 同一段 200 字 prompt，在 360px 面板里不再出现 6–8 行窄条；步骤多时默认只占 1 行。

**价值/成本：** 高 / 低–中。

**状态（2026-11-02）：计划条与工作区改动条已实现。** 计划条取最近一条带 `todos`
的消息，显示 `已完成/总数`、当前项和展开清单；工作区改动条取 `gitStatus` 的
`changes`，点击文件直接打开 main 区的 diff。逐轮 `changed_files` 当时还缺数据源，
先展示工作区改动，不冒充“本轮改动”。

**状态（2026-11-03）：逐轮 `changed_files` 已实现。** 提问前用
`git status --porcelain=v1 -z` 记录工作区未提交文件（状态 + mtime/size）与 HEAD，
回答结束后再拍一次快照：新增、修改、删除以及本轮内产生的提交都计入
`messages.changed_files`，随回答落库，刷新会话后仍在。前端在回答下方显示
`本轮改动` 卡片与状态短码 chip，底部摘要显示 `N 个文件变更`，点 chip 直接打开
主区 Diff。聊天工具本身只读，纯问答时列表为空；技能命令、MCP 工具或并发编辑
产生的真实改动才会出现，不把“工作区已有改动”冒充成“本轮改动”。

**状态（2026-11-03）：整宽用户卡与折叠步骤已实现。** 用户消息改为整宽卡片：
左侧 2px accent 边、顶部“你”标签、绿色调背景，编辑按钮放在卡片右上角；长 prompt
不再被压成 360px 面板里的窄条。助手步骤默认只占一行（`N 步 · 工具 ×次数`），
点击展开时间线，运行中的步骤显示 spinner；页脚只保留引用 / 文件 / 耗时，避免与
步骤摘要重复。

**状态（2026-11-03）：AgentRun 的 `patch.files` 也接入会话。** 输入框旁新增
“运行”按钮，把当前输入作为 change 目标提交；后端用 `attach_conversation` 新建或
复用会话，并写入一条带 `agent_run_id` 的助手消息。`list_messages` 读取运行当前的
`patch.diff`，把文件与 A/M/D 状态填进 `changed_files`，所以待审批、执行中、完成后
都会更新。前端每 4 秒刷新仍有 `pending / running / waiting_approval` 运行的会话，
消息顶部显示运行状态与“运行详情”，文件 chip 跳到 Run 详情查看 patch——未应用的
改动不在工作区 Diff 里，这样不会让用户误以为已经落盘。终态后轮询自动停止。

**状态（2026-11-02）：会话标签已实现。** AI 面板标题下方显示最近打开的会话标签，
可切换/关闭/新建；每个会话保留输入草稿和滚动位置，未读会话显示圆点；回答生成中
标签显示 spinner 并禁止切换，避免流式消息串会话。

**状态（2026-11-02）：内联问题卡已实现。** 审批/提问不再全屏遮罩，而是作为会话内
卡片出现在最新消息下方；处理后写入本地互动记录，按会话展示，刷新/切换标签仍可见。
互动记录存在浏览器本地，不写入后端消息表；对话正文仍由后端持久化。

**状态（2026-11-03）：PR 草稿、创建与 CI 状态已实现。** Run 详情新增 PR 面板：
从 goal / spec / patch / test / review 生成标题与 Markdown 正文，展示分支、基准与
文件数；可复制，或调用 `gh pr create` 创建 PR（可选 Draft），成功后把 URL / 编号
写回 `run.result.pr`。CI 区通过 `gh pr checks <url> --json` 读取检查项，失败/进行中
用不同颜色和图标展示，PR 链接刷新后仍在。不自动 push / merge；要求先应用 diff、
提交并推送当前分支，且 `gh` 已登录。已在私有仓库用临时分支真实创建 PR 并观察到
Backend tests / Frontend checks 成功，随后关闭 PR 与删除分支；浅克隆下
`gh pr create` 需要显式 `--head`，该修复已落库并加回归测试。

**状态（2026-11-03）：worktree 管理已实现。** SCM 视图新增工作树区：列出主工作区与
CodeHive 管理的任务 worktree（分支 / 路径 / 主标记），可创建独立分支
`codehive/<name>-<id>`、复制路径、确认后移除；移除用 `--force` 丢弃未提交改动，
但保留分支。worktree 根目录由 `WORKTREE_ROOT` 配置（默认
`D:/CodeHiveWorkspaces/worktrees`）。受管理的 worktree 可一键“打开为工作区”：
注册为普通工作区并自动排队建索引，之后可以像普通工作区一样跑 AgentRun。
RunsPage 新建运行也可以直接选择受管理 worktree，提交时自动打开为工作区并在其中
创建 AgentRun。

**状态（2026-11-03）：SPEC 图已实现。** Run 详情新增 `SpecGraph`：以纵向节点图
展示目标、验收（行为 + 测试）、涉及文件（新建 / 修改 / 测试）、评审重点
（输入 → 期望）与约束 / 非目标，替换原先的纯文本 Spec 卡片；数据来自
`run.result.spec`。

**状态（2026-11-03）：排队与插话均已实现。** 回答生成中输入框保持可编辑：Enter 或
“排队”把消息加入本地队列，当前流结束后自动发送下一条；点“插话”则通过
`POST /chat/interject` 进入运行中的工具循环，下一轮模型调用前作为 user 消息注入，
并作为普通 user 消息落库。没有活跃工具循环时接口返回 409，前端自动回退为排队。
队列按“工作区 + 会话”持久化到 `localStorage`，刷新后打开同一会话会恢复并自动发送；
停止时清空当前会话队列。模型正在流式输出正文的中途打断并重写仍未做。

### 10.5 Diff 与 Changes：折叠、Inline、List/Tree、vs origin

ThinkRail 的 Diff 顶部有 `Split | Inline`，未修改行折叠成 `43 unmodified lines` /
`69 unmodified lines`，变更行右侧悬浮“撤销 / 评论”两个图标；Changes 面板有
`All changes`、`vs origin/main`、`List | Tree` 和每文件 `+1 -0`。

CodeHive 的 `DiffViewer` 目前固定并排（`renderSideBySide: true`）、
`hideUnchangedRegions: false`，没有行内模式、没有 hunk 操作；SCM 只有列表。

**建议按成本从低到高：**

1. 打开 Monaco 的 `hideUnchangedRegions`（`contextLineCount: 3`），立刻得到
   “N unmodified lines”折叠；
2. 增加 `Split | Inline` 切换，偏好存 `localStorage`；
3. SCM 增加 `List | Tree`、每文件 `+/-`（后端 `git diff --numstat`）、
   `vs origin/main` 选择；
4. hunk 悬浮“评论”→ 打开评论 popover，保存到本地评论列表；“撤销”先不做
   （需要反向 patch 与二次确认），留到 P2；
5. 评论列表做成右侧抽屉，支持“全部发送到会话”（复用 §4.1 的预填格式）。

- 验收：打开一个有 40+ 行改动的文件，默认只显示变更 hunk 与 3 行上下文；切换 Inline
  后单栏显示；SCM 能看到 `+/-` 与 tree。
- 价值/成本：高；第 1–2 项成本低，第 3–5 项成本中。

**状态（2026-11-02）：第 1–2 项已实现。** `DiffViewer` 默认
`hideUnchangedRegions`（`contextLineCount: 3`），diff 头部有 `并排 | 行内` 切换和
`折叠未改行 / 展开未改行` 按钮，偏好保存在 `localStorage`。文件树也已接入 git 标记：
文件显示 `M/A/D/??/UU` 短码，目录显示聚合圆点（冲突/删除 > 新增 > 修改），与 SCM 共用
`gitStatus`，每 15s 刷新。**hunk 评论也已实现：** modified 侧选区后点“评论”，保存到
浏览器本地；Diff 头部显示数量并打开右侧评论抽屉，可删除或“发送到会话”（单条/全部），
评论行在 Monaco gutter 显示琥珀标记。SCM 的 `List | Tree`、每文件 `+/-` 与 base 选择
也已实现：后端 `status` / `diff` 接受 base，前端可选工作区 / HEAD / 远端默认
（`origin/HEAD`），diff 头部显示与 base 对比。

### 10.6 注意力信号：绿点、TODO 0/0、Skills 点

ThinkRail 在 workspace 行上放绿点表示“有活动/待处理”，顶栏 `Connected` 绿点表示连接
状态，会话列顶部有 `TODO list 0/0` 与 `Skills` 点，Settled 有计数。这些不是装饰，
而是把“哪里需要我”放在一屏内。

CodeHive 有索引状态、运行状态、测试状态，但分散在 Topbar / 侧栏 / 设置里；用户要切到
对应页面才知道有没有待审批/失败。

**建议：** 做一个轻量 Attention 聚合（前端即可）：待审批的 run、待回答的 interaction、
失败的 test、失败的 index job、未读回答。在 ActivityBar 底部或状态栏放一个红/琥珀点，
点开是列表；工作区卡片上加同样的点；命令面板空态也列这些项（§11 第 15 项）。

- 价值/成本：高 / 低–中（复用现有查询，先不做新表）。

**状态（2026-11-02）：已实现。** 活动栏底部新增待处理收件箱：聚合待审批运行、
近 7 天失败运行、失败测试与最近一次失败索引；徽标显示数量，弹层分四组，点击可直接
跳到 Run 详情、Tests 页或设置·知识库。待回答的 interaction 仍由 AI 面板的弹窗处理，
没有进入收件箱。

### 10.7 视觉语气：近黑、1px 边框、绿色强调、克制圆角

ThinkRail：近黑偏绿背景、`#1a1b1e` 面板、1px 细边框、绿色强调、6–8px 圆角、
几乎没有面板间距（flush panes）。CodeHive：GitHub Primer 蓝、14px 圆角、6px 间距的
卡片式工作台。两者都成立，但气质不同：ThinkRail 更像“工具”，CodeHive 更像“产品”。

不建议整体换成 ThinkRail 的绿色/近黑，也不必把卡片改成 flush。可借的是**克制**：

- 圆角从 14px 收到 12px（与 `docs/08` 的 10–12px 一致），内部控件 6–8px；
- 强调色只用于交互与状态，不用来装饰大块背景；
- 1px 边框 + 极低对比填充，避免阴影堆叠；
- 数字（token、耗时、+/−）用 tabular numerals，指标卡不跳动；
- 若答辩投影偏暗，用演示模式临时提高对比度，不另做一套主题。

### 10.8 与 CodeHive 现状对照

| 维度 | ThinkRail | CodeHive 现状 | 建议 |
|---|---|---|---|
| 布局 | 四栏，Agent 主列 | 编辑器 + 360px AI 侧栏 | 增加 Focus 评审布局，不改默认 |
| 字号 | UI 13–14 / code 12.5–13 | 8–12px 为主 | 语义字号 + 演示模式 |
| 对话 | 整宽用户卡、无气泡回答、折叠步骤 | 右对齐气泡、step chips | 整宽卡 + 默认折叠步骤 |
| Diff | Split/Inline、折叠未改行、hunk 操作 | 并排、未折叠、无 hunk | 先折叠 + Inline，再评论 |
| Changes | List/Tree、vs origin、+/- | 列表 + 提交 | 加 tree / +/- / base |
| 注意力 | 绿点、TODO、Skills、Settled | 状态分散 | 聚合 Attention |
| 面板 | 每栏自带标题/操作 | 全局 Topbar 承担 | PaneHeader + segmented |
| 视觉 | 近黑、1px、绿、6–8px 圆角 | 蓝、14px 圆角、卡片 | 收圆角 / 克制强调，不换色 |

### 10.9 运行上下文条：子代理 / MCP / 后台命令

ThinkRail 把“这次运行牵扯到的东西”放在会话旁边：MCP 服务器、后台命令、子代理都与
聊天并列可见，而不是埋在设置或 Trace 里。CodeHive 的子代理信息只在 `RunDetailPage`
的 delegation 卡片里，MCP 工具只在上下文统计里，测试运行在底栏；用户在对话时看不到
“现在有哪些东西在跑”。

**建议：** 在 AI 面板底部或顶部加一条可折叠的“运行上下文”条，最多显示三类 chip：

- 子代理：`coder · running` / `reviewer · done`，点开看 delegation 摘要；
- 后台命令：`pytest · 12s`，点开跳到 BottomPanel / Tests；
- MCP / 工具：`mcp: filesystem · 3 calls`，点开看本轮调用。

数据可从 `messages.steps` 的 delegation 输出、`tool_calls`、测试运行查询聚合；先只做
只读展示，不做控制。它与 §10.6 的 Attention 条可以合并成一个“运行状态条”，
避免 AI 面板出现两条常驻横条。

- 价值/成本：中 / 中（数据已有，主要是聚合与折叠 UI）。

**状态（2026-11-02）：已实现。** AI 面板在计划条/工作区改动条下方增加可折叠“运行”
条：子代理（`run_subagent` / `spawn_subagent`）、后台命令（`skill_command` 与
queued/running 测试）、启用的 MCP 服务器与工具名；回答生成中实时更新，展开后显示
状态与摘要，测试命令可跳到 Tests 页。

### 10.10 只读文档视图

ThinkRail 的 Specs 把项目意图放在编辑器里只读渲染；CodeHive 已有 `docs/`、`AGENT.md`、
`.codehive/memory.md`，但只能从文件树按路径找。

**状态（2026-11-02）：已实现。** 活动栏新增“文档”入口，按“进入上下文 / 项目文档”
分组列出 `AGENT.md`、`.codehive/AGENT.md`、`.codehive/memory.md`、`README.md`、
`SPEC.md` 和 `docs/*.md`；打开 Markdown 默认只读预览，可在“预览 / 源码”间切换；
文件头标注“上下文 / 项目文档”。预览复用现有 Markdown 渲染器，支持代码块与 Mermaid。

## 11. 页面级落地清单（v0.3）

| # | 项目 | 优先级 | 价值/成本 | 落点 | 验收 |
|---|---|---|---|---|---|
| 1 | 语义字号 + 答辩演示模式 | P0 | 高 / 低–中 | `styles/index.css`、`Topbar`、布局 store | 1280×720 投影可读；开关不破 Monaco |
| 2 | AI 面板计划条（TODO 2/5） | P0 | 高 / 低 | `AiPanel` + `messages.todos` | 最新 todo 固定在顶部，可展开；后续可勾选/改计划项 |
| 3 | 本轮改动文件 chips ✅ | P0 | 高 / 低 | `messages.changed_files`（工作区快照 + AgentRun patch） | 回答下方显示 `N files changed`，点击开 Diff / Run 详情 |
| 4 | 折叠步骤摘要 ✅ | P1 | 中 / 低 | `AiPanel` + `MessageRow` | 默认一行，点开时间线/chips |
| 5 | Diff 折叠未修改行 + Inline | P1 | 高 / 低 | `DiffViewer` | 40+ 行改动默认只显示 hunk + 3 行上下文 |
| 6 | Focus 评审布局 | P1 | 高 / 中 | `AppShell` + `AiPanel` | 对话与 Diff 同屏，退出恢复 |
| 7 | 文件树 git 标记 | P1 | 中 / 低 | `FileTree` + `gitStatus` | M/A/D 颜色与目录聚合点 |
| 8 | SCM List/Tree + +/- + base | P1 | 中 / 中 | `ScmView` + git API | 可切 tree、看 +/−、对比 origin/main |
| 9 | Attention 收件箱 | P1 | 高 / 低–中 | ActivityBar / StatusBar / 命令面板 | 待审批、待回答、失败测试一屏可见 |
| 10 | 会话标签与未读点 | P1 | 中 / 中 | `AiPanel` + conversations | 多会话切换保留草稿与滚动 |
| 11 | 整宽用户消息卡 ✅ | P1 | 中 / 低 | `MessageRow` | 360px 面板长 prompt 不再窄条 |
| 12 | 内联问题卡 | P2 | 中 / 中 | `interaction` + `MessageRow` | 问题/答案进入历史，不再全屏遮罩 |
| 13 | 排队 / 插话 ✅ | P2 | 中高 / 中–高 | composer + 本地队列 + 插话 API | 运行中可排队；插话在下一轮工具调用注入，无流时回退排队 |
| 14 | 只读文档 / 规格视图 | P2 | 中 / 低 | `Markdown` + `docs/`、`AGENT.md` | Preview/Source，标注是否进上下文 |
| 15 | 命令面板细节 | P2 | 中 / 低 | `QuickOpenDialog` / `SearchDialog` | 分区、快捷键、空态 Attention、跳转设置分区 |
| 16 | 外观设置（代码字号/密度） ✅ | P2 | 中 / 低 | `SettingsDialog` + `CodeViewer` | 代码 12–16、密度 compact/comfortable |
| 17 | PaneHeader / Segmented ✅ | P2 | 中 / 低 | `components/ui` + 各面板 | 面板头统一，Topbar 减负 |
| 18 | 圆角 / 数字细节 ✅ | P3 | 低 / 低 | `styles/index.css` | 12px 面板、tabular numerals |
| 19 | 运行上下文条（子代理/MCP/后台命令） | P2 | 中 / 中 | `AiPanel` + steps/tool_calls/tests | 三类 chip 可折叠，与 Attention 合并 |

> 第 1 项的“答辩演示模式 + 语义字号”、第 2 项“计划条”、第 3 项“工作区改动”版本、
> 第 5 项“Diff 折叠 + Split/Inline + hunk 评论”、第 6 项“Focus 评审布局”、第 7 项
> “文件树 git 标记”、第 8 项“SCM List/Tree + `+/-` + base”、第 9 项“Attention 收件箱”、
> 第 10 项“会话标签与未读点”、第 12 项“内联问题卡”、第 14 项“只读文档视图”、
> 第 15 项“命令面板细节”、第 19 项“运行上下文条”已于 2026-11-02 实现；另外 §4.1
> 的 Diff 选区 → AI 也已实现。第 3 项的逐轮 `changed_files` 于 2026-11-03 补齐：
> 用提问前后的工作区快照计算本轮真实改动并随消息落库，不再依赖聊天编辑能力或
> AgentRun 关联；第 4 项“折叠步骤摘要”与第 11 项“整宽用户消息卡”也于同日实现。
> 第 16 项“外观设置（代码字号/密度）”于 2026-11-03 补齐独立代码字号滑杆（12–16px）；
> 第 17 项“PaneHeader / Segmented”也在同日落地，SidePanel / AiPanel / BottomPanel
> 共用统一标题栏与图标按钮；第 18 项圆角 / 数字细节把 `.panel` 统一到 12px，并给
> `.font-mono` / `.mono-label` 加上 `tabular-nums`。第 13 项的“排队 + 插话”均已实现：
> 排队在当前流结束后自动发送；插话通过后端工具循环的插话队列在下一轮注入。
> 暂缓项中的“SPEC 图”也已在 Run 详情落地为纵向 SpecGraph；worktree 生命周期
> 已在 SCM 视图落地（创建 / 列表 / 移除，分支保留）；PR 草稿、`gh pr create`
> 创建与 CI 检查状态（`gh pr checks`）也已落地。

## 12. 更新后的优先级与演示顺序

### 12.1 推荐顺序

| 批次 | 做什么 | 理由 |
|---|---|---|
| 第一批（P0） | 已完成：逐轮 `changed_files` | 语义字号、Diff 选区→AI、演示模式、计划条、工作区改动已完成 |
| 第二批（P1） | 已完成：Diff 折叠/Inline、hunk 评论、Attention、文件树标记、Focus、SCM Tree/`+/-`/base、折叠步骤、整宽用户卡 | “看代码 / 评审”闭环已覆盖 |
| 第三批（P2/P3） | 已完成：命令面板、运行上下文条、代码字号、PaneHeader、圆角/数字细节 | 体验完整度 |
| 暂缓 | 暂无 | ThinkRail 借鉴项均已完成 MVP；worktree / PR / CI 的真实远端流程需在演示环境配置认证 |

**如果只做一项：** 仍是 Diff 选区 → AI（§4.1）。
**如果做三项：** 加“答辩演示模式”和“计划条 + 本轮改动文件”。
**如果做五项：** 再加“Diff 折叠/Inline”和“Attention 收件箱”。
**如果做八项：** 再加“文件树 git 标记”“Focus 评审布局”“会话标签”。

### 12.2 答辩演示脚本 v2（3–5 分钟）

1. 打开“演示模式”，说明字号/对比度是为投影调的（§10.2）；
2. 打开一个有改动的文件，在 Diff 上选中 3–5 行，点“问 AI”，发送
   “这段改动有什么风险”（§4.1）；
3. 回答过程中看顶部计划条 `TODO 2/5` 和本轮改动文件；回答后展开
   `N steps · ...`，说明工具调用、引用校验、耗时（§10.4 / §4.4）；
4. 打开“上下文”面板，指出本次回答加载了哪层 `AGENT.md`、哪些 memory/skill（§4.2）；
5. 切到 Focus 评审布局，左侧对话、右侧 Diff；在 hunk 上留一条评论并“发送到会话”
   （§10.1 / §10.5）；
6. 打开 Attention 收件箱，展示待审批的 run 或失败的 test，说明多智能体的“可接管”
   （§10.6）。

这六步分别对应“看得清”“改得对不对”“Agent 做了什么”“AI 为什么这么答”
“评审闭环”“哪里需要我”，比单纯展示聊天窗口更能体现 CodeHive 的 harness 能力。
