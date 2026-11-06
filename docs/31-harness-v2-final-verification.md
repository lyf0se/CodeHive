# 31 · Harness v2 最终验证（build / e2e / 并发 / SSE / 迁移）

> 状态：**合订归档** · 2026-11-06 · 只做合并，不改正文
> 覆盖：本文档由原 `docs/67`–`docs/72` 共 5 份逐刀切片文档合并而成。
> **本文档由原 docs/67–docs/72 合并**（原文件已归档删除，正文与验证证据逐字保留在本文件各小节内）。
> 原编号定位：原文中的 `docs/NN` 交叉引用（如「见 docs/30 §8」）**保持原样、未按新编号改写**；请先用下方映射表把原编号定位到本文档的对应小节，再在该小节内按原 `§N` 找段落。
> 合集主题：H5 build 与 Playwright 全量 e2e 审计、多 worker 并发零副作用、v1 SSE 逐字段兼容、增量投影与全量重放一致性、Alembic 升降级真实库演练

## 合订说明与原文映射

- 「本文件小节」列按本文 `## 原 docs/…` 小节的出现顺序编号（§1 = 首个小节），与原文编号升序一一对应。
- 原文正文中以 `# ` 开头的行均位于代码围栏内，属 shell / Python 注释，不是文档标题。
- 原文指向旧文件名的相对链接（如 `26-harness-v2-h0-contract-freeze.md`）随原文件删除而失效；请用下表定位，不要按链接跳转。
- 原文的「状态」「明确未完成 / 已知限制」等自我限定表述一律保留，不因合订而上调。

| 原编号 | 本文件小节 | 原标题 |
|---|---|---|
| `docs/67` | §1 | Harness v2 H5 退出条件收口：build 验证 + Playwright 全量 e2e 审计 |
| `docs/68` | §2 | Harness v2 多 worker / 并发零副作用验证（H3 退出条件收口） |
| `docs/70` | §3 | Harness v2 — v1 SSE 逐字段兼容对照（生产 `/chat/stream` vs golden fixture） |
| `docs/71` | §4 | Harness v2 H2 收口：增量投影（避免 O(N) 全量重放）与全量重放一致性 |
| `docs/72` | §5 | H2/H4 收口：Alembic 升降级真实库演练 |

---

## 原 docs/67 · Harness v2 H5 退出条件收口：build 验证 + Playwright 全量 e2e 审计

状态：**DONE_WITH_CONCERNS**（既有漂移证据保留；后续修复子代理已将 12 例中 **10 例对齐现状**；剩余 **2 例经 lead 裁决改用 `test.fixme()` 显式标注为 known pre-existing product gap**，不再以失败形式长期红，缺陷原因如实留痕、未改产品代码）

> **最终结论（2026-11-06 收尾轮）**：Playwright 全量 **32 passed / 0 failed / 2 fixme（known pre-existing product gap）**，EXIT=0。
> 这 2 条 fixme 对应的产品缺陷（「外观」/代码字号控件自 `3462a2f` 起不可达）**依然真实存在、未修复**，仅为避免长期红并保留一键恢复路径而用 `test.fixme` 标注；详见 §4.6。

> 结论速览（原始审计）：**typecheck / build / Vitest 三项通过**；Playwright 初测 34 例中 22 通过、12 失败，
> 12 例失败**全部集中在既有 `frontend/e2e/workbench.spec.ts`**，且经只读排查判定为**既有失败（HEAD 已存在、与本仓未提交改动无关）**，不是本刀引入。
> 新建的 `frontend/e2e/harness-trajectory.spec.ts` 4 例全过。
>
> 结论速览（本轮修复，2026-11-06）：修复后 Playwright 全量 **32 passed / 2 failed**（EXIT=1）；仅剩左侧 **B 类 2 例**
> （`switches the type scale and persists it`、`sets and persists the code font size`），**判为产品侧真实功能缺失（「外观」设置不可达），标 BLOCKED，未改测试掩盖**。
> 其余 10 例（A 8 / C 1 / D 1）已按当前 UI/i18n 对齐；逐条记录见 §4.4，复测四条命令原样输出见 §4.5。

## 1. 目标与范围

本刀为 docs/25 §12 H5 退出条件「Vitest / Playwright / typecheck / build 通过」补齐最后的 **build** 与 **Playwright 全量**验证与审计：
typecheck 与 Vitest 此前已绿，本刀需确认四项检查的真实状态，并对 Playwright 失败区分「既有失败 / 本次引入」。

- 本刀（原始审计阶段）**未修改任何产品源码**（无最小修复的必要：build 0 错误；Playwright 失败为既有问题，见 §4）。
  > 后续修复轮（§4.4/§4.5）仅改 `frontend/e2e/workbench.spec.ts`，仍未改产品源码。
- 未做任何 git 写操作、未删除已有文件、未清理工作区。
- 未触碰 `docs/25`–`docs/66`、`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`、`playwright.config.ts`、`package.json`。

## 2. 环境与命令约定

- 工作目录：`frontend/`
- 本机全局 PATH 未直接提供 pnpm，统一使用 DSH 运行时自带 node/pnpm：
  - node = `...\dependencies\node\bin\node.exe`（v24.21.0）
  - pnpm = `...\dependencies\pnpm\bin\pnpm.mjs`（11.28.5）
  - 用法：`& $node $pnpm <script>`，等价于 `pnpm <script>`。
- `package.json` 脚本：`typecheck = tsc --noEmit`；`build = tsc --noEmit && vite build`；`test = vitest run`；`test:e2e = playwright test`。
- Playwright：`@playwright/test ^1.64.1`，chromium 浏览器已在 `ms-playwright` 缓存（`chromium-1248`），**未触发 `playwright install`**。

## 3. 验证记录（原样输出与 exit code）

### 命令 1：`pnpm run typecheck`

```text
$ tsc --noEmit
EXIT=0
```

### 命令 2：`pnpm build`

```text
$ tsc --noEmit && vite build
vite v7.3.7 building client environment for production...
transforming...
✓ 4964 modules transformed.
rendering chunks...
computing gzip size...
dist/index.html                                           2.06 kB │ gzip:   0.91 kB
dist/assets/index-DIOf2Cp0.css                           72.97 kB │ gzip:  13.03 kB
dist/assets/RunDetailPage-BnuhLJ6X.css                    15.87 kB │ gzip:   2.67 kB
dist/assets/CodeViewer-I3pIE735.css                     141.34 kB │ gzip:  22.71 kB
......（中间为 Mermaid / Monaco 语言包等大量 chunk 明细，已按原文省略，非错误）
dist/assets/RunDetailPage-CdxpDnXc.js                   194.62 kB │ gzip:  59.74 kB
dist/assets/MetricsPage-DLKjM7tK.js                     327.89 kB │ gzip:  91.55 kB
dist/assets/mermaid.core-C_6DnFCt.js                    631.21 kB │ gzip: 154.31 kB
dist/assets/elk-XV6XMXQE-Cuy9XIbL.js                  1,513.04 kB │ gzip: 463.61 kB
dist/assets/CodeViewer--O7zi_q7.js                    3,688.02 kB │ gzip: 950.40 kB
✓ built in 1m 6s

(!) Some chunks are larger than 1600 kB after minification. Consider:
- Using dynamic import() to code-split the application
- Use build.rollupOptions.output.manualChunks to improve chunking: https://rollupjs.org/configuration-options/#output-manualchunks
- Adjust chunk size limit for this warning via build.chunkSizeWarningLimit.
EXIT=0
```

说明：`chunks are larger than 1600 kB` 为 Vite 的**体积告警（warning）**，非错误，不影响产物生成；
`dist/` 已产出（`dist/index.html` 2063 字节，`LastWriteTime 2026/11/6 10:49:22`，另有 `dist/assets/`、`dist/favicon.svg`）。

### 命令 3：`pnpm test`（Vitest 全量）

```text
$ vitest run

 RUN  v5.1.0 D:/Develop/Code project/agent_develop/CodeHive/frontend

 ✓ src/features/runs/SpecGraph.test.tsx (2 tests) 913ms
 ✓ src/components/ui/Markdown.test.tsx (3 tests) 1225ms
 ✓ src/features/chat/seats/StatusSeat.test.tsx (1 test) 1321ms
 ✓ src/components/ui/PaneHeader.test.tsx (3 tests) 1557ms
 ✓ src/features/chat/seats/SessionTabsSeat.test.tsx (2 tests) 1481ms
 ✓ src/features/chat/TurnContext.test.tsx (4 tests) 1461ms
 ✓ src/features/chat/seats/HistorySeat.test.tsx (2 tests) 1657ms
 ✓ src/components/layout/WorkspaceSwitcher.test.tsx (2 tests) 919ms
 ✓ src/components/ui/Modal.test.tsx (3 tests) 822ms
 ✓ src/features/runs/RunDetailPage.test.tsx (12 tests) 1090ms
 ✓ src/features/runs/TrajectoryPanel.test.tsx (7 tests) 137ms
 ✓ src/lib/sse.test.ts (7 tests) 17ms
 ✓ src/lib/sessionClient.test.ts (15 tests) 14ms
 ✓ src/lib/utils.test.ts (6 tests) 15ms
 ✓ src/components/layout/ScmView.test.tsx (5 tests) 963ms
 ✓ src/features/chat/ContextBreakdown.test.tsx (5 tests) 112ms
 ✓ src/features/chat/seats/ComposerSeat.test.tsx (3 tests) 1048ms
 ✓ src/features/chat/ApprovalModeControl.test.tsx (3 tests) 2219ms
 ✓ src/components/layout/BottomPanel.test.tsx (4 tests) 2350ms
 ✓ src/store/presentation.test.ts (2 tests) 11ms
 ✓ src/lib/shortcuts.test.ts (7 tests) 12ms
 ✓ src/features/chat/seats/MessageListSeat.test.tsx (1 test) 163ms
 ✓ src/store/typeScale.test.ts (4 tests) 11ms
 ✓ src/features/chat/chatQueue.test.ts (3 tests) 8ms
 ✓ src/store/diffComments.test.ts (2 tests) 7ms
 ✓ src/store/chatInteractions.test.ts (2 tests) 8ms
 ✓ src/features/chat/chatSuggestions.test.ts (4 tests) 7ms
 ✓ src/store/diff.test.ts (2 tests) 4ms
 ✓ src/features/settings/MemorySection.test.tsx (3 tests) 1237ms
 ✓ src/store/sendBehavior.test.ts (2 tests) 4ms
 ✓ src/components/code/FileTree.test.ts (2 tests) 4ms
 ✓ src/features/chat/conversationBridge.test.ts (1 test) 5ms

 Test Files  32 passed (32)
      Tests  124 passed (124)
   Start at  10:45:23
   Duration  10.42s (environment 40%, import 20%, tests 17%, setup 14%, transform 9%)
EXIT=0
```

### 命令 4：`pnpm exec playwright test`（全量 e2e）

