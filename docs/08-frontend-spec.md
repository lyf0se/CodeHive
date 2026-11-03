# 08 前端规格与设计系统

> 版本：v0.1 · 2026-10-28
> 上游：01 / 04 · 下游：10

## 1. 设计目标

老师先看样式，这是事实。但“好看”不是堆渐变，而是：

1. **信息密度**：一屏能看懂项目、索引、代码、Agent 状态。
2. **层次**：导航、工作区、内容、辅助面板四级清晰。
3. **一致性**：颜色、间距、圆角、动效统一。
4. **可信感**：引用、状态、错误都明确，不伪装。
5. **记忆点**：至少三个让评委记住的画面（Trace 流动、索引进度、引用跳转）。

## 2. 视觉方向

**GitHub Primer cockpit**：以 GitHub 的深色 / 浅色两套界面为基准——细边框、克制的层次、等宽字体点缀，强调色只用在可交互与状态上。参考 GitHub、Linear、VS Code，不做 Ant Design 默认后台风。

### 2.1 双主题

默认 **跟随系统**（`prefers-color-scheme`），用户可在顶栏按钮或 Settings → Appearance 里切换 跟随系统 / 浅色 / 深色。实现要点：

- `index.html` 内联脚本在首屏渲染前写入 `data-theme`，避免刷新闪烁。
- 主题变量定义在 `src/styles/index.css`：`:root` 为深色，`:root[data-theme="light"]` 覆盖为浅色。
- 组件一律使用语义化 class（`panel` / `mono-label` / `border-line` / `text-slate-*`），不在 JSX 里写死颜色。
- Monaco、Recharts、React Flow 通过各自的 theme / palette 参数跟随主题，颜色表集中在 `src/store/theme.ts` 与组件内部。
- 选择保存在 `localStorage` 的 `codehive-theme`，只影响界面，不影响索引与 Agent。

### 2.2 Design tokens

深色为默认值，浅色同名覆盖。

```css
/* dark */
--color-ink-950: #0D1117;   /* canvas */
--color-ink-900: #161B22;   /* surface */
--color-ink-700: #30363D;   /* border */
--color-line:    rgba(240, 246, 252, 0.10);
--color-accent:  #58A6FF;
--color-mint:    #3FB950;
--color-amber:   #D29922;
--color-rose:    #F85149;
--text:          #E6EDF3;
--muted:         #8B949E;

/* light */
--color-ink-950: #FFFFFF;
--color-ink-900: #F6F8FA;
--color-ink-700: #D0D7DE;
--color-line:    #D0D7DE;
--color-accent:  #0969DA;
--color-mint:    #1A7F37;
--color-amber:   #9A6700;
--color-rose:    #CF222E;
--text:          #1F2328;
--muted:         #656D76;
```

浅色下把 `--color-white` 反转为 `#1F2328`，让代码里 `bg-white/5`、`bg-white/[0.02]` 这类“微填充”在浅色背景上仍然可见；`slate-*` 同样按 GitHub Light 的灰度覆盖。

字体：

```css
--font-ui: "Inter", "SF Pro Display", system-ui, -apple-system, "Segoe UI", sans-serif;
--font-mono: "JetBrains Mono", "SFMono-Regular", Consolas, monospace;
```

字号已收口为语义 token（Tailwind v4 `@theme`）：`--text-ui: 12px`（正文/对话）、
`--text-meta: 11px`（次级说明）、`--text-micro: 10px`（面板标签）、
`--text-tiny: 9px`（键帽/极小状态）、`--text-code: 12.5px`（Monaco）。组件里优先用
`text-ui` / `text-meta` / `text-micro` / `text-tiny`，不再新增 `text-[12px]` 这类
任意值。设置 → 外观提供 `紧凑 / 标准 / 舒适` 三档（默认紧凑），档位同时把根字号设为
13 / 16 / 17px，以同步缩放 rem 间距与标题；AI 面板在紧凑档仍使用标准字号，保证
对话可读；需要演示/投影放大时再用顶栏“演示模式”。设置 → 外观另有独立“代码字号”
滑杆（12–16px、0.5 步进），默认勾选“跟随界面字号”；取消后覆盖值写入
`localStorage`，Monaco 与 Diff 行高按字号 ×1.68 计算，设置页提供代码预览。

