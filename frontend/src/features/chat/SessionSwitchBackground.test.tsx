import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api } from "@/lib/api";

import type { ChatMessage } from "@/lib/types";
import { useChatSession } from "./useChatSession";

function createWrapper() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  window.localStorage.clear();
  window.sessionStorage.clear();
});

afterEach(() => {
  vi.restoreAllMocks();
});

describe("会话运行中新增会话再切回不丢失对话", () => {
  it("运行中调用 startNewSession 不强杀后端会话，点回原会话时自动重连并恢复内容", async () => {
    vi.spyOn(api, "conversations").mockResolvedValue([]);
    const abortSpy = vi.spyOn(api, "abortConversation").mockResolvedValue({ aborted: true });

    let releaseFirstStream!: () => void;
    const firstStreamGate = new Promise<void>((resolve) => {
      releaseFirstStream = resolve;
    });

    vi.spyOn(api, "chatStream").mockImplementation(async (_wsId, _body, handlers) => {
      handlers.onMeta?.({
        conversation_id: "conv-a",
        citations: [],
        injection_warnings: [],
      });
      handlers.onDelta?.("正在后台思考...");
      await firstStreamGate;
    });

    const { result } = renderHook(() => useChatSession("ws-bg"), {
      wrapper: createWrapper(),
    });

    // 1. 会话 A 开始运行，尚未结束
    act(() => {
      void result.current.send("帮我分析一下代码");
    });
    await waitFor(() => {
      expect(result.current.pending).toBe(true);
      expect(result.current.conversationId).toBe("conv-a");
    });

    // 2. 运行中点击「新增会话」：只断开前端订阅，绝不能调用 abortConversation 杀死后台任务
    act(() => {
      result.current.startNewSession();
    });
    expect(abortSpy).not.toHaveBeenCalled();
    expect(result.current.conversationId).toBeNull();
    expect(result.current.pending).toBe(false);
    expect(result.current.messages).toEqual([]);

    // 3. 切回会话 A：后端仍在运行中，前端拉取已持久化用户消息并重连 SSE 增量流
    vi.spyOn(api, "conversationStatus").mockResolvedValue({
      running: true,
      finished: false,
      last_seq: 0,
      active_turn_start_seq: 0,
      active_user_message_id: "msg-user-1",
      pending_interactions: [],
    });
    vi.spyOn(api, "messages").mockResolvedValue([
      {
        id: "msg-user-1",
        role: "user",
        content: "帮我分析一下代码",
        citations: [],
        steps: [],
        created_at: "2026-12-08T10:55:00Z",
      },
    ]);

    let releaseReconnect!: () => void;
    const reconnectGate = new Promise<void>((resolve) => {
      releaseReconnect = resolve;
    });
    const reconnectSpy = vi
      .spyOn(api, "reconnectConversationStream")
      .mockImplementation(async (_wsId, _convId, handlers) => {
        handlers.onDelta?.("正在回复你的问题");
        await reconnectGate;
        handlers.onDone?.({
          conversation_id: "conv-a",
          message_id: "msg-assistant-1",
          citations: [],
          content: "正在回复你的问题（已完成）",
        });
      });

    await act(async () => {
      const opened = await result.current.openConversation("conv-a");
      expect(opened).toBe(true);
    });

    expect(reconnectSpy).toHaveBeenCalledWith(
      "ws-bg",
      "conv-a",
      expect.objectContaining({ afterSeq: 0 }),
    );
    await waitFor(() => {
      expect(result.current.conversationId).toBe("conv-a");
      expect(result.current.messages.some((m) => m.content.includes("帮我分析一下代码"))).toBe(true);
      expect(result.current.messages.some((m) => m.content.includes("正在回复你的问题"))).toBe(true);
    });

    // 4. 用户主动点「停止」仍必须调用 abortConversation 停止后端运行
    act(() => {
      result.current.stop();
    });
    expect(abortSpy).toHaveBeenCalledWith("ws-bg", "conv-a");

    releaseFirstStream();
    releaseReconnect();
  });

  it("重连运行中会话时复用已落库草稿气泡并重置重放，不产生重复气泡或双拼正文", async () => {
    vi.spyOn(api, "conversations").mockResolvedValue([]);
    vi.spyOn(api, "conversationStatus").mockResolvedValue({
      running: true,
      finished: false,
      last_seq: 1,
      active_turn_start_seq: 0,
      active_user_message_id: "u-draft-1",
      pending_interactions: [],
    });
    vi.spyOn(api, "messages").mockResolvedValue([
      {
        id: "u-draft-1",
        role: "user",
        content: "画一只鹈鹕",
        citations: [],
        steps: [],
        created_at: "2026-12-08T11:10:00Z",
      },
      {
        id: "a-draft-1",
        role: "assistant",
        content: "旧草稿正文",
        citations: [],
        steps: [
          { id: "think-0", tool: "thinking", kind: "reasoning", status: "running", text: "草稿思考" },
        ] as unknown as ChatMessage["steps"],
        created_at: "2026-12-08T11:10:02Z",
      },
    ]);
    vi.spyOn(api, "reconnectConversationStream").mockImplementation(
      async (_wsId, _convId, handlers) => {
        handlers.onDelta?.("重放完整正文");
        handlers.onDone?.({
          conversation_id: "conv-draft",
          message_id: "a-draft-1",
          citations: [],
          content: "重放完整正文",
        });
      },
    );

    const { result } = renderHook(() => useChatSession("ws-draft-reuse"), {
      wrapper: createWrapper(),
    });

    await act(async () => {
      await result.current.openConversation("conv-draft");
    });

    await waitFor(() => {
      expect(result.current.pending).toBe(false);
    });
    expect(result.current.messages).toHaveLength(2);
    expect(result.current.messages[1].id).toBe("a-draft-1");
    expect(result.current.messages[1].content).toBe("重放完整正文");
  });

  it("浏览器刷新重新挂载后自动恢复上次会话，主动新建会话会清除记忆", async () => {
    window.sessionStorage.setItem("codehive:last-conversation:ws-refresh", "conv-saved-9");
    vi.spyOn(api, "conversations").mockResolvedValue([]);
    vi.spyOn(api, "conversationStatus").mockResolvedValue({
      running: false,
      finished: true,
      last_seq: 0,
      pending_interactions: [],
    });
    const messagesSpy = vi.spyOn(api, "messages").mockResolvedValue([
      {
        id: "u-9",
        role: "user",
        content: "上次的问题",
        citations: [],
        steps: [],
        created_at: "2026-12-08T11:12:00Z",
      },
      {
        id: "a-9",
        role: "assistant",
        content: "",
        citations: [],
        steps: [
          {
            id: "think-0",
            tool: "thinking",
            kind: "reasoning",
            status: "error",
            text: "中断前已经思考的内容",
          },
        ] as unknown as ChatMessage["steps"],
        created_at: "2026-12-08T11:12:02Z",
      },
    ]);

    const { result } = renderHook(() => useChatSession("ws-refresh"), {
      wrapper: createWrapper(),
    });

    await waitFor(() => {
      expect(messagesSpy).toHaveBeenCalledWith("ws-refresh", "conv-saved-9", { limit: 50 });
      expect(result.current.conversationId).toBe("conv-saved-9");
    });
    expect(result.current.messages).toHaveLength(2);
    expect(result.current.messages[1].steps?.[0]?.text).toBe("中断前已经思考的内容");

    // 主动新建会话必须清除 sessionStorage，避免下次刷新跳回旧会话
    act(() => {
      result.current.startNewSession();
    });
    expect(result.current.conversationId).toBeNull();
    expect(window.sessionStorage.getItem("codehive:last-conversation:ws-refresh")).toBeNull();
  });
});
