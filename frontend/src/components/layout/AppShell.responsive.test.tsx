import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api } from "@/lib/api";
import type { Workspace } from "@/lib/types";
import { AppShell } from "./AppShell";

vi.mock("@/features/chat/AiPanel", () => ({
  AiPanel: ({
    open,
    width,
    onClose,
  }: {
    open: boolean;
    width: number;
    onClose: () => void;
  }) => (
    <aside
      aria-label="AI 助手"
      data-testid="mock-ai-panel"
      data-open={open ? "true" : "false"}
      style={{ width: `min(var(--ai-w, ${width}px), var(--ai-max-w, 100%))` }}
      className={open ? "flex" : "hidden"}
    >
      <button type="button" onClick={onClose}>
        关闭 AI
      </button>
    </aside>
  ),
}));

vi.mock("@/components/layout/SidePanel", () => ({
  SidePanel: () => <div data-testid="mock-side-panel">side</div>,
}));

vi.mock("@/components/layout/BottomPanel", () => ({
  BottomPanel: () => <div data-testid="mock-bottom-panel" />,
}));

vi.mock("@/components/layout/CommandPalette", () => ({
  CommandPalette: () => null,
}));
vi.mock("@/components/layout/QuickOpenDialog", () => ({
  QuickOpenDialog: () => null,
}));
vi.mock("@/components/layout/SearchDialog", () => ({
  SearchDialog: () => null,
}));
vi.mock("@/features/settings/SettingsDialog", () => ({
  SettingsDialog: () => null,
}));
vi.mock("@/features/shortcuts/ShortcutsDialog", () => ({
  ShortcutsDialog: () => null,
}));
vi.mock("@/features/workspaces/AddWorkspaceDialog", () => ({
  AddWorkspaceDialog: () => null,
}));

const SAMPLE_WS: Workspace = {
  id: "ws-resp-1",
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

function stubMatchMedia(width: number) {
  Object.defineProperty(window, "innerWidth", {
    configurable: true,
    writable: true,
    value: width,
  });
  vi.spyOn(window, "matchMedia").mockImplementation((query: string) => {
    const maxMatch = query.match(/\(max-width:\s*(\d+)px\)/);
    const matches = maxMatch ? width <= Number(maxMatch[1]) : false;
    return {
      matches,
      media: query,
      onchange: null,
      addListener: () => {},
      removeListener: () => {},
      addEventListener: () => {},
      removeEventListener: () => {},
      dispatchEvent: () => false,
    } as MediaQueryList;
  });
}

function renderShell() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[`/w/${SAMPLE_WS.id}/code`]}>
        <Routes>
          <Route path="/w/:workspaceId/*" element={<AppShell />}>
            <Route path="code" element={<div data-testid="main-content">code</div>} />
          </Route>
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  window.localStorage.setItem(
    "codehive-layout",
    JSON.stringify({
      view: "explorer",
      sideOpen: true,
      sideWidth: 260,
      aiOpen: true,
      aiWidth: 360,
      panelOpen: false,
      panelHeight: 220,
    }),
  );
  vi.spyOn(api, "listWorkspaces").mockResolvedValue([SAMPLE_WS]);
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
  vi.spyOn(api, "execTrust").mockResolvedValue({
    trusted: true,
    global_allow: false,
  });
});

afterEach(() => {
  window.localStorage.clear();
  vi.restoreAllMocks();
});

describe("AppShell 三档响应式布局", () => {
  it("半屏 960px 时左侧栏收起，主区与 AI 助手保持两栏并排且无遮罩覆盖", async () => {
    stubMatchMedia(960);
    renderShell();

    const aiPanel = await screen.findByTestId("mock-ai-panel");
    expect(aiPanel).toHaveAttribute("data-open", "true");
    expect(screen.queryByTestId("ai-drawer-overlay")).not.toBeInTheDocument();
    expect(screen.queryByTestId("mock-side-panel")).not.toBeInTheDocument();
    expect(screen.getByRole("separator")).toBeInTheDocument();
  });

  it("窄屏 640px 时 AI 助手改为顶栏下方的右侧抽屉，点击遮罩可收起且与左侧抽屉互斥", async () => {
    const user = userEvent.setup();
    stubMatchMedia(640);
    renderShell();

    const overlay = await screen.findByTestId("ai-drawer-overlay");
    expect(overlay).toHaveClass("top-11", "justify-end");

    // 点击遮罩关闭 AI 抽屉
    await user.click(screen.getByTestId("ai-drawer-backdrop"));
    await waitFor(() => {
      expect(screen.queryByTestId("ai-drawer-overlay")).not.toBeInTheDocument();
    });

    // 打开左侧抽屉后再点击 AI 开关，左侧抽屉自动收起
    await user.click(screen.getByRole("button", { name: "工作区" }));
    expect(screen.getByTestId("side-drawer-overlay")).toHaveClass("top-11");

    await user.click(screen.getByRole("button", { name: "显示 / 隐藏 AI 助手" }));
    await waitFor(() => {
      expect(screen.queryByTestId("side-drawer-overlay")).not.toBeInTheDocument();
      expect(screen.getByTestId("ai-drawer-overlay")).toHaveClass("justify-end");
    });
  });
});