间距：8px 网格。圆角：12px（面板/卡片）、8px（按钮）、6px（标签）。等宽数字使用 `tabular-nums`，统计、耗时、行号和计数刷新时不跳动。阴影：`0 1px 0 rgba(255,255,255,0.03) inset, 0 8px 24px rgba(0,0,0,0.35)`。

### 2.3 动效

- 页面切换：120ms fade + 4px translate。
- 索引进度：环形进度 + 数字滚动。
- Trace 边：1.8s 流动虚线。
- 引用 hover：120ms 弹出代码预览。
- 禁止大面积粒子、霓虹、过度玻璃拟态。

## 3. 信息架构

```text
CodeHive
├── /                          → /w/:id/code
├── /workspaces                Workspace manager（从顶栏工作区下拉进入）
├── /w/:id/code                Code Explorer
├── /w/:id/runs                Agent Runs
├── /w/:id/runs/:run           Run Detail / Trace
├── /w/:id/tests               Tests & Sandbox
├── /w/:id/metrics             Metrics
└── /w/:id/settings            Settings
```

没有独立的总览页和 AI 页面：进入工作区直接落到代码浏览器，AI 助手是右侧可开合面板。

## 4. 布局

采用 VS Code 式工作台：每个区域是一张圆角卡片（12px 圆角、1px 边框），区域之间留 6px 间隙，用留白和边框区分；顶栏右上角是布局开关。

```text
┌─────┬───────────────┬─────────────────────────────────────────────┐
│     │               │ 顶栏：工作区 · 分支 · 布局开关                │
│ 活  │ Side panel    ├───────────────────────────────┬─────────────┤
│ 动  │ 文件 / 大纲    │                               │ AI 助手      │
│ 栏  │ 检索 / SCM     │        编辑器 / 页面           │ （可拖拽、   │
│     │ 运行           │                               │  可关闭）    │
│     │               ├───────────────────────────────┤             │
│     │               │ 底部面板：终端（PowerShell）    │             │
├─────┴───────────────┴───────────────────────────────┴─────────────┤
│ 状态栏：工作区 · 索引状态 · 向量模型 · LLM · 主题 / 语言             │
└───────────────────────────────────────────────────────────────────┘
```

