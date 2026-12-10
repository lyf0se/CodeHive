import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { _consumeChatStreamResponse, api, type ChatStreamHandlers } from "@/lib/api";
import { useApprovalMode } from "@/store/approvalMode";
import { usePlanModeStore } from "@/store/planMode";
import { QUEUE_STORAGE_KEY, queueKey } from "./chatQueue";
import { useChatSession } from "./useChatSession";

function createTestWrapper() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

function makeSseResponse(frames: string[]): Response {
  const encoder = new TextEncoder();
  return {
    ok: true,
    status: 200,
    body: new ReadableStream<Uint8Array>({
      start(controller) {
        for (const frame of frames) controller.enqueue(encoder.encode(frame));
        controller.close();
      },
    }),
  } as unknown as Response;
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  usePlanModeStore.setState({ enabled: false });
  useApprovalMode.setState({ mode: "ask" });
  window.localStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("二次复查回归 · 后续消息排队自动出队、turn_done 兼容与 steer_applied 分发", () => {
  it("运行中 send() 先暂存后续消息队列，当前流完成后自动按 [u1, a1, u2, a2] 出队续发", async () => {
    vi.spyOn(api, "conversations").mockResolvedValue([]);

    let releaseFirst!: () => void;
    const firstGate = new Promise<void>((resolve) => {
      releaseFirst = resolve;
    });

    const chatStreamSpy = vi
      .spyOn(api, "chatStream")
      .mockImplementationOnce(async (_wsId, _body, handlers) => {
        handlers.onMeta?.({
          conversation_id: "conv-fu-1",
          citations: [],
          injection_warnings: [],
        });
        handlers.onDelta?.("第一轮回答");
        await firstGate;
        handlers.onDone?.({
          conversation_id: "conv-fu-1",
          message_id: "a1-db-id",
          citations: [],
          content: "第一轮完整回答",
        });
      })
      .mockImplementationOnce(async (_wsId, _body, handlers) => {
        handlers.onDelta?.("第二轮回答");
        handlers.onDone?.({
          conversation_id: "conv-fu-1",
          message_id: "a2-db-id",
          citations: [],
          content: "第二轮回答",
        });
      });

    const { result } = renderHook(() => useChatSession("ws-fu"), {
      wrapper: createTestWrapper(),
    });

    let firstSendPromise!: Promise<void>;
    act(() => {
      firstSendPromise = result.current.send("第一条问题");
    });

    await waitFor(() => {
      expect(result.current.pending).toBe(true);
      expect(result.current.conversationId).toBe("conv-fu-1");
    });

    // 运行期间发送追问先进入「后续消息」队列，不提前写入会话气泡
    await act(async () => {
      await result.current.send("第二条追问");
    });
    expect(result.current.queued.map((q) => q.text)).toEqual(["第二条追问"]);
    expect(result.current.messages.map((m) => [m.role, m.content])).toEqual([
      ["user", "第一条问题"],
      ["assistant", "第一轮回答"],
    ]);

    // 第一轮完成后自动出队发送第二条并完成渲染
    act(() => {
      releaseFirst();
    });
    await act(async () => {
      await firstSendPromise;
    });

    await waitFor(() => {
      expect(chatStreamSpy).toHaveBeenCalledTimes(2);
      expect(result.current.pending).toBe(false);
    });

    expect(
      result.current.messages.map((m) => ({
        role: m.role,
        content: m.content,
        streaming: Boolean(m.streaming),
      })),
    ).toEqual([
      { role: "user", content: "第一条问题", streaming: false },
      { role: "assistant", content: "第一轮完整回答", streaming: false },
      { role: "user", content: "第二条追问", streaming: false },
      { role: "assistant", content: "第二轮回答", streaming: false },
    ]);
  });

  it("在 stop() 暂停队列后，startNewSession() 与 openConversation() 均应重置 queuePaused 并自动继续出队", async () => {
    vi.spyOn(api, "conversations").mockResolvedValue([]);
    vi.spyOn(api, "messages").mockResolvedValue([]);
    vi.spyOn(api, "conversationStatus").mockResolvedValue({
      running: false,
      finished: false,
      last_seq: 0,
      pending_interactions: [],
    });

    // 预先在会话 B 中放入待发送消息，同时留空 __new__
    window.localStorage.setItem(
      QUEUE_STORAGE_KEY,
      JSON.stringify({
        [queueKey("ws-q", "conv-b")]: [
          {
            id: "q-item-b",
            text: "切换会话后自动发出的消息",
            workspaceId: "ws-q",
            conversationId: "conv-b",
          },
        ],
      }),
    );

    let releaseFirst!: () => void;
    const firstGate = new Promise<void>((resolve) => {
      releaseFirst = resolve;
    });
    const chatStreamSpy = vi
      .spyOn(api, "chatStream")
      .mockImplementationOnce(async () => {
        await firstGate;
      })
      .mockImplementation(async (_wsId, body, handlers) => {
        handlers.onDone?.({
          conversation_id: body.conversation_id ?? "conv-resumed",
          message_id: "m-done",
          citations: [],
          content: "自动出队成功",
        });
      });

    const { result } = renderHook(() => useChatSession("ws-q"), {
      wrapper: createTestWrapper(),
    });

    // 1. 先发起一条卡住的请求并排队第二条消息，然后调用 stop() 暂停队列
    let p1!: Promise<void>;
    act(() => {
      p1 = result.current.send("首条未完成消息");
    });
    await waitFor(() => expect(result.current.pending).toBe(true));

    await act(async () => {
      await result.current.send("被stop暂停的草稿消息");
    });
    expect(result.current.queued).toHaveLength(1);

    act(() => {
      result.current.stop();
      releaseFirst();
    });
    await act(async () => {
      await p1;
    });
    await waitFor(() => expect(result.current.pending).toBe(false));
    // queuePaused 为 true：仅发过首次请求，滞留队列不会自动发送
    expect(chatStreamSpy).toHaveBeenCalledTimes(1);
    expect(result.current.queued).toHaveLength(1);

    // 2. 调用 startNewSession()：应重置 queuePaused，滞留在 __new__ 的消息立即自动出队
    act(() => {
      result.current.startNewSession();
    });
    await waitFor(() => {
      expect(chatStreamSpy).toHaveBeenCalledWith(
        "ws-q",
        expect.objectContaining({ message: "被stop暂停的草稿消息" }),
        expect.any(Object),
      );
      expect(result.current.pending).toBe(false);
    });

    // 3. 再次 stop() 后调用 openConversation("conv-b")：同样重置 queuePaused 并自动出队 conv-b 的队列
    act(() => {
      result.current.stop();
    });
    await act(async () => {
      await result.current.openConversation("conv-b");
    });
    await waitFor(() => {
      expect(chatStreamSpy).toHaveBeenCalledWith(
        "ws-q",
        expect.objectContaining({
          conversation_id: "conv-b",
          message: "切换会话后自动发出的消息",
        }),
        expect.any(Object),
      );
    });
  });

  it("_consumeChatStreamResponse 正确分发 turn_done、turn_start 与 steer_applied 事件", async () => {
    const onTurnDone = vi.fn();
    const onTurnStart = vi.fn();
    const onSteerApplied = vi.fn();
    const onDone = vi.fn();

    const response = makeSseResponse([
      'event: steer_applied\ndata: {"message_ids":["u-steer"],"texts":["立即转向"]}\n\n',
      'event: turn_done\ndata: {"conversation_id":"c1","message_id":"a1","citations":[],"content":"r1"}\n\n',
      'event: turn_start\ndata: {"turn_index":2,"user_message_ids":["u2"]}\n\n',
      'event: done\ndata: {"conversation_id":"c1","message_id":"a2","citations":[],"content":"r2"}\n\n',
    ]);

    await _consumeChatStreamResponse(response, {
      onTurnDone,
      onTurnStart,
      onSteerApplied,
      onDone,
    });

    expect(onSteerApplied).toHaveBeenCalledWith({
      message_ids: ["u-steer"],
      texts: ["立即转向"],
    });
    expect(onTurnDone).toHaveBeenCalledWith(
      expect.objectContaining({ message_id: "a1", content: "r1" }),
    );
    expect(onTurnStart).toHaveBeenCalledWith({
      turn_index: 2,
      user_message_ids: ["u2"],
    });
    expect(onDone).toHaveBeenCalledWith(
      expect.objectContaining({ message_id: "a2", content: "r2" }),
    );
  });
});
