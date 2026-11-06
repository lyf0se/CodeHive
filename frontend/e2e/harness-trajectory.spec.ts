import { expect, test, type Page } from "@playwright/test";

/**
 * Harness v2 H5 第五刀 e2e（docs/63）：TrajectoryPanel 断线/空态/终态渲染。
 *
 * 全 mock 后端：本 spec 只拦截 `**\/api/**`，不连真实后端、不连数据库、不连
 * SessionClient。mock 手法沿用 `e2e/workbench.spec.ts` 的 `page.route` 模式
 * （权威样例）。断言全部走语义选择器（getByRole / getByText / getByTestId），
 * 不使用脆弱的 CSS 链。
 *
 * 覆盖：
 *   1. 空态：projection 返回 status:null、nodes:{} → 「暂无事件」空态，无 console error。
 *   2. 终态：status:"completed" + 2 个 completed 节点 → status 徽章 + node 行。
 *   3. 失败态：status:"failed" + node 带 error → error 文本可见。
 *   4. 接口 500 降级：projection 端点 500 → 页面不白屏、其余 run 内容仍渲染。
 *
 * H5 退出条件 #2（docs/63 §6）追加：
 *   5. 断线重连：projection 首次 503、自动重试第二次成功 → 页面从错误/空态恢复为正常渲染。
 *   6. 审批刷新：run 详情审批卡 + AttentionInbox 待审批列表，`page.reload()` 后按后端
 *      mock 的**新数据**重建（gate/列表项均变化，排除本地残留）。
 *   7. 证据恢复：run 详情 result.citations → Evidence 区域，`page.reload()` 后重新请求
 *      （`/agent-runs/{id}` 命中计数 ≥2）并正确渲染 citations。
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

/**
 * RunDetailPage 需要的 run 详情（docs/44 的 run 终态白名单内）。
 *
 * `result` 可注入（审批 gate `approval_gate`、证据 `citations` 等），供 §6 的
 * 审批刷新 / 证据恢复用例复用；默认 `{}` 保持既有 4 个用例行为不变。
 */
function runDetail(status: string, result: Record<string, unknown> = {}) {
  return {
    id: RUN_ID,
    workspace_id: WORKSPACE_ID,
    conversation_id: "conv-1",
    task_type: "change",
    agent_mode: "multi",
    status,
    goal: "Implement the change",
    plan: [],
    result,
    budget: {},
    started_at: "2026-11-06T00:00:00Z",
    finished_at: status === "running" ? null : "2026-11-06T00:01:00Z",
    created_at: "2026-11-06T00:00:00Z",
    steps: [],
    blackboard: {},
  };
}

/** projection 端点 mock 的三种形态：正常 JSON / 500 降级。 */
type ProjectionMock =
  | { kind: "json"; body: unknown }
  | { kind: "error"; status: number; detail?: string };

/** 完成态 projection envelope（state 形状见 docs/44 §3.1 / types.ts TrajectoryProjectionState）。 */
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
 * 全 mock 后端：AppShell（workspaces / git / tree / conversations 等）、
 * RunDetailPage（run / diff / tests / projection）、PrPanel（pr-draft / checks）
 * 的所有请求都由本函数应答，测试不触达真实后端。
 *
 * 追加的可选项（§6 用例使用）：
 * - `projectionSequence`：按请求次数依次返回，耗尽后固定用最后一项——用于「首次失败、
 *   重试成功」的断线重连模拟；
 * - `runResult`：注入 run 详情 `result`（审批 gate / citations）；
 * - `runList`：`/workspaces/{id}/agent-runs` 返回的 run 列表（AttentionInbox 待审批列表）；
 * - `hits`：端点命中计数器（`projection` / `runDetail` / `runList`），用于断言重试与
 *   刷新后确实重新发起了请求。
 */