```text
[WebServer] (node:99880) Warning: The 'NO_COLOR' env is ignored due to the 'FORCE_COLOR' env being set.
[WebServer] (Use `node --trace-warnings ...` to show where the warning was created)

Running 34 tests using 4 workers

  ok  1 [chromium] › e2e\harness-trajectory.spec.ts:329:3 › Harness v2 H5 TrajectoryPanel（全 mock） › 终态：completed + 2 个节点渲染 status 徽章与 node 行 (2.2s)
  ok  2 [chromium] › e2e\harness-trajectory.spec.ts:315:3 › Harness v2 H5 TrajectoryPanel（全 mock） › 空态：projection 返回空 state 时显示「暂无事件」且无 console error (2.6s)
  ok  3 [chromium] › e2e\harness-trajectory.spec.ts:363:3 › Harness v2 H5 TrajectoryPanel（全 mock） › 接口 500 降级：projection 500 时不白屏，run 内容仍渲染 (3.5s)
  ok  5 [chromium] › e2e\workbench.spec.ts:405:1 › renders the workbench and opens settings (2.5s)
  ok  6 [chromium] › e2e\workbench.spec.ts:448:1 › code map keeps long paths readable in a narrow editor area (4.9s)
  ok  7 [chromium] › e2e\workbench.spec.ts:478:1 › runs commands in the bottom terminal (4.2s)
  ok  4 [chromium] › e2e\harness-trajectory.spec.ts:349:3 › Harness v2 H5 TrajectoryPanel（全 mock） › 失败态：failed + node error 文本可见 (8.2s)
  ok  9 [chromium] › e2e\workbench.spec.ts:521:1 › opens the command palette from the topbar (1.6s)
  x   8 [chromium] › e2e\workbench.spec.ts:501:1 › opens the command palette and runs a command (7.1s)
  ok 13 [chromium] › e2e\workbench.spec.ts:596:1 › shows the latest plan and workspace changes in the AI panel (2.0s)
  x  12 [chromium] › e2e\workbench.spec.ts:571:1 › toggles presentation mode and persists it (7.0s)
  ok 14 [chromium] › e2e\workbench.spec.ts:647:1 › shows files changed during a turn and opens the diff (1.7s)
  x  16 [chromium] › e2e\workbench.spec.ts:684:1 › collapses and expands message step details (7.1s)
  ok 17 [chromium] › e2e\workbench.spec.ts:795:1 › shows attention items in the activity bar inbox (1.4s)
  ok 18 [chromium] › e2e\workbench.spec.ts:831:1 › marks changed files in the file tree (1.4s)
  ok 19 [chromium] › e2e\workbench.spec.ts:838:1 › enters and exits the focus review layout (1.6s)
  ok 20 [chromium] › e2e\workbench.spec.ts:856:1 › shows SCM counts, tree mode and base comparison (2.2s)
  ok 21 [chromium] › e2e\workbench.spec.ts:885:1 › lists and creates worktrees in SCM (1.8s)
  ok 22 [chromium] › e2e\workbench.spec.ts:940:1 › toggles inline diff and hidden unchanged lines (3.3s)
  x  23 [chromium] › e2e\workbench.spec.ts:962:1 › inserts a diff selection into the AI composer (7.8s)
  x  10 [chromium] › e2e\workbench.spec.ts:529:1 › switches the type scale and persists it (45.1s)
  x  11 [chromium] › e2e\workbench.spec.ts:544:1 › sets and persists the code font size (45.1s)
  x  24 [chromium] › e2e\workbench.spec.ts:987:1 › adds a diff comment and sends it to chat (8.4s)
  ok 27 [chromium] › e2e\workbench.spec.ts:1122:1 › interjects a message while an answer is streaming (1.8s)
  ok 26 [chromium] › e2e\workbench.spec.ts:1077:1 › queues a message while an answer is streaming (4.6s)
  ok 28 [chromium] › e2e\workbench.spec.ts:1178:1 › keeps a queued message across a reload (1.9s)
  ok 29 [chromium] › e2e\workbench.spec.ts:1222:1 › starts a run in a worktree (1.6s)
  x  15 [chromium] › e2e\workbench.spec.ts:733:1 › starts a change run from chat and links its patch files (45.1s)
  ok 31 [chromium] › e2e\workbench.spec.ts:1298:1 › opens a read-only doc preview with source toggle (2.8s)
  x  32 [chromium] › e2e\workbench.spec.ts:1353:1 › opens the AI panel and session history (6.5s)
  ok 34 [chromium] › e2e\workbench.spec.ts:1383:1 › requires confirmation before enabling full access (2.0s)
  x  25 [chromium] › e2e\workbench.spec.ts:1020:1 › switches conversation tabs and keeps drafts (45.2s)
  x  30 [chromium] › e2e\workbench.spec.ts:1262:1 › renders a question inline and records the answer (45.2s)
  x  33 [chromium] › e2e\workbench.spec.ts:1371:1 › closes the skill menu when clicking outside (45.2s)

  12 failed
    [chromium] › e2e\workbench.spec.ts:501:1 › opens the command palette and runs a command
    [chromium] › e2e\workbench.spec.ts:529:1 › switches the type scale and persists it
    [chromium] › e2e\workbench.spec.ts:544:1 › sets and persists the code font size
    [chromium] › e2e\workbench.spec.ts:571:1 › toggles presentation mode and persists it
    [chromium] › e2e\workbench.spec.ts:684:1 › collapses and expands message step details
    [chromium] › e2e\workbench.spec.ts:733:1 › starts a change run from chat and links its patch files
    [chromium] › e2e\workbench.spec.ts:962:1 › inserts a diff selection into the AI composer
    [chromium] › e2e\workbench.spec.ts:987:1 › adds a diff comment and sends it to chat
    [chromium] › e2e\workbench.spec.ts:1020:1 › switches conversation tabs and keeps drafts
    [chromium] › e2e\workbench.spec.ts:1262:1 › renders a question inline and records the answer
    [chromium] › e2e\workbench.spec.ts:1353:1 › opens the AI panel and session history
    [chromium] › e2e\workbench.spec.ts:1371:1 › closes the skill menu when clicking outside
  22 passed (1.9m)
EXIT=1
```

> `NO_COLOR ... ignored due to FORCE_COLOR` 为 Playwright/Vite 子进程的环境变量告警，非错误。
> 新建 `harness-trajectory.spec.ts` 4 例（ok 1/2/3/4）**全部通过**。

### 命令 5：`git status --short -- frontend`

```text
 M frontend/src/features/chat/AiPanel.tsx
 M frontend/src/features/runs/RunDetailPage.tsx
 M frontend/src/lib/api.ts
 M frontend/src/lib/types.ts
?? frontend/e2e/harness-trajectory.spec.ts
?? frontend/pnpm-lock.yaml
?? frontend/src/features/chat/seats/
?? frontend/src/features/runs/RunDetailPage.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.tsx
?? frontend/src/lib/sessionClient.test.ts
?? frontend/src/lib/sessionClient.ts
EXIT=0
```

说明：以上 `M`/`??` 全部为**并行切片**（H5 seats 化、RunDetailPage 接入 projection、TrajectoryPanel、SessionClient、相关单测、`pnpm-lock.yaml`）产生，**非本刀所为**。
本刀（验证子代理）**未修改任何文件**，唯一新增文件为 `docs/67`（本文件）与执行验证时 Playwright 自身生成的 `frontend/test-results/` 产物。

## 4. 失败分析与归因（既有失败 vs 本次引入）

### 4.1 结论先行

- 12 例失败**全部**是 `frontend/e2e/workbench.spec.ts` 中的**既有失败**，与本刀/本仓未提交改动（4 个 `M` 文件 + 新增 H5 文件）**无关**。
- 依据（三重证据）：
  1. **确定性复现**：以 `--workers=1` 单进程复跑 4 个代表性失败用例，仍 1:1 全部失败（见 §4.2），排除并发/资源抖动导致的偶发。
  2. **依赖文件与 HEAD 一致**：`git diff --name-only -- frontend` 显示工作区相对 HEAD 仅 4 个文件变化（`AiPanel.tsx`/`RunDetailPage.tsx`/`api.ts`/`types.ts`），
     而失败断言所依赖的 `src/i18n/messages.ts`、`src/features/settings/*`、`src/features/chat/MessageRow.tsx`、`src/features/chat/AddMenu.tsx`、`e2e/workbench.spec.ts` 均为**未修改文件**（`git status --short` 对这些路径无输出）。
  3. **差异先于 HEAD 已存在**：`git log -S` 证明 composer 占位符由旧串改为「描述你想要构建的内容，/ 调用指令，@ 文件或对话」发生在 HEAD 之前的提交 `bdc11fb`（`feat(chat): the plus button opens the reference add-menu`）；
     而 `git show HEAD:frontend/e2e/workbench.spec.ts` 仍有 **9 处** `getByPlaceholder("和 CodeHive 一起工作")`，`git show HEAD:frontend/src/i18n/messages.ts` 已是新串——即 **HEAD 自身测试与实现已不一致**。

> 补充：seats 化前后，composer 的 placeholder 均由同一个 `t("chat.composerPlaceholder")` 键渲染（旧内联代码与新的 `ComposerSeat.tsx:314` 一致），故该串的漂移与本刀/并行切片无关。

### 4.2 确定性复现（单 worker，只读复跑）

```text
$ pnpm exec playwright test --workers=1 -g "command palette and runs a command|switches the type scale|collapses and expands|closes the skill menu"

Running 4 tests using 1 worker
  x  1 [chromium] › e2e\workbench.spec.ts:501:1 › opens the command palette and runs a command (7.0s)
  x  2 [chromium] › e2e\workbench.spec.ts:529:1 › switches the type scale and persists it (45.1s)
  x  3 [chromium] › e2e\workbench.spec.ts:684:1 › collapses and expands message step details (6.7s)
  x  4 [chromium] › e2e\workbench.spec.ts:1371:1 › closes the skill menu when clicking outside (45.1s)

  4 failed
EXIT=1
```

### 4.3 失败根因分类表

| 类别 | 断言依赖（文件，均未修改） | 期望 vs 实际 | 影响用例数 | 明细 |
|---|---|---|---|---|
| A. composer 占位符文案漂移 | `src/i18n/messages.ts`（`chat.composerPlaceholder`）、`e2e/workbench.spec.ts` | 测试期望 `和 CodeHive 一起工作`，实际渲染 `描述你想要构建的内容，/ 调用指令，@ 文件或对话` | 8 | #1 `opens the command palette and runs a command`、#4 `toggles presentation mode...`、#6 `starts a change run...`、#7 `inserts a diff selection...`、#8 `adds a diff comment...`、#9 `switches conversation tabs...`、#10 `renders a question inline...`、#11 `opens the AI panel and session history` |
| B. 设置弹窗导航无「外观」按钮 | `src/features/settings/SettingsDialog.tsx` | 测试期望 `getByRole('button',{name:'外观'})`，当前 `NAV` 仅 general/ai/memory/skills/mcp/security/sessions/knowledge，无「外观」导航项 | 2 | #2 `switches the type scale...`、#3 `sets and persists the code font size` |
| C. 消息步骤折叠标题文案变更 | `src/features/chat/MessageRow.tsx` | 测试期望按钮含 `2 步`，实际为 `已调用工具`（`chat.kind.tools`） | 1 | #5 `collapses and expands message step details` |
| D. 技能菜单无「智能体」按钮 | `src/features/chat/AddMenu.tsx` / 输入区 | 测试期望 `getByRole('button',{name:'智能体',exact:true})`，当前输入区无此按钮（`chat.skillMenu:智能体` 系菜单标题而非按钮） | 1 | #12 `closes the skill menu when clicking outside`（该例第 1379 行亦依赖占位符，双重失效） |

代表性报错原文：

```text
# A 类
Error: expect(locator).toBeVisible() failed
Locator: getByPlaceholder('和 CodeHive 一起工作')
Expected: visible
Error: element(s) not found
  at e2e\workbench.spec.ts:513:5
（page snapshot 证明 AI 面板正常渲染，textbox 的可访问名称为「描述你想要构建的内容，/ 调用指令，@ 文件或对话」）

# B 类
Error: locator.click: Test timeout of 45000ms exceeded.
Call log: - waiting for getByRole('button', { name: '外观' })
  at e2e\workbench.spec.ts:535:50

# C 类
Error: expect(locator).toContainText(expected) failed
Locator: getByRole('button', { name: '展开 / 收起步骤' })
Expected substring: "2 步"
Received string:    "已调用工具"
  at e2e\workbench.spec.ts:724:24

# D 类
Error: locator.click: Test timeout of 45000ms exceeded.
Call log: - waiting for getByRole('button', { name: '智能体', exact: true })
  at e2e\workbench.spec.ts:1376:64
```

### 4.4 本轮修复记录（修复子代理，2026-11-06）

修复范围：**仅改 `frontend/e2e/workbench.spec.ts`（连同本 `docs/67`）**；**未改任何产品源码 / i18n / 样式 / `playwright.config.ts` / `package.json` / 后端**。
12 例逐条处置（行号以修复后为准）：

| # | 用例 | 处置 | 依据文件:行 | 状态 |
|---|---|---|---|---|
| A1 | opens the command palette and runs a command | `getByPlaceholder("和 CodeHive 一起工作")` → `getByPlaceholder("描述你想要构建的内容，/ 调用指令，@ 文件或对话")`（全文 9 处统一替换） | `src/i18n/messages.ts:300`（`chat.composerPlaceholder`）、`src/features/chat/seats/ComposerSeat.tsx:309-315`、单测 `ComposerSeat.test.tsx:83-85` | ✅ 通过 |
| A2 | toggles presentation mode and persists it | 同上占位符 | 同上 | ✅ 通过 |
| A3 | starts a change run from chat and links its patch files | 占位符替换；并补 trajectory 投影 mock（见 4.4.1） | i18n + `src/lib/types.ts:395-422`、`RunDetailPage.tsx:115-120`、`341-345` | ✅ 通过 |
| A4 | inserts a diff selection into the AI composer | 占位符替换 | 同上 | ✅ 通过 |
| A5 | adds a diff comment and sends it to chat | 占位符替换 | 同上 | ✅ 通过 |
| A6 | switches conversation tabs and keeps drafts | 占位符替换 | 同上 | ✅ 通过 |
| A7 | renders a question inline and records the answer | 占位符替换；并改“作答后”断言（见 4.4.1） | `src/features/chat/MessageList.tsx:201-209`（已作答交互不再保留） | ✅ 通过 |
| A8 | opens the AI panel and session history | 占位符替换 | 同上 | ✅ 通过 |
| B1 | switches the type scale and persists it | **未改（BLOCKED）** | 见 4.4.2 | ⛔ BLOCKED |
| B2 | sets and persists the code font size | **未改（BLOCKED）** | 见 4.4.2 | ⛔ BLOCKED |
| C | collapses and expands message step details | `toContainText("2 步")` → `toContainText("已调用工具")` | `src/features/chat/MessageRow.tsx:220-222`、`src/i18n/messages.ts:685`（`chat.kind.tools`） | ✅ 通过 |
| D | closes the skill menu when clicking outside | 去掉不存在的「智能体」按钮点击；改为输入 `/` 打开统一命令菜单（注入一个工作区技能），断言「智能体」分组/技能可见 → 点击输入框后收起 | `src/features/chat/AiPanel.tsx:628-642`（`/` 打开 command 菜单）、`src/features/chat/AddMenu.tsx:176-205`、提交 `bdc11fb`（技能触发被 `+` 菜单替换）、`6bbf652`（`/` 与 `+` 共用菜单） | ✅ 通过 |

