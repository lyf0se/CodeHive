import { expect, test, type Page } from "@playwright/test";

const workspace = {
  id: "ws-1",
  name: "CodeHive",
  root_path: "/tmp/codehive",
  source_type: "local",
  git_url: null,
  git_branch: null,
  status: "ready",
  primary_language: "python",
  languages: ["python"],
  active_index_job_id: "job-1",
  last_opened_at: null,
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-01T00:00:00Z",
  error_message: null,
};

const tree = {
  name: "codehive",
  path: "",
  type: "dir",
  language: null,
  size_bytes: 0,
  children: [
    { name: "app.py", path: "app.py", type: "file", language: "python", size_bytes: 10, children: null },
  ],
};

/** 所有 /api 请求都用固定数据应答，e2e 不依赖后端与数据库。 */
async function mockApi(
  page: Page,
  options: {
    conversations?: unknown[];
    messages?: unknown[];
    messagesByConversation?: Record<string, unknown[]>;
    gitChanges?: unknown[];
    gitBases?: Record<string, unknown[]>;
    worktrees?: unknown[];
    runs?: unknown[];
    tests?: unknown[];
    indexJobs?: unknown[];
    skills?: unknown[];
    trees?: Record<string, unknown>;
    fileContent?: string;
  } = {},
) {
  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;
    if (path === "/api/workspaces") return route.fulfill({ json: [workspace] });
    if (path === "/api/ai/config") {
      return route.fulfill({ json: { llm: { model: "test-model" } } });
    }
    if (path === "/api/health") {
      return route.fulfill({
        json: {
          status: "ok",
          version: "0.1.0",
          env: "test",
          database: "ok",
          llm_configured: true,
          embedding_provider: "hash",
          llm_model: "test-model",
          embedding_model: "hash-1024",
        },
      });
    }
    if (path.endsWith("/tree")) {
      const treePath = url.searchParams.get("path") ?? "";
      return route.fulfill({ json: options.trees?.[treePath] ?? tree });
    }
    if (path.endsWith("/file")) {
      const filePath = url.searchParams.get("path") ?? "";
      return route.fulfill({
        json: {
          path: filePath,
          language: "markdown",
          content: options.fileContent ?? "# Document\n\nContent.",
          size_bytes: 20,
          line_count: 3,
          truncated: false,
          is_binary: false,
        },
      });
    }
    if (path.endsWith("/agent-runs")) {
      if (route.request().method() === "POST") {
        return route.fulfill({
          status: 202,
          json: {
            id: "run-chat-1",
            workspace_id: "ws-1",
            conversation_id: "conv-run",
            task_type: "change",
            agent_mode: "multi",
            status: "pending",
            goal: "Implement the change",
            plan: [],
            result: {},
            budget: {},
            started_at: null,
            finished_at: null,
            created_at: new Date().toISOString(),
          },
        });
      }
      return route.fulfill({ json: options.runs ?? [] });
    }
    if (path.endsWith("/console/stream")) {
      const body = [
        'event: meta\ndata: {"shell":"cmd.exe","cwd":"/tmp/codehive"}\n\n',
        'event: stdout\ndata: {"text":"hello from console\\n"}\n\n',
        'event: done\ndata: {"exit_code":0,"cwd":"/tmp/codehive","duration_ms":5,"timed_out":false}\n\n',
      ].join("");
      return route.fulfill({
        status: 200,
        headers: { "content-type": "text/event-stream" },
        body,
      });
    }
    if (path.endsWith("/console")) {
      return route.fulfill({ json: { shell: "PowerShell", version: "7.6.9", cwd: "/tmp/codehive" } });
    }
    if (path.endsWith("/tests") && !path.includes("/agent-runs/")) {
      return route.fulfill({ json: options.tests ?? [] });
    }
    const runMatch = path.match(/\/agent-runs\/([^/]+)$/);
    if (runMatch && route.request().method() === "GET") {
      return route.fulfill({
        json: {
          id: runMatch[1],
          workspace_id: "ws-1",
          conversation_id: "conv-run",
          task_type: "change",
          agent_mode: "multi",
          status: "running",
          goal: "Implement the change",
          plan: [],
          result: {
            spec: {
              goal: "Implement the change",
              acceptance: [
                { behavior: "The change works", test: "pytest -q" },
              ],
              likely_files: { create: [], modify: ["app.py"], tests: [] },
              review_focus: [
                { input_or_condition: "empty input", expected: "reject" },
              ],
              constraints: ["no new dependencies"],
            },
          },
          budget: {},
          started_at: null,
          finished_at: null,
          created_at: new Date().toISOString(),
          steps: [],
          blackboard: {},
        },
      });
    }
    if (/\/agent-runs\/[^/]+\/pr-draft$/.test(path)) {
      return route.fulfill({
        json: {
          title: "Implement the change",
          body: "## 目标\nImplement the change\n\n## 改动文件\n- `app.py`",
          branch: "main",
          base: "main",
          remote: "https://github.com/example/repo.git",
          files: ["app.py"],
          can_create: true,
          note: "创建前请先提交并推送当前分支；CodeHive 不会自动 push 或 merge",
          pr_url: "https://github.com/example/repo/pull/1",
          pr_number: 1,
        },
      });
    }
    if (/\/agent-runs\/[^/]+\/checks$/.test(path)) {
      return route.fulfill({
        json: {
          available: true,
          url: "https://github.com/example/repo/pull/1",
          checks: [
            {
              name: "pytest",
              status: "completed",
              conclusion: "success",
              url: "https://github.com/example/repo/actions/1",
              started_at: "",
              completed_at: "",
            },
          ],
          note: "",
        },
      });
    }
    if (/\/agent-runs\/[^/]+\/diff$/.test(path)) {
      return route.fulfill({
        json: {
          run_id: "run-chat-1",
          status: "proposed",
          diff: "",
          files: [],
          iterations: 0,
          applied: false,
          note: "",
        },
      });
    }
    if (/\/agent-runs\/[^/]+\/tests$/.test(path)) {
      return route.fulfill({
        json: {
          run_id: "run-chat-1",
          status: "none",
          passed: false,
          language: "",
          exit_code: null,
          summary: {},
          stdout: "",
          stderr: "",
          duration_ms: 0,
          affected_tests: [],
          test_target: null,
        },
      });
    }
    if (path.endsWith("/index/jobs")) {
      return route.fulfill({ json: options.indexJobs ?? [] });
    }
    if (path.endsWith("/git/diff")) {
      const requestedPath = url.searchParams.get("path") || "app.py";
      return route.fulfill({
        json: {
          available: true,
          path: requestedPath,
          old_path: requestedPath,
          status: "M",
          original: "def main():\n    print('hello')\n\nmain()\n",
          modified: "def main():\n    print('hello world')\n\nmain()\n",
          binary: false,
          truncated: false,
          error: "",
          base: url.searchParams.get("base") || "HEAD",
        },
      });
    }
    if (path.endsWith("/messages")) {
      const match = path.match(/\/conversations\/([^/]+)\/messages$/);
      const id = match?.[1];
      return route.fulfill({
        json:
          (id && options.messagesByConversation?.[id]) ??
          options.messages ??
          [],
      });
    }
    if (path.endsWith("/conversations")) {
      return route.fulfill({ json: options.conversations ?? [] });
    }
    if (path.endsWith("/skills")) return route.fulfill({ json: options.skills ?? [] });
    if (path.endsWith("/mcp")) return route.fulfill({ json: [] });
    if (/\/worktrees\/open$/.test(path)) {
      return route.fulfill({
        json: {
          id: "ws-wt",
          name: "CodeHive · demo",
          root_path: "/tmp/managed/repo-demo",
          source_type: "local",
          git_url: null,
          git_branch: null,
          status: "ready",
          primary_language: "python",
          languages: ["python"],
          active_index_job_id: "job-wt",
          last_opened_at: null,
          created_at: new Date().toISOString(),
          updated_at: new Date().toISOString(),
          error_message: null,
        },
      });
    }
    if (path.endsWith("/worktrees")) {
      if (route.request().method() === "POST") {
        return route.fulfill({
          status: 201,
          json: {
            path: "/tmp/managed/repo-feature-x-abc123",
            branch: "codehive/feature-x-abc123",
            head: "abc123",
            name: "repo-feature-x-abc123",
            primary: false,
            detached: false,
            locked: false,
            bare: false,
            managed: true,
          },
        });
      }
      if (route.request().method() === "DELETE") {
        return route.fulfill({ status: 204, body: "" });
      }
      return route.fulfill({ json: options.worktrees ?? [] });
    }
    if (path.endsWith("/git")) {
      const base = url.searchParams.get("base") ?? "";
      const changes =
        base && options.gitBases?.[base]
          ? options.gitBases[base]
          : options.gitChanges ?? [];
      return route.fulfill({
        json: {
          available: true,
          branch: "main",
          changes,
          commits: [],
          error: "",
          base: base || "HEAD",
        },
      });
    }
    // Harness v2 H5：run 详情页会查询 trajectory 投影（docs/54/61）。返回空投影
    // envelope（state 合法为空），避免页面因缺该接口拿到 {} 后取值崩溃。
    if (/\/harness\/streams\/[^/]+\/projection\/trajectory$/.test(path)) {
      return route.fulfill({
        json: {
          stream_id: "run-chat-1",
          target: "trajectory",
          last_seq: 0,
          schema_version: 1,
          state: {
            run_id: "run-chat-1",
            status: null,
            nodes: {},
            settlement: null,
            last_seq: 0,
          },
        },
      });
    }
    if (path.endsWith("/map")) {
      return route.fulfill({
        json: {
          index_job_id: "job-1",
          available: true,
          stats: { files: 211, symbols: 1962, relations: 6961 },
          communities: [
            {
              id: 0,
              label: "backend.app",
              files: 119,
              symbols: 1045,
              examples: ["run_builtin", "prepare_chat", "get_workspace"],
            },
            {
              id: 1,
              label: "backend.tests",
              files: 57,
              symbols: 667,
              examples: ["conftest", "test_agent_citations"],
            },
          ],
          god_nodes: [
            {
              name: "run_builtin",
              qualified_name: "backend.app.agents.chat_tools.run_builtin",
              path: "backend/app/agents/chat_tools.py",
              kind: "function",
              line: 393,
              degree: 64,
            },
            {
              name: "prepare_chat",
              qualified_name: "backend.app.services.chat_service.prepare_chat",
              path: "backend/app/services/chat_service.py",
              kind: "function",
              line: 399,
              degree: 61,
            },
            {
              name: "get_workspace",
              qualified_name: "backend.app.services.workspace_service.get_workspace",
              path: "backend/app/services/workspace_service.py",
              kind: "function",
              line: 32,
              degree: 56,
            },
          ],
          entry_points: [
            {
              name: "overview",
              qualified_name: "backend.app.api.metrics.overview",
              path: "backend/app/api/metrics.py",
              kind: "function",
              line: 24,
              degree: 19,
              route: "/overview",
            },
            {
              name: "list_runs",
              qualified_name: "backend.app.api.agents.list_runs",
              path: "backend/app/api/agents.py",
              kind: "function",
              line: 83,
              degree: 12,
              route: "/workspaces/{workspace_id}/agent-runs",
            },
          ],
          cycles: [
            {
              files: [
                "backend/app/agents/change.py",
                "backend/app/agents/orchestrator.py",
                "backend/app/agents/change.py",
              ],
            },
          ],
        },
      });
    }
    return route.fulfill({ json: {} });
  });
}

