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

间距：8px 网格。圆角：10px（卡片）、8px（按钮）、6px（标签）。阴影：`0 1px 0 rgba(255,255,255,0.03) inset, 0 8px 24px rgba(0,0,0,0.35)`。

### 2.3 动效

- 页面切换：120ms fade + 4px translate。
- 索引进度：环形进度 + 数字滚动。
- Trace 边：1.8s 流动虚线。
- 引用 hover：120ms 弹出代码预览。
- 禁止大面积粒子、霓虹、过度玻璃拟态。

## 3. 信息架构

```text
CodeHive
├── /                          Workspaces
├── /workspaces/:id            Overview
├── /workspaces/:id/explorer   Code Explorer
├── /workspaces/:id/chat       AI Workspace
├── /workspaces/:id/runs       Agent Runs
├── /workspaces/:id/runs/:run  Run Detail / Trace
├── /workspaces/:id/tests      Tests & Sandbox
├── /workspaces/:id/metrics    Metrics
└── /settings                  Settings
```

## 4. 布局

采用 VS Code 式工作台：活动栏、可折叠侧栏、编辑区、右侧 AI 面板、底部状态栏。

```text
┌────┬──────────────┬──────────────────────────┬──────────────────┐
│    │ Side panel   │ Topbar（工作区 / 索引）   │ AI 助手           │
│ 活 │ 文件 / 大纲   ├──────────────────────────┤ （上下文 chip、   │
│ 动 │ 检索 / 运行   │                          │  消息、输入框）    │
│ 栏 │ （可拖拽）    │        编辑区 / 页面      │  可拖拽、可关闭    │
├────┴──────────────┴──────────────────────────┴──────────────────┤
│ 状态栏：工作区 · 索引状态 · 向量模型 · LLM · 主题 / 语言            │
└────────────────────────────────────────────────────────────────┘
```

- 活动栏（48px）：总览、资源管理器、检索、源代码管理、运行、测试、指标、AI 助手、设置。
- 侧栏：资源管理器在「文件 / 大纲」之间切换，大纲选中符号后展示影响面；检索、源代码管理（git 分支 / 改动 / 最近提交）、运行各自成视图。
- 编辑器：多标签页（打开过的文件，`localStorage` 保留最近 12 个），面包屑 + Monaco。
- 底部面板：测试输出，`Ctrl+J` 或右上角按钮开合，可拖拽高度。
- 右上角两个布局按钮分别开合侧栏与底部面板（状态持久化）。
- 侧栏可拖拽调宽、可折叠，宽度与开关存 `localStorage` 的 `codehive-layout`。
- 快捷键：`Ctrl+K` 知识库检索，`Ctrl+P` 快速打开文件，`Ctrl+B` 折叠侧栏，`Ctrl+J` 折叠底部面板。

Topbar：

- 工作区切换器（当前项目名 + 语言徽章）。
- `Ctrl+K` 命令面板。
- 索引进度 / 模型状态。
- 用户头像（local 模式显示 “Local”）。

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
│ Recent activity: index completed / agent run / test passed    │
└──────────────────────────────────────────────────────────────┘
```

空状态：一张大卡片 + “Add your first workspace”，说明支持本地目录和公共仓库。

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

### 5.3 Workspace Overview

- 头部：项目名、路径、语言徽章、Git 分支 / commit。
- 四个统计卡：文件、符号、chunk、关系解析率。
- 索引进度：环形 + 当前阶段 + 最近日志。
- 快捷入口：Open Explorer / Ask AI / Run Agent / Run Tests。
- 最近活动列表。

### 5.4 Code Explorer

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

### 5.5 AI Workspace

```text
┌──────────────────────────────────────────────┬───────────────┐
│ Conversation                                 │ EVIDENCE      │
│ ┌──────────────────────────────────────────┐ │ 1 AuthService │
│ │ You: 用户登录逻辑在哪里实现？              │ │   :42-78      │
│ └──────────────────────────────────────────┘ │ 2 LoginCtrl   │
│ ┌──────────────────────────────────────────┐ │   :18-35      │
│ │ CodeHive: 登录逻辑主要在 AuthService...   │ │               │
│ │ [AuthService.java:42-78] [LoginController]│ │ AGENT TRACE   │
│ └──────────────────────────────────────────┘ │ Planner → ... │
│ ┌──────────────────────────────────────────┐ │               │
│ │ [Ask about this workspace...]      [Send]│ │               │
│ └──────────────────────────────────────────┘ │               │
└──────────────────────────────────────────────┴───────────────┘
```

要求：

- 引用 chip 可点击，hover 预览代码。
- 回答流式输出（P1），Phase 0 可一次性返回。
- 右侧 Evidence 面板与回答引用联动。
- 无证据时显示黄色 “证据不足” 卡片，不显示确定语气。
- 计划审批 / diff 审批以卡片形式插入对话流。

### 5.6 Agent Runs

- 列表：goal、状态、耗时、token、创建时间。
- 筛选：状态、任务类型。
- 空状态：引导去 AI Workspace 发起任务。

### 5.7 Run Detail / Trace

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

### 5.8 Tests & Sandbox

- 目标选择：文件 / 符号 / 测试命令。
- 运行按钮 + 状态（排队 / 运行中 / 通过 / 失败 / 超时）。
- 终端风格输出：stdout / stderr 分 tab，自动滚动到底部。
- 结果卡：exit code、耗时、通过 / 失败 / 跳过数。
- 历史运行列表。

### 5.9 Metrics

- 顶部：工作区、文件、符号、chunk、解析率。
- 图表：
  - 语言分布（donut）。
  - 关系解析状态（stacked bar）。
  - 检索指标（Recall@5 / MRR）。
  - Agent 成功率、平均返工轮数。
  - token 成本趋势。
- 导出 CSV / JSON。

### 5.10 Settings

- AI 模型：对话与向量两张卡片，选择供应商（通义千问 / DeepSeek / Kimi / GLM / OpenAI / 硅基流动 / Ollama / 自定义）、接口地址、模型、API Key（只回显掩码）、温度与最大 tokens。
- 每张卡片可「测试连接」：用草稿配置发起一次最小调用，显示耗时与返回摘要，不落库。
- 保存后立即生效；更换向量模型会提示「重建索引」。
- 外观：跟随系统 / 浅色 / 深色。
- 语言：中文 / English，切换即时生效并写入 localStorage。
- 工作区：显示名称、根目录、来源、语言、接管时间。
- 代码知识库：文件 / 符号 / 分块 / 关系计数、关系解析质量、重建索引、最近任务。
- 运行时：后端、数据库、LLM 网关、向量模型与版本。
- 安全边界说明与危险操作（移除工作区）。

### 5.11 国际化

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
- [ ] 五个核心页面可用：Workspaces / Explorer / Chat / Runs / Tests
- [ ] 文件树 + Monaco + 引用跳转闭环
- [ ] 索引进度实时更新
- [ ] 空 / 加载 / 错误状态齐全
- [ ] 1280×720 不横向滚动
- [ ] 答辩演示 5 分钟不出现白屏
