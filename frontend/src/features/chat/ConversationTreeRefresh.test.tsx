import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { toast } from "sonner";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api } from "@/lib/api";

import { useChatSession } from "./useChatSession";

function createClient() {
  return new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
}

function createWrapper(client: QueryClient) {
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

/** 基础查询 mock：保证 hook 初始化时不产生真实网络请求。 */
function mockBasics() {
  vi.spyOn(api, "conversations").mockResolvedValue([]);
  vi.spyOn(api, "messages").mockResolvedValue([]);
  vi.spyOn(api, "conversationStatus").mockResolvedValue({
    running: false,
    finished: false,
    last_seq: 0,
    pending_interactions: [],
  });
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  window.localStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("会话树 · 回复完成刷新与并发切换反馈", () => {
  it("新回复完成后失效当前会话的会话树查询", async () => {
    const client = createClient();
    const invalidateSpy = vi.spyOn(client, "invalidateQueries");
    mockBasics();
    vi.spyOn(api, "chatStream").mockImplementation(
      async (_workspaceId, _body, handlers) => {
        handlers.onMeta?.({
          conversation_id: "conv-tree",
          citations: [],
          injection_warnings: [],
        });
        handlers.onDone?.({
          conversation_id: "conv-tree",
          message_id: "msg-tree-done",
          citations: [],
          content: "已完成",
        });
      },
    );

    const { result } = renderHook(() => useChatSession("ws-tree"), {
      wrapper: createWrapper(client),
    });

    await act(async () => {
      await result.current.send("首轮问题");
    });

    expect(invalidateSpy).toHaveBeenCalledWith({
      queryKey: ["conversation-tree", "ws-tree", "conv-tree"],
    });
  });

  it("生成中刷新会话被拒绝时给出提示，而不是静默吞掉", async () => {
    const client = createClient();
    mockBasics();
    let releaseStream!: () => void;
    const gate = new Promise<void>((resolve) => {
      releaseStream = resolve;
    });
    vi.spyOn(api, "chatStream").mockImplementation(
      async (_workspaceId, _body, handlers) => {
        handlers.onMeta?.({
          conversation_id: "conv-running",
          citations: [],
          injection_warnings: [],
        });
        await gate;
        handlers.onDone?.({
          conversation_id: "conv-running",
          message_id: "msg-running-done",
          citations: [],
          content: "done",
        });
      },
    );
    const toastSpy = vi.spyOn(toast, "info").mockImplementation(() => "1");

    const { result } = renderHook(() => useChatSession("ws-tree"), {
      wrapper: createWrapper(client),
    });

    let streamPromise!: Promise<void>;
    act(() => {
      streamPromise = result.current.send("首轮问题");
    });
    await waitFor(() => {
      expect(result.current.pending).toBe(true);
      expect(result.current.conversationId).toBe("conv-running");
    });

    let opened = true;
    await act(async () => {
      opened = await result.current.openConversation("conv-other");
    });

    expect(opened).toBe(false);
    expect(toastSpy).toHaveBeenCalledWith(
      "当前回合仍在生成，暂时无法切换会话，请在本回合结束后重试",
    );
    expect(result.current.conversationId).toBe("conv-running");

    await act(async () => {
      releaseStream();
      await streamPromise;
    });
  });
});