test("renders the workbench and opens settings", async ({ page }) => {
  await mockApi(page);
  await page.goto("/w/ws-1/code");

  await expect(page.getByText("打开一个源文件")).toBeVisible();
  await page.getByRole("button", { name: "设置" }).click();

  const dialog = page.getByRole("dialog");
  await expect(dialog).toBeVisible();
  await expect(page.locator(".font-mono").first()).toHaveCSS(
    "font-variant-numeric",
    "tabular-nums",
  );
  await expect(page.locator(".panel").first()).toHaveCSS("border-radius", "12px");
  await expect(dialog.getByText("通用").first()).toBeVisible();

  // 左右两栏各自滚动：左侧导航与右侧内容各有自己的滚动容器，
  // 两者之间不再夹着一层共享滚动条（否则滚动内容会把导航一起带走）。
  const settingsNav = page.getByTestId("settings-nav");
  const settingsContent = page.getByTestId("settings-content");
  await expect(settingsNav).toHaveCSS("overflow-y", "auto");
  await expect(settingsContent).toHaveCSS("overflow-y", "auto");
  const sharedScroller = await settingsContent.evaluate((el) => {
    const dialog = el.closest('[role="dialog"]');
    let node = el.parentElement;
    while (node && node !== dialog) {
      const overflowY = getComputedStyle(node).overflowY;
      if (overflowY === "auto" || overflowY === "scroll") return node.className.toString();
      node = node.parentElement;
    }
    return null;
  });
  expect(sharedScroller).toBeNull();
  await settingsContent.evaluate((el) => {
    el.scrollTop = 400;
  });
  await expect.poll(() => settingsNav.evaluate((el) => el.scrollTop)).toBe(0);

  await dialog.getByRole("button", { name: "技能" }).click();
  await expect(dialog.getByText("新建技能")).toBeVisible();
  await expect(dialog.getByRole("button", { name: "关于" })).toHaveCount(0);
});