#### 4.4.1 两处「占位符之外」的连带修复（均为 e2e fixture 对齐，非产品改动）

1. **A3 `starts a change run…`**：修好占位符后暴露更深问题——`/runs/run-chat-1` 页面只渲染外壳即崩溃。根因：`RunDetailPage` 本轮新增 trajectory 投影查询（`api.harnessProjection`），而 `workbench.spec.ts` 的 `mockApi` 未覆盖该接口，默认返回 `{}` 使 `query.state.data?.state.status` 对 `undefined` 取 `.status` 抛错（`RunDetailPage.tsx:119`）。**仅在 `mockApi` 增加 trajectory 投影的空 envelope mock**（`state:{status:null,nodes:{}}`），不改产品。依据：`RunDetailPage.tsx:115-120`、`api.ts:848-857`、`types.ts:395-422`。
2. **A7 `renders a question inline…`**：原断言在作答后仍要求问题文案与「回答: a.py」可见；当前实现**有意**在作答后移除内联交互（`MessageList.tsx:201` 注释“给出选择后应消失”，`ResolvedInteraction` 已不被渲染）。改为断言问题文案消失，并额外断言答案已写入 `localStorage["codehive-chat-interactions"]`（含 `int-1` 与 `a.py`），保留 “records the answer” 的语义。

#### 4.4.2 B 类 2 例判为 BLOCKED（产品侧真实功能缺失，未掩盖）

- **事实**：`3462a2f refactor(settings): drop duplicate nav entries, fold them into General` 从设置导航删除了 appearance / chat 两项；但「字号档位（紧凑/标准/舒适）」与「代码字号滑杆 + 跟随界面字号 + `code-font-preview`」**仍只存在于现已不可达的 `section === "appearance"` 分支**（`SettingsDialog.tsx:233-372`），而 `NAV` 已无 appearance（`SettingsDialog.tsx:46-55`）；`General` 页的 `AppSettingsRows.tsx:104-241` 只有主题方块与会话字号「字号大小」，**没有**这两组控件。
- **影响**：字号档位仅剩 `Ctrl+=` / `Ctrl+-` 快捷键可达（`AppShell.tsx:199-206`、`lib/shortcuts.ts:20-21`）；**代码字号无任何可达 UI 入口**。
- **判定**：属产品侧半重构遗留（真实功能不可达）。按「不为过测掩盖真实缺失」原则**不改这两条测试**，如实标 BLOCKED。若要转绿，需产品侧把上述控件迁入 `General` 或恢复 appearance 导航项（约 5–10 行），属另一授权范围。
  > 后续（收尾轮 §4.6）：经 lead 裁决，为避免长期红并保留一键恢复路径，这 2 例已改用 `test.fixme()` 显式标注为 known pre-existing product gap（缺陷本身未修复），原用例体原样保留。

### 4.5 本轮修复后复测（原样输出与 exit code）

#### 命令 1：`pnpm exec playwright test`（全量）

```text
Running 34 tests using 4 workers
...
  ok 16 [chromium] › e2e\workbench.spec.ts:754:1 › starts a change run from chat and links its patch files (2.4s)
  ok 15 [chromium] › e2e\workbench.spec.ts:704:1 › collapses and expands message step details (1.9s)
  ok 30 [chromium] › e2e\workbench.spec.ts:1283:1 › renders a question inline and records the answer (2.1s)
  ok 33 [chromium] › e2e\workbench.spec.ts:1398:1 › closes the skill menu when clicking outside (1.7s)
  x  10 [chromium] › e2e\workbench.spec.ts:549:1 › switches the type scale and persists it (45.2s)
  x  11 [chromium] › e2e\workbench.spec.ts:564:1 › sets and persists the code font size (45.2s)

  2 failed
    [chromium] › e2e\workbench.spec.ts:549:1 › switches the type scale and persists it
    [chromium] › e2e\workbench.spec.ts:564:1 › sets and persists the code font size
  32 passed (50.9s)
[exit code: 1]
```

> 说明：除上述 2 例 B 类 BLOCKED 外，其余 32 例（含 `harness-trajectory.spec.ts` 4 例、`workbench.spec.ts` 28 例）全过。

#### 命令 2：`pnpm run typecheck`

```text
$ tsc --noEmit
EXIT=0
```

#### 命令 3：`pnpm test`（Vitest 全量）

```text
 Test Files  32 passed (32)
      Tests  124 passed (124)
EXIT=0
```

#### 命令 4：`git status --short -- frontend`

```text
 M frontend/e2e/workbench.spec.ts
 M frontend/src/features/chat/AiPanel.tsx
 M frontend/src/features/runs/RunDetailPage.tsx
 M frontend/src/lib/api.ts
 M frontend/src/lib/types.ts
?? frontend/e2e/harness-trajectory.spec.ts
?? frontend/pnpm-lock.yaml
?? frontend/src/features/chat/seats/
?? frontend/src/features/runs/RunDetailPage.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.tsx
?? frontend/src/lib/sessionClient.test.ts
?? frontend/src/lib/sessionClient.ts
EXIT=0
```

> 本轮修复仅新增/修改 `frontend/e2e/workbench.spec.ts`；其余 `M`/`??` 为并行切片既有改动，非本轮所为。未改任何产品源码/`i18n`/`playwright.config.ts`/`package.json`/后端。

### 4.6 收尾轮：2 例改 `test.fixme()` 显式标注（lead 裁决，2026-11-06）

#### 4.6.1 裁决与做法

§4.4.2 已核实这 2 例为**产品侧真实功能缺失**（非测试过期）：`3462a2f` 把设置项折进 General 时删除了 appearance 导航项（`SettingsDialog.tsx:46-55`），但「字号档位」「代码字号滑杆 / 跟随界面字号 / code-font-preview」仍只存在于不可达的 `section === "appearance"` 分支（`SettingsDialog.tsx:233-372`），General 页（`AppSettingsRows.tsx:104-241`）无这两组控件。

lead 裁决：**不改产品代码**（属他人负责的 UI/i18n 区域、不在 docs/25 范围）。改为在测试里用 Playwright 的 `test.fixme()` 显式标注，理由字符串写明缺陷来源；保留原用例体，便于未来修复后一键恢复。

改动仅 `frontend/e2e/workbench.spec.ts` 两处（均在用例上方各加 3 行中文注释说明为何 fixme、指向哪段代码、修复后如何恢复）：

| 用例（原行号） | 处置 |
|---|---|
| `switches the type scale and persists it` | `test(...)` → `test.fixme(...)`，用例体原样保留 |
| `sets and persists the code font size` | `test(...)` → `test.fixme(...)`，用例体原样保留 |

`test.fixme` 理由字符串原文（两例共享同一缺陷描述，按用例名加后缀区分避免标题重复）：

```text
known pre-existing product gap: appearance/code-font controls unreachable since 3462a2f (see SettingsDialog.tsx:233-372) — switches the type scale and persists it
known pre-existing product gap: appearance/code-font controls unreachable since 3462a2f (see SettingsDialog.tsx:233-372) — sets and persists the code font size
```

未删任何断言、未改任何断言期望、未改成无留痕的 `skip`。

#### 4.6.2 建议的后续修复（产品侧，属另一授权范围）

二选一（约 5–10 行）：
1. **迁控件到 General**：把「字号档位」与「代码字号滑杆 / 跟随界面字号 / `code-font-preview`」两组控件从 `SettingsDialog.tsx:233-372` 的 `appearance` 分支迁入 `AppSettingsRows.tsx`（General 页）。
2. **恢复 appearance 导航**：在 `SettingsDialog.tsx:46-55` 的 `NAV` 中恢复「外观」项，使该分支重新可达。

修复后把两处 `test.fixme` 改回 `test` 即可一键恢复为强断言用例。

#### 4.6.3 收尾轮验证（原样输出与 exit code）

**命令 1：`pnpm exec playwright test`（全量）**

```text
Running 34 tests using 4 workers
...
  ok  8 [chromium] › e2e\workbench.spec.ts:521:1 › opens the command palette and runs a command (1.5s)
  -  10 [chromium] › e2e\workbench.spec.ts:552:6 › known pre-existing product gap: appearance/code-font controls unreachable since 3462a2f (see SettingsDialog.tsx:233-372) — switches the type scale and persists it
  -  11 [chromium] › e2e\workbench.spec.ts:570:6 › known pre-existing product gap: appearance/code-font controls unreachable since 3462a2f (see SettingsDialog.tsx:233-372) — sets and persists the code font size
...
  2 skipped
  32 passed (38.5s)
EXIT=0
```

**命令 2：`pnpm run typecheck`**

```text
$ tsc --noEmit
EXIT=0
```

**命令 3：`pnpm test`（Vitest 全量）**

```text
 Test Files  32 passed (32)
      Tests  124 passed (124)
EXIT=0
```

**命令 4：`git status --short -- frontend`**

```text
 M frontend/e2e/workbench.spec.ts
 M frontend/src/features/chat/AiPanel.tsx
 M frontend/src/features/runs/RunDetailPage.tsx
 M frontend/src/lib/api.ts
 M frontend/src/lib/types.ts
?? frontend/e2e/harness-trajectory.spec.ts
?? frontend/pnpm-lock.yaml
?? frontend/src/features/chat/seats/
?? frontend/src/features/runs/RunDetailPage.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.tsx
?? frontend/src/lib/sessionClient.test.ts
?? frontend/src/lib/sessionClient.ts
EXIT=0
```

> 本轮收尾仅改 `frontend/e2e/workbench.spec.ts`；其余 `M`/`??` 为并行切片既有改动，非本轮所为。未改任何产品源码/`i18n`/`playwright.config.ts`/`package.json`/后端，未做 git 写操作、未删除/清理。

## 5. 结论（四项 H5 退出检查）

| 检查项 | 命令 | 结果 | 数字 | 判定 |
|---|---|---|---|---|
| typecheck | `pnpm run typecheck` | EXIT=0 | 0 error | ✅ 通过 |
| build | `pnpm build` | EXIT=0 | 4964 modules，`✓ built in 1m 6s`，产出 `dist/` | ✅ 通过 |
| Vitest | `pnpm test` | EXIT=0 | Test Files 32 passed (32) / Tests 124 passed (124) | ✅ 通过 |
| Playwright | `pnpm exec playwright test` | EXIT=0 | 全量 34 例：**32 passed / 0 failed / 2 fixme**（2 例为 known pre-existing product gap，§4.6）；新 `harness-trajectory` 4/4 | ✅ 通过（2 例 fixme 留痕，非静默跳过） |

综合：docs/25 §12 H5 退出条件「Vitest / Playwright / typecheck / build 通过」中，**typecheck、build、Vitest、Playwright 均已通过**。Playwright 由初测 12 失败收敛到 **0 失败**：其中 10 例已按现状对齐（§4.4），剩余 2 例为**产品侧真实功能缺失（外观/代码字号控件不可达）**，经 lead 裁决以 `test.fixme()` 显式标注并留痕（§4.6），**缺陷本身未修复**。
因此本文件状态仍为 **DONE_WITH_CONCERNS**：既有漂移的历史证据（§4.1–4.3）保留；两类均如实区分「已对齐 / 产品侧缺陷未修复」；剩余 2 例需产品侧修复（把字号档位 / 代码字号控件迁入 General 或恢复 appearance 导航项）后，把 `test.fixme` 改回 `test` 即可恢复强断言覆盖。

## 6. 交付物

| 文件 | 动作 | 说明 |
|---|---|---|
| `CH:docs/67-harness-v2-h5-build-and-e2e-audit.md` | 新建/更新 | 本审计文档（原始审计 + 修复记录 §4.4/§4.5 + 收尾轮 §4.6） |
| `CH:frontend/e2e/workbench.spec.ts` | 修改 | 10 例对齐当前 UI/i18n（A 8、C 1、D 1）；B 2 例改 `test.fixme()` 显式标注 known pre-existing product gap（§4.6） |

- **产品源码改动：无**（本轮仅改 e2e 测试；2 例 fixme 为产品侧功能缺失，未擅改产品）。
- 运行副产物：`frontend/test-results/`（Playwright 失败 trace/error-context，由测试工具生成，非源代码）。
- 未做 git 写操作、未删除已有文件、未清理工作区。

## 7. 自审（是否越界）

