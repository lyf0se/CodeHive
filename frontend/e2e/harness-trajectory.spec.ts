import { expect, test, type Page } from "@playwright/test";

/**
 * Harness v2 H5 e2e（docs/63）：纯 Trajectory 投影查看页（RunDetailPage）的
 * 空态 / 终态 / 失败态 / 降级 / 断线重连 / 刷新恢复与零 /agent-runs 死请求验证。
 *
 * 全 mock 后端：本 spec 只拦截 `**\/api/**`，不连真实后端与数据库。
 */

const WORKSPACE_ID = "ws-1";
const RUN_ID = "run-1";

const workspace = {
  id: WORKSPACE_ID,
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
    {
      name: "app.py",
      path: "app.py",
      type: "file",
      language: "python",
      size_bytes: 10,
      children: null,
    },
  ],
};

/** projection 端点 mock 的形态：正常 JSON / HTTP 错误降级。 */
type ProjectionMock =
  | { kind: "json"; body: unknown }
  | { kind: "error"; status: number; detail?: string };

const emptyProjection = {
  stream_id: RUN_ID,
  target: "trajectory",
  last_seq: 0,
  schema_version: 1,
  state: {
    run_id: null,
    status: null,
    nodes: {},
    settlement: null,
    last_seq: 0,
  },
};

const runningProjection = {
  stream_id: RUN_ID,
  target: "trajectory",
  last_seq: 4,
  schema_version: 1,
  state: {
    run_id: RUN_ID,
    status: "running",
    nodes: {
      "node-plan": { status: "running", attempts: 1, finished_seq: null, error: null },
    },
    settlement: null,
    last_seq: 4,
  },
};

const completedProjection = {
  stream_id: RUN_ID,
  target: "trajectory",
  last_seq: 9,
  schema_version: 1,
  state: {
    run_id: RUN_ID,
    status: "completed",
    nodes: {
      "node-plan": { status: "completed", attempts: 1, finished_seq: 3, error: null },
      "node-implement": { status: "completed", attempts: 2, finished_seq: 8, error: null },
    },
    settlement: { status: "completed", reason: "all nodes done", _seq: 9 },
    last_seq: 9,
  },
};

const failedProjection = {
  stream_id: RUN_ID,
  target: "trajectory",
  last_seq: 12,
  schema_version: 1,
  state: {
    run_id: RUN_ID,
    status: "failed",
    nodes: {
      "node-implement": {
        status: "failed",
        attempts: 3,
        finished_seq: 12,
        error: "RuntimeError: boom: node failed",
      },
    },
    settlement: { status: "failed", reason: "node error", _seq: 12 },
    last_seq: 12,
  },
};

/**
 * 全 mock 后端：AppShell（workspaces / git / tree / conversations / tests / index）
 * 与 RunDetailPage（仅 `/harness/streams/{id}/projection/trajectory`）的请求由本函数应答。
 */