test("code map keeps long paths readable in a narrow editor area", async ({ page }) => {
  await mockApi(page);
  // 侧栏与 AI 面板都展开时，编辑区比窗口窄得多：布局应按内容区宽度收缩，
  // 而不是继续按窗口宽度切三栏（旧实现会挤到路径被省略号截断、整页横向滚动）。
  await page.setViewportSize({ width: 1180, height: 800 });
  await page.goto("/w/ws-1/map");

  await expect(page.getByText("核心符号").first()).toBeVisible();
  await expect(page.getByText("导入环").first()).toBeVisible();

  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - document.documentElement.clientWidth,
  );
  expect(overflow).toBeLessThanOrEqual(0);

  // 代码路径整段展示：不再被 text-overflow 省略号截断。
  await expect(page.getByText(/workspace_service\.py:32/).first()).toBeVisible();
  const clipped = await page.evaluate(() => {
    const clipped: string[] = [];
    document.querySelectorAll("main *").forEach((element) => {
      if (element.children.length) return;
      const text = (element.textContent ?? "").trim();
      if (!/\.py:\d+$/.test(text)) return;
      if (element.scrollWidth > element.clientWidth + 1) clipped.push(text);
    });
    return clipped;
  });
  expect(clipped).toEqual([]);
});

test("runs commands in the bottom terminal", async ({ page }) => {
  await mockApi(page);
  await page.goto("/w/ws-1/code");

  await page.getByTitle("显示 / 隐藏底部面板").click();
  await expect(page.getByText("终端")).toBeVisible();
  await expect(page.getByRole("button", { name: "本地" })).toBeVisible();
  await expect(page.getByText("PowerShell 7.6.9")).toBeVisible();
  await expect(page.getByRole("button", { name: "测试输出" })).toHaveCount(0);

  const input = page.getByTestId("console-input");
  await expect(input).toBeVisible();
  await input.fill("echo hello");
  await input.press("Enter");

  const output = page.getByTestId("console-output");
  await expect(output).toContainText("PS /tmp/codehive> echo hello");
  await expect(output).toContainText("hello from console");

  await page.getByRole("button", { name: "新建终端" }).click();
  await expect(page.getByRole("button", { name: "本地" })).toHaveCount(2);
});

test("opens the command palette and runs a command", async ({ page }) => {
  await mockApi(page);
  await page.goto("/w/ws-1/code");

  await page.keyboard.press("Control+Shift+P");
  const palette = page.getByPlaceholder("输入命令…");
  await expect(palette).toBeVisible();

  await palette.fill("新建");
  await page.keyboard.press("Enter");
  await expect(
    page.getByPlaceholder("描述你想要构建的内容，/ 调用指令，@ 文件或对话"),
  ).toBeVisible();

  await page.keyboard.press("Control+Shift+P");
  await page.getByPlaceholder("输入命令…").fill("设置");
  await page.keyboard.press("Enter");
  await expect(page.getByText("通用").first()).toBeVisible();
});

test("opens the command palette from the topbar", async ({ page }) => {
  await mockApi(page);
  await page.goto("/w/ws-1/code");

  await page.getByRole("button", { name: "搜索命令" }).click();
  await expect(page.getByPlaceholder("输入命令…")).toBeVisible();
});

test("switches the type scale from General settings and persists it", async ({ page }) => {
  await mockApi(page);
  await page.goto("/w/ws-1/code");
  await expect(page.locator("html")).toHaveAttribute("data-type-scale", "compact");

  await page.getByRole("button", { name: "设置" }).click();
  await page.getByRole("button", { name: "通用" }).click();
  await expect(page.getByText("字号", { exact: true })).toBeVisible();

  const standard = page.getByTestId("type-scale-option-standard");
  await expect(standard).toHaveAttribute("aria-pressed", "false");
  await standard.click();
  await expect(standard).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByTestId("type-scale-option-compact")).toHaveAttribute(
    "aria-pressed",
    "false",
  );
  await expect(page.locator("html")).toHaveAttribute("data-type-scale", "standard");
  expect(
    await page.evaluate(() => localStorage.getItem("codehive-type-scale")),
  ).toBe("standard");

  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-type-scale", "standard");
  await page.getByRole("button", { name: "设置" }).click();
  await page.getByRole("button", { name: "通用" }).click();
  await expect(page.getByTestId("type-scale-option-standard")).toHaveAttribute(
    "aria-pressed",
    "true",
  );
});

test("sets and persists the code font size from General settings", async ({ page }) => {
  await mockApi(page);
  await page.goto("/w/ws-1/code");
  await page.getByRole("button", { name: "设置" }).click();
  await page.getByRole("button", { name: "通用" }).click();

  const follow = page.getByTestId("code-font-follow");
  const slider = page.getByTestId("code-font-slider");
  await expect(follow).toBeChecked();
  await expect(slider).toBeDisabled();
  await expect(page.getByTestId("code-font-preview")).toHaveCSS("font-size", "12px");

  await follow.uncheck();
  await expect(slider).toBeEnabled();
  await slider.fill("14");
  await expect(page.getByTestId("code-font-preview")).toHaveCSS("font-size", "14px");
  expect(
    await page.evaluate(() => localStorage.getItem("codehive-code-font-size")),
  ).toBe("14");

  await page.reload();
  await page.getByRole("button", { name: "设置" }).click();
  await page.getByRole("button", { name: "通用" }).click();
  await expect(page.getByTestId("code-font-slider")).toHaveValue("14");
  await expect(page.getByTestId("code-font-follow")).not.toBeChecked();
  await expect(page.getByTestId("code-font-preview")).toHaveCSS("font-size", "14px");

  // 重新勾选「跟随界面字号」：清除本地覆盖，回到当前档位（compact → 12px）的预设值。
  await page.getByTestId("code-font-follow").check();
  await expect(page.getByTestId("code-font-preview")).toHaveCSS("font-size", "12px");
  expect(
    await page.evaluate(() => localStorage.getItem("codehive-code-font-size")),
  ).toBeNull();
});

