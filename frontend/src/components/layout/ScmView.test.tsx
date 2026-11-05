import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api } from "@/lib/api";
import type { GitStatus } from "@/lib/types";

vi.mock("@/lib/api", () => ({
  api: {
    gitStatus: vi.fn(),
    worktrees: vi.fn().mockResolvedValue([]),
  },
}));

import { ScmView } from "./SidePanel";

const mockedStatus = vi.mocked(api.gitStatus);

const status: GitStatus = {
  available: true,
  branch: "main",
  changes: [
    { status: "M", path: "src/app.py" },
    { status: "??", path: "tests/test_new.py" },
  ],
  commits: [{ sha: "abc12345", subject: "init" }],
  error: "",
};

function renderView(onOpenDiff = vi.fn(), onOpen = vi.fn()) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <ScmView workspaceId="ws-1" onOpen={onOpen} onOpenDiff={onOpenDiff} />
      </QueryClientProvider>
    </MemoryRouter>,
  );
  return { onOpenDiff, onOpen };
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  mockedStatus.mockResolvedValue(status);
});

describe("ScmView", () => {
  it("shows the branch, change count and status legend", async () => {
    renderView();

    expect(await screen.findByText("main")).toBeInTheDocument();
    expect(screen.getByText("2 项改动")).toBeInTheDocument();
    expect(screen.getByText(/M 已修改/)).toBeInTheDocument();
    expect(screen.getByText(/未跟踪/)).toBeInTheDocument();
  });

  it("opens the diff when a changed file is clicked", async () => {
    const { onOpenDiff } = renderView();

    await userEvent.click(await screen.findByText("src/app.py"));

    expect(onOpenDiff).toHaveBeenCalledWith("src/app.py", undefined);
  });

  it("marks untracked files with ??", async () => {
    renderView();

    await screen.findByText("tests/test_new.py");

    expect(screen.getByText("??")).toBeInTheDocument();
  });

  it("shows the empty state for a clean workspace", async () => {
    mockedStatus.mockResolvedValue({ ...status, changes: [] });
    renderView();

    expect(await screen.findByText("工作区干净")).toBeInTheDocument();
  });

  it("explains when the workspace is not a git repository", async () => {
    mockedStatus.mockResolvedValue({ ...status, available: false, changes: [] });
    renderView();

    expect(await screen.findByText("该工作区不是 git 仓库")).toBeInTheDocument();
  });
});
