import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api } from "@/lib/api";
import type { TrajectoryProjectionResponse } from "@/lib/types";

vi.mock("@/lib/api", () => ({
  api: {
    harnessProjection: vi.fn(),
  },
}));

import RunDetailPage, { trajectoryRefetchInterval } from "./RunDetailPage";

const mockedProjection = vi.mocked(api.harnessProjection);

const RUN_ID = "run-abc123";

/** 空态：projection 空（status null、last_seq 0、nodes {}）。 */
const emptyProjection: TrajectoryProjectionResponse = {
  stream_id: RUN_ID,
  target: "trajectory",
  last_seq: 0,
  schema_version: 1,
  state: { run_id: null, status: null, nodes: {}, settlement: null, last_seq: 0 },
};

/** 运行态：projection 正在推进节点执行。 */
const runningProjection: TrajectoryProjectionResponse = {
  stream_id: RUN_ID,
  target: "trajectory",
  last_seq: 4,
  schema_version: 1,
  state: {
    run_id: RUN_ID,
    status: "running",
    nodes: {
      "node-coder": {
        status: "running",
        attempts: 1,
        started_at_seq: 2,
        finished_seq: null,
        error: null,
      },
    },
    settlement: null,
    last_seq: 4,
  },
};

/** 终态：projection 已结算完成。 */
const completedProjection: TrajectoryProjectionResponse = {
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
  vi.clearAllMocks();
  useLocaleStore.setState({ locale: "zh" });
});

describe("RunDetailPage · 纯 Harness v2 Trajectory 投影查看页", () => {
  it("空态：projection 返回 status=null 时状态徽章展示 pending 且轨迹面板显示空态", async () => {
    mockedProjection.mockResolvedValue(emptyProjection);

    renderPage();

    expect(mockedProjection).toHaveBeenCalledWith(RUN_ID, "trajectory");
    const badge = await screen.findByTestId("run-status-badge");
    expect(within(badge).getByText("pending")).toBeInTheDocument();
    expect(
      await screen.findByText("Harness v2 运行轨迹暂无事件（引擎接线后填充）"),
    ).toBeInTheDocument();
    expect(screen.queryByText("node_id")).not.toBeInTheDocument();
  });

  it("运行态：projection 返回 running 时状态徽章展示 running 并渲染进行中节点", async () => {
    mockedProjection.mockResolvedValue(runningProjection);

    renderPage();

    const badge = await screen.findByTestId("run-status-badge");
    expect(await within(badge).findByText("running")).toBeInTheDocument();
    expect(await screen.findByText("node-coder")).toBeInTheDocument();
    expect(screen.getByText("last_seq 4")).toBeInTheDocument();
  });

  it("终态：projection 返回 completed 时状态徽章展示 completed 并渲染节点与结算", async () => {
    mockedProjection.mockResolvedValue(completedProjection);

    renderPage();

    const badge = await screen.findByTestId("run-status-badge");
    expect(await within(badge).findByText("completed")).toBeInTheDocument();
    expect(await screen.findByText("node-planner")).toBeInTheDocument();
    expect(screen.getByText("last_seq 12")).toBeInTheDocument();
  });

  it("查询失败降级：projection 抛错时展示错误提示而不白屏", async () => {
    mockedProjection.mockRejectedValue(new Error("projection unavailable"));

    renderPage();

    expect(await screen.findByText("projection unavailable")).toBeInTheDocument();
    expect(screen.getByTestId("trajectory-panel")).toBeInTheDocument();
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