async function mockBackend(
  page: Page,
  options: {
    projection: ProjectionMock;
    projectionSequence?: ProjectionMock[];
    hits?: Record<string, number>;
    legacyRunPaths?: string[];
  } = {
    projection: { kind: "json", body: emptyProjection },
  },
) {
  const bump = (key: string) => {
    if (options.hits) options.hits[key] = (options.hits[key] ?? 0) + 1;
    return options.hits?.[key] ?? 1;
  };

  await page.route("**/api/**", async (route) => {
    const url = new URL(route.request().url());
    const path = url.pathname;

    if (path.includes("/agent-runs")) {
      options.legacyRunPaths?.push(path);
      return route.fulfill({ status: 404, json: { detail: "Not Found" } });
    }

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

    // Harness v2 H5：trajectory 投影端点（本 spec 的核心被测面）。
    if (path.includes("/projection/trajectory")) {
      const attempt = bump("projection");
      const mock = options.projectionSequence
        ? options.projectionSequence[
            Math.min(attempt - 1, options.projectionSequence.length - 1)
          ]
        : options.projection;
      if (mock.kind === "error") {
        return route.fulfill({
          status: mock.status,
          json: { detail: mock.detail ?? "internal server error" },
        });
      }
      return route.fulfill({ json: mock.body });
    }

    if (path.endsWith("/tree")) return route.fulfill({ json: tree });
    if (path.endsWith("/tests")) return route.fulfill({ json: [] });
    if (path.endsWith("/index/jobs")) return route.fulfill({ json: [] });
    if (path.endsWith("/git")) {
      return route.fulfill({
        json: { available: true, branch: "main", changes: [], commits: [], error: "", base: "HEAD" },
      });
    }
    if (path.endsWith("/messages")) return route.fulfill({ json: [] });
    if (path.endsWith("/conversations")) return route.fulfill({ json: [] });
    if (path.endsWith("/skills")) return route.fulfill({ json: [] });
    if (path.endsWith("/mcp")) return route.fulfill({ json: [] });
    if (path.endsWith("/worktrees")) return route.fulfill({ json: [] });

    return route.fulfill({ json: {} });
  });
}

/** 收集 console error / 未捕获异常（过滤静态资源 404 噪声）。 */
function collectErrors(page: Page) {
  const errors: string[] = [];
  page.on("console", (message) => {
    if (message.type() === "error") errors.push(message.text());
  });
  page.on("pageerror", (error) => errors.push(`pageerror: ${error.message}`));
  return () =>
    errors.filter((text) => !/favicon|Failed to load resource/i.test(text));
}