async function mockBackend(
  page: Page,
  options: {
    projection: ProjectionMock;
    projectionSequence?: ProjectionMock[];
    runStatus?: string;
    runResult?: Record<string, unknown>;
    runList?: unknown[];
    hits?: Record<string, number>;
  } = {
    projection: { kind: "json", body: emptyProjection },
  },
) {
  const runStatus = options.runStatus ?? "completed";
  const bump = (key: string) => {
    if (options.hits) options.hits[key] = (options.hits[key] ?? 0) + 1;
    return options.hits?.[key] ?? 1;
  };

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

    // Harness v2 H5：trajectory 投影端点（本 spec 的核心被测面）。
    if (path.includes("/projection/trajectory")) {
      const attempt = bump("projection");
      // 有 sequence 时按请求序号取（越界固定取最后一项），否则用单一 projection。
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

    if (path.endsWith("/tree")) {
      return route.fulfill({ json: tree });
    }
    if (path.endsWith("/file")) {
      const filePath = url.searchParams.get("path") ?? "";
      return route.fulfill({
        json: {
          path: filePath,
          language: "markdown",
          content: "# Document\n\nContent.",
          size_bytes: 20,
          line_count: 3,
          truncated: false,
          is_binary: false,
        },
      });
    }

    // PrPanel。
    if (/\/agent-runs\/[^/]+\/pr-draft$/.test(path)) {
      return route.fulfill({
        json: {
          title: "",
          body: "",
          branch: "",
          base: "main",
          remote: null,
          files: [],
          can_create: false,
          note: "",
          pr_url: null,
          pr_number: null,
        },
      });
    }
    if (/\/agent-runs\/[^/]+\/checks$/.test(path)) {
      return route.fulfill({
        json: { available: false, url: null, checks: [], note: "" },
      });
    }

    // RunDetailPage：diff / tests。
    if (/\/agent-runs\/[^/]+\/diff$/.test(path)) {
      return route.fulfill({
        json: {
          run_id: RUN_ID,
          status: "none",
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
          run_id: RUN_ID,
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

    // 全局 CommandPalette 会拉取当前 workspace 的 run 列表，必须是数组，
    // 否则 `(runs.data ?? []).slice` 抛错、整棵组件树被替换导致白屏。
    // AttentionInbox 也从同一端点派生「待审批运行」列表。
    if (path.endsWith("/agent-runs") && route.request().method() === "GET") {
      bump("runList");
      return route.fulfill({ json: options.runList ?? [] });
    }

    // RunDetailPage：run 详情。
    const runMatch = path.match(/\/agent-runs\/([^/]+)$/);
    if (runMatch && route.request().method() === "GET") {
      bump("runDetail");
      return route.fulfill({ json: runDetail(runStatus, options.runResult) });
    }

    if (path.endsWith("/tests") && !path.includes("/agent-runs/")) {
      return route.fulfill({ json: [] });
    }
    if (path.endsWith("/index/jobs")) return route.fulfill({ json: [] });
    if (path.endsWith("/git/diff")) {
      return route.fulfill({
        json: {
          available: true,
          path: url.searchParams.get("path") || "app.py",
          old_path: url.searchParams.get("path") || "app.py",
          status: "M",
          original: "",
          modified: "",
          binary: false,
          truncated: false,
          error: "",
          base: url.searchParams.get("base") || "HEAD",
        },
      });
    }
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

    // 兜底：未知端点返回空对象，保证不挂起、不触达真实后端。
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

test.describe("Harness v2 H5 TrajectoryPanel（全 mock）", () => {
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
      runStatus: "completed",
    });
    await page.goto(`/w/${WORKSPACE_ID}/runs/${RUN_ID}`);

    const panel = page.getByTestId("trajectory-panel");
    await expect(panel).toBeVisible();
    await expect(panel.getByText(/last_seq 9/)).toBeVisible();

    // status 徽章（表头区域）+ 两个 node 行。
    await expect(panel.getByText("completed", { exact: true }).first()).toBeVisible();
    await expect(panel.getByRole("row", { name: /node-plan/ })).toContainText("completed");
    await expect(panel.getByRole("row", { name: /node-implement/ })).toContainText("completed");
    // 表头列语义存在（node_id / status / attempts / finished_seq / error）。
    await expect(panel.getByRole("columnheader", { name: "node_id" })).toBeVisible();
    await expect(panel.getByRole("columnheader", { name: "error" })).toBeVisible();
  });

  test("失败态：failed + node error 文本可见", async ({ page }) => {
    await mockBackend(page, {
      projection: { kind: "json", body: failedProjection },
      runStatus: "failed",
    });
    await page.goto(`/w/${WORKSPACE_ID}/runs/${RUN_ID}`);

    const panel = page.getByTestId("trajectory-panel");
    await expect(panel).toBeVisible();
    await expect(panel.getByText("failed", { exact: true }).first()).toBeVisible();
    await expect(panel.getByRole("row", { name: /node-implement/ })).toContainText("failed");
    await expect(panel.getByText("RuntimeError: boom: node failed")).toBeVisible();
  });

  test("接口 500 降级：projection 500 时不白屏，run 内容仍渲染", async ({ page }) => {
    await mockBackend(page, {
      projection: { kind: "error", status: 500, detail: "database exploded" },
      runStatus: "completed",
    });
    await page.goto(`/w/${WORKSPACE_ID}/runs/${RUN_ID}`);

    // 其余 run 内容照常渲染（标题/目标）。
    await expect(page.getByRole("heading", { name: "Implement the change" })).toBeVisible();

    // 轨迹面板降级为空态（不白屏、不抛错），而不是整页崩溃。
    const panel = page.getByTestId("trajectory-panel");
    await expect(panel).toBeVisible();
    await expect(panel.getByText(/Harness v2 轨迹/)).toBeVisible();
    await expect(panel.getByText(/暂无事件/)).toBeVisible();
  });

  // ---------------------------------------------------------------------------
  // §6 H5 退出条件 #2：断线重连 / 审批刷新 / 证据恢复
  // ---------------------------------------------------------------------------

  test("断线重连：projection 首次 503、自动重试后恢复为正常渲染且无未捕获 console error", async ({
    page,
  }) => {
    const readErrors = collectErrors(page);
    const hits: Record<string, number> = {};
    await mockBackend(page, {
      projection: { kind: "json", body: completedProjection },
      // 第一次请求 503，之后固定成功；queryClient `retry:1` 会自动重试一次。
      projectionSequence: [
        { kind: "error", status: 503, detail: "projection temporarily unavailable" },
        { kind: "json", body: completedProjection },
      ],
      runStatus: "completed",
      hits,
    });
    await page.goto(`/w/${WORKSPACE_ID}/runs/${RUN_ID}`);

    const panel = page.getByTestId("trajectory-panel");
    await expect(panel).toBeVisible();
    // 从错误/空态恢复到正常渲染：终态数据最终可见（auto-wait 到重试成功）。
    await expect(panel.getByText(/last_seq 9/)).toBeVisible();
    await expect(panel.getByRole("row", { name: /node-implement/ })).toContainText("completed");

    // 首次失败 + 至少一次重试成功 → projection 命中计数 ≥ 2。
    expect(hits.projection ?? 0).toBeGreaterThanOrEqual(2);
    expect(readErrors()).toEqual([]);
  });

  test("审批刷新：page.reload() 后审批卡与待审批列表按后端 mock 新数据重建", async ({ page }) => {
    const hits: Record<string, number> = {};
    // 可变 mock 数据：reload 前改成不同 gate / goal，若仍显示旧值即为本地残留。
    const runResult: Record<string, unknown> = { approval_gate: "plan" };
    const runList: Array<Record<string, unknown>> = [
      {
        id: RUN_ID,
        workspace_id: WORKSPACE_ID,
        conversation_id: "conv-1",
        task_type: "change",
        agent_mode: "multi",
        status: "waiting_approval",
        goal: "Approve the migration plan",
        plan: [],
        result: {},
        budget: {},
        started_at: "2026-11-06T00:00:00Z",
        finished_at: null,
        created_at: new Date().toISOString(),
      },
    ];

    await mockBackend(page, {
      projection: { kind: "json", body: emptyProjection },
      runStatus: "waiting_approval",
      runResult,
      runList,
      hits,
    });
    await page.goto(`/w/${WORKSPACE_ID}/runs/${RUN_ID}`);

    // 审批卡（RunDetailPage）：plan gate 文案 + 批准/拒绝按钮。
    await expect(page.getByText("计划审批")).toBeVisible();
    await expect(page.getByRole("button", { name: "批准计划" })).toBeVisible();
    await expect(page.getByRole("button", { name: "拒绝" })).toBeVisible();

    const openInbox = async () => {
      await page.getByRole("button", { name: "待处理" }).click();
      return page.getByRole("dialog", { name: "待处理" });
    };

    // 审批列表（AttentionInbox）：从 mock 的 waiting_approval run 派生。
    let dialog = await openInbox();
    await expect(dialog.getByText("待审批运行")).toBeVisible();
    await expect(dialog.getByText("Approve the migration plan")).toBeVisible();

    const runDetailBefore = hits.runDetail ?? 0;

    // 变更后端 mock 数据后 reload：断言重建的是新数据，而非本地残留。
    runResult.approval_gate = "diff";
    runList[0] = { ...runList[0], goal: "Approve the release plan" };
    await page.reload();

    await expect(page.getByText("diff 审批 · 批准后写入工作区")).toBeVisible();
    await expect(page.getByRole("button", { name: "批准并应用" })).toBeVisible();
    await expect(page.getByRole("button", { name: "拒绝" })).toBeVisible();

    dialog = await openInbox();
    await expect(dialog.getByText("Approve the release plan")).toBeVisible();

    // reload 触发全新请求：run 详情命中计数较刷新前增加。
    await expect.poll(() => hits.runDetail ?? 0).toBeGreaterThan(runDetailBefore);
  });

  test("证据恢复：page.reload() 后 Evidence 区域重新请求并恢复 citations 渲染", async ({
    page,
  }) => {
    const readErrors = collectErrors(page);
    const hits: Record<string, number> = {};
    const runResult: Record<string, unknown> = {
      citations: [
        { path: "app.py", start_line: 10, end_line: 20, score: 0.91, symbol_name: "main" },
      ],
    };

    await mockBackend(page, {
      projection: { kind: "json", body: emptyProjection },
      runStatus: "completed",
      runResult,
      hits,
    });
    await page.goto(`/w/${WORKSPACE_ID}/runs/${RUN_ID}`);

    // Evidence 区域（右侧面板，mono-label「证据」）渲染 mock 的 citations。
    await expect(page.getByText("证据", { exact: true })).toBeVisible();
    await expect(page.getByText("1 处引用")).toBeVisible();
    await expect(page.getByText("app.py:10-20")).toBeVisible();

    const runDetailBefore = hits.runDetail ?? 0;

    await page.reload();

    // 刷新后从新请求恢复：同一 citation 仍渲染，且 `/agent-runs/{id}` 命中计数 ≥2。
    await expect(page.getByText("app.py:10-20")).toBeVisible();
    await expect(page.getByText("1 处引用")).toBeVisible();
    await expect.poll(() => hits.runDetail ?? 0).toBeGreaterThanOrEqual(2);
    expect(hits.runDetail ?? 0).toBeGreaterThan(runDetailBefore);
    expect(readErrors()).toEqual([]);
  });
});