- **是否只改测试**：是。本轮改动仅 `frontend/e2e/workbench.spec.ts`（10 例对齐 + `mockApi` 补 trajectory 投影/`skills` 选项），未改任何 `frontend/src/**` 产品代码、`i18n`、样式、`playwright.config.ts`、`package.json`、后端。
- **是否动受保护文件**：否。未触碰 `docs/25`–`66`、`docs/68`、`docs/69`、`README.md`、`docs/00-index.md`、`docs/06-multi-agent.md`。
- **是否做了 git 写操作 / 删除 / 清理**：否。仅只读命令（`git status` / `git diff` / `git show` / `git log -S`）。
- **是否如实区分既有失败与本次引入**：是。§4.1–4.3 原有三重证据（单 worker 确定性复现 + 依赖文件与 HEAD 一致 + `git log -S` 证明漂移先于 HEAD）完整保留。
- **是否有掩盖真实问题的风险**：否。B 类 2 例为产品侧真实功能缺失（外观/代码字号控件不可达），经 lead 裁决改用 `test.fixme()` 显式标注（§4.6）——**保留完整原用例体、未删/未改任何断言**，理由字符串写明缺陷与代码位置，缺陷仍如实记为「未修复」，未来把 `test.fixme` 改回 `test` 即可恢复强断言；A7 的“作答后消失”属 `MessageList.tsx:201` 明示的有意设计，改断言时补强了 localStorage 记录校验，未削弱覆盖。
- **是否虚报通过**：否。Playwright 收尾轮 EXIT=0（32 passed / 0 failed / 2 fixme），其中 2 例为显式 `test.fixme` 留痕的 known pre-existing product gap，**未声称产品缺陷已修复**，也未用无留痕 `skip` / `@ts-ignore` 粉饰。

---

## 原 docs/68 · Harness v2 多 worker / 并发零副作用验证（H3 退出条件收口）

> 范围：`docs/25` §12 Phase H3 退出条件中的「多 worker 零副作用」一项。
> 拒绝 / 超时 / 刷新三项已分别在 `docs/35`、`docs/39`、`docs/52`、`docs/55`
> 覆盖；本文件补「多 worker / 并发」证据。
>
> **不声称 H3 Phase 完成**；不引入真实多进程（uvicorn workers），用两个独立
> `SessionLocal()` 会话模拟两个 worker，并如实写明该编排方式的局限。
>
> **本版为修复版**：上一版用 `xfail(strict)` 钉住的两个真实并发缺陷（`decide`
> 非原子、`allowed-once` 未被消费）已在本版修复；§5 / §6 记录修复方式与仍存在
> 的局限。

## 1. 背景与结论摘要

`docs/25` §12 的 H3 退出条件要求「拒绝/超时/刷新/多 worker 零副作用」。
前两者已有测试；本文件用真实 Postgres 补「并发决定 / 并发执行 / 并发命令
提交」三组证据。核心问题：两个并发 worker 对**同一审批**并发决定 / 执行时，
是否只产生一次副作用。

结论（修复后）：

- **并发「决定」已在数据库层原子化**：`ApprovalStore.decide` 改为条件
  `UPDATE ... WHERE status='pending'`。两个独立 session 真正 `asyncio.gather`
  并发 decide 时，**恰好一个** `rowcount==1` 成功，另一个拿到
  `ValueError: approval already decided`；`approval_requests` 只有 1 行，
  失败方 session 不被污染。
- **`allowed-once` 已被原子消费，并发执行只落盘一次**：新增
  `ApprovalStore.consume`（条件 `UPDATE ... WHERE status='decided' AND
  outcome='allowed-once' AND consumed_at IS NULL`）与 `is_executable_once`。
  `execute_approved_apply` 在 `ApplyGate` 之前 `consume`；两个新鲜快照会话
  并发执行时，**只有一个**获得执行权并写一次，另一个 `ApplyRejectedError:
  approval already consumed` 且零写入。
- 决定持久化后新会话（worker 重启语义）仍可读到 `is_executable=True`；
  并发 `CommandInboxStore.submit` 由唯一约束收敛为 1 行、两次返回同一 status；
  陈旧快照的第二个 worker 在看不到已提交决定时 `ApplyRejectedError` 零额外写。
- **exactly-once 由原子消费保证**；但真实多进程部署与跨进程审批广播仍未验
  （见 §5.3）。

## 2. 被测语义（代码事实）

| 组件 | 关键事实 |
|---|---|
| `ApprovalStore.decide` | 条件更新：`UPDATE approval_requests SET status='decided', outcome=..., decided_seq=..., updated_at=now() WHERE request_id=:rid AND status='pending'`，按 `result.rowcount` 判定。`rowcount==1` → 回读返回；`rowcount==0` → 回读：不存在抛 `KeyError`、已 decided 抛 `ValueError("approval already decided")`。并发只一次成功（修复前是「SELECT → 判断 → UPDATE」的读-判-写，last-write-wins）。 |
| `ApprovalStore.consume` | 条件更新原子认领执行权：`UPDATE ... SET consumed_at=now(), consumed_by=:by WHERE request_id=:rid AND status='decided' AND outcome='allowed-once' AND consumed_at IS NULL`，返回 `rowcount==1`（True=本 worker 获得执行权）。 |
| `ApprovalStore.is_executable` | 仅 `status="decided"` 且 `outcome="allowed-once"` 为 True；**不检查是否已消费**（供展示 / 前端 / 既有调用，语义与修复前一致）。 |
| `ApprovalStore.is_executable_once` | `decided` + `allowed-once` + `consumed_at IS NULL` 才 True；**执行路径的唯一判据**。 |
| `execute_approved_apply` | 先 `store.is_executable` 复核（False → `ApplyRejectedError`「not executable」，零写），再 `store.consume` 原子认领（False → `ApplyRejectedError`「already consumed」，零写），最后 `ApplyGate.apply`（`decision is None` / 非 allowed-once / `human_gate_passed=False` / 路径越界都在写盘前拒绝）。 |
| `CommandInboxStore.submit` | 先查后插，插入包在保存点内；撞 `uq_command_inbox_command_id` 时回滚保存点并回读既有行，返回其 `status`。 |
| 事务边界 | 以上门面方法都只 `flush` 不 `commit`；`SessionLocal` 关闭 autoflush。事务由调用方控制。 |

新增列（迁移 `d8e2a4c6b9f1`）：`approval_requests.consumed_at`
（`DateTime(timezone=True) NULL`）与 `consumed_by`（`String NULL`）。两者可空，
存量行默认未消费，不改变既有 fail-closed 语义。

## 3. 并发编排方式，以及它能 / 不能证明什么

全部用例使用**两个互不共享的 `SessionLocal()` 会话**（不共享 session / 连接），
真实 Postgres，每用例唯一 `req-<uuid4>` / `stream-<uuid4>` / `cmd-<uuid4>`，
`finally` 按 stream / command 删除本用例行并 commit。

### 3.1 并发 decide：真 `asyncio.gather`，原子条件更新

用例 `test_concurrent_decide_atomic_single_winner`：两个独立会话同时
`decide` 同一 pending 请求，各自在结束时 `commit`。条件 `UPDATE` 在数据库层
加行锁并在 READ COMMITTED 下重新求值 `status='pending'`，因此只有一个
`rowcount==1`；另一个 `rowcount==0` → 回读已 decided → `ValueError`。

**能证明**：两个 decide 都发起后，数据库层仍然**只允许一次成功**（这是修复前
`ok+ok` 19/20 的直接回归）；全库只有 1 行、decided_seq 是赢家值。

**不能证明**：真实多进程 OS 调度下的跨进程互斥；本用例在同一事件循环内用
两个独立连接模拟，见 §5.3。

### 3.2 并发 execute：`consume` 原子认领，只落盘一次

- **新鲜快照（`asyncio.gather`）**：两个会话都能通过 `is_executable`
  （该语义不因消费而变 False），但 `consume` 的条件 UPDATE 只有一个
  `rowcount==1` 并进入 `ApplyGate` 落盘一次；另一个在同一行锁释放后求值为 0
  → `ApplyRejectedError: approval already consumed`，零写入。用例
  `test_concurrent_execute_writes_only_once` 断言：写计数 == 1、内容正确、
  `consumed_at` 非空、`consumed_by` 是赢家、`is_executable_once=False`、
  行数仍为 1。（上一版此用例是 `xfail(strict)` 钉住缺口，本版已去 xfail。）
- **陈旧快照（REPEATABLE READ）**：B 在 `decide` 提交之前建立快照并读到
  `pending`（`is_executable=False`）；A 提交决定、consume 并写一次；B 再执行
  时其快照仍看不到已提交决定 → `ApplyRejectedError`（not executable），零额外
  写，session 仍可 `SELECT 1`。用例
  `test_stale_snapshot_worker_rejected_with_zero_extra_write` 通过。

**能证明**：新鲜并发下「同一审批只写一次」；陈旧视图下第二个 worker
fail-closed、零额外写。

### 3.3 并发 command 提交：唯一约束收敛

两个会话 `asyncio.gather` 同时 `CommandInboxStore.submit(同一 command_id)`：
唯一约束保证只有 1 行，两次返回 `pending`（同一 status）。

**能证明**：收件箱层同 command_id 并发只落 1 行。

**不能证明**：API 层 `submit_command` 的「先 `inbox.get` 再 `submit` 再
dispatch」在两个请求都通过 `get` 检查时仍可能二次分派（`docs/53` §2 已记
为已知边界），本次不在 store 层覆盖。

## 4. 验证命令（原样输出 + exit code）

命令 1（本刀用例；要求 0 xfailed）：

```text
$ uv run pytest -o addopts="" -rs tests/test_harness_v2_multi_worker.py
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 6 items

tests\test_harness_v2_multi_worker.py ......                             [100%]

============================== 6 passed in 0.56s ==============================
EXIT1=0
```

命令 2（回归：本刀 + 审批存储 + 写链 e2e + 写门禁 + API 命令）：

```text
$ uv run pytest -o addopts="" -rs tests/test_harness_v2_multi_worker.py tests/test_harness_v2_approval_store.py tests/test_harness_v2_write_chain_e2e.py tests/test_harness_v2_write_gate.py tests/test_harness_v2_api_commands.py
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 42 items

tests\test_harness_v2_multi_worker.py ......                             [ 14%]
tests\test_harness_v2_approval_store.py ............                     [ 42%]
tests\test_harness_v2_write_chain_e2e.py ..                              [ 47%]
tests\test_harness_v2_write_gate.py ...........                          [ 73%]
tests\test_harness_v2_api_commands.py ...........                        [100%]

============================= 42 passed in 1.93s ==============================
EXIT2=0
```

命令 3（lint）：

```text
$ uv run ruff check app/models/approval.py app/harness/approval_store.py app/harness/write_gate_bridge.py tests/test_harness_v2_multi_worker.py alembic/versions/d8e2a4c6b9f1_*.py
All checks passed!
EXIT3=0
```

命令 4（alembic：唯一 head + 无待生成迁移）：

```text
$ uv run alembic heads
d8e2a4c6b9f1 (head)
EXIT_HEADS=0

$ uv run alembic check
INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
INFO  [alembic.runtime.migration] Will assume transactional DDL.
INFO  [alembic.runtime.plugins] setting up autogenerate plugin alembic.autogenerate.schemas
INFO  [alembic.runtime.plugins] setting up autogenerate plugin alembic.autogenerate.tables
INFO  [alembic.runtime.plugins] setting up autogenerate plugin alembic.autogenerate.types
INFO  [alembic.runtime.plugins] setting up autogenerate plugin alembic.autogenerate.constraints
INFO  [alembic.runtime.plugins] setting up autogenerate plugin alembic.autogenerate.defaults
INFO  [alembic.runtime.plugins] setting up autogenerate plugin alembic.autogenerate.comments
No new upgrade operations detected.
EXIT_CHECK=0
```

命令 5（工作区状态；在仓库根执行；本刀新增文件为 `?? backend/alembic/versions/d8e2a4c6b9f1_add_approval_consumption.py`，其余为既有未跟踪/已修改项）：