test.describe("Harness v2 H5 TrajectoryPanel（全 mock，零 /agent-runs）", () => {
  test("空态：projection 返回空 state 时显示「暂无事件」且无 console error", async ({ page }) => {
    const readErrors = collectErrors(page);
    await mockBackend(page, { projection: { kind: "json", body: emptyProjection } });
    await page.goto(`/w/${WORKSPACE_ID}/runs/${RUN_ID}`);

    const panel = page.getByTestId("trajectory-panel");
    await expect(panel).toBeVisible();
    await expect(panel.getByText(/Harness v2 轨迹/)).toBeVisible();
    await expect(panel.getByText(/暂无事件/)).toBeVisible();
    await expect(panel.getByText(/last_seq 0/)).toBeVisible();

    expect(readErrors()).toEqual([]);
  });

  test("终态：completed + 2 个节点渲染 status 徽章与 node 行", async ({ page }) => {
    await mockBackend(page, {
      projection: { kind: "json", body: completedProjection },
    });
    await page.goto(`/w/${WORKSPACE_ID}/runs/${RUN_ID}`);

    const panel = page.getByTestId("trajectory-panel");
    await expect(panel).toBeVisible();
    await expect(panel.getByText(/last_seq 9/)).toBeVisible();

    await expect(panel.getByText("completed", { exact: true }).first()).toBeVisible();
    await expect(panel.getByRole("row", { name: /node-plan/ })).toContainText("completed");
    await expect(panel.getByRole("row", { name: /node-implement/ })).toContainText("completed");
    await expect(panel.getByRole("columnheader", { name: "node_id" })).toBeVisible();
    await expect(panel.getByRole("columnheader", { name: "error" })).toBeVisible();
  });

  test("失败态：failed + node error 文本可见", async ({ page }) => {
    await mockBackend(page, {
      projection: { kind: "json", body: failedProjection },
    });
    await page.goto(`/w/${WORKSPACE_ID}/runs/${RUN_ID}`);

    const panel = page.getByTestId("trajectory-panel");
    await expect(panel).toBeVisible();
    await expect(panel.getByText("failed", { exact: true }).first()).toBeVisible();
    await expect(panel.getByRole("row", { name: /node-implement/ })).toContainText("failed");
    await expect(panel.getByText("RuntimeError: boom: node failed")).toBeVisible();
  });

  test("接口 500 降级：projection 500 时不白屏，头部与轨迹容器仍渲染", async ({ page }) => {
    await mockBackend(page, {
      projection: { kind: "error", status: 500, detail: "database exploded" },
    });
    await page.goto(`/w/${WORKSPACE_ID}/runs/${RUN_ID}`);

    await expect(page.getByRole("heading", { name: "运行轨迹" })).toBeVisible();

    const panel = page.getByTestId("trajectory-panel");
    await expect(panel).toBeVisible();
    await expect(panel.getByText(/Harness v2 轨迹/)).toBeVisible();
    await expect(panel.getByText(/暂无事件/)).toBeVisible();
  });

  test("断线重连：projection 首次 503、自动重试后恢复为正常渲染且无未捕获 console error", async ({
    page,
  }) => {
    const readErrors = collectErrors(page);
    const hits: Record<string, number> = {};
    await mockBackend(page, {
      projection: { kind: "json", body: completedProjection },
      projectionSequence: [
        { kind: "error", status: 503, detail: "projection temporarily unavailable" },
        { kind: "json", body: completedProjection },
      ],
      hits,
    });
    await page.goto(`/w/${WORKSPACE_ID}/runs/${RUN_ID}`);

    const panel = page.getByTestId("trajectory-panel");
    await expect(panel).toBeVisible();
    await expect(panel.getByText(/last_seq 9/)).toBeVisible();
    await expect(panel.getByRole("row", { name: /node-implement/ })).toContainText("completed");

    expect(hits.projection ?? 0).toBeGreaterThanOrEqual(2);
    expect(readErrors()).toEqual([]);
  });

  test("刷新恢复：page.reload() 后重新请求 trajectory 投影并按最新状态重建", async ({ page }) => {
    const readErrors = collectErrors(page);
    const hits: Record<string, number> = {};
    const projection = { kind: "json" as const, body: runningProjection };

    await mockBackend(page, { projection, hits });
    await page.goto(`/w/${WORKSPACE_ID}/runs/${RUN_ID}`);

    const badge = page.getByTestId("run-status-badge");
    await expect(badge.getByText("running")).toBeVisible();
    await expect(page.getByRole("row", { name: /node-plan/ })).toContainText("running");

    const beforeReload = hits.projection ?? 0;
    projection.body = completedProjection;
    await page.reload();

    await expect(badge.getByText("completed")).toBeVisible();
    await expect(page.getByRole("row", { name: /node-implement/ })).toContainText("completed");
    await expect.poll(() => hits.projection ?? 0).toBeGreaterThan(beforeReload);
    expect(readErrors()).toEqual([]);
  });

  test("零 404 请求：打开工作台、待处理收件箱、命令面板与轨迹页均不发起 /agent-runs 请求", async ({
    page,
  }) => {
    const legacyRunPaths: string[] = [];
    const readErrors = collectErrors(page);
    await mockBackend(page, {
      projection: { kind: "json", body: completedProjection },
      legacyRunPaths,
    });

    await page.goto(`/w/${WORKSPACE_ID}/runs`);
    await expect(page).toHaveURL(new RegExp(`/w/${WORKSPACE_ID}/code$`));

    await page.getByRole("button", { name: "待处理" }).click();
    await expect(page.getByRole("dialog", { name: "待处理" })).toBeVisible();
    await page.keyboard.press("Escape");

    await page.keyboard.press("Control+Shift+P");
    await expect(page.getByPlaceholder("输入命令…")).toBeVisible();
    await page.keyboard.press("Escape");

    await page.goto(`/w/${WORKSPACE_ID}/runs/${RUN_ID}`);
    await expect(page.getByTestId("trajectory-panel")).toBeVisible();

    expect(legacyRunPaths).toEqual([]);
    expect(readErrors()).toEqual([]);
  });
});