- 顶栏右上角三个按钮分别开合 AI 助手、侧栏、底部面板（`Ctrl+I` / `Ctrl+B` / `Ctrl+J`），状态存 `localStorage`。
- 顶栏工作区切换是按钮 + 卡片，不再用原生 `select`：卡片顶部显示本机、工作区路径与当前分支，中间列出工作区并高亮当前项，底部只保留一个“管理工作区…”入口，避免“选择工作区 / 管理工作区”两个入口跳同一页面。
- 顶栏不再包在圆角卡片里，横跨整个窗口顶部（包括左侧活动栏与侧栏上方）；只保留工作区切换、分支 chip 和演示 / 侧栏 / 底栏 / AI 四个布局开关。
- 顶栏正中有命令栏按钮：显示“搜索命令”和 `Ctrl+Shift+P`（macOS `⇧⌘P`），点击打开命令面板；窗口窄于 1280px 时隐藏，快捷键仍然可用。语言徽标、索引状态与“搜索代码 Ctrl+K”按钮不再显示（`Ctrl+K` 检索仍然可用）。
- 左侧活动栏与侧栏保持圆角卡片，位于顶栏下方；编辑区与 AI 面板同样保留圆角卡片和间距。
- 活动栏（44px）：资源管理器、检索、文档、源代码管理、运行、测试、指标，底部是设置；没有总览和 AI 入口。
- 文档视图：列出 `AGENT.md`、`.codehive/AGENT.md`、`.codehive/memory.md`、`README.md`、`SPEC.md` 和 `docs/*.md`；Markdown 默认只读预览，可切换源码，文件头标注“上下文 / 项目文档”。
- 侧栏：资源管理器在「文件 / 大纲」之间切换，大纲选中符号后展示影响面；检索、源代码管理（git 分支 / 改动 / 最近提交）、运行各自成视图。
- SCM 视图新增 worktree 区：列出主工作区与 CodeHive 管理的任务 worktree，可创建（独立分支 `codehive/<name>-<id>`）、复制路径、确认后移除；移除保留分支，未提交改动需确认丢弃。受管理的 worktree 可“打开为工作区”，注册为普通工作区并自动排队建索引。
- RunsPage 新建运行可选择“运行位置”：主工作区或受管理 worktree；选择 worktree 时先自动打开为工作区，再在该工作区创建 AgentRun。
- 侧栏、AI 助手、底部面板、代码主区标题栏与 Diff 评论抽屉共用 `PaneHeader`：36px 标题栏、标题 / 计数、可选 segmented、右侧图标按钮；文件 / 大纲 segmented 统一 24px 高、1px 边框、选中 `bg-white/[0.06]`，图标按钮统一走 `PaneHeaderButton`。
- 编辑器：多标签页（`localStorage` 保留最近 12 个），面包屑 + Monaco。
- AI 助手：右侧面板，无独立页面；引用 chip 点击直接跳到编辑器对应行。
- AI 面板顶部有会话标签栏：最近打开的会话可切换/关闭/新建，切换保留输入草稿与滚动位置，未读会话显示圆点；回答生成中禁止切换。
- 工具审批与向用户提问在会话内显示为内联卡片，不再全屏遮罩；处理结果按会话保存在浏览器本地。
- AI 面板标题栏的“状态”按钮打开状态卡片：工作区改动（分支 + 文件 chip）与运行上下文（子代理、后台命令与运行中测试、启用的 MCP 服务器和工具名）两段，均可折叠；点击文件 chip 直接打开 diff，运行项可跳到 Test Lab。原先直接占位的改动条与运行条不再常驻。
- 每条助手回答下方显示本轮工作区改动：`本轮改动` 卡片列出路径与 M/A/D/R/?? 短码，底部摘要显示 `N 个文件变更`；点 chip 直接打开主区 Diff。数据由提问前后的 `git status` 快照计算，随消息落库，刷新会话后仍可见。
- 输入框右下角“运行”把当前输入作为 change 目标提交 AgentRun，并在会话里插入运行消息；消息顶部显示运行状态与“运行详情”，文件 chip 跳 Run 详情查看未应用的 patch。运行处于 pending / running / waiting approval 时每 4 秒刷新消息，终态后停止。
- 输入框改为圆角卡片：底部左侧 `+` 打开技能菜单，旁边是访问权限选择（请求批准 / 帮我批准 / 完全访问）；右侧依次是上下文用量圆圈、模型名（点击进模型设置）、运行按钮与圆形发送按钮。
- 访问权限存 `localStorage`，随聊天请求发送 `approval_mode`：`ask` 对所有 MCP 工具弹窗，`auto` 只对非只读工具弹窗，`full` 不再弹窗；危险技能命令在 `full` 下也直接执行。选择完全访问必须先通过确认弹窗，列出文件、终端命令、互联网三类影响。
- 用户消息使用整宽卡片（左侧 2px accent 边、“你”标签、右上角编辑），长 prompt 不再被压成窄条；助手步骤默认折叠为一行 `N 步 · 工具 ×次数`，点击展开时间线，运行中的步骤显示 spinner。
- 回答生成中输入框保持可编辑：Enter 或“排队”把消息加入本地队列，当前流结束后自动发送下一条；点“插话”通过 `POST /chat/interject` 进入运行中的工具循环，下一轮模型调用前注入并落库，没有活跃循环时返回 409、前端回退为排队。队列按“工作区 + 会话”持久化到 `localStorage`，刷新后恢复；停止时清空当前会话队列。
- 底部面板：终端，可拖拽高度；默认使用系统 shell（Windows 优先 PowerShell 7 → Windows PowerShell → cmd），显示 `PowerShell 7.6.9` 版本行和 `PS <cwd>>` 提示，支持多标签页（本地 / + / × / 下拉菜单）、命令历史上下键、`Ctrl+L` 清空、超时终止；`cd` 只允许切到工作区内目录。原“测试输出”标签已移除。
- 侧栏可拖拽调宽，宽度与开关存 `localStorage` 的 `codehive-layout`。
- 快捷键：`Ctrl+K` 知识库检索，`Ctrl+P` 快速打开文件，`Ctrl+Shift+P` 命令面板，`Ctrl+I` AI 助手；macOS 上快捷键提示显示 `⌘`。
- 命令面板：新会话、设置、文档、测试、重建索引、应用最近一次 Agent Diff、切换侧栏/底栏/AI、切换主题，以及最近会话/运行/工作区跳转。

