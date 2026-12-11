import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api } from "@/lib/api";
import type { Workspace } from "@/lib/types";
import { Topbar } from "./Topbar";

const SAMPLE_WS: Workspace = {
  id: "ws-trust-1",
  name: "test",
  root_path: "D:\\Develop\\test",
  source_type: "local",
  git_url: null,
  git_branch: null,
  status: "ready",
  primary_language: null,
  languages: [],
  active_index_job_id: null,
  error_message: null,
  last_opened_at: null,
  created_at: "2026-12-10T01:00:00Z",
  updated_at: "2026-12-10T01:00:00Z",
};

function renderTopbar(workspace?: Workspace) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={["/w/ws-trust-1/code"]}>
        <Topbar
          current={workspace}
          workspaces={workspace ? [workspace] : []}
          sideOpen
          aiOpen
          panelOpen={false}
          onMenu={vi.fn()}
          onCommand={vi.fn()}
          onToggleSide={vi.fn()}
          onToggleAi={vi.fn()}
          onTogglePanel={vi.fn()}
        />
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  vi.spyOn(api, "gitStatus").mockResolvedValue({
    available: false,
    branch: "",
    changes: [],
    commits: [],
    error: "not a git repository",
  });
  vi.spyOn(api, "sandboxStatus").mockResolvedValue({
    mode: "subprocess",
    full: false,
    enforcement: "partial",
    reason: "",
    warning: null,
    docker_available: false,
    docker_reason: "stopped",
    can_switch: true,
  });
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("Topbar 快捷信任工作区入口", () => {
  it("工作区未信任时展示一键信任按钮，点击调用 setExecTrust(id, true)", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "execTrust").mockResolvedValue({
      trusted: false,
      global_allow: false,
    });
    const setTrustSpy = vi.spyOn(api, "setExecTrust").mockResolvedValue({
      trusted: true,
      global_allow: false,
    });

    renderTopbar(SAMPLE_WS);

    const btn = await screen.findByTestId("topbar-quick-trust");
    expect(btn).toHaveTextContent("信任工作区");

    await user.click(btn);
    await waitFor(() => {
      expect(setTrustSpy).toHaveBeenCalledWith(SAMPLE_WS.id, true);
    });
  });

  it("工作区已信任时不渲染快捷信任按钮", async () => {
    vi.spyOn(api, "execTrust").mockResolvedValue({
      trusted: true,
      global_allow: false,
    });

    renderTopbar(SAMPLE_WS);

    await screen.findByTestId("sandbox-badge");
    expect(screen.queryByTestId("topbar-quick-trust")).not.toBeInTheDocument();
  });
});
