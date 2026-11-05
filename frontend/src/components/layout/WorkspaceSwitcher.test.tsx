import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, useLocation } from "react-router-dom";
import { beforeEach, describe, expect, it } from "vitest";

import { useLocaleStore } from "@/i18n";
import type { Workspace } from "@/lib/types";

import { WorkspaceSwitcher } from "./WorkspaceSwitcher";

const base = {
  root_path: "/tmp/codehive",
  source_type: "local",
  git_url: null,
  git_branch: null,
  status: "ready",
  primary_language: "python",
  languages: ["python"],
  active_index_job_id: null,
  last_opened_at: null,
  created_at: "2026-11-01T00:00:00Z",
  updated_at: "2026-11-01T00:00:00Z",
  error_message: null,
};

const workspaces: Workspace[] = [
  { ...base, id: "ws-1", name: "CodeHive" },
  { ...base, id: "ws-2", name: "订单服务" },
] as Workspace[];

function Location() {
  const location = useLocation();
  return <div data-testid="location">{location.pathname}</div>;
}

function renderSwitcher() {
  render(
    <MemoryRouter initialEntries={["/w/ws-1/code"]}>
      <WorkspaceSwitcher
        current={workspaces[0]}
        workspaces={workspaces}
        branch="feat/tiered-memory"
      />
      <Location />
    </MemoryRouter>,
  );
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
});

describe("WorkspaceSwitcher", () => {
  it("shows the environment and switches workspaces", async () => {
    const user = userEvent.setup();
    renderSwitcher();

    await user.click(screen.getByRole("button", { name: "工作区菜单" }));
    expect(screen.getByText("本机")).toBeInTheDocument();
    expect(screen.getByText("feat/tiered-memory")).toBeInTheDocument();

    await user.click(screen.getByRole("menuitemradio", { name: /订单服务/ }));
    expect(screen.getByTestId("location")).toHaveTextContent("/w/ws-2/code");
  });

  it("keeps a single management entry", async () => {
    const user = userEvent.setup();
    renderSwitcher();

    await user.click(screen.getByRole("button", { name: "工作区菜单" }));
    expect(screen.getAllByText("管理工作区…")).toHaveLength(1);
    expect(screen.queryByText("选择工作区…")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "管理工作区…" }));
    expect(screen.getByTestId("location")).toHaveTextContent("/workspaces");
  });
});
