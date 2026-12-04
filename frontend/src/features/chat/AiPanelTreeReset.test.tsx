import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, fireEvent, render, renderHook, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api } from "@/lib/api";

import { QUEUE_STORAGE_KEY, queueKey } from "./chatQueue";

const sessionMock = vi.hoisted(() => ({
  current: {} as Record<string, unknown>,
  calls: [] as unknown[][],
}));

vi.mock("./useChatSession", () => ({
  useChatSession: (...args: unknown[]) => {
    sessionMock.calls.push(args);
    return sessionMock.current;
  },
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

/** 手动控制的 Promise，用于制造“切换请求在途”的时间窗。 */
function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((res) => {
    resolve = res;
  });
  return { promise, resolve };
}

/** 派发全局快捷键命令（注册表在 lib/shortcuts.ts，通过 window 事件解耦）。 */
function dispatchCommand(command: string) {
  act(() => {
    window.dispatchEvent(new CustomEvent("codehive:command", { detail: command }));
  });
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  sessionMock.calls = [];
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

  it("归档当前会话时收起会话树入口", async () => {
    const user = userEvent.setup();
    const archiveSpy = vi
      .spyOn(api, "archiveConversation")
      .mockResolvedValue({} as never);

    renderPanel();
    await user.click(screen.getByRole("button", { name: "会话树" }));
    expect(
      await screen.findByRole("region", { name: "会话树" }),
    ).toBeInTheDocument();

    dispatchCommand("archiveConversation");

    await waitFor(() => {
      expect(archiveSpy).toHaveBeenCalledWith("ws-1", "conv-1");
    });
    // 归档后已无当前会话可导航，树入口必须同步收起。
    await waitFor(() => {
      expect(
        screen.queryByRole("region", { name: "会话树" }),
      ).not.toBeInTheDocument();
    });
  });

  it("关闭最后一个标签时收起会话树入口", async () => {
    const user = userEvent.setup();
    const startNewSession = vi.fn();
    sessionMock.current = makeSession({ startNewSession });

    renderPanel();
    await user.click(screen.getByRole("button", { name: "会话树" }));
    expect(
      await screen.findByRole("region", { name: "会话树" }),
    ).toBeInTheDocument();

    // 当前会话只有一个标签，关闭后回到空态。
    await user.click(await screen.findByRole("button", { name: "关闭标签" }));

    await waitFor(() => expect(startNewSession).toHaveBeenCalledTimes(1));
    expect(
      screen.queryByRole("region", { name: "会话树" }),
    ).not.toBeInTheDocument();
  });

  it("分支切换提交期间阻断发送与切换类快捷键，结束后恢复", async () => {
    const user = userEvent.setup();
    const send = vi.fn();
    const startNewSession = vi.fn();
    sessionMock.current = makeSession({
      input: "待发送草稿",
      send,
      startNewSession,
    });
    vi.spyOn(api, "getConversationTree").mockResolvedValue({
      active_entry_id: "n1",
      nodes: [
        {
          id: "n1",
          parent_id: null,
          kind: "message",
          role: "assistant",
          preview: "目标分支",
          created_at: 1,
        },
      ],
    });
    const gate = deferred<{
      conversation_id: string;
      entry_id: string;
      summary_added: boolean;
    }>();
    vi.spyOn(api, "switchConversationBranch").mockImplementation(
      () => gate.promise,
    );
    const archiveSpy = vi
      .spyOn(api, "archiveConversation")
      .mockResolvedValue({} as never);

    renderPanel();
    await user.click(screen.getByRole("button", { name: "会话树" }));
    await user.click(await screen.findByText("目标分支"));
    await user.click(screen.getByRole("button", { name: "切换分支" }));
    await waitFor(() => {
      expect(api.switchConversationBranch).toHaveBeenCalledTimes(1);
    });

    // 在途态已上抛给 useChatSession 的 blockSend 门控。
    await waitFor(() => {
      expect(sessionMock.calls.at(-1)?.[2]).toEqual({ blockSend: true });
    });

    // 发送按钮被阻断：不触发会话层的 send。
    // 确认弹窗为模态，背景面板对可访问性树隐藏，这里用 hidden 查询并直接派发点击。
    fireEvent.click(screen.getByRole("button", { name: "发送", hidden: true }));
    expect(send).not.toHaveBeenCalled();

    // 切换类全局快捷键全部不响应。
    dispatchCommand("archiveConversation");
    dispatchCommand("newConversation");
    dispatchCommand("forkConversation");
    dispatchCommand("closeTab");
    expect(archiveSpy).not.toHaveBeenCalled();
    expect(startNewSession).not.toHaveBeenCalled();

    // 切换完成后解除阻断，发送与快捷键恢复。
    await act(async () => {
      gate.resolve({
        conversation_id: "conv-1",
        entry_id: "n1",
        summary_added: false,
      });
      await gate.promise;
    });
    await waitFor(() => {
      expect(sessionMock.calls.at(-1)?.[2]).toEqual({ blockSend: false });
    });

    await user.click(screen.getByRole("button", { name: "发送" }));
    expect(send).toHaveBeenCalledTimes(1);

    dispatchCommand("newConversation");
    expect(startNewSession).toHaveBeenCalledTimes(1);
  });
});

describe("useChatSession · 分支切换在途阻断", () => {
  afterEach(() => {
    window.localStorage.clear();
  });

  it("blockSend 为 true 时拒绝发送且队列不自动出队，解除后自动继续", async () => {
    const actual = await vi.importActual<typeof import("./useChatSession")>(
      "./useChatSession",
    );
    vi.spyOn(api, "conversations").mockResolvedValue([]);
    const chatStreamSpy = vi
      .spyOn(api, "chatStream")
      .mockImplementation(async (_wsId, _body, handlers) => {
        handlers.onDone?.({
          conversation_id: "conv-q",
          message_id: "m-done",
          citations: [],
          content: "已发送",
        });
      });

    // 预置一条排队消息：切换在途期间不得自动出队。
    window.localStorage.setItem(
      QUEUE_STORAGE_KEY,
      JSON.stringify({
        [queueKey("ws-q", null)]: [
          { id: "q-1", text: "排队消息", workspaceId: "ws-q" },
        ],
      }),
    );

    const client = new QueryClient({
      defaultOptions: { queries: { retry: false } },
    });
    const wrapper = ({ children }: { children: ReactNode }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    );
    const { result, rerender } = renderHook(
      ({ block }: { block: boolean }) =>
        actual.useChatSession("ws-q", undefined, { blockSend: block }),
      { wrapper, initialProps: { block: true } },
    );

    await act(async () => {
      await result.current.send("直接发送");
    });
    expect(chatStreamSpy).not.toHaveBeenCalled();
    expect(result.current.queued).toHaveLength(1);

    // 解除阻断后，排队消息自动出队发送。
    rerender({ block: false });
    await waitFor(() => {
      expect(chatStreamSpy).toHaveBeenCalledTimes(1);
    });
    expect(chatStreamSpy).toHaveBeenCalledWith(
      "ws-q",
      expect.objectContaining({ message: "排队消息" }),
      expect.any(Object),
    );
  });
});