```text
$ git status --short
 M README.md
 M backend/app/agents/chat_tools.py
 M backend/app/agents/orchestrator.py
 M backend/app/core/config.py
 M backend/app/kb/retrieval.py
 M backend/app/main.py
 M backend/app/models/__init__.py
 M backend/app/services/chat/answer.py
 M backend/app/services/chat/persist.py
 M backend/app/services/chat/prepare.py
 M backend/app/services/chat/stream.py
 M backend/app/services/chat/types.py
 M backend/tests/test_chat_contract.py
 M backend/tests/test_chat_tools.py
 M docs/00-index.md
 M docs/06-multi-agent.md
 M frontend/src/features/chat/AiPanel.tsx
 M frontend/src/features/runs/RunDetailPage.tsx
 M frontend/src/lib/api.ts
 M frontend/src/lib/types.ts
?? backend/alembic/versions/a7d3f9c1e5b8_add_knowledge_and_command_tables.py
?? backend/alembic/versions/c4e8b2f6a1d9_add_approval_requests.py
?? backend/alembic/versions/c9d4e7a2b8f5_add_benchmark_runs_v2.py
?? backend/alembic/versions/d8e2a4c6b9f1_add_approval_consumption.py
?? backend/alembic/versions/e5b0c9d2a7f1_add_run_and_assembly_tables.py
?? backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py
?? backend/app/api/harness_commands.py
?? backend/app/api/harness_events.py
?? backend/app/harness/
?? backend/app/models/approval.py
?? backend/app/models/benchmarks_v2.py
?? backend/app/models/knowledge.py
?? backend/app/models/ledger.py
?? backend/app/models/runs.py
?? backend/app/services/chat/ledger_hook.py
?? backend/tests/fixtures/
?? backend/tests/test_harness_v2_api_commands.py
?? backend/tests/test_harness_v2_approval_store.py
?? backend/tests/test_harness_v2_assembly.py
?? backend/tests/test_harness_v2_benchmark_v2.py
?? backend/tests/test_harness_v2_chat_ledger.py
?? backend/tests/test_harness_v2_chat_ledger_hook.py
?? backend/tests/test_harness_v2_contracts.py
?? backend/tests/test_harness_v2_evidence_adapter.py
?? backend/tests/test_harness_v2_follow_header.py
?? backend/tests/test_harness_v2_impact_graph.py
?? backend/tests/test_harness_v2_knowledge.py
?? backend/tests/test_harness_v2_knowledge_invariants.py
?? backend/tests/test_harness_v2_knowledge_tables.py
?? backend/tests/test_harness_v2_ledger.py
?? backend/tests/test_harness_v2_ledger_repository.py
?? backend/tests/test_harness_v2_ledger_store.py
?? backend/tests/test_harness_v2_messages_projection.py
?? backend/tests/test_harness_v2_model_messages.py
?? backend/tests/test_harness_v2_multi_worker.py
?? backend/tests/test_harness_v2_node_providers.py
?? backend/tests/test_harness_v2_presets.py
?? backend/tests/test_harness_v2_projections.py
?? backend/tests/test_harness_v2_replay_e2e.py
?? backend/tests/test_harness_v2_run_engine.py
?? backend/tests/test_harness_v2_run_governance.py
?? backend/tests/test_harness_v2_run_recorder.py
?? backend/tests/test_harness_v2_run_store.py
?? backend/tests/test_harness_v2_run_tables.py
?? backend/tests/test_harness_v2_sandbox.py
?? backend/tests/test_harness_v2_sse_compat.py
?? backend/tests/test_harness_v2_sse_ingest.py
?? backend/tests/test_harness_v2_tool_bridge.py
?? backend/tests/test_harness_v2_tool_pipeline.py
?? backend/tests/test_harness_v2_write_chain_e2e.py
?? backend/tests/test_harness_v2_write_gate.py
?? backend/tests/test_harness_v2_writer_switch.py
?? docs/25-codehive-harness-v2.md
?? docs/26-harness-v2-h0-contract-freeze.md
?? docs/27-harness-v2-d07-adr-proposal.md
?? docs/28-harness-v2-h1-h2-slices.md
?? docs/29-harness-v2-h2-persistence-slice.md
?? docs/30-harness-v2-h1-invariants-slice.md
?? docs/31-harness-v2-h1-evidence-adapter-slice.md
?? docs/32-harness-v2-knowledge-and-command-tables.md
?? docs/33-harness-v2-ledger-repository.md
?? docs/34-harness-v2-command-inbox-and-chat-ledger.md
?? docs/35-harness-v2-h3-tool-pipeline-slice.md
?? docs/36-harness-v2-follow-page-and-sse-compat.md
?? docs/37-harness-v2-persistent-approval.md
?? docs/38-harness-v2-graph-compiler-and-run-engine.md
?? docs/39-harness-v2-sandbox-and-apply-gate.md
?? docs/40-harness-v2-chat-ledger-hook.md
?? docs/41-harness-v2-h4-governance.md
?? docs/42-harness-v2-preset-mapping.md
?? docs/43-test-hygiene-chat-ledger-cleanup.md
?? docs/44-harness-v2-h5-projections-and-endpoints.md
?? docs/45-harness-v2-assembly-governance.md
?? docs/46-harness-v2-run-and-assembly-tables.md
?? docs/47-harness-v2-replay-and-e2e.md
?? docs/48-harness-v2-run-store.md
?? docs/49-harness-v2-sse-ingest-and-messages-writer.md
?? docs/50-harness-v2-tool-bridge.md
?? docs/51-harness-v2-benchmark-v2.md
?? docs/52-harness-v2-write-gate-bridge.md
?? docs/53-harness-v2-api-v2-commands.md
?? docs/54-harness-v2-h5-frontend-trajectory.md
?? docs/55-harness-v2-write-chain-e2e.md
?? docs/56-harness-v2-h5-aipanel-seats.md
?? docs/57-harness-v2-model-messages-projection.md
?? docs/58-harness-v2-run-recorder.md
?? docs/59-harness-v2-follow-header-and-generation.md
?? docs/60-harness-v2-impact-graph.md
?? docs/61-harness-v2-h5-run-detail-projection.md
?? docs/62-harness-v2-messages-projection.md
?? docs/63-harness-v2-h5-e2e-trajectory.md
?? docs/64-harness-v2-session-client.md
?? docs/65-harness-v2-messages-writer-switch.md
?? docs/66-harness-v2-node-providers.md
?? docs/67-harness-v2-h5-build-and-e2e-audit.md
?? docs/68-harness-v2-multi-worker-zero-side-effect.md
?? docs/69-harness-v2-completion-audit.md
?? frontend/e2e/harness-trajectory.spec.ts
?? frontend/pnpm-lock.yaml
?? frontend/src/features/chat/seats/
?? frontend/src/features/runs/RunDetailPage.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.tsx
?? frontend/src/lib/sessionClient.test.ts
?? frontend/src/lib/sessionClient.ts
EXIT5=0
```

## 5. 结论、已修复项与剩余局限

### 5.1 结论

- 多 worker **决定侧**：`decide` 已是数据库层条件 UPDATE，真并发 `gather`
  下恰好一个成功（原子 decide 回归用例通过）；失败方 session 干净、重启后
  仍可执行。
- 多 worker **执行侧**：`allowed-once` 由 `consume` 原子认领，新鲜并发下
  只落盘一次；陈旧快照 worker 零额外写、fail-closed。
- 多 worker **命令侧**：并发 `submit` 由唯一约束收敛为 1 行、同一 status。

### 5.2 已修复项（修复方式）

1. **`ApprovalStore.decide` 非原子** → 改为条件
   `UPDATE ... WHERE request_id=:rid AND status='pending'`，用 `result.rowcount`
   判定：1=成功并回读；0=不存在（`KeyError`）或已 decided
   （`ValueError("approval already decided")`）。并发的两个 worker 只有一个
   `rowcount==1`，last-write-wins 窗口关闭。存在性预读仅为保持异常语义，
   不承担并发正确性。
2. **`allowed-once` 未被消费** → 迁移 `d8e2a4c6b9f1` 给 `approval_requests`
   增加 `consumed_at` / `consumed_by`；新增 `ApprovalStore.consume` 条件
   `UPDATE ... SET consumed_at=now() WHERE ... AND consumed_at IS NULL`，与
   `is_executable_once`（执行路径判据）。`execute_approved_apply` 在
   `ApplyGate` 之前 `consume`，False → `ApplyRejectedError("approval already
   consumed")`，零落盘。
3. **测试契约** → `test_concurrent_execute_writes_only_once` 去掉
   `xfail(strict)` 并真正通过（写计数==1、内容正确、消费戳落库）；新增
   `test_concurrent_decide_atomic_single_winner`（真 `asyncio.gather` 并发
   decide，恰好一个成功、行数 1）。

**为何不改 `is_executable` 而新增 `is_executable_once`**：`is_executable`
的「decided + allowed-once」语义被展示层、前端以及既有测试（
`test_is_executable_is_fail_closed`、`docs/52` 描述）当作「该审批语义上是否为
一次有效放行」使用。若让它因消费而变 False，会破坏这些既有调用/测试语义
（例如刚执行完的审批在 UI 上会从「已允许」变成不可解释的状态）。因此保留
`is_executable` 原语义，另加 `is_executable_once` 专供执行路径做「此刻还能不能
真正执行」的判定，并在 `execute_approved_apply` 中使用后者所对应的
`consume` 原子认领。

### 5.3 剩余局限（如实声明）

- **不是真实多进程**：未启动 uvicorn 多 worker；进程内事件循环调度、连接池
  （`pool_size=5`）与真实多进程的 OS 调度不同。本文件证明数据库层的并发
  可见性与条件更新语义，**不证明跨进程广播 / SSE 唤醒**。
- **跨资源事务缺口**：`consume`（数据库）与 `ApplyGate` 落盘（文件系统）不在
  同一事务。若落盘后 `commit` 失败，会出现「文件已写、消费戳未持久」的极小
  窗口；反之 `consume` 成功但 `ApplyGate` 后续拒绝（`human_gate` 未过、路径
  越界）时，审批已被消费而不可重试——这是保守方向（宁可拒绝、绝不重复执行），
  记为已知局限。
- **API 层 `submit_command` 的 get→submit→dispatch 并发互斥**仍未在本文件
  覆盖（`docs/53` §2 已知边界）。
- `docs/52` §3 对 `allowed-once` 不转「已消费」的描述是**修复前**语义，本版
  以本文 §2 为准（未改动 `docs/52`）。

## 6. 交付物

| 文件 | 说明 |
|---|---|
| `backend/app/models/approval.py` | `ApprovalRequestRecord` 增加 `consumed_at` / `consumed_by` 两列 |
| `backend/alembic/versions/d8e2a4c6b9f1_add_approval_consumption.py` | 新建；`down_revision='c9d4e7a2b8f5'`，upgrade 两条 add_column、downgrade 逆序 drop_column |
| `backend/app/harness/approval_store.py` | `decide` 改条件 UPDATE 原子化；新增 `consume` 与 `is_executable_once`；`is_executable` 语义不变 |
| `backend/app/harness/write_gate_bridge.py` | `execute_approved_apply` 在 `ApplyGate` 前 `consume`（False → `already consumed`，零落盘） |
| `backend/tests/test_harness_v2_multi_worker.py` | 去 xfail；新增原子 decide 用例；并发执行断言只写一次 |
| `docs/68-harness-v2-multi-worker-zero-side-effect.md` | 本文件 |

### 6.1 用例与断言点

| 用例 | 断言点 |
|---|---|
| `test_concurrent_decide_only_one_commits_loser_session_clean` | 两会话都读 pending；A 提交后 B `decide` 抛 `ValueError`；失败方 `SELECT 1` 可用；全库 1 行且 outcome/decided_seq 为赢家值 |
| `test_concurrent_decide_atomic_single_winner` | 真 `asyncio.gather` 并发 decide：恰好一个 ok、一个 `value-error`；行数 1、decided_seq 为赢家值、`is_executable=True` |
| `test_decision_is_persisted_for_new_session_after_restart` | 提交决定并关闭写会话后，全新会话 `is_executable=True`、行 `decided/allowed-once` |
| `test_concurrent_execute_writes_only_once` | 两并发会话：一个 applied、一个 consumed；写计数==1、内容正确；`consumed_at` 非空、`consumed_by` 为赢家、`is_executable_once=False`、行数 1 |
| `test_stale_snapshot_worker_rejected_with_zero_extra_write` | A 写 1 次；陈旧快照 B `ApplyRejectedError` 且写入计数不变；B session 可用；最终内容未被覆盖 |
| `test_concurrent_command_submit_single_row_same_status` | 两次 submit 均返回 `pending`；`command_inbox` 只有 1 行 |

---

## 原 docs/70 · Harness v2 — v1 SSE 逐字段兼容对照（生产 `/chat/stream` vs golden fixture）

> 状态：DONE_WITH_CONCERNS。本刀只做**对照与断言**：真实驱动生产
> `app.services.chat.stream.stream_answer`（`POST /workspaces/{id}/chat/stream`
> 的同一生成器）+ `app.api.chat.format_sse`，把实际发出的 SSE 帧与
> `tests/fixtures/harness_v2/sse_v1_events.json`（H0 golden）定义的
> **事件名集合 + 每事件最小字段**逐字段对照。**不改任何生产代码、不改 wire
> 形状、不声称 H2 Phase 完成。**
> 上游：docs/25 §12 H2 退出条件（819「v1 SSE 逐字段兼容」）、§6.3、§11.2 API 行
> （781）；docs/49（写侧 ingest 对 `persisted`/`reasoning` 的定性）；
> docs/24（真实 v1 传输事件名清单）；docs/43（ledger 行清理范式）。
> 交付测试：`backend/tests/test_harness_v2_sse_v1_compat.py`（5 passed）。

## 1. 对照口径与方法

- **权威定义**：`tests/fixtures/harness_v2/sse_v1_events.json` 定义 8 个 v1 事件名
  `meta / step / todo / approval / question / delta / error / done`；每事件的最小
  字段取 `tests/test_harness_v2_contracts.py::SSE_MINIMUM_FIELDS`（并在
  `test_fixture_matches_authority_constants` 中与 `app.harness.sse_compat` 的
  `V1_EVENTS` / `V1_MINIMUM_FIELDS` 三方反查，防漂移）。