Topbar：

- 工作区切换器（当前项目名 + 语言徽章），下拉最后一项「管理工作区…」进入 `/workspaces`。
- `Ctrl+K` 命令面板。
- 索引状态 / 重建索引（未建索引时直接显示「建立索引」）。
- 右上角布局按钮与主题 / 语言开关（状态栏）。

## 5. 页面规格

### 5.1 Workspaces

```text
┌──────────────────────────────────────────────────────────────┐
│ Workspaces                                   [+ Add workspace]│
│                                                              │
│ ┌──────────────────┐ ┌──────────────────┐ ┌────────────────┐ │
│ │ shop-service     │ │ ocean-verse      │ │ data-lab       │ │
│ │ Java · Maven     │ │ Python · pytest  │ │ Python · uv    │ │
│ │ ● indexed  386f  │ │ ◐ indexing 62%   │ │ ○ not indexed  │ │
│ │ last opened 2h   │ │ 1,204 files      │ │ 42 files       │ │
│ └──────────────────┘ └──────────────────┘ └────────────────┘ │
│                                                              │
└──────────────────────────────────────────────────────────────┘
```

页面只保留标题行（数量、已索引数、接入按钮）与工作区卡片；不放大段说明文字和特性卡片。入口是顶栏工作区下拉的最后一项「管理工作区…」。

### 5.2 Add workspace

```text
┌─ Add workspace ──────────────────────────────────────────────┐
│ [Local folder]  [Clone repo]  [Upload zip]                   │
│                                                              │
│  Roots: D:/Code  D:/Projects                                 │
│  ┌────────────────────────────────────────────────────────┐  │
│  │ 📁 shop-service      Java · Maven · git                │  │
│  │ 📁 ocean-verse       Python · pyproject · git          │  │
│  │ 📁 data-lab          Python · requirements             │  │
│  └────────────────────────────────────────────────────────┘  │
│                                                              │
│  Selected: D:/Code/shop-service                              │
│  Detected: Java 21 · Maven · 386 files · branch main         │
│                                      [Cancel]  [Add workspace]│
└──────────────────────────────────────────────────────────────┘
```

Clone tab：Git URL、分支、目标名；显示校验规则（仅 https、公网、无凭据）。

### 5.3 Code Explorer

```text
┌──────────────┬────────────────────────────────┬────────────────┐
│ FILES        │ src/main/java/.../AuthService  │ SYMBOLS        │
│ ▾ src        │ ┌────────────────────────────┐ │ AuthService    │
│  ▾ main      │ │ 1  package com.example;    │ │  login()       │
│   ▸ java     │ │ 2                          │ │  logout()      │
│    Auth.java │ │ 42 public LoginResult...   │ │ REFERENCES     │
│    ● indexed │ │ 43   ...                   │ │ 2 callers      │
│ ▸ tests      │ │                            │ │ AI             │
│              │ └────────────────────────────┘ │ [Explain]      │
└──────────────┴────────────────────────────────┴────────────────┘
```

交互：

- 点击文件树节点 → 加载文件（懒加载目录）。
- 点击符号 → 滚动到定义行并高亮。
- 点击引用 → 跳转到引用位置。
- 右键文件 → “在 AI 中提问”“复制路径”“重新索引此文件”（P1）。
- 顶部面包屑 + 索引状态徽章。
- 未索引文件显示灰色圆点 + tooltip 原因。

### 5.4 AI 助手（右侧面板）

```text
┌────────────────────────────┬───────────────────────────┐
│      编辑器 / 当前页面      │ CodeHive         ⌕ + ×    │
│                            │ ┌───────────────────────┐ │
│                            │ │ You: 登录逻辑在哪？    │ │
│                            │ └───────────────────────┘ │
│                            │ CodeHive: 主要在……      │ │
│                            │ [AuthService.java:42]     │ │
│                            │                           │
│                            │ [询问实现细节…]    [发送] │
└────────────────────────────┴───────────────────────────┘
```

