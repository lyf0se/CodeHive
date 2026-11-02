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
async function mockApi(page: Page) {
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
    if (path.endsWith("/index/jobs")) return route.fulfill({ json: [] });
    if (path.endsWith("/conversations")) return route.fulfill({ json: [] });
    if (path.endsWith("/skills")) return route.fulfill({ json: [] });
    if (path.endsWith("/git")) {
      return route.fulfill({
        json: { available: true, branch: "main", changes: [], commits: [], error: "" },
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