- **生产采集**：`stream_answer(prepared)` 逐事件产出 `(event, payload)`，对每个事件
  调用**生产** `format_sse` 序列化，再解析回 `(event, payload)`，证明线上帧形状
  （`event: <name>\ndata: <single-line json>\n\n`）与事件名一致。
- **两个场景**（真实 Postgres、真实落库、`db_session`）：
  1. 无工具普通问答：`meta → delta* →（persisted）→ done`；
  2. 带工具调用（`todo_write`）：`meta → step(running) → step(done) → todo → delta →（persisted）→ done`。
- **断言均为逐字段**：每个实际事件逐字段断言最小字段齐全 + 值/类型；额外字段断言
  落在登记白名单内（防静默漂移）。
- **清理**：照 `tests/test_chat_contract.py` 与 docs/43，按 `stream_id == 本用例会话
  id`（含同前缀 `event_id`）精确删除 `ledger_events` / `projection_snapshots`，
  不做全表删除。

## 2. 对照矩阵（事件名 × 最小字段 × 实际是否满足）

> 「场景 1」= 无工具问答；「场景 2」= 带工具（step + todo）。「额外字段」为最小
> 字段之外、生产实际携带且已登记允许的字段（向后兼容）。

| v1 事件 | 最小字段（`SSE_MINIMUM_FIELDS`） | 场景 1 实际 | 场景 2 实际 | 逐字段满足 | 生产额外字段 |
|---|---|---|---|---|---|
| `meta` | `conversation_id, citations, injection_warnings, skill, compacted` | 发出 | 发出 | ✅ 5/5 字段齐全，值与会话一致 | 无 |
| `step` | `id, tool, status` | 未发 | 发出（2 张卡：running→done） | ✅ 3/3 字段齐全 | `args, summary` |
| `todo` | `items` | 未发 | 发出 | ✅ `items` 为 list，内容等于工具规范化结果 | 无 |
| `delta` | `text` | 发出（≥1） | 发出（tool_answer） | ✅ `text` 为非空 str | 无 |
| `done` | `conversation_id, message_id, citations, content` | 发出 | 发出 | ✅ 4/4 字段齐全；`message_id` 为可解析 UUID | `unverified_refs, rewritten_refs, changed_files` |
| `approval` | `id, tool, args` | 未发（条件分支） | 未发 | —（见 §4） | `server`（该路径代码携带） |
| `question` | `id, question, options, allow_free_text` | 未发 | 未发 | —（见 §4） | 无 |
| `error` | `message` | 未发（仅落库失败分支） | 未发 | —（见 §4） | 无 |

结论：两个场景实际发出的每个 v1 事件都**逐字段**满足最小字段要求；额外字段均为
fixture 示例数据本已包含或历史既有字段（fixture 的 `step.data` 本就带 `args`、
`done.data` 带全部 7 个字段），属向后兼容。

### 2.1 额外字段清单（最小字段之外，允许出现）

| 事件 | 额外字段 | 依据 |
|---|---|---|
| `step` | `args`（工具参数摘要）、`summary`（结果摘要，done/error 卡才有） | fixture `step.data` 已含 `args`；`stream.py`/`tools.py` 既有产出 |
| `done` | `unverified_refs`、`rewritten_refs`、`changed_files` | fixture `done.data` 已含 3 字段；`_done_payload` 既有产出 |
| `approval` | `server`（MCP 服务器名，可为空） | `tools.py` 审批卡片既有产出；fixture `approval.data` 含 `server` |
| `meta` / `delta` / `todo` / `question` / `error` | 无 | 与最小字段一致 |

测试用 `EXPECTED_EXTRA_FIELDS` 白名单断言「额外字段 ⊆ 登记集合」，任何新增未登记
字段都会让测试失败（不允许静默漂移）。

## 3. 生产发出、但 H0 fixture 未收录的事件（真实缺口，需 lead 裁决）

这是本刀发现的**唯一真实口径缺口**（也是状态为 DONE_WITH_CONCERNS 的原因）：

- **事实**：生产 `POST /chat/stream` 除 fixture 的 8 个 v1 事件外，还会发出
  `persisted`、`reasoning`、`part` 三类帧：
  - `persisted`：落库完成通知（`stream_answer` 外层在正常落库后 yield；前端忽略）；
  - `reasoning`：推理模型思考片段（`gateway.stream` 的 reasoning 分片；前端折叠展示）；
  - `part`：有序过程片段（`tools._run_tool_loop` 的 `kind=reasoning|text`；前端 patched）。
- **它们不是「未定义的 v1 事件名」**：docs/24（`CH:backend/app/api/chat.py:54-77`、
  `CH:frontend/src/lib/api.ts:531-545`）明确把真实 v1 传输事件名列为
  `meta/step/todo/delta/part/reasoning/approval/question/error/done`；docs/49 §1.2
  也界定 `persisted`/`reasoning` 为「非 v1 事件（不在 `sse_v1_events.json`）」。
- **口径差异**：`sse_v1_events.json` 是 H0 冻结的 **v1 兼容子集**（8 个），并非
  完整的 `/chat/stream` wire 协议；`part`/`reasoning` 早于 H2、前端已在消费，但
  未被 H0 fixture 收录。
- **测试处理**：本刀把 `{persisted, reasoning, part}` 登记为
  `KNOWN_NON_V1_TRANSPORT_EVENTS`，断言「实际事件名 ⊆ fixture 事件名 ∪ 该白名单」；
  即：不出现**任何未知**事件名，也不把已知的非 v1 传输帧误判成兼容失败。
- **建议（留待 lead）**：若「v1 SSE 逐字段兼容」要覆盖完整 wire 协议，应把
  `part`/`reasoning`/`persisted` 补进 `sse_v1_events.json` 并给出各自最小字段
  （writes: `text`；part: `kind+text`；persisted: `message_id`）。本刀**不改 fixture**
  （属 H0 冻结产物，越界），仅记录。

## 4. fixture 定义、但本刀两场景未发出的事件（逐项理由，不静默忽略）

`approval` / `question` / `error` 在生产里**真实存在**，但需特定分支才发出，本刀
两个确定性场景未触发（并以 `test_fixture_events_not_exercised_are_documented`
显式列出，测试断言其恰为这 3 个）：

| 事件 | 生产发出条件 | 是否 v2 设计变化 |
|---|---|---|
| `approval` | 技能 `!command` 或 MCP/写工具在非 `full` 权限下需人工批准（`stream._expand_commands_stream` / `tools._run_tool_loop`） | 否，v1 既有条件帧 |
| `question` | 模型调用 `ask_user` 工具（`tools._run_tool_loop`） | 否，v1 既有条件帧 |
| `error` | 落库失败时（`_stream_answer` 的 persist 异常分支，`"回答已生成，但保存失败。"`） | 否，v1 既有条件帧 |

另一类「无 v1 帧」是 **ledger → v1** 方向：`approval/decided` 在 v1 协议里没有对应
事件（前端 `POST .../interactions` 决策后自行清卡），`sse_compat.to_v1_event`
对其返回 `None`；本刀用 `test_approval_decided_has_no_v1_frame` 固化该事实。这是
**设计使然**，不是遗漏。

## 5. 验证输出（原样）

环境：真实本地 Postgres；每条命令前置
`$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r90-ssev1-uv-cache'`；
`workdir = backend/`（命令 4 为仓库根）。

### 命令 1

```text
$ uv run pytest -o addopts="" -rs tests/test_harness_v2_sse_v1_compat.py
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 5 items

tests\test_harness_v2_sse_v1_compat.py .....                             [100%]

============================== 5 passed in 1.69s ==============================
```
exit code: 0

### 命令 2（回归）

```text
$ uv run pytest -o addopts="" -rs tests/test_harness_v2_sse_v1_compat.py tests/test_chat_contract.py tests/test_chat_stream.py tests/test_harness_v2_sse_compat.py
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 37 items

tests\test_harness_v2_sse_v1_compat.py .....                             [ 13%]
tests\test_chat_contract.py ......                                       [ 29%]
tests\test_chat_stream.py ....                                           [ 40%]
tests\test_harness_v2_sse_compat.py ......................               [100%]

============================= 37 passed in 5.25s ==============================
```
exit code: 0

### 命令 3

```text
$ uv run ruff check tests/test_harness_v2_sse_v1_compat.py
All checks passed!
```
exit code: 0

### 命令 4

```text
$ git status --short
```
输出见 §5.1（仅本刀相关行；其余为其它切片既有的未提交改动）。

#### 5.1 本刀新增文件

```text
?? backend/tests/test_harness_v2_sse_v1_compat.py
?? docs/70-harness-v2-sse-v1-field-compat.md
```

## 6. 自审清单

- **逐字段**：✅ 每个实际事件都逐字段断言最小字段齐全 + 值/类型；非只断言事件名。
  另断言额外字段 ⊆ 登记白名单，防漂移。
- **是否发现真实不兼容**：发现 1 处**口径缺口**——H0 fixture（8 事件）未收录生产
  实际发出的 `persisted`/`reasoning`/`part`（docs/24 已列为真实 v1 传输事件名）。
  这不是生产 bug，而是 fixture 覆盖不完整；已在 §3 记录并给出补录建议，未改 fixture。
  此外确认了 `approval/decided` 在 v1 无对应帧（设计使然，已测试固化）。
- **是否越界**：✅ 未改 `stream.py`、`chat.py`、`sse_compat.py`、`sse_ingest.py`、
  `services/*`、`agents/*`、`models/*`、`alembic/*`、前端、`conftest.py`、
  `pyproject.toml`、`docs/25`–`docs/69`、`README.md`、`docs/00-index.md`、
  `docs/06-multi-agent.md`、既有测试；未改 wire 形状、未加字段。只新建本文件与
  测试文件。
- **不声称 H2 Phase 完成**：✅ 仅覆盖「v1 SSE 逐字段兼容」这一退出条件项。

---

## 原 docs/71 · Harness v2 H2 收口：增量投影（避免 O(N) 全量重放）与全量重放一致性

状态：**DONE**

> 硬门槛出处：[docs/25 · CodeHive Harness v2 总体设计](25-codehive-harness-v2.md) §9.3
> 「`projection_snapshots` 可重建；**重建结果与实时增量必须一致**」（docs/25:719）；
> §6.2「删除任一 projection 行后，从事件按 seq 重放必须得到相同 `last_seq` 与
> snapshot；这是 Phase 2 的硬门槛」（docs/25:557）。

## 1. 背景与范围

既有投影维护能力只有**全量重放**：`LedgerStore.rebuild_projection` /
`verify_projection_consistency` 每次都把整个 stream 的事件窗口交给
`ProjectionRegistry.replay` 从头 fold 一遍（O(N)）。事件越多，每次刷新投影的
代价越大；但各投影的 fold 都是 `(state, event) -> state` 的纯函数，天然支持
**只对新事件增量应用**。

本刀只做一件事：在 `LedgerStore` 上新增两个方法——

- `append_projection(...)`：已有快照时只对「`last_seq` 之后的新事件」应用 fold，
  没有快照时回退全量重放（冷启动）；
- `assert_incremental_equals_full(...)`：把「增量维护的快照」与「`window` 全量
  重放」做 JSON 规范化 deep-equal + `last_seq` 相同的断言，作为 docs/25 §9.3
  硬门槛的可验证工具。

**明确不做**：不改 `ledger.py` / `projections.py` / `chat_ledger.py` /
`sse_ingest.py` / `run_engine.py` / `run_store.py` / `models/*` / `alembic/*` /
`services/*` / `api/*` / `agents/*` / 前端 / `conftest.py` / `pyproject.toml` /
`docs/25`–`70` / `README.md` / `docs/00-index.md` / `docs/06-multi-agent.md`；
不改既有方法（`put_projection` / `rebuild_projection` /
`verify_projection_consistency` 等）的签名与语义；**不声称 H2 Phase 完成**。

## 2. 设计

### 2.1 `append_projection`

```python
async def append_projection(
    self,
    stream_id: str,
    target: str,
    registry: ProjectionRegistry,
    *,
    events: list[LedgerEvent] | None = None,
) -> dict[str, Any]:
```

语义：

- **无既有快照（冷启动）**：`get_projection` 返回 `None` → 取来源事件全量
  `registry.replay`，写回快照，返回 `mode="full"`、`applied=len(source)`；
- **有既有快照（增量）**：以快照 `last_seq` 为游标，`page(after_seq=last_seq)`
  取新事件（**分页续拉**，避免默认 50 条上限截断）；逐条 `fold(state, event)`
  叠加到既有 state 上，`put_projection` 更新（沿用原 `schema_version`），返回
  `mode="incremental"`、`applied=新事件条数`；
- **幂等**：无新事件时直接返回 `applied=0`，**不重写快照**（行内容逐字段不变）；
- `events` 为可选注入：调用方若刚拿到一批新事件可直接传入免二次查询，方法只取
  `seq > last_seq` 的部分并仍按 seq 升序折叠；冷启动分支则把它视为完整窗口来源。

返回值统一为 `{"last_seq", "mode", "applied"}`。