- 从顶栏右上角的星标按钮或 `Ctrl+I` 开合；默认宽 360px，可拖拽，宽度记在 `codehive-layout`。
- 回答通过 SSE 流式返回：先出引用，再逐 token 渲染，末尾补上消息 id；等待首 token 时显示检索动画，生成中可点「停止生成」中断。
- 面板常驻应用外壳，切换页面不丢会话；头部提供历史会话、新会话、关闭。
- 引用 chip 点击直接跳到编辑器对应文件与行；回答里出现无法核实的 `path:line` 时，在引用下方显示黄色提示（悬停看具体条目）。
- 回答按 Markdown 渲染（标题、列表、代码块、表格、链接）；原始 HTML 转义为文本，图片不渲染，链接只保留 http(s) / mailto，避免把模型输出当 HTML 执行。
- 标记为 `mermaid` 的代码块会渲染成流程图 / 时序图，按自然尺寸显示、在容器内滚动，颜色跟随深浅主题；渲染失败时回退为源码点击图表或右上角按钮可全屏查看，支持 50%–300% 缩放，`Esc` 或点击遮罩关闭。
- 无索引时输入框禁用，并提示先建立索引；回答失败显示红色错误气泡。
- 面板标题显示当前工作区名，而不是固定的“AI 助手”。
- 空状态是工作区首页：渐变卡片展示工作区名、分支、未提交改动数和索引状态，下方“推荐问题”按真实状态生成——未提交改动、失败/运行中的测试、非主干分支、最近会话依次优先，最后才回退通用问题；没有索引时禁用发送类推荐，仍可打开最近会话。
- 不再保留独立的 AI 页面，避免第二个 AI 入口。

### 5.5 Agent Runs

- 列表：goal、状态、耗时、token、创建时间。
- 筛选：状态、任务类型。
- 空状态：引导在 AI 助手面板里发起任务。

### 5.6 Run Detail / Trace

```text
┌──────────────────────────────────────────────────────────────┐
│ Run: 为 AuthService.login 生成测试          ● completed 2m14s │
│                                                              │
│  ┌────────┐   ┌──────────┐   ┌───────┐   ┌────────┐         │
│  │Planner │──▶│Retriever │──▶│ Coder │──▶│ Tester │──▶ ...  │
│  └────────┘   └──────────┘   └───────┘   └────────┘         │
│                                                              │
│  Timeline                                                    │
│  00:00  planner    plan        1.2k tok   ✓                  │
│  00:08  retriever  context     3 calls    ✓                  │
│  00:21  coder      patch       2.4k tok   ✓                  │
│  00:39  tester     pytest      exit 1     ✗                  │
│  00:52  coder      patch       rework     ✓                  │
│  01:10  reviewer   approved               ✓                  │
│                                                              │
│  [Plan] [Diff] [Test output] [Review]                        │
└──────────────────────────────────────────────────────────────┘
```

要求：

- 节点可点击，右侧抽屉显示输入摘要、输出 JSON、工具调用、token、耗时。
- 失败节点红色，返工边虚线高亮。
- diff 用 Monaco diff，接受 / 拒绝按钮明确。
- 审批操作有二次确认。
- Spec 区使用纵向 SpecGraph：目标 → 验收（行为 + 测试）→ 涉及文件（新建 / 修改 / 测试）→ 评审重点（输入 → 期望）→ 约束 / 非目标；数据来自 `run.result.spec`。
- PR 面板从 goal / spec / patch / test / review 生成标题与 Markdown 正文，展示分支 / 基准 / 文件数；可复制或调用 `gh pr create` 创建（可选 Draft），成功后写回 PR 链接。CI 区通过 `gh pr checks` 展示检查项、状态颜色与链接；不自动 push / merge，要求先应用、提交并推送分支。

### 5.7 Tests & Sandbox

- 目标选择：文件 / 符号 / 测试命令。
- 运行按钮 + 状态（排队 / 运行中 / 通过 / 失败 / 超时）。
- 终端风格输出：stdout / stderr 分 tab，自动滚动到底部。
- 结果卡：exit code、耗时、通过 / 失败 / 跳过数。
- 历史运行列表。

### 5.8 Metrics

- 顶部：工作区、文件、符号、chunk、解析率。
- 图表：
  - 语言分布（donut）。
  - 关系解析状态（stacked bar）。
  - 检索指标（Recall@5 / MRR）。
  - Agent 成功率、平均返工轮数。
  - token 成本趋势。
