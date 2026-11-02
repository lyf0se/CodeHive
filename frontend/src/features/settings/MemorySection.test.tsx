import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api } from "@/lib/api";
import type { MemoryEntry } from "@/lib/types";
import { MemorySection } from "./MemorySection";

const entry: MemoryEntry = {
  id: "a1b2c3d4-0000-0000-0000-000000000001",
  scope: "project",
  kind: "decision",
  title: "接口统一使用 SSE",
  content: "聊天接口使用 SSE。",
  files: ["backend/app/api/chat.py"],
  tags: ["api"],
  source: "auto",
  importance: 4,
  confidence: 0.9,
  pinned: true,
  use_count: 2,
  conversation_id: "6f1c0000-0000-0000-0000-000000000002",
  created_at: "2026-10-30T08:00:00Z",
  last_used_at: "2026-11-02T09:00:00Z",
};

function renderSection() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <MemoryRouter>
      <QueryClientProvider client={client}>
        <MemorySection workspaceId="ws-1" />
      </QueryClientProvider>
    </MemoryRouter>,
  );
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
});

describe("MemorySection", () => {
  it("renders entries and selects the first one", async () => {
    vi.spyOn(api, "memoryEntries").mockResolvedValue({
      items: [entry],
      total: 1,
      limit: 100,
      offset: 0,
    });

    renderSection();

    expect((await screen.findAllByText("接口统一使用 SSE")).length).toBeGreaterThan(0);
    expect(screen.getAllByText("聊天接口使用 SSE。").length).toBeGreaterThan(0);
    expect(screen.getAllByText("决策").length).toBeGreaterThan(0);
    expect(screen.getAllByText("backend/app/api/chat.py").length).toBeGreaterThan(0);
  });

  it("runs memory reflection", async () => {
    vi.spyOn(api, "memoryEntries").mockResolvedValue({
      items: [entry],
      total: 1,
      limit: 100,
      offset: 0,
    });
    const reflect = vi.spyOn(api, "reflectMemory").mockResolvedValue({
      merged: 1,
      superseded: 2,
      archived: 0,
      promoted: 1,
      skipped: false,
    });

    renderSection();
    await screen.findAllByText("接口统一使用 SSE");

    await userEvent.click(screen.getByTitle("整理记忆"));

    await waitFor(() => expect(reflect).toHaveBeenCalledWith("ws-1", true));
  });

  it("reloads with the debounced query", async () => {
    const spy = vi.spyOn(api, "memoryEntries").mockResolvedValue({
      items: [entry],
      total: 1,
      limit: 100,
      offset: 0,
    });

    renderSection();
    await screen.findAllByText("接口统一使用 SSE");

    await userEvent.type(screen.getByPlaceholderText("搜索记忆…"), "接口");

    await waitFor(() =>
      expect(spy).toHaveBeenLastCalledWith(
        "ws-1",
        expect.objectContaining({ query: "接口" }),
      ),
    );
  });
});