test("toggles presentation mode and persists it", async ({ page }) => {
  await mockApi(page);
  await page.goto("/w/ws-1/code");

  const toggle = page.getByRole("button", { name: "演示模式" });
  await expect(toggle).toHaveAttribute("aria-pressed", "false");
  await toggle.click();
  await expect(page.locator("html")).toHaveAttribute("data-presentation", "true");
  await expect(toggle).toHaveAttribute("aria-pressed", "true");

  // 缩放后的布局仍能正常命中点击目标。
  await page.getByRole("button", { name: "显示 / 隐藏 AI 助手" }).click();
  await expect(page.getByPlaceholder("描述你想要构建的内容，/ 调用指令，@ 文件或对话")).toBeVisible();

  await page.reload();
  await expect(page.locator("html")).toHaveAttribute("data-presentation", "true");
  await expect(page.getByRole("button", { name: "演示模式" })).toHaveAttribute(
    "aria-pressed",
    "true",
  );

  await page.getByRole("button", { name: "演示模式" }).click();
  await expect(page.locator("html")).not.toHaveAttribute("data-presentation", "true");
});

test("shows the latest plan and workspace changes in the AI panel", async ({ page }) => {
  await mockApi(page, {
    conversations: [
      {
        id: "conv-1",
        title: "Plan demo",
        created_at: "2026-11-02T00:00:00Z",
        updated_at: "2026-11-02T00:00:00Z",
      },
    ],
    messages: [
      {
        id: "msg-1",
        role: "assistant",
        content: "Done",
        citations: [],
        steps: [
          {
            id: "step-1",
            tool: "run_subagent",
            status: "running",
            summary: "coder · 实现登录",
          },
        ],
        todos: [
          { content: "Read the entry point", status: "completed" },
          { content: "Trace the call chain", status: "in_progress" },
        ],
        created_at: "2026-11-02T00:00:00Z",
      },
    ],
    gitChanges: [{ status: "M", path: "src/app.ts" }],
  });
  await page.goto("/w/ws-1/code");
  await page.getByRole("button", { name: "显示 / 隐藏 AI 助手" }).click();
  await page.getByRole("button", { name: "会话记录" }).click();
  await page.getByRole("button", { name: /^Plan demo/ }).click();

  await expect(page.getByText("1/2")).toBeVisible();
  await expect(page.getByText("Trace the call chain")).toBeVisible();

  await page.getByRole("button", { name: "展开 / 收起计划" }).click();
  await expect(page.getByText("Read the entry point")).toBeVisible();

  await page.getByRole("button", { name: "状态" }).click();
  await expect(page.getByRole("button", { name: /工作区改动/ })).toBeVisible();
  await expect(page.getByText("app.ts")).toBeVisible();
  await expect(page.getByText("子代理")).toBeVisible();
  await expect(page.getByText("coder · 实现登录", { exact: true })).toBeVisible();
});

test("shows files changed during a turn and opens the diff", async ({ page }) => {
  const now = new Date().toISOString();
  await mockApi(page, {
    conversations: [
      { id: "conv-files", title: "Files demo", created_at: now, updated_at: now },
    ],
    messages: [
      {
        id: "msg-files",
        role: "assistant",
        content: "Updated the implementation",
        citations: [],
        steps: [],
        todos: [],
        changed_files: [
          { path: "app.py", status: "M" },
          { path: "docs/new.md", status: "??" },
        ],
        created_at: now,
      },
    ],
  });
  await page.goto("/w/ws-1/code");
  await page.getByRole("button", { name: "显示 / 隐藏 AI 助手" }).click();
  await page.getByRole("button", { name: "会话记录" }).click();
  await page.getByRole("button", { name: /^Files demo/ }).click();

  await expect(page.getByText("本轮改动")).toBeVisible();
  await expect(page.getByText("2 个文件变更")).toBeVisible();
  const chips = page.getByTestId("turn-changes");
  await expect(chips.getByRole("button", { name: /app\.py/ })).toBeVisible();
  await expect(chips.getByRole("button", { name: /docs\/new\.md/ })).toBeVisible();

  await chips.getByRole("button", { name: /app\.py/ }).click();
  await expect(page).toHaveURL(/\/code\?path=app\.py&diff=1/);
});

test("collapses and expands message step details", async ({ page }) => {
  const now = new Date().toISOString();
  await mockApi(page, {
    conversations: [
      { id: "conv-steps", title: "Steps demo", created_at: now, updated_at: now },
    ],
    messages: [
      {
        id: "msg-steps",
        role: "assistant",
        content: "Answer",
        citations: [],
        steps: [
          {
            id: "s1",
            tool: "read_file",
            status: "done",
            args: "path=app.py",
            summary: "read 12 lines",
          },
          {
            id: "s2",
            tool: "search_code",
            status: "error",
            args: "query=login",
            summary: "no matches",
          },
        ],
        todos: [],
        created_at: now,
      },
    ],
  });
  await page.goto("/w/ws-1/code");
  await page.getByRole("button", { name: "显示 / 隐藏 AI 助手" }).click();
  await page.getByRole("button", { name: "会话记录" }).click();
  await page.getByRole("button", { name: /^Steps demo/ }).click();

  const toggle = page.getByRole("button", { name: "展开 / 收起步骤" });
  await expect(toggle).toBeVisible();
  // 折叠头现在是「过程类型标签」而非步数：两步都是工具调用，故显示“已调用工具”。
  await expect(toggle).toContainText("已调用工具");
  await expect(page.getByText("path=app.py")).not.toBeVisible();

  await toggle.click();
  await expect(toggle).toHaveAttribute("aria-expanded", "true");
  await expect(page.getByText("path=app.py")).toBeVisible();
  await expect(page.getByText("no matches")).toBeVisible();
});