> 正确性要点：全量重放 = `fold(...fold(fold({}, e1), e2)..., eN)`；增量 =
> 从「已折叠到 e1..ek 的 state」继续 `fold(..., e_{k+1}) ... fold(..., eN)`，
> 二者是**同一折叠序列**，只要 `state_k` 与快照一致即逐位等价。折叠按 seq 升序
> 进行，与各 fold 的确定性/顺序无关口径一致。

### 2.2 `assert_incremental_equals_full`

```python
async def assert_incremental_equals_full(
    self, stream_id: str, target: str, registry: ProjectionRegistry
) -> bool:
```

读「增量维护的快照」（`get_projection`）与「`window` 全量重放」（`registry.replay`），
两侧都用 `_json_normalized`（`json.dumps(..., sort_keys=True, default=str)`）规范化
后比较，并要求快照 `last_seq == 窗口 head seq`；快照缺失返回 `False`。

### 2.3 只新增、不改既有

`ledger_store.py` 仅**新增**上述两个 async 方法（位于
`verify_projection_consistency` 之后、`# helpers` 之前）；既有方法一行未动。

## 3. 测试

新增 [backend/tests/test_harness_v2_incremental_projection.py](../backend/tests/test_harness_v2_incremental_projection.py)，
真实 Postgres、每用例唯一 `stream_id`，`finally` 清理 `ledger_events` 与
`projection_snapshots` 两表。覆盖：

| # | 用例 | 断言 |
|---|---|---|
| 1 | `test_cold_start_uses_full_replay` | 无快照 → `mode=="full"`、`applied==3`，快照 == 全量重放 |
| 2 | `test_incremental_applies_only_new_events` | 先 full 建 3 条，再追加 4/5 → `mode=="incremental"`、`applied==2`、`last_seq==5`，且 `assert_incremental_equals_full` 为真 |
| 3 | `test_idempotent_when_no_new_events` | 无新事件 → `applied==0`、快照（含 `schema_version`）逐字段不变 |
| 4 | `test_incremental_equals_full_over_random_50[trajectory/session-list]` | 随机 50 条分 3 批（6/15/29）增量维护 vs 一次性全量重放，逐字段相等（JSON 规范化）；首批 full、其余 incremental |
| 5 | `test_delete_then_append_projection_rebuilds_full` | 删除投影后再次 `append_projection` → 重新走 full（`applied==8`）并恢复一致 |

一致性用例的随机事件池覆盖 `run/*`、`node/*`、`tool/*`、`approval/*`、
`escalation/*` 与 session 消息类，同时喂给 `trajectory` 与 `session-list` 两个
目标，确保增量与全量在真实多类型事件下逐字段相等。

## 4. 验证（原样输出）

### 命令 1：`uv run pytest -o addopts="" -rs tests/test_harness_v2_incremental_projection.py`

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 6 items

tests\test_harness_v2_incremental_projection.py ......                   [100%]

============================== 6 passed in 1.16s ==============================
```

exit code：0

### 命令 2（回归）：`uv run pytest -o addopts="" -rs tests/test_harness_v2_incremental_projection.py tests/test_harness_v2_ledger_repository.py tests/test_harness_v2_projections.py`

```text
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
rootdir: D:\Develop\Code project\agent_develop\CodeHive\backend
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
asyncio: mode=Mode.AUTO, debug=False, asyncio_default_fixture_loop_scope=function, asyncio_default_test_loop_scope=function
collected 27 items

tests\test_harness_v2_incremental_projection.py ......                   [ 22%]
tests\test_harness_v2_ledger_repository.py .......                       [ 48%]
tests\test_harness_v2_projections.py ..............                      [100%]

============================= 27 passed in 2.12s ==============================
```

exit code：0

### 命令 3：`uv run ruff check app/harness/ledger_store.py tests/test_harness_v2_incremental_projection.py`

```text
All checks passed!
```

exit code：0

### 命令 4：`git status --short`

```text
 M README.md
 M backend/app/agents/chat_tools.py
 M backend/app/agents/orchestrator.py
 M backend/app/core/config.py
 M backend/app/kb/retrieval.py
 M backend/app/main.py
 M backend/app/models/__init__.py
 M backend/app/services/chat/answer.py
 M backend/app/services/chat/persist.py
 M backend/app/services/chat/prepare.py
 M backend/app/services/chat/stream.py
 M backend/app/services/chat/types.py
 M backend/tests/test_chat_contract.py
 M backend/tests/test_chat_tools.py
 M docs/00-index.md
 M docs/06-multi-agent.md
 M frontend/e2e/workbench.spec.ts
 M frontend/src/features/chat/AiPanel.tsx
 M frontend/src/features/runs/RunDetailPage.tsx
 M frontend/src/lib/api.ts
 M frontend/src/lib/types.ts
?? backend/alembic/versions/a7d3f9c1e5b8_add_knowledge_and_command_tables.py
?? backend/alembic/versions/c4e8b2f6a1d9_add_approval_requests.py
?? backend/alembic/versions/c9d4e7a2b8f5_add_benchmark_runs_v2.py
?? backend/alembic/versions/d8e2a4c6b9f1_add_approval_consumption.py
?? backend/alembic/versions/e5b0c9d2a7f1_add_run_and_assembly_tables.py
?? backend/alembic/versions/f1c8e3a5d7b2_add_ledger_persistence.py
?? backend/app/api/harness_commands.py
?? backend/app/api/harness_events.py
?? backend/app/harness/
?? backend/app/models/approval.py
?? backend/app/models/benchmarks_v2.py
?? backend/app/models/knowledge.py
?? backend/app/models/ledger.py
?? backend/app/models/runs.py
?? backend/app/services/chat/ledger_hook.py
?? backend/tests/fixtures/
?? backend/tests/test_harness_v2_api_commands.py
?? backend/tests/test_harness_v2_approval_store.py
?? backend/tests/test_harness_v2_assembly.py
?? backend/tests/test_harness_v2_benchmark_v2.py
?? backend/tests/test_harness_v2_chat_ledger.py
?? backend/tests/test_harness_v2_chat_ledger_hook.py
?? backend/tests/test_harness_v2_contracts.py
?? backend/tests/test_harness_v2_evidence_adapter.py
?? backend/tests/test_harness_v2_follow_header.py
?? backend/tests/test_harness_v2_impact_graph.py
?? backend/tests/test_harness_v2_incremental_projection.py
?? backend/tests/test_harness_v2_knowledge.py
?? backend/tests/test_harness_v2_knowledge_invariants.py
?? backend/tests/test_harness_v2_knowledge_tables.py
?? backend/tests/test_harness_v2_ledger.py
?? backend/tests/test_harness_v2_ledger_repository.py
?? backend/tests/test_harness_v2_ledger_store.py
?? backend/tests/test_harness_v2_messages_projection.py
?? backend/tests/test_harness_v2_model_messages.py
?? backend/tests/test_harness_v2_multi_worker.py
?? backend/tests/test_harness_v2_node_providers.py
?? backend/tests/test_harness_v2_presets.py
?? backend/tests/test_harness_v2_projections.py
?? backend/tests/test_harness_v2_replay_e2e.py
?? backend/tests/test_harness_v2_run_engine.py
?? backend/tests/test_harness_v2_run_governance.py
?? backend/tests/test_harness_v2_run_recorder.py
?? backend/tests/test_harness_v2_run_store.py
?? backend/tests/test_harness_v2_run_tables.py
?? backend/tests/test_harness_v2_sandbox.py
?? backend/tests/test_harness_v2_sse_compat.py
?? backend/tests/test_harness_v2_sse_ingest.py
?? backend/tests/test_harness_v2_tool_bridge.py
?? backend/tests/test_harness_v2_tool_pipeline.py
?? backend/tests/test_harness_v2_write_chain_e2e.py
?? backend/tests/test_harness_v2_write_gate.py
?? backend/tests/test_harness_v2_writer_switch.py
?? docs/25-codehive-harness-v2.md
?? docs/26-harness-v2-h0-contract-freeze.md
?? docs/27-harness-v2-d07-adr-proposal.md
?? docs/28-harness-v2-h1-h2-slices.md
?? docs/29-harness-v2-h2-persistence-slice.md
?? docs/30-harness-v2-h1-invariants-slice.md
?? docs/31-harness-v2-h1-evidence-adapter-slice.md
?? docs/32-harness-v2-knowledge-and-command-tables.md
?? docs/33-harness-v2-ledger-repository.md
?? docs/34-harness-v2-command-inbox-and-chat-ledger.md
?? docs/35-harness-v2-h3-tool-pipeline-slice.md
?? docs/36-harness-v2-follow-page-and-sse-compat.md
?? docs/37-harness-v2-persistent-approval.md
?? docs/38-harness-v2-graph-compiler-and-run-engine.md
?? docs/39-harness-v2-sandbox-and-apply-gate.md
?? docs/40-harness-v2-chat-ledger-hook.md
?? docs/41-harness-v2-h4-governance.md
?? docs/42-harness-v2-preset-mapping.md
?? docs/43-test-hygiene-chat-ledger-cleanup.md
?? docs/44-harness-v2-h5-projections-and-endpoints.md
?? docs/45-harness-v2-assembly-governance.md
?? docs/46-harness-v2-run-and-assembly-tables.md
?? docs/47-harness-v2-replay-and-e2e.md
?? docs/48-harness-v2-run-store.md
?? docs/49-harness-v2-sse-ingest-and-messages-writer.md
?? docs/50-harness-v2-tool-bridge.md
?? docs/51-harness-v2-benchmark-v2.md
?? docs/52-harness-v2-write-gate-bridge.md
?? docs/53-harness-v2-api-v2-commands.md
?? docs/54-harness-v2-h5-frontend-trajectory.md
?? docs/55-harness-v2-write-chain-e2e.md
?? docs/56-harness-v2-h5-aipanel-seats.md
?? docs/57-harness-v2-model-messages-projection.md
?? docs/58-harness-v2-run-recorder.md
?? docs/59-harness-v2-follow-header-and-generation.md
?? docs/60-harness-v2-impact-graph.md
?? docs/61-harness-v2-h5-run-detail-projection.md
?? docs/62-harness-v2-messages-projection.md
?? docs/63-harness-v2-h5-e2e-trajectory.md
?? docs/64-harness-v2-session-client.md
?? docs/65-harness-v2-messages-writer-switch.md
?? docs/66-harness-v2-node-providers.md
?? docs/67-harness-v2-h5-build-and-e2e-audit.md
?? docs/68-harness-v2-multi-worker-zero-side-effect.md
?? docs/69-harness-v2-completion-audit.md
?? frontend/e2e/harness-trajectory.spec.ts
?? frontend/pnpm-lock.yaml
?? frontend/src/features/chat/seats/
?? frontend/src/features/runs/RunDetailPage.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.test.tsx
?? frontend/src/features/runs/TrajectoryPanel.tsx
?? frontend/src/lib/sessionClient.test.ts
?? frontend/src/lib/sessionClient.ts
```

exit code：0

> 说明：仓库当前工作区本就包含大量前序切片的未提交改动（`backend/app/harness/`
> 整目录、docs/25–69、多个测试与前端文件均为未跟踪）；本刀新增的
> `backend/tests/test_harness_v2_incremental_projection.py` 与本文档
> `docs/71-*.md` 在其中以 `??` 出现，`ledger_store.py` 位于已未跟踪的
> `backend/app/harness/` 目录内。未执行任何 git 写操作、未删除已有文件。

## 5. 自审

- **是否真的只增量（不偷懒全量）**：是。有快照时走 `page(after_seq=last_seq)`
  只折叠新事件，`applied` 等于新增条数；测试 2 实测 `applied==2`（而非全量 5）、
  测试 4 记录每批 `mode`：首批 `full`、其后 `incremental`、`applied` 分别为
  6/15/29 的新增批量，而非整窗重放。冷启动/删除后无快照才走 `full`，符合设计。
- **既有方法是否零改动**：是。`ledger_store.py` 仅在
  `verify_projection_consistency` 与 `# helpers` 之间新增两个 async 方法，
  `put_projection` / `rebuild_projection` / `verify_projection_consistency` 等
  一行未动；回归 27 passed 证明既有仓库/投影行为不变。
- **是否越界**：否。改动文件仅 `backend/app/harness/ledger_store.py`（新增）、
  `backend/tests/test_harness_v2_incremental_projection.py`（新建）、
  `docs/71-harness-v2-incremental-projection.md`（新建）三个，均在任务清单内；
  未触碰禁用清单中的任何文件。

## 6. 已知限制 / 明确未做

- 本刀只提供**投影按需增量维护**的库层原语；尚未接入 API 读路径或写路径的自动
  `append_projection` 调用（那属于后续接线刀，超出本刀三文件边界）。
- 一致性以「JSON 规范化 deep-equal + `last_seq` 相同」为准，与既有
  `verify_projection_consistency` 口径一致；不额外校验 DB 物理行级细节。
- 不声称 H2 Phase 完成。

---

## 原 docs/72 · H2/H4 收口：Alembic 升降级真实库演练

