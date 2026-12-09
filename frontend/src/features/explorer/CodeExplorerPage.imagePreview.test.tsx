import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter, Outlet, Route, Routes } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api } from "@/lib/api";
import type { Workspace } from "@/lib/types";
import { useTabsStore } from "@/store/tabs";
import CodeExplorerPage from "./CodeExplorerPage";

vi.mock("@/components/code/CodeViewer", () => ({
  CodeViewer: ({ content, path }: { content: string; path: string }) => (
    <pre data-testid="mock-code-viewer" data-path={path}>
      {content}
    </pre>
  ),
}));

const SAMPLE_WORKSPACE: Workspace = {
  id: "ws-img-1",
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
  created_at: "2026-12-09T01:00:00Z",
  updated_at: "2026-12-09T01:00:00Z",
};

function renderExplorer(initialUrl: string) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[initialUrl]}>
        <Routes>
          <Route
            element={
              <Outlet
                context={{
                  workspace: SAMPLE_WORKSPACE,
                  openAi: vi.fn(),
                  openQuickOpen: vi.fn(),
                  openCommandPalette: vi.fn(),
                  togglePanel: vi.fn(),
                }}
              />
            }
          >
            <Route path="/w/:workspaceId/code" element={<CodeExplorerPage />} />
          </Route>
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  useTabsStore.setState({ tabs: {} });
  window.localStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("CodeExplorerPage 图片与 SVG 预览", () => {
  it("非 Git 工作区打开 ?path=gamepad-bicycle-pelican.svg&diff=1 时自动回退为预览，不报错且支持切到源码", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "gitStatus").mockResolvedValue({
      available: false,
      branch: "",
      changes: [],
      commits: [],
      error: "not a git repository",
    });
    vi.spyOn(api, "file").mockResolvedValue({
      path: "gamepad-bicycle-pelican.svg",
      language: null,
      content: '<svg xmlns="http://www.w3.org/2000/svg"><circle cx="10" cy="10" r="8"/></svg>',
      size_bytes: 77,
      line_count: 1,
      truncated: false,
      is_binary: false,
    });

    renderExplorer("/w/ws-img-1/code?path=gamepad-bicycle-pelican.svg&diff=1");

    const img = await screen.findByRole("img", { name: "gamepad-bicycle-pelican.svg" });
    expect(img).toBeInTheDocument();
    expect(screen.queryByText("not a git repository")).not.toBeInTheDocument();
    expect(screen.queryByText("该工作区不是 git 仓库")).not.toBeInTheDocument();

    // 切换到「源码」视图可查看 SVG 源码
    await user.click(screen.getByRole("button", { name: "源码" }));
    const codeViewer = await screen.findByTestId("mock-code-viewer");
    expect(codeViewer).toHaveTextContent("<circle");

    // 切回「预览」重新展示预览画布
    await user.click(screen.getByRole("button", { name: "预览" }));
    expect(
      await screen.findByRole("img", { name: "gamepad-bicycle-pelican.svg" }),
    ).toBeInTheDocument();
  });

  it("打开 PNG 光栅图片直接通过 /file/raw 预览，不显示二进制文件占位且支持背景与缩放切换", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "gitStatus").mockResolvedValue({
      available: false,
      branch: "",
      changes: [],
      commits: [],
      error: "not a git repository",
    });
    const fileSpy = vi.spyOn(api, "file");

    renderExplorer("/w/ws-img-1/code?path=preview.png&diff=1");

    const img = await screen.findByRole("img", { name: "preview.png" });
    expect(img.getAttribute("src")).toContain("/api/workspaces/ws-img-1/file/raw");
    expect(img.getAttribute("src")).toContain("path=preview.png");
    expect(fileSpy).not.toHaveBeenCalled();
    expect(screen.queryByText("二进制文件")).not.toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "浅色背景" }));
    expect(screen.getByTestId("image-preview-canvas")).toHaveClass("bg-white");

    await user.click(screen.getByRole("button", { name: "100%" }));
    await waitFor(() => {
      expect(img).toHaveStyle({ width: "100%" });
    });
  });
});