test("starts a change run from chat and links its patch files", async ({ page }) => {
  const now = new Date().toISOString();
  await mockApi(page, {
    conversations: [
      { id: "conv-run", title: "Implement the change", created_at: now, updated_at: now },
    ],
    messagesByConversation: {
      "conv-run": [
        {
          id: "run-msg-1",
          role: "assistant",
          content: "已提交变更运行：Implement the change",
          citations: [],
          steps: [],
          todos: [],
          changed_files: [
            { path: "app.py", status: "M" },
            { path: "app/new.py", status: "A" },
          ],
          agent_run_id: "run-chat-1",
          run_status: "running",
          created_at: now,
        },
      ],
    },
  });
  const posted = page.waitForRequest(
    (request) =>
      request.url().endsWith("/agent-runs") && request.method() === "POST",
  );
  await page.goto("/w/ws-1/code");
  await page.getByRole("button", { name: "显示 / 隐藏 AI 助手" }).click();
  const composer = page.getByPlaceholder("描述你想要构建的内容，/ 调用指令，@ 文件或对话");
  await composer.fill("Implement the change");
  await page
    .getByRole("button", { name: "用当前输入提交一个变更运行" })
    .click();

  const body = (await posted).postDataJSON();
  expect(body.task_type).toBe("change");
  expect(body.attach_conversation).toBe(true);

  await expect(
    page.getByText("已提交变更运行：Implement the change"),
  ).toBeVisible();
  await expect(page.getByText("智能体运行", { exact: true })).toBeVisible();
  await expect(page.getByRole("button", { name: "运行详情" })).toBeVisible();

  const chips = page.getByTestId("turn-changes");
  await expect(chips.getByRole("button", { name: /app\.py/ })).toBeVisible();
  await chips.getByRole("button", { name: /app\.py/ }).click();
  await expect(page).toHaveURL(/\/runs\/run-chat-1/);
  await expect(page.getByText("Spec 图")).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText("The change works")).toBeVisible({
    timeout: 15_000,
  });
  await expect(page.getByText("PR 草稿")).toBeVisible({ timeout: 15_000 });
  await expect(page.getByRole("button", { name: "创建 PR" })).toBeEnabled();
  await expect(page.getByText("CI 检查")).toBeVisible({ timeout: 15_000 });
  await expect(page.getByText("pytest", { exact: true })).toBeVisible();
});

test("shows attention items in the activity bar inbox", async ({ page }) => {
  const now = new Date().toISOString();
  await mockApi(page, {
    runs: [
      { id: "run-1", status: "waiting_approval", goal: "Apply the migration", created_at: now },
      { id: "run-2", status: "failed", goal: "Broken run", created_at: now },
    ],
    tests: [
      { id: "test-1", status: "failed", command: "pytest -q", created_at: now, summary: { failed: 2 } },
    ],
    indexJobs: [
      { id: "job-1", status: "failed", error_message: "Parser crashed", created_at: now },
    ],
  });
  await page.goto("/w/ws-1/code");

  const inbox = page.getByRole("button", { name: "待处理" });
  await expect(inbox).toBeVisible();
  await expect(inbox.getByText("4")).toBeVisible();

  await inbox.click();
  const dialog = page.getByRole("dialog", { name: "待处理" });
  await expect(dialog).toBeVisible();
  await expect(dialog.getByText("待审批运行")).toBeVisible();
  await expect(dialog.getByText("Apply the migration")).toBeVisible();
  await expect(dialog.getByText("运行失败")).toBeVisible();
  await expect(dialog.getByText("Broken run")).toBeVisible();
  await expect(dialog.getByText("测试失败")).toBeVisible();
  await expect(dialog.getByText("pytest -q")).toBeVisible();
  await expect(dialog.getByText("索引失败")).toBeVisible();
  await expect(dialog.getByText("Parser crashed")).toBeVisible();

  await page.keyboard.press("Escape");
  await expect(dialog).not.toBeVisible();
});

test("marks changed files in the file tree", async ({ page }) => {
  await mockApi(page, { gitChanges: [{ status: "M", path: "app.py" }] });
  await page.goto("/w/ws-1/code");

  await expect(page.getByRole("button", { name: "app.py M" })).toBeVisible();
});

test("enters and exits the focus review layout", async ({ page }) => {
  await mockApi(page, { gitChanges: [{ status: "M", path: "app.py" }] });
  await page.goto("/w/ws-1/code");
  await page.getByRole("button", { name: "显示 / 隐藏 AI 助手" }).click();

  const focus = page.getByRole("button", { name: "评审布局" });
  await expect(focus).toHaveAttribute("aria-pressed", "false");
  await focus.click();

  await expect(page.getByText("与 HEAD 对比")).toBeVisible();
  await expect(focus).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("button", { name: "app.py M" })).toHaveCount(0);

  await page.keyboard.press("Escape");
  await expect(focus).toHaveAttribute("aria-pressed", "false");
  await expect(page.getByRole("button", { name: "app.py M" })).toBeVisible();
});

test("shows SCM counts, tree mode and base comparison", async ({ page }) => {
  await mockApi(page, {
    gitChanges: [{ status: "M", path: "src/app.py", additions: 2, deletions: 1 }],
    gitBases: {
      "origin/HEAD": [
        { status: "A", path: "src/new.ts", additions: 5, deletions: 0 },
      ],
    },
  });
  await page.goto("/w/ws-1/code");
  await page.getByRole("button", { name: "源代码管理" }).click();
  const scm = page.getByRole("complementary").first();

  await expect(page.getByText("+2", { exact: true })).toBeVisible();
  await expect(page.getByText("-1", { exact: true })).toBeVisible();

  await page.getByRole("button", { name: "树" }).click();
  await expect(scm.getByText("src", { exact: true })).toBeVisible();
  await expect(scm.getByText("app.py", { exact: true })).toBeVisible();

  await page.getByLabel("对比基准").selectOption("origin/HEAD");
  await expect(scm.getByText("new.ts", { exact: true })).toBeVisible();
  await expect(page.getByText("+5", { exact: true })).toBeVisible();

  await scm.getByText("new.ts", { exact: true }).click();
  await expect(page).toHaveURL(/base=origin(%2F|\/)HEAD/i);
  await expect(page.getByText("与 origin/HEAD 对比")).toBeVisible();
});

test("lists and creates worktrees in SCM", async ({ page }) => {
  await mockApi(page, {
    worktrees: [
      {
        path: "/tmp/codehive-wt/demo",
        branch: "codehive/demo-abc123",
        head: "abc123",
        name: "demo",
        primary: false,
        detached: false,
        locked: false,
        bare: false,
        managed: true,
      },
      {
        path: "/tmp/codehive",
        branch: "main",
        head: "def456",
        name: "main",
        primary: true,
        detached: false,
        locked: false,
        bare: false,
        managed: false,
      },
    ],
  });
  const posted = page.waitForRequest(
    (request) =>
      request.url().endsWith("/worktrees") && request.method() === "POST",
  );
  await page.goto("/w/ws-1/code");
  await page.getByRole("button", { name: "源代码管理" }).click();
  const scm = page.getByRole("complementary").first();

  await expect(scm.getByText("codehive/demo-abc123")).toBeVisible();
  await expect(scm.getByText("主工作区")).toBeVisible();

  await page.getByRole("button", { name: "新建 worktree" }).click();
  await page.getByPlaceholder("worktree 名称").fill("feature-x");
  await page.getByRole("button", { name: "创建" }).click();

  const body = (await posted).postDataJSON();
  expect(body.name).toBe("feature-x");

  const opened = page.waitForRequest(
    (request) =>
      request.url().includes("/worktrees/open") && request.method() === "POST",
  );
  await page.getByText("codehive/demo-abc123").hover();
  await page.getByRole("button", { name: "打开为工作区" }).click();
  await opened;
  await expect(page).toHaveURL(/\/w\/ws-wt\/code/);
});

