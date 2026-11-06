import { render, screen } from "@testing-library/react";
import { describe, expect, it } from "vitest";

import { TrajectoryPanel } from "./TrajectoryPanel";
import type { TrajectoryProjectionState } from "@/lib/types";

const EMPTY_STATE: TrajectoryProjectionState = {
  run_id: null,
  status: null,
  nodes: {},
  settlement: null,
  last_seq: 0,
};

const COMPLETED_STATE: TrajectoryProjectionState = {
  run_id: "run-abc123",
  status: "completed",
  nodes: {
    "node-planner": {
      status: "completed",
      attempts: 1,
      started_at_seq: 2,
      finished_seq: 5,
      error: null,
    },
    "node-coder": {
      status: "completed",
      attempts: 2,
      started_at_seq: 6,
      finished_seq: 11,
      error: null,
    },
  },
  settlement: { status: "completed", reason: "all nodes settled", _seq: 12 },
  last_seq: 12,
};

const FAILED_STATE: TrajectoryProjectionState = {
  run_id: "run-def456",
  status: "failed",
  nodes: {
    "node-coder": {
      status: "failed",
      attempts: 3,
      started_at_seq: 6,
      finished_seq: 9,
      error: "pytest: 2 failed",
    },
  },
  settlement: null,
  last_seq: 9,
};

const NEEDS_HUMAN_STATE: TrajectoryProjectionState = {
  run_id: "run-ghi789",
  status: "needs_human",
  nodes: {
    "node-reviewer": {
      status: "needs_human",
      attempts: 0,
      started_at_seq: null,
      finished_seq: 4,
      error: "escalation: budget exceeded",
    },
  },
  settlement: null,
  last_seq: 4,
};

describe("TrajectoryPanel", () => {
  it("空态：nodes 为空且 status 为 null 时显示指定文案，不误报错误", () => {
    render(<TrajectoryPanel state={EMPTY_STATE} lastSeq={0} isLoading={false} />);

    expect(
      screen.getByText("Harness v2 运行轨迹暂无事件（引擎接线后填充）"),
    ).toBeInTheDocument();
    expect(screen.getByText("last_seq 0")).toBeInTheDocument();
    // 空态不算错误：不渲染任何节点行与错误文本
    expect(screen.queryByText("node_id")).not.toBeInTheDocument();
  });

  it("state 为 null（查询失败/未就绪）同样渲染空态而不崩", () => {
    render(<TrajectoryPanel state={null} lastSeq={0} isLoading={false} />);

    expect(
      screen.getByText("Harness v2 运行轨迹暂无事件（引擎接线后填充）"),
    ).toBeInTheDocument();
  });

  it("isLoading 时渲染骨架，不渲染空态文案", () => {
    render(<TrajectoryPanel state={null} lastSeq={0} isLoading={true} />);

    expect(screen.getByTestId("trajectory-skeleton")).toBeInTheDocument();
    expect(
      screen.queryByText("Harness v2 运行轨迹暂无事件（引擎接线后填充）"),
    ).not.toBeInTheDocument();
  });

  it("completed：渲染 run 状态徽章、节点表与 settlement 摘要", () => {
    render(<TrajectoryPanel state={COMPLETED_STATE} lastSeq={12} isLoading={false} />);

    expect(screen.getAllByText("completed").length).toBeGreaterThanOrEqual(3);
    // run_id 与 "run" 前缀同处一个元素（文本跨节点），用正则匹配其内容
    expect(screen.getByText(/run-abc123/)).toBeInTheDocument();
    expect(screen.getByText("last_seq 12")).toBeInTheDocument();
    expect(screen.getByText("node-planner")).toBeInTheDocument();
    expect(screen.getByText("node-coder")).toBeInTheDocument();
  });

  it("attempts 计数正确显示（含失败重试次数）", () => {
    render(<TrajectoryPanel state={COMPLETED_STATE} lastSeq={12} isLoading={false} />);

    expect(screen.getByText("×1")).toBeInTheDocument();
    expect(screen.getByText("×2")).toBeInTheDocument();
  });

  it("failed：显示节点 error 文本", () => {
    render(<TrajectoryPanel state={FAILED_STATE} lastSeq={9} isLoading={false} />);

    expect(screen.getByText("pytest: 2 failed")).toBeInTheDocument();
    expect(screen.getByText("node-coder")).toBeInTheDocument();
    expect(screen.getByText("×3")).toBeInTheDocument();
  });

  it("needs_human：渲染 needs_human 徽章与 escalation 错误", () => {
    render(<TrajectoryPanel state={NEEDS_HUMAN_STATE} lastSeq={4} isLoading={false} />);

    // run 状态徽章 + 节点状态徽章各渲染一次 needs_human
    expect(screen.getAllByText("needs_human").length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText("escalation: budget exceeded")).toBeInTheDocument();
  });
});
