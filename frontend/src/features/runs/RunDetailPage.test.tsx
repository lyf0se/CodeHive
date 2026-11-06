import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api } from "@/lib/api";
import type {
  AgentDiff,
  AgentTestReport,
  RunDetail,
  TrajectoryProjectionResponse,
} from "@/lib/types";

// 重组件与网络子面板做最小 stub：本刀只验 RunDetailPage 的
// 「projection 优先 / getRun fallback」状态选择逻辑，不重测子组件。
vi.mock("@/components/agents/AgentFlow", () => ({
  AgentFlow: () => <div data-testid="agent-flow-stub" />,
}));
vi.mock("./PrPanel", () => ({
  PrPanel: () => <div data-testid="pr-panel-stub" />,
}));
vi.mock("./SpecGraph", () => ({
  SpecGraph: () => null,
  hasSpecContent: () => false,
}));
vi.mock("@/lib/api", () => ({
  api: {
    getRun: vi.fn(),
    getRunDiff: vi.fn(),
    getRunTests: vi.fn(),
    harnessProjection: vi.fn(),
    approveRun: vi.fn(),
    applyRunDiff: vi.fn(),
    resumeRun: vi.fn(),
    getPrDraft: vi.fn(),
    getPrChecks: vi.fn(),
  },
}));

import RunDetailPage, { trajectoryRefetchInterval } from "./RunDetailPage";

const mockedGetRun = vi.mocked(api.getRun);
const mockedGetRunDiff = vi.mocked(api.getRunDiff);
const mockedGetRunTests = vi.mocked(api.getRunTests);
const mockedProjection = vi.mocked(api.harnessProjection);

const RUN_ID = "run-abc123";

const baseRun: RunDetail = {
  id: RUN_ID,
  workspace_id: "ws-1",
  conversation_id: null,
  task_type: "code",
  agent_mode: "multi",
  status: "running",
  goal: "ship the feature",
  plan: [],
  result: {},
  budget: {},
  started_at: "2026-01-01T00:00:00Z",
  finished_at: null,
  created_at: "2026-01-01T00:00:00Z",
  steps: [],
  blackboard: {},
};

const diffNone: AgentDiff = {
  run_id: RUN_ID,
  status: "none",
  diff: "",
  files: [],
  iterations: 0,
  applied: false,
  note: "",
};

const testNone: AgentTestReport = {
  run_id: RUN_ID,
  status: "none",
  passed: true,
  language: "",
  exit_code: null,
  summary: {},
  stdout: "",
  stderr: "",
  duration_ms: 0,
};

/** 历史 run / 引擎未接线：projection 空（status null、last_seq 0）。 */
const emptyProjection: TrajectoryProjectionResponse = {
  stream_id: RUN_ID,
  target: "trajectory",
  last_seq: 0,
  schema_version: 1,
  state: { run_id: null, status: null, nodes: {}, settlement: null, last_seq: 0 },
};

/** 新 run：projection 有真实状态与节点。 */
const populatedProjection: TrajectoryProjectionResponse = {
  stream_id: RUN_ID,
  target: "trajectory",
  last_seq: 12,
  schema_version: 1,
  state: {
    run_id: RUN_ID,
    status: "completed",
    nodes: {
      "node-planner": {
        status: "completed",
        attempts: 1,
        started_at_seq: 2,
        finished_seq: 5,
        error: null,
      },
    },
    settlement: { status: "completed", _seq: 12 },
    last_seq: 12,
  },
};

function renderPage() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false, gcTime: 0 } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/w/ws-1/runs/${RUN_ID}`]}>
        <Routes>
          <Route path="/w/:workspaceId/runs/:runId" element={<RunDetailPage />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  mockedGetRun.mockResolvedValue(baseRun);
  mockedGetRunDiff.mockResolvedValue(diffNone);
  mockedGetRunTests.mockResolvedValue(testNone);
});

describe("RunDetailPage · trajectory projection 优先 / getRun fallback（docs/61）", () => {
  it("projection 有数据：状态徽章用 projection 的 status（覆盖 getRun 的 running），轨迹区渲染节点", async () => {
    mockedGetRun.mockResolvedValue({ ...baseRun, status: "running" });
    mockedProjection.mockResolvedValue(populatedProjection);

    renderPage();

    const badge = await screen.findByTestId("run-status-badge");
    expect(within(badge).getByText("completed")).toBeInTheDocument();
    expect(within(badge).queryByText("running")).not.toBeInTheDocument();

    // TrajectoryPanel 消费 projection，节点表出现
    expect(await screen.findByText("node-planner")).toBeInTheDocument();
    // fallback 查询仍在（不删除既有 api.getRun）
    expect(mockedGetRun).toHaveBeenCalledWith(RUN_ID);
  });

  it("projection 为空：状态徽章回退到 getRun 的 status，且既有渲染不退化（轨迹面板空态、其余区块在）", async () => {
    mockedGetRun.mockResolvedValue({ ...baseRun, status: "running" });
    mockedProjection.mockResolvedValue(emptyProjection);

    renderPage();

    const badge = await screen.findByTestId("run-status-badge");
    expect(within(badge).getByText("running")).toBeInTheDocument();

    // 既有空态文案（docs/54），不是白屏/报错
    expect(
      await screen.findByText("Harness v2 运行轨迹暂无事件（引擎接线后填充）"),
    ).toBeInTheDocument();
    // 其它区块按原样渲染
    expect(screen.getByTestId("agent-flow-stub")).toBeInTheDocument();
    expect(screen.getByTestId("pr-panel-stub")).toBeInTheDocument();
    expect(screen.queryByText("node_id")).not.toBeInTheDocument();
  });

  it("projection 为空且 getRun 为 waiting_approval：徽章显示 getRun 状态（严格 fallback）", async () => {
    mockedGetRun.mockResolvedValue({ ...baseRun, status: "waiting_approval" });
    mockedProjection.mockResolvedValue(emptyProjection);

    renderPage();

    const badge = await screen.findByTestId("run-status-badge");
    expect(within(badge).getByText("awaiting approval")).toBeInTheDocument();
  });
});

describe("trajectoryRefetchInterval（终态停止 refetch）", () => {
  it.each(["completed", "failed", "cancelled", "superseded", "needs_human"])(
    "终态 %s → 停止轮询（false）",
    (status) => {
      expect(trajectoryRefetchInterval(status)).toBe(false);
    },
  );

  it.each(["running", "pending", null, undefined] as const)(
    "非终态 %s → 保持 1.8s 轮询（1800）",
    (status) => {
      expect(trajectoryRefetchInterval(status)).toBe(1800);
    },
  );
});