test("toggles inline diff and hidden unchanged lines", async ({ page }) => {
  await mockApi(page, { gitChanges: [{ status: "M", path: "app.py" }] });
  await page.goto("/w/ws-1/code?path=app.py&diff=1");

  const split = page.getByRole("button", { name: "并排" });
  const inline = page.getByRole("button", { name: "行内" });
  const hide = page.getByRole("button", { name: "折叠未改行" });

  await expect(split).toHaveAttribute("aria-pressed", "true");
  await expect(inline).toHaveAttribute("aria-pressed", "false");
  await expect(hide).toHaveAttribute("aria-pressed", "true");

  await inline.click();
  await expect(inline).toHaveAttribute("aria-pressed", "true");
  await expect(split).toHaveAttribute("aria-pressed", "false");

  await hide.click();
  const show = page.getByRole("button", { name: "展开未改行" });
  await expect(show).toHaveAttribute("aria-pressed", "false");
  await expect(show).toBeVisible();
});

test("inserts a diff selection into the AI composer", async ({ page }) => {
  await mockApi(page, { gitChanges: [{ status: "M", path: "app.py" }] });
  await page.goto("/w/ws-1/code?path=app.py&diff=1");
  await page.waitForFunction(() => Boolean((window as any).monaco));

  await page.evaluate(() => {
    const monaco = (window as any).monaco;
    const editor = monaco.editor
      .getEditors()
      .find((item: any) => item.getModel()?.getValue().includes("hello world"));
    if (!editor) throw new Error("modified editor not found");
    const model = editor.getModel();
    editor.setSelection(new monaco.Selection(2, 1, 2, model.getLineMaxColumn(2)));
  });

  const ask = page.getByRole("button", { name: "问 AI" });
  await expect(ask).toBeVisible();
  await ask.click();

  const composer = page.getByPlaceholder("描述你想要构建的内容，/ 调用指令，@ 文件或对话");
  await expect(composer).toBeVisible();
  await expect(composer).toHaveValue(/app\.py:2/);
  await expect(composer).toHaveValue(/print\('hello world'\)/);
});

test("adds a diff comment and sends it to chat", async ({ page }) => {
  await mockApi(page, { gitChanges: [{ status: "M", path: "app.py" }] });
  await page.goto("/w/ws-1/code?path=app.py&diff=1");
  await page.waitForFunction(() => Boolean((window as any).monaco));

  await page.evaluate(() => {
    const monaco = (window as any).monaco;
    const editor = monaco.editor
      .getEditors()
      .find((item: any) => item.getModel()?.getValue().includes("hello world"));
    if (!editor) throw new Error("modified editor not found");
    const model = editor.getModel();
    editor.setSelection(new monaco.Selection(2, 1, 2, model.getLineMaxColumn(2)));
  });

  await page.getByRole("button", { name: "评论", exact: true }).click();
  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("添加 Diff 评论")).toBeVisible();
  await dialog.getByPlaceholder("写下你的问题或建议…").fill("这行改动需要补测试");
  await dialog.getByRole("button", { name: "保存" }).click();

  const commentsButton = page.getByRole("button", { name: "Diff 评论" });
  await expect(commentsButton).toBeVisible();
  await commentsButton.click();
  await expect(page.getByText("这行改动需要补测试")).toBeVisible();

  await page.getByRole("button", { name: "发送到会话", exact: true }).click();
  const composer = page.getByPlaceholder("描述你想要构建的内容，/ 调用指令，@ 文件或对话");
  await expect(composer).toBeVisible();
  await expect(composer).toHaveValue(/这行改动需要补测试/);
  await expect(composer).toHaveValue(/print\('hello world'\)/);
});

test("switches conversation tabs and keeps drafts", async ({ page }) => {
  const now = new Date().toISOString();
  await mockApi(page, {
    conversations: [
      { id: "conv-1", title: "First task", created_at: now, updated_at: now },
      { id: "conv-2", title: "Second task", created_at: now, updated_at: now },
    ],
    messagesByConversation: {
      "conv-1": [
        {
          id: "m1",
          role: "assistant",
          content: "First answer",
          citations: [],
          steps: [],
          todos: [],
          created_at: now,
        },
      ],
      "conv-2": [
        {
          id: "m2",
          role: "assistant",
          content: "Second answer",
          citations: [],
          steps: [],
          todos: [],
          created_at: now,
        },
      ],
    },
  });
  await page.goto("/w/ws-1/code");
  await page.getByRole("button", { name: "显示 / 隐藏 AI 助手" }).click();
  const composer = page.getByPlaceholder("描述你想要构建的内容，/ 调用指令，@ 文件或对话");

  await page.getByRole("button", { name: "会话记录" }).click();
  await page.getByRole("button", { name: /^First task/ }).click();
  await expect(page.getByText("First answer")).toBeVisible();
  await composer.fill("draft one");

  await page.getByRole("button", { name: "会话记录" }).click();
  await page.getByRole("button", { name: /^Second task/ }).click();
  await expect(page.getByText("Second answer")).toBeVisible();
  await composer.fill("draft two");

  await page.getByRole("button", { name: "First task" }).click();
  await expect(page.getByText("First answer")).toBeVisible();
  await expect(composer).toHaveValue("draft one");

  await page.getByRole("button", { name: "Second task" }).click();
  await expect(composer).toHaveValue("draft two");

  await page.getByRole("button", { name: "关闭标签" }).last().click();
  await expect(page.getByRole("button", { name: "Second task" })).not.toBeVisible();
});

