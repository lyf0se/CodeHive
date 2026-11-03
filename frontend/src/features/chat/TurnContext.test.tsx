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
  it("shows changes and runtime, and opens a changed file", async () => {
    useLocaleStore.setState({ locale: "zh" });
    const user = userEvent.setup();
    const onOpen = vi.fn();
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
        onOpenChange={onOpen}
        onOpenTests={vi.fn()}
      />,
    );

    expect(screen.getByText("coder · 实现登录")).toBeInTheDocument();
    await user.click(screen.getByTitle("M · src/app.ts"));
    expect(onOpen).toHaveBeenCalledWith(change);
  });
});
