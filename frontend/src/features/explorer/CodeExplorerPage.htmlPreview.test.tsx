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
  id: "ws-html-1",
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

describe("CodeExplorerPage HTML 实时预览", () => {
  it("打开 ?path=hello.html&view=preview 时渲染安全沙箱 iframe，支持桌面/移动切换并切回源码", async () => {
    const user = userEvent.setup();
    vi.spyOn(api, "gitStatus").mockResolvedValue({
      available: false,
      branch: "",
      changes: [],
      commits: [],
      error: "not a git repository",
    });
    vi.spyOn(api, "file").mockResolvedValue({
      path: "hello.html",
      language: "html",
      content: "<!doctype html><html><body><h1>Hello</h1></body></html>",
      size_bytes: 52,
      line_count: 1,
      truncated: false,
      is_binary: false,
    });

    renderExplorer("/w/ws-html-1/code?path=hello.html&view=preview");

    const iframe = await screen.findByTestId("html-preview-iframe");
    expect(iframe.getAttribute("src")).toContain("/api/workspaces/ws-html-1/preview/hello.html");
    const sandboxAttr = iframe.getAttribute("sandbox") ?? "";
    expect(sandboxAttr).toContain("allow-scripts");
    expect(sandboxAttr).not.toContain("allow-same-origin");
    expect(iframe).toHaveClass("w-full");

    // 切换到 1:1 方框视口
    await user.click(screen.getByTestId("html-viewport-square"));
    await waitFor(() => {
      expect(screen.getByTestId("html-preview-iframe")).toHaveClass("aspect-square");
    });

    // 切换到移动端 390px 视口
    await user.click(screen.getByTestId("html-viewport-mobile"));
    await waitFor(() => {
      expect(screen.getByTestId("html-preview-iframe")).toHaveClass("w-[390px]");
    });

    // 切回桌面视口
    await user.click(screen.getByTestId("html-viewport-desktop"));
    await waitFor(() => {
      expect(screen.getByTestId("html-preview-iframe")).toHaveClass("w-full");
    });

    // 切换到「源码」视图查看 HTML 源码
    await user.click(screen.getByTestId("html-mode-source"));
    const codeViewer = await screen.findByTestId("mock-code-viewer");
    expect(codeViewer).toHaveTextContent("<h1>Hello</h1>");
  });
});