test("queues a message while an answer is streaming", async ({ page }) => {
  await mockApi(page);
  const calls: string[] = [];
  await page.route("**/api/workspaces/ws-1/chat/stream", async (route) => {
    const body = route.request().postDataJSON() as { message: string };
    calls.push(body.message);
    if (calls.length === 1) {
      await new Promise((resolve) => setTimeout(resolve, 2000));
    }
    const messageId = `m${calls.length}`;
    await route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: [
        "event: meta",
        `data: {"conversation_id":"conv-queue","message_id":"${messageId}","injection_warnings":[]}`,
        "",
        "event: delta",
        `data: {"text":"Answer ${calls.length}"}`,
        "",
        "event: done",
        `data: {"conversation_id":"conv-queue","message_id":"${messageId}","citations":[],"content":"Answer ${calls.length}"}`,
        "",
      ].join("\n"),
    });
  });
  await page.goto("/w/ws-1/code");
  await page.getByRole("button", { name: "显示 / 隐藏 AI 助手" }).click();
  const composer = page.locator(".ai-panel textarea");
  await composer.fill("first question");
  await composer.press("Enter");

  await expect(page.getByRole("button", { name: "排队" })).toBeVisible();
  await expect(composer).toBeEnabled();
  await composer.fill("second question");
  await composer.press("Enter");

  const queued = page.getByTestId("queued-message");
  await expect(queued).toHaveCount(1);
  await expect(queued).toContainText("second question");
  await expect.poll(() => calls.length).toBe(2);
  expect(calls).toEqual(["first question", "second question"]);
  await expect(queued).toHaveCount(0);
});

test("interjects a message while an answer is streaming", async ({ page }) => {
  const now = new Date().toISOString();
  await mockApi(page, {
    conversations: [
      { id: "conv-interject", title: "Interject demo", created_at: now, updated_at: now },
    ],
    messagesByConversation: { "conv-interject": [] },
  });
  let interjectBody: { conversation_id: string; message: string } | null = null;
  await page.route("**/api/workspaces/ws-1/chat/interject", async (route) => {
    interjectBody = route.request().postDataJSON() as {
      conversation_id: string;
      message: string;
    };
    await route.fulfill({ json: { ok: true, message_id: "interject-1" } });
  });
  await page.route("**/api/workspaces/ws-1/chat/stream", async (route) => {
    await new Promise((resolve) => setTimeout(resolve, 1500));
    await route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: [
        "event: meta",
        'data: {"conversation_id":"conv-interject","message_id":"m1","injection_warnings":[]}',
        "",
        "event: delta",
        'data: {"text":"Answer"}',
        "",
        "event: done",
        'data: {"conversation_id":"conv-interject","message_id":"m1","citations":[],"content":"Answer"}',
        "",
      ].join("\n"),
    });
  });
  await page.goto("/w/ws-1/code");
  await page.getByRole("button", { name: "显示 / 隐藏 AI 助手" }).click();
  await page.getByRole("button", { name: "会话记录" }).click();
  await page.getByRole("button", { name: /^Interject demo/ }).click();

  const composer = page.locator(".ai-panel textarea");
  await composer.fill("first question");
  await composer.press("Enter");

  const interject = page.getByRole("button", { name: "插话" });
  await composer.fill("look at app.py");
  await expect(interject).toBeEnabled();
  await composer.press("Control+Enter");

  await expect.poll(() => interjectBody?.message).toBe("look at app.py");
  expect(interjectBody?.conversation_id).toBe("conv-interject");
  const userCards = page.getByTestId("user-message");
  await expect(userCards).toHaveCount(2);
  await expect(userCards.last()).toContainText("look at app.py");
  await expect(page.getByTestId("queued-message")).toHaveCount(0);
});

test("keeps a queued message across a reload", async ({ page }) => {
  await mockApi(page);
  const calls: string[] = [];
  await page.route("**/api/workspaces/ws-1/chat/stream", async (route) => {
    const body = route.request().postDataJSON() as { message: string };
    calls.push(body.message);
    if (calls.length === 1) {
      await new Promise((resolve) => setTimeout(resolve, 4000));
    }
    const messageId = `q${calls.length}`;
    await route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: [
        "event: meta",
        `data: {"conversation_id":"conv-queue","message_id":"${messageId}","injection_warnings":[]}`,
        "",
        "event: delta",
        `data: {"text":"Answer ${calls.length}"}`,
        "",
        "event: done",
        `data: {"conversation_id":"conv-queue","message_id":"${messageId}","citations":[],"content":"Answer ${calls.length}"}`,
        "",
      ].join("\n"),
    });
  });
  await page.goto("/w/ws-1/code");
  await page.getByRole("button", { name: "显示 / 隐藏 AI 助手" }).click();
  const composer = page.locator(".ai-panel textarea");
  await composer.fill("persisted first");
  await composer.press("Enter");
  await expect(page.getByRole("button", { name: "排队" })).toBeVisible();
  await composer.fill("persisted second");
  await composer.press("Enter");
  await expect(page.getByTestId("queued-message")).toContainText(
    "persisted second",
  );

  await page.reload();
  await expect
    .poll(() => calls.includes("persisted second"), { timeout: 15_000 })
    .toBe(true);
});