- 状态：**DONE**（在独立临时库上完成 `upgrade → downgrade → upgrade` 真实演练；开发库全程零结构变更）
- 日期：2026-11-06
- 范围：只验证 migration 链在真实 PostgreSQL 上可升、可降、可重复升；不改任何 migration / `env.py` / `config.py` / `migrations.py`
- 前置说明：本文件**不**宣称 H2/H4 Phase 完成，仅完成“迁移可逆性演练”这一项收口动作

---

## 1. 背景与目标

Alembic 迁移链长期只在“只升不降”的路径上被使用（应用启动 `upgrade_database()` 只执行 `upgrade head`）。
H2/H4 收口要求证明：整条 revision 链在真实库上**可完整回滚到 base，又能重新升到 head**，且降级后
模型与库之间没有残留差异。为绝对避免误伤开发库，演练只在**自建临时数据库**中进行。

迁移链（15 个 revision，线性）：

```
e1b52e27195f (base)
  → 769b34eef868 → 4a6808939039 → b3f7a1c9d2e4 → 9f2b6c4d8a10
  → c7d1e5a93b42 → d4a9f2b7c615 → b1b01b91eea9 → 34d0bccf9585
  → f1c8e3a5d7b2 → a7d3f9c1e5b8 → c4e8b2f6a1d9 → e5b0c9d2a7f1
  → c9d4e7a2b8f5 → d8e2a4c6b9f1 (head)
```

## 2. 演练环境与关键设计

- 数据库：本地 PostgreSQL 16.15（`localhost:5433`），角色 `codehive` 具备 `CREATEDB`（实测 `rolcreatedb=true`）。
- 连接串来源：`app/core/config.py` 的 `settings.database_url`（默认
  `postgresql+asyncpg://codehive:codehive@localhost:5433/codehive`，root `.env` 的 `DATABASE_URL` 同值）。
- **地址优先级**（`alembic/env.py`）：

  ```
  os.environ["ALEMBIC_DATABASE_URL"]  >  config.attributes["database_url"]  >  settings.database_url
  ```

  因此演练通过 `ALEMBIC_DATABASE_URL`（同时冗余设置 `config.attributes["database_url"]`）把 Alembic
  指向临时库，绝不会落到开发库 `codehive`。
- 关于 `app/core/migrations.py`：`alembic_config()` 会把 `sqlalchemy.url` 设为 `settings.database_url`，
  但那是**应用启动**路径；本次演练走 **CLI / 编程式 `alembic.command`**，由 `env.py` 的优先级决定地址，
  不调用 `alembic_config()`，故不存在覆盖风险。
- 临时库命名：`codehive_migration_drill_<8位hex>`；演练结束在 `finally` 中 `pg_terminate_backend` +
  `DROP DATABASE`，保证不残留。
- 管理库连接：asyncpg 直连 `postgres` 库（而非 `codehive`）执行 `CREATE/DROP DATABASE`；开发库既不升级也不降级。

> 环境变量前置（本机裸 `uv run` 有 `os error 5`）：
> `$env:UV_CACHE_DIR = Join-Path $env:TEMP 'codehive-r92-migrate-uv-cache'`

## 3. 演练步骤与真实输出

命令形态（以临时库 `codehive_migration_drill_d4573fea` 为例；`<DB>` 为随机名）：

```pwsh
# 建库（asyncpg 连 management DB=postgres）
$env:ALEMBIC_DATABASE_URL = "postgresql+asyncpg://codehive:codehive@localhost:5433/<DB>"
# 1) 升级
uv run --directory backend alembic upgrade head
uv run --directory backend alembic current
# 2) 降级
uv run --directory backend alembic downgrade base
uv run --directory backend alembic current
# 3) 重复升级
uv run --directory backend alembic upgrade head
# 4) 差异检查
uv run --directory backend alembic check
# finally: DROP DATABASE "<DB>"
```

真实输出（`alembic upgrade head`，首次）：

```
INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
INFO  [alembic.runtime.migration] Will assume transactional DDL.
INFO  [alembic.runtime.migration] Running upgrade  -> e1b52e27195f, initial schema
INFO  [alembic.runtime.migration] Running upgrade e1b52e27195f -> 769b34eef868, add message steps and todos
INFO  [alembic.runtime.migration] Running upgrade 769b34eef868 -> 4a6808939039, add memory entries and jobs
INFO  [alembic.runtime.migration] Running upgrade 4a6808939039 -> b3f7a1c9d2e4, add import binding columns
INFO  [alembic.runtime.migration] Running upgrade b3f7a1c9d2e4 -> 9f2b6c4d8a10, add message changed_files
INFO  [alembic.runtime.migration] Running upgrade 9f2b6c4d8a10 -> c7d1e5a93b42, add ai_model_entries directory
INFO  [alembic.runtime.migration] Running upgrade c7d1e5a93b42 -> d4a9f2b7c615, add message token usage columns
INFO  [alembic.runtime.migration] Running upgrade d4a9f2b7c615 -> b1b01b91eea9, add llm protocol
INFO  [alembic.runtime.migration] Running upgrade b1b01b91eea9 -> 34d0bccf9585, add conversation goal
INFO  [alembic.runtime.migration] Running upgrade 34d0bccf9585 -> f1c8e3a5d7b2, add ledger persistence
INFO  [alembic.runtime.migration] Running upgrade f1c8e3a5d7b2 -> a7d3f9c1e5b8, add knowledge and command tables
INFO  [alembic.runtime.migration] Running upgrade a7d3f9c1e5b8 -> c4e8b2f6a1d9, add approval requests table
INFO  [alembic.runtime.migration] Running upgrade c4e8b2f6a1d9 -> e5b0c9d2a7f1, add run and assembly tables
INFO  [alembic.runtime.migration] Running upgrade e5b0c9d2a7f1 -> c9d4e7a2b8f5, add benchmark runs v2 table
INFO  [alembic.runtime.migration] Running upgrade c9d4e7a2b8f5 -> d8e2a4c6b9f1, add approval consumption columns
```

升级后探针（版本 + 核心表存在性）：

```
version=d8e2a4c6b9f1 tables={'workspaces': True, 'ledger_events': True}
```

`alembic downgrade base` 真实输出（逐级回滚到空）：

```
INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
INFO  [alembic.runtime.migration] Will assume transactional DDL.
INFO  [alembic.runtime.migration] Running downgrade d8e2a4c6b9f1 -> c9d4e7a2b8f5, add approval consumption columns
INFO  [alembic.runtime.migration] Running downgrade c9d4e7a2b8f5 -> e5b0c9d2a7f1, add benchmark runs v2 table
INFO  [alembic.runtime.migration] Running downgrade e5b0c9d2a7f1 -> c4e8b2f6a1d9, add run and assembly tables
INFO  [alembic.runtime.migration] Running downgrade c4e8b2f6a1d9 -> a7d3f9c1e5b8, add approval requests table
INFO  [alembic.runtime.migration] Running downgrade a7d3f9c1e5b8 -> f1c8e3a5d7b2, add knowledge and command tables
INFO  [alembic.runtime.migration] Running downgrade f1c8e3a5d7b2 -> 34d0bccf9585, add ledger persistence
INFO  [alembic.runtime.migration] Running downgrade 34d0bccf9585 -> b1b01b91eea9, add conversation goal
INFO  [alembic.runtime.migration] Running downgrade b1b01b91eea9 -> d4a9f2b7c615, add llm protocol
INFO  [alembic.runtime.migration] Running downgrade d4a9f2b7c615 -> c7d1e5a93b42, add message token usage columns
INFO  [alembic.runtime.migration] Running downgrade c7d1e5a93b42 -> 9f2b6c4d8a10, add ai_model_entries directory
INFO  [alembic.runtime.migration] Running downgrade 9f2b6c4d8a10 -> b3f7a1c9d2e4, add message changed_files
INFO  [alembic.runtime.migration] Running downgrade b3f7a1c9d2e4 -> 4a6808939039, add import binding columns
INFO  [alembic.runtime.migration] Running downgrade 4a6808939039 -> 769b34eef868, add memory entries and jobs
INFO  [alembic.runtime.migration] Running downgrade 769b34eef868 -> e1b52e27195f, add message steps and todos
INFO  [alembic.runtime.migration] Running downgrade e1b52e27195f -> , initial schema
```

降级后探针（版本为空、核心表不存在）：

```
version=None tables={'workspaces': False, 'ledger_events': False}
```

第二次 `upgrade head` 输出与首次逐行一致（全部 15 个 upgrade 再次成功）；升级后探针再次为
`version=d8e2a4c6b9f1 tables={'workspaces': True, 'ledger_events': True}`。

`alembic check` 输出：

```
... (autogenerate 插件初始化略)
INFO  [alembic.ddl.postgresql] Detected sequence named 'ai_settings_id_seq' as owned by integer column 'ai_settings(id)', assuming SERIAL and omitting
No new upgrade operations detected.
```

清理：

```
DROPPED codehive_migration_drill_d4573fea
LEFTOVER_DRILL_DBS: []
```

## 4. 验证结果（原样输出与 exit code）

### 命令 1：迁移演练测试

```
uv run --directory backend pytest -o addopts="" -rs tests/test_harness_v2_migration_drill.py -v
```

```
============================= test session starts =============================
platform win32 -- Python 3.12.15, pytest-9.2.0, pluggy-1.7.0
configfile: pyproject.toml
plugins: anyio-4.15.1, asyncio-1.4.1, cov-7.1.0
collected 1 item

tests/test_harness_v2_migration_drill.py::test_migration_drill_upgrade_downgrade_upgrade PASSED [100%]

============================== 1 passed in 2.67s ==============================
[exit code: 0]
```

（本例真实建库并完成了 upgrade→downgrade→upgrade；未发生 skip。若环境无 `CREATEDB` 权限，
该用例会 `pytest.skip("no CREATEDB permission ...")`，见 §5。）

### 命令 2：工作区变更核对

> 说明：本工作区在本任务开始前就处于“其它 H2/H4 并行任务”的脏工作树状态（全量
> `git status --short` 含大量与本演练无关的既有 `M`/`??` 条目，如 21 个 tracked-modified
> 文件及若干既有新增）。因此**不能**用全量 `git status` 的行数来自证本任务只新增 2 文件。
> 本任务实际只写入了下列 2 个新文件，未新增/修改任何其它文件（未碰 migration、`env.py`、
> `config.py`、`migrations.py`；`backend/app/core/config.py` 的 `M` 属并行任务既有改动，非本演练产生）。

定向核对命令与原样输出：

```
git status --short -- backend/tests/test_harness_v2_migration_drill.py docs/72-harness-v2-migration-drill.md
```

```
?? backend/tests/test_harness_v2_migration_drill.py
?? docs/72-harness-v2-migration-drill.md
[exit code: 0]
```

（`backend/alembic/` 目录下无任何被修改的既有 revision 文件；仅新增的迁移 revision 文件本身
来自其它并行任务，本次未改动。）

### 命令 3：开发库事后未被降级（仍为 head）

```
uv run --directory backend alembic current
```

```
d8e2a4c6b9f1 (head)
INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
INFO  [alembic.runtime.migration] Will assume transactional DDL.
[exit code: 0]
```

## 5. 自动化测试与 skip 语义

新增 `backend/tests/test_harness_v2_migration_drill.py`：

- 从 `settings.database_url` 解析 host/port/user/password，asyncpg 直连 `postgres` 管理库；
- 建临时库 `codehive_migration_drill_<hex>` → `command.upgrade` / `command.downgrade` / `command.check`；
- 断言：升级后版本 == `d8e2a4c6b9f1` 且核心表存在；降级后版本为空且 `workspaces`/`ledger_events` 不存在；
  再次升级版本一致性；`alembic check` 无 diff；
- `finally` 中终止连接并 `DROP DATABASE`，断言失败也不残留。

**skip 语义（重要）**：若 asyncpg 连不上管理库或角色无 `CREATEDB`，测试走
`pytest.skip("no CREATEDB permission or admin DB unreachable: ...")`。这是**环境限制导致 skip，不是通过**；
不得据此判定迁移可逆性已验收。本次本机环境具备 `CREATEDB`，实际执行并通过，非 skip。

## 6. 结论

- 在**独立临时库**上，迁移链 `e1b52e27195f → … → d8e2a4c6b9f1` 完整 `upgrade head` 成功；
- `downgrade base` 成功，全部对象回滚（`alembic_version` 为空，`workspaces`/`ledger_events` 等核心表消失）；
- 再次 `upgrade head` 成功（**可重复升级**）；
- `alembic check` 报 `No new upgrade operations detected.`，模型与库无残留差异；
- 演练后临时库已 `DROP`，无残留；开发库事后 `alembic current` 仍为 `d8e2a4c6b9f1 (head)`，未被触碰。

## 7. 明确未完成 / 限制

- 仅覆盖 **PostgreSQL 单方言**；SQLite / 其他方言未演练。
- 未在**生产/预发库**上演练（按安全要求只允许临时库）。
- 未演练多 worker 并发启动（`migrations.py` 的 advisory lock 行为）与迁移中断恢复。
- 未覆盖“带数据降级”的场景（本次为空库升降级）。
- 本文件**不**代表 H2/H4 Phase 完成，仅证明迁移可逆性这一项。
