import { useState } from "react";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import type { ChatStep } from "@/lib/api";

import { PlanStrip, StatusPopover, latestTodos } from "./TurnContext";

describe("latestTodos", () => {
  it("returns the last non-empty todo list", () => {
    const todos = [{ content: "ship it", status: "pending" as const }];
    expect(
      latestTodos([
        { todos: [{ content: "old", status: "completed" as const }] },
        {},
        { todos },
      ]),
    ).toEqual({ index: 2, todos });
  });

  it("returns -1 when no message has todos", () => {
    expect(latestTodos([{}, { todos: [] }])).toEqual({ index: -1, todos: [] });
  });
});

const todos = [
  { content: "Read the entry point", status: "completed" as const },
  { content: "Trace the call chain", status: "in_progress" as const },
  { content: "Write the answer", status: "pending" as const },
];

function PlanHarness() {
  const [open, setOpen] = useState(false);
  return <PlanStrip todos={todos} open={open} onToggle={() => setOpen((value) => !value)} />;
}

describe("PlanStrip", () => {
  it("shows progress and expands the full checklist", async () => {
    const user = userEvent.setup();
    render(<PlanHarness />);

    expect(screen.getByText("1/3")).toBeInTheDocument();
    expect(screen.getByText("Trace the call chain")).toBeInTheDocument();
    expect(screen.queryByText("Write the answer")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button"));
    expect(screen.getByText("Write the answer")).toBeInTheDocument();
  });
});

describe("StatusPopover", () => {
  it("仅展示运行轨迹（子智能体与工具），不再渲染工作区改动区块", () => {
    useLocaleStore.setState({ locale: "zh" });
    const change = { status: "M", path: "src/app.ts" };
    const step: ChatStep = {
      id: "s1",
      tool: "run_subagent",
      status: "running",
      summary: "coder · 实现登录",
      args: "",
    };
    render(
      <StatusPopover
        changes={[change]}
        branch="main"
        steps={[step]}
        tests={[]}
        servers={[]}
        onOpenChange={vi.fn()}
        onOpenTests={vi.fn()}
      />,
    );

    expect(screen.getByText("coder · 实现登录")).toBeInTheDocument();
    expect(screen.queryByText(/工作区改动/)).toBeNull();
    expect(screen.queryByTitle("M · src/app.ts")).toBeNull();
  });
});