test("starts a run in a worktree", async ({ page }) => {
  await mockApi(page, {
    worktrees: [
      {
        path: "/tmp/codehive-wt/demo",
        branch: "codehive/demo-abc123",
        head: "abc123",
        name: "demo",
        primary: false,
        detached: false,
        locked: false,
        bare: false,
        managed: true,
      },
    ],
  });
  const opened = page.waitForRequest(
    (request) =>
      request.url().includes("/worktrees/open") && request.method() === "POST",
  );
  const created = page.waitForRequest(
    (request) =>
      request.url().endsWith("/workspaces/ws-wt/agent-runs") &&
      request.method() === "POST",
  );
  await page.goto("/w/ws-1/runs");
  await page.getByRole("button", { name: "新建运行" }).click();
  const dialog = page.getByRole("dialog");
  await dialog
    .getByPlaceholder(/分析订单创建流程/)
    .fill("Worktree task");
  await expect(dialog.locator("select option")).toHaveCount(2);
  await dialog.locator("select").selectOption({ index: 1 });
  await dialog.getByRole("button", { name: "发起运行" }).click();

  await opened;
  await created;
  await expect(page).toHaveURL(/\/w\/ws-wt\/runs\//);
});

test("renders a question inline and records the answer", async ({ page }) => {
  await mockApi(page);
  await page.route("**/api/workspaces/ws-1/chat/stream", (route) =>
    route.fulfill({
      status: 200,
      contentType: "text/event-stream",
      body: [
        "event: meta",
        'data: {"conversation_id":"conv-1","message_id":"tmp-1","injection_warnings":[]}',
        "",
        "event: question",
        'data: {"id":"int-1","question":"Which file should I change?","options":["a.py","b.py"],"allow_free_text":true}',
        "",
      ].join("\n"),
    }),
  );
  await page.goto("/w/ws-1/code");
  await page.getByRole("button", { name: "显示 / 隐藏 AI 助手" }).click();

  const composer = page.getByPlaceholder("描述你想要构建的内容，/ 调用指令，@ 文件或对话");
  await composer.fill("Please change something");
  await composer.press("Enter");

  const userCard = page.getByTestId("user-message");
  await expect(userCard).toBeVisible();
  await expect(userCard.getByText("你", { exact: true })).toBeVisible();
  await expect(userCard.getByText("Please change something")).toBeVisible();

  await expect(page.getByText("Which file should I change?")).toBeVisible();
  await page.getByRole("button", { name: "a.py" }).click();

  // 已作答的内联提问会从页面移除（MessageList.tsx 注释：给出选择后应消失），
  // 但答案仍会写入 chatInteractions store 并持久化。
  await expect(page.getByText("Which file should I change?")).toHaveCount(0);
  await expect(page.locator(".absolute.inset-0.z-30")).toHaveCount(0);
  const storedInteractions = await page.evaluate(() =>
    localStorage.getItem("codehive-chat-interactions"),
  );
  expect(storedInteractions).toContain("int-1");
  expect(storedInteractions).toContain("a.py");
});

test("opens a read-only doc preview with source toggle", async ({ page }) => {
  const docsRoot = {
    name: "codehive",
    path: "",
    type: "dir",
    language: null,
    size_bytes: 0,
    children: [
      { name: "AGENT.md", path: "AGENT.md", type: "file", language: "markdown", size_bytes: 20, children: null },
      { name: "README.md", path: "README.md", type: "file", language: "markdown", size_bytes: 20, children: null },
      { name: "docs", path: "docs", type: "dir", language: null, size_bytes: 0, children: null },
      { name: ".codehive", path: ".codehive", type: "dir", language: null, size_bytes: 0, children: null },
    ],
  };
  const docsTree = {
    name: "docs",
    path: "docs",
    type: "dir",
    language: null,
    size_bytes: 0,
    children: [
      { name: "01-product.md", path: "docs/01-product.md", type: "file", language: "markdown", size_bytes: 20, children: null },
    ],
  };
  const codehiveTree = {
    name: ".codehive",
    path: ".codehive",
    type: "dir",
    language: null,
    size_bytes: 0,
    children: [
      { name: "AGENT.md", path: ".codehive/AGENT.md", type: "file", language: "markdown", size_bytes: 20, children: null },
      { name: "memory.md", path: ".codehive/memory.md", type: "file", language: "markdown", size_bytes: 20, children: null },
    ],
  };
  await mockApi(page, {
    trees: { "": docsRoot, docs: docsTree, ".codehive": codehiveTree },
    fileContent: "# AGENT\n\nProject rules.",
  });
  await page.goto("/w/ws-1/code");
  await page.getByRole("button", { name: "文档" }).click();

  await expect(page.getByText("01-product.md", { exact: true })).toBeVisible();
  await page.getByText("AGENT.md", { exact: true }).first().click();

  await expect(page.getByText("Project rules.")).toBeVisible();
  await expect(page.getByRole("button", { name: "预览" })).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByText("进入上下文").last()).toBeVisible();

  await page.getByRole("button", { name: "源码" }).click();
  await expect(page.getByRole("button", { name: "源码" })).toHaveAttribute("aria-pressed", "true");
  await expect(page.getByRole("button", { name: "预览" })).toHaveAttribute("aria-pressed", "false");
  await expect(page.locator(".monaco-editor").first()).toBeVisible();
});

test("opens the AI panel and session history", async ({ page }) => {
  await mockApi(page);
  await page.goto("/w/ws-1/code");

  await page.getByRole("button", { name: "显示 / 隐藏 AI 助手" }).click();
  await expect(page.getByPlaceholder("描述你想要构建的内容，/ 调用指令，@ 文件或对话")).toBeVisible();
  await expect(page.getByText("推荐问题")).toBeVisible();
  await expect(
    page.getByRole("complementary", { name: "AI 助手" }).getByText("CodeHive").first(),
  ).toBeVisible();
  await expect(
    page.getByRole("complementary", { name: "AI 助手" }).getByText("test-model"),
  ).toBeVisible();

  await page.getByRole("button", { name: "会话记录" }).click();
  await expect(page.getByPlaceholder("搜索会话…")).toBeVisible();
});

test("closes the skill menu when clicking outside", async ({ page }) => {
  // bdc11fb 起「智能体」独立按钮已被「+」添加菜单取代，斜杠/加号共用同一命令
  // 菜单（6bbf652）；技能分组「智能体」由工作区技能列表填充。这里注入一个技能
  // 以覆盖「打开技能菜单 → 点击外部收起」的行为。
  await mockApi(page, {
    skills: [{ name: "review", description: "审查改动" }],
  });
  await page.goto("/w/ws-1/code");
  await page.getByRole("button", { name: "显示 / 隐藏 AI 助手" }).click();

  const composer = page.getByPlaceholder("描述你想要构建的内容，/ 调用指令，@ 文件或对话");
  await composer.click();
  // 输入「/」打开命令菜单，技能分组「智能体」列出该技能。
  await composer.fill("/");
  await expect(page.getByText("智能体", { exact: true })).toBeVisible();
  await expect(page.getByText("review", { exact: true })).toBeVisible();

  // 点击输入框（菜单之外）收起菜单。
  await composer.click();
  await expect(page.getByText("review", { exact: true })).toHaveCount(0);
});

test("requires confirmation before enabling full access", async ({ page }) => {
  await mockApi(page);
  await page.goto("/w/ws-1/code");
  await page.getByRole("button", { name: "显示 / 隐藏 AI 助手" }).click();

  await page.getByRole("button", { name: "访问权限" }).click();
  await expect(page.getByText("帮我批准")).toBeVisible();
  await page.getByRole("menuitemradio", { name: /完全访问/ }).click();

  const dialog = page.getByRole("dialog");
  await expect(dialog.getByText("要开启完全访问权限吗？")).toBeVisible();
  await dialog.getByRole("button", { name: "取消" }).click();
  await expect(page.getByRole("button", { name: "访问权限" })).toContainText("请求批准");

  await page.getByRole("button", { name: "访问权限" }).click();
  await page.getByRole("menuitemradio", { name: /完全访问/ }).click();
  await page.getByRole("dialog").getByRole("button", { name: "确认" }).click();
  await expect(page.getByRole("button", { name: "访问权限" })).toContainText("完全访问");
});
