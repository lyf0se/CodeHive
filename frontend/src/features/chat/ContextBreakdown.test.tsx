import { render, screen } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";

import { useLocaleStore } from "@/i18n";
import type { ContextStats } from "@/lib/types";
import { ContextBreakdown } from "./ContextBreakdown";

const stats: ContextStats = {
  conversation_id: "abcdef12-3456-7890-abcd-ef1234567890",
  model: "qwen3.8-flash",
  limit: 1000,
  used: 500,
  breakdown: { history: 300, mcp_tools: 150, system_prompt: 50 },
  updated_at: null,
};

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
});

describe("ContextBreakdown", () => {
  it("shows the used/limit total and percentage", () => {
    render(<ContextBreakdown stats={stats} />);

    expect(screen.getByText("500 / 1,000 tokens")).toBeInTheDocument();
    expect(screen.getAllByText("50.0%")).toHaveLength(2); // 已用 + 剩余
  });

  it("lists every category with its token count", () => {
    render(<ContextBreakdown stats={stats} />);

    expect(screen.getByText("历史消息")).toBeInTheDocument();
    expect(screen.getByText("300")).toBeInTheDocument();
    expect(screen.getByText("MCP 工具")).toBeInTheDocument();
    expect(screen.getByText("150")).toBeInTheDocument();
    expect(screen.getByText("系统提示")).toBeInTheDocument();
    expect(screen.getByText("剩余空间")).toBeInTheDocument();
  });

  it("shows core and retrieved memory separately", () => {
    render(
      <ContextBreakdown
        stats={{
          ...stats,
          used: 540,
          breakdown: { ...stats.breakdown, memory_core: 20, memory_retrieved: 20 },
        }}
      />,
    );

    expect(screen.getByText("核心记忆")).toBeInTheDocument();
    expect(screen.getByText("检索记忆")).toBeInTheDocument();
  });

  it("renders the model and conversation id", () => {
    render(<ContextBreakdown stats={stats} />);

    expect(screen.getByText("qwen3.8-flash · abcdef12")).toBeInTheDocument();
  });

  it("keeps unknown categories visible instead of dropping them", () => {
    render(
      <ContextBreakdown
        stats={{ ...stats, used: 510, breakdown: { ...stats.breakdown, custom_tool: 10 } }}
      />,
    );

    expect(screen.getByText("custom_tool")).toBeInTheDocument();
    expect(screen.getByText("10")).toBeInTheDocument();
  });
});
