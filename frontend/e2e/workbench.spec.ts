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
    gitChanges?: unknown[];
    runs?: unknown[];
    tests?: unknown[];
    indexJobs?: unknown[];
  } = {},
) {
  await page.route("**/api/**", async (route) => {
    const path = new URL(route.request().url()).pathname;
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
    if (path.endsWith("/tree")) return route.fulfill({ json: tree });
    if (path.endsWith("/agent-runs")) {
      return route.fulfill({ json: options.runs ?? [] });
    }
    if (path.endsWith("/tests")) {
      return route.fulfill({ json: options.tests ?? [] });
    }
    if (path.endsWith("/index/jobs")) {
      return route.fulfill({ json: options.indexJobs ?? [] });
    }
    if (path.endsWith("/git/diff")) {
      return route.fulfill({
        json: {
          available: true,
          path: "app.py",
          old_path: "app.py",
          status: "M",
          original: "def main():\n    print('hello')\n\nmain()\n",
          modified: "def main():\n    print('hello world')\n\nmain()\n",
          binary: false,
          truncated: false,
          error: "",
        },
      });
    }
    if (path.endsWith("/messages")) {
      return route.fulfill({ json: options.messages ?? [] });
    }
    if (path.endsWith("/conversations")) {
      return route.fulfill({ json: options.conversations ?? [] });
    }
    if (path.endsWith("/skills")) return route.fulfill({ json: [] });
    if (path.endsWith("/git")) {
      return route.fulfill({
        json: {
          available: true,
          branch: "main",
          changes: options.gitChanges ?? [],
          commits: [],
          error: "",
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
  await expect(dialog.getByText("通用").first()).toBeVisible();
  await dialog.getByRole("button", { name: "技能" }).click();
  await expect(dialog.getByText("新建技能")).toBeVisible();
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
  await expect(page.getByPlaceholder("询问实现细节、调用链、影响面…")).toBeVisible();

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
        steps: [],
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
  await page.getByText("Plan demo").click();

  await expect(page.getByText("1/2")).toBeVisible();
  await expect(page.getByText("Trace the call chain")).toBeVisible();
  await expect(page.getByText("app.ts")).toBeVisible();

  await page.getByRole("button", { name: "展开 / 收起计划" }).click();
  await expect(page.getByText("Read the entry point")).toBeVisible();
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

  const composer = page.getByPlaceholder("询问实现细节、调用链、影响面…");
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
  await page.screenshot({ path: "test-results/comment-modal.png" });
  await dialog.getByRole("button", { name: "保存" }).click();

  const commentsButton = page.getByRole("button", { name: "Diff 评论" });
  await expect(commentsButton).toBeVisible();
  await commentsButton.click();
  await expect(page.getByText("这行改动需要补测试")).toBeVisible();
  await page.screenshot({ path: "test-results/comment-drawer.png" });

  await page.getByRole("button", { name: "发送到会话", exact: true }).click();
  const composer = page.getByPlaceholder("询问实现细节、调用链、影响面…");
  await expect(composer).toBeVisible();
  await expect(composer).toHaveValue(/这行改动需要补测试/);
  await expect(composer).toHaveValue(/print\('hello world'\)/);
});

test("opens the AI panel and session history", async ({ page }) => {
  await mockApi(page);
  await page.goto("/w/ws-1/code");

  await page.getByRole("button", { name: "显示 / 隐藏 AI 助手" }).click();
  await expect(page.getByPlaceholder("询问实现细节、调用链、影响面…")).toBeVisible();
  await expect(page.getByText("询问 CodeHive")).toBeVisible();
  await expect(
    page.getByRole("complementary", { name: "AI 助手" }).getByText("test-model"),
  ).toBeVisible();

  await page.getByRole("button", { name: "会话记录" }).click();
  await expect(page.getByPlaceholder("搜索会话…")).toBeVisible();
});
