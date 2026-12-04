import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api } from "@/lib/api";

const sessionMock = vi.hoisted(() => ({
  current: {} as Record<string, unknown>,
}));

vi.mock("./useChatSession", () => ({
  useChatSession: () => sessionMock.current,
}));

import { AiPanel } from "./AiPanel";

function makeSession(overrides: Record<string, unknown> = {}) {
  return {
    messages: [],
    input: "",
    setInput: vi.fn(),
    attachments: [],
    uploadingAttachments: false,
    addImageFiles: vi.fn(),
    removeAttachment: vi.fn(),
    pending: false,
    compaction: null,
    autoRetry: null,
    hasEarlier: false,
    loadingEarlier: false,
    loadEarlier: vi.fn(),
    queued: [],
    removeQueued: vi.fn(),
    conversationId: "conv-1",
    conversations: { data: [], isPending: false },
    conversationQuery: "",
    setConversationQuery: vi.fn(),
    conversationLimit: 50,
    loadMoreConversations: vi.fn(),
    startNewSession: vi.fn(),
    openConversation: vi.fn().mockResolvedValue(true),
    send: vi.fn(),
    interject: vi.fn(),
    regenerate: vi.fn(),
    editMessage: vi.fn(),
    stop: vi.fn(),
    interaction: null,
    resolveInteraction: vi.fn(),
    approvePlan: vi.fn(),
    ...overrides,
  };
}

function renderPanel(workspaceId = "ws-1") {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  const props = {
    workspaceName: "Workspace",
    hasIndex: true,
    width: 420,
    open: true,
    reviewMode: false,
    onToggleReview: vi.fn(),
    onClose: vi.fn(),
  };
  const ui = (wsId: string) => (
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <AiPanel workspaceId={wsId} {...props} />
      </MemoryRouter>
    </QueryClientProvider>
  );
  const view = render(ui(workspaceId));
  return {
    ...view,
    rerenderWorkspace: (wsId: string) => view.rerender(ui(wsId)),
  };
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  sessionMock.current = makeSession();
  vi.spyOn(api, "aiConfig").mockResolvedValue(null as never);
  vi.spyOn(api, "aiRegistry").mockResolvedValue({} as never);
  vi.spyOn(api, "gitStatus").mockResolvedValue({
    available: false,
    changes: [],
  } as never);
  vi.spyOn(api, "listTests").mockResolvedValue([]);
  vi.spyOn(api, "mcpServers").mockResolvedValue([]);
  vi.spyOn(api, "contextStats").mockResolvedValue({
    used: 0,
    limit: 1000,
  } as never);
  vi.spyOn(api, "getConversationWorktree").mockResolvedValue(null as never);
  vi.spyOn(api, "getConversationTree").mockResolvedValue({
    active_entry_id: null,
    nodes: [],
  });
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("AiPanel · 会话树入口生命周期", () => {
  it("新建会话时收起会话树入口", async () => {
    const user = userEvent.setup();
    const startNewSession = vi.fn();
    sessionMock.current = makeSession({ startNewSession });

    renderPanel();

    await user.click(screen.getByRole("button", { name: "会话树" }));
    expect(
      await screen.findByRole("region", { name: "会话树" }),
    ).toBeInTheDocument();

    // 头部与空态可能有同名按钮，按 DOM 顺序取头部入口。
    await user.click(
      screen.getAllByRole("button", { name: "新会话" })[0],
    );

    expect(startNewSession).toHaveBeenCalledTimes(1);
    expect(
      screen.queryByRole("region", { name: "会话树" }),
    ).not.toBeInTheDocument();
  });

  it("切换工作区时收起会话树入口", async () => {
    const user = userEvent.setup();

    const { rerenderWorkspace } = renderPanel("ws-1");

    await user.click(screen.getByRole("button", { name: "会话树" }));
    expect(
      await screen.findByRole("region", { name: "会话树" }),
    ).toBeInTheDocument();

    rerenderWorkspace("ws-2");

    await waitFor(() => {
      expect(
        screen.queryByRole("region", { name: "会话树" }),
      ).not.toBeInTheDocument();
    });
  });
});