- 导出 CSV / JSON。

### 5.9 Settings

- AI 模型：对话与向量两张卡片，选择供应商（通义千问 / DeepSeek / Kimi / GLM / OpenAI / 硅基流动 / Ollama / 自定义）、接口地址、模型、API Key（只回显掩码）、温度与最大 tokens。
- 每张卡片可「测试连接」：用草稿配置发起一次最小调用，显示耗时与返回摘要，不落库。
- 保存后立即生效；更换向量模型会提示「重建索引」。
- 外观：跟随系统 / 浅色 / 深色。
- 语言：中文 / English，切换即时生效并写入 localStorage。
- 工作区：显示名称、根目录、来源、语言、接管时间。
- 代码知识库：文件 / 符号 / 分块 / 关系计数、关系解析质量、重建索引、最近任务。
- 运行时：后端、数据库、LLM 网关、向量模型与版本。
- 安全边界说明与危险操作（移除工作区）。

### 5.10 国际化

- 文案集中在 `src/i18n/messages.ts`，`zh` / `en` 两套扁平 key（`nav.overview`、`ai.title` …），`{name}` 占位符。
- `useI18n()` 提供 `t` / `locale` / `setLocale`；非组件代码用 `tStatic()`（时间、数字格式化）。
- 首次访问跟随 `navigator.language`（`zh*` → 中文，其余 → English），用户选择写入 `codehive-locale`。
- 顶栏 `中 / EN` 按钮与 Settings → 语言都能切换；`<html lang>` 同步更新。
- 服务端返回的供应商名称与描述有英文覆盖，缺省回退中文目录值。

## 6. 组件清单

```text
components/ui/
  Button, IconButton, Card, Badge, Input, Textarea, Select,
  Dialog, Sheet, Tabs, Tooltip, ScrollArea, Skeleton, Spinner,
  EmptyState, ProgressRing, Toast (sonner), CommandPalette

components/layout/
  AppShell, Sidebar, Topbar, WorkspaceSwitcher, PageHeader

components/code/
  FileTree, FileTreeNode, CodeViewer (Monaco), DiffViewer,
  SymbolList, ReferenceList, Breadcrumbs

components/agents/
  TraceGraph (React Flow), TraceTimeline, StepDrawer,
  ApprovalCard, AgentBadge, TokenMeter

components/charts/
  LanguageDonut, ResolutionBar, MetricCard, TrendChart
```

## 7. 状态设计

每个数据页面必须有：

- `loading`：骨架屏，不是空白。
- `empty`：图标 + 一句说明 + 主操作按钮。
- `error`：错误码 + 可操作建议（例如“启动 PostgreSQL”）。
- `partial`：部分数据失败时保留可用部分，不用整页报错。

## 8. 响应式

- 主目标：1440×900 笔记本。
- 最小支持：1280×720。
- < 1100px：右栏折叠为抽屉。
- < 900px：Rail 变底部导航（不优先，答辩不用手机）。

## 9. 可访问性

- 所有交互元素可键盘聚焦，焦点环可见。
- 颜色对比度 ≥ 4.5:1。
- 图标按钮有 `aria-label`。
- 动效尊重 `prefers-reduced-motion`。

## 10. 技术实现映射

| 需求 | 实现 |
|---|---|
| 路由 | React Router |
| 数据请求 | TanStack Query |
| 本地 UI 状态 | Zustand |
| 样式 | Tailwind v4 + CSS variables |
| 组件原语 | Radix UI |
| 代码视图 | `@monaco-editor/react` |
| Trace 图 | `@xyflow/react` |
| 图表 | Recharts |
| 动效 | Framer Motion |
| 图标 | Lucide |
| Toast | Sonner |

## 11. 验收清单

- [ ] 深浅双主题统一，默认跟随系统，切换无闪烁、无默认组件库痕迹
- [ ] 四个核心页面可用：Explorer / Runs / Tests / Metrics，AI 助手为右侧面板
- [ ] 文件树 + Monaco + 引用跳转闭环
- [ ] 索引进度实时更新
- [ ] 空 / 加载 / 错误状态齐全
- [ ] 1280×720 不横向滚动
- [ ] 答辩演示 5 分钟不出现白屏
