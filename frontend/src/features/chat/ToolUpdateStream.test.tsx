import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, renderHook, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import { api, type ChatStreamHandlers } from "@/lib/api";
import type { ChatMessage } from "@/lib/types";
import { MessageRow } from "./MessageRow";
import { render } from "@testing-library/react";
import type { ChatStreamToolUpdate } from "@/lib/api";
import { useChatSession } from "./useChatSession";

function createTestWrapper() {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return function Wrapper({ children }: { children: ReactNode }) {
    return <QueryClientProvider client={client}>{children}</QueryClientProvider>;
  };
}

/** 启动一条挂起的聊天流，返回捕获的处理器与手动收尾函数。 */
function setupStreaming() {
  let captured: ChatStreamHandlers | undefined;
  let release!: () => void;
  vi.spyOn(api, "chatStream").mockImplementation(
    async (_wsId, _body, handlers) => {
      captured = handlers;
      await new Promise<void>((resolve, reject) => {
        release = resolve;
        handlers.signal?.addEventListener(
          "abort",
          () => reject(new DOMException("Aborted", "AbortError")),
          { once: true },
        );
      });
    },
  );
  const { result, unmount } = renderHook(() => useChatSession("ws-1"), {
    wrapper: createTestWrapper(),
  });
  let sendPromise!: Promise<void>;
  act(() => {
    sendPromise = result.current.send("请回答");
  });
  return {
    result,
    unmount,
    getHandlers: () => captured!,
    finish: async () => {
      release();
      await sendPromise;
    },
  };
}

function update(
  sequence: number,
  partial_output: string,
  stream: "stdout" | "stderr" = "stdout",
  tool_call_id = "call-1",
): ChatStreamToolUpdate {
  return {
    tool_call_id,
    tool_name: "bash",
    partial_output,
    sequence,
    stream,
  };
}

beforeEach(() => {
  useLocaleStore.setState({ locale: "zh" });
  window.localStorage.clear();
  vi.spyOn(api, "conversations").mockResolvedValue([]);
});

describe("useChatSession 消费 tool_update 增量", () => {
  it("按 sequence 去重与排序，分 stdout / stderr 累积展示", async () => {
    const { result, getHandlers, finish } = setupStreaming();
    await waitFor(() => expect(getHandlers()).toBeDefined());

    act(() => {
      const h = getHandlers();
      h.onToolUpdate?.(update(2, "second"));
      h.onToolUpdate?.(update(1, "first"));
      h.onToolUpdate?.(update(2, "duplicate"));
      h.onToolUpdate?.(update(3, "error-line", "stderr"));
    });

    const streaming = result.current.messages.at(-1)!;
    const state = streaming.toolStreams?.["call-1"];
    expect(state?.chunks.map((chunk) => chunk.sequence)).toEqual([1, 2, 3]);
    expect(state?.chunks.map((chunk) => chunk.text)).toEqual([
      "first",
      "second",
      "error-line",
    ]);
    expect(state?.chunks.map((chunk) => chunk.stream)).toEqual([
      "stdout",
      "stdout",
      "stderr",
    ]);

    await act(async () => {
      await finish();
    });
  });

  it("step 到达后衔接工具行，done 后清理增量缓冲避免与 output 重复", async () => {
    const { result, getHandlers, finish } = setupStreaming();
    await waitFor(() => expect(getHandlers()).toBeDefined());

    act(() => {
      const h = getHandlers();
      h.onToolUpdate?.(update(1, "running-output"));
      h.onStep?.({ id: "call-1", tool: "bash", status: "running" });
    });

    let streaming = result.current.messages.at(-1)!;
    // step 到达后工具行存在，且缓冲仍可继续追加。
    expect(streaming.steps?.find((step) => step.id === "call-1")).toMatchObject({
      tool: "bash",
      status: "running",
    });
    expect(streaming.toolStreams?.["call-1"].chunks).toHaveLength(1);

    act(() => {
      getHandlers().onStep?.({
        id: "call-1",
        tool: "bash",
        status: "done",
        output: "final-output",
      });
    });

    streaming = result.current.messages.at(-1)!;
    expect(streaming.steps?.find((step) => step.id === "call-1")?.output).toBe(
      "final-output",
    );
    expect(streaming.toolStreams?.["call-1"]).toBeUndefined();

    // 工具结束后的迟到增量不得复活缓冲。
    act(() => {
      getHandlers().onToolUpdate?.(update(2, "late-output"));
    });
    expect(result.current.messages.at(-1)!.toolStreams?.["call-1"]).toBeUndefined();

    await act(async () => {
      await finish();
    });
  });

  it("abort 后旧流的迟到增量被忽略", async () => {
    const { result, getHandlers, finish } = setupStreaming();
    await waitFor(() => expect(getHandlers()).toBeDefined());

    act(() => {
      getHandlers().onToolUpdate?.(update(1, "before-abort"));
    });
    expect(result.current.messages.at(-1)!.toolStreams?.["call-1"]).toBeDefined();

    await act(async () => {
      result.current.stop();
      await finish();
    });

    act(() => {
      getHandlers().onToolUpdate?.(update(2, "after-abort"));
    });
    const last = result.current.messages.at(-1)!;
    expect(last.toolStreams?.["call-1"]).toBeUndefined();
    expect(JSON.stringify(last)).not.toContain("after-abort");
  });

  it("openConversation 切会话后旧流迟到的增量被忽略", async () => {
    // mock 历史与状态为空，让 openConversation 走真实的 pending=false 切换路径。
    vi.spyOn(api, "messages").mockResolvedValue([]);
    vi.spyOn(api, "conversationStatus").mockResolvedValue({
      running: false,
      finished: true,
      last_seq: 0,
      pending_interactions: [],
      session_approval_rules: [],
    });
    // 用一条会自行收尾的流：发出 running step + 增量后 resolve（无 done），
    // 收尾时缓冲即被清空、pending 归零，这样 openConversation 能走真实切换路径。
    let captured!: ChatStreamHandlers;
    vi.spyOn(api, "chatStream").mockImplementation(
      async (_wsId, _body, handlers) => {
        captured = handlers;
        handlers.onStep?.({ id: "call-1", tool: "bash", status: "running" });
        handlers.onToolUpdate?.(update(1, "before-switch"));
      },
    );
    const { result } = renderHook(() => useChatSession("ws-1"), {
      wrapper: createTestWrapper(),
    });
    await act(async () => {
      await result.current.send("请回答");
    });

    expect(result.current.pending).toBe(false);
    // W2-P2-2：无 done 提前关闭走 settle 时会一并清空实时缓冲。
    expect(result.current.messages.at(-1)!.toolStreams).toBeUndefined();

    let switched = false;
    await act(async () => {
      switched = await result.current.openConversation("conv-2");
    });
    expect(switched).toBe(true);
    // 切换完成后历史为空；旧消息的缓冲不得残留。
    expect(result.current.messages).toHaveLength(0);

    act(() => {
      captured.onToolUpdate?.(update(2, "after-switch"));
    });
    expect(JSON.stringify(result.current.messages)).not.toContain("after-switch");
    expect(JSON.stringify(result.current.messages)).not.toContain("before-switch");
  });

  it("workspace 切换后清空缓冲，旧流的迟到增量被忽略", async () => {
    vi.spyOn(api, "messages").mockResolvedValue([]);
    vi.spyOn(api, "conversationStatus").mockResolvedValue({
      running: false,
      finished: true,
      last_seq: 0,
      pending_interactions: [],
      session_approval_rules: [],
    });
    let workspaceId = "ws-1";
    let captured: ChatStreamHandlers | undefined;
    let release!: () => void;
    vi.spyOn(api, "chatStream").mockImplementation(
      async (_wsId, _body, handlers) => {
        captured = handlers;
        await new Promise<void>((resolve, reject) => {
          release = resolve;
          handlers.signal?.addEventListener(
            "abort",
            () => reject(new DOMException("Aborted", "AbortError")),
            { once: true },
          );
        });
      },
    );
    const { result, rerender } = renderHook(
      () => useChatSession(workspaceId),
      { wrapper: createTestWrapper() },
    );
    let sendPromise!: Promise<void>;
    act(() => {
      sendPromise = result.current.send("请回答");
    });
    await waitFor(() => expect(captured).toBeDefined());

    act(() => {
      captured!.onToolUpdate?.(update(1, "before-workspace-switch"));
    });
    expect(result.current.messages.at(-1)!.toolStreams?.["call-1"]).toBeDefined();

    act(() => {
      workspaceId = "ws-2";
      rerender();
    });
    expect(result.current.messages).toHaveLength(0);

    act(() => {
      captured!.onToolUpdate?.(update(2, "after-workspace-switch"));
    });
    expect(JSON.stringify(result.current.messages)).not.toContain(
      "after-workspace-switch",
    );

    await act(async () => {
      release();
      await sendPromise;
    });
  });

  it("新会话后旧流的迟到增量被忽略", async () => {
    const { result, getHandlers, finish } = setupStreaming();
    await waitFor(() => expect(getHandlers()).toBeDefined());

    act(() => {
      getHandlers().onToolUpdate?.(update(1, "before-new"));
    });
    expect(result.current.messages.at(-1)!.toolStreams?.["call-1"]).toBeDefined();

    act(() => {
      result.current.startNewSession();
    });
    act(() => {
      getHandlers().onToolUpdate?.(update(2, "after-new"));
    });
    expect(result.current.messages).toHaveLength(0);

    await act(async () => {
      await finish();
    });
  });

  it("done 收尾后清理全部流式缓冲", async () => {
    const { result, getHandlers, finish } = setupStreaming();
    await waitFor(() => expect(getHandlers()).toBeDefined());

    act(() => {
      getHandlers().onToolUpdate?.(update(1, "pending"));
    });
    expect(result.current.messages.at(-1)!.toolStreams).toBeDefined();

    act(() => {
      getHandlers().onDone?.({
        conversation_id: "conv-1",
        message_id: "m-1",
        citations: [],
        content: "完成",
      });
    });
    await act(async () => {
      await finish();
    });

    expect(result.current.messages.at(-1)!.toolStreams).toBeUndefined();
  });

  it("无 done 提前关闭时清空实时缓冲并按失败收尾", async () => {
    const { result, getHandlers, finish } = setupStreaming();
    await waitFor(() => expect(getHandlers()).toBeDefined());

    act(() => {
      getHandlers().onStep?.({ id: "call-1", tool: "bash", status: "running" });
      getHandlers().onToolUpdate?.(update(1, "half-output"));
    });
    expect(result.current.messages.at(-1)!.toolStreams?.["call-1"]).toBeDefined();

    // 流直接关闭且没有 done 事件：按提前结束收尾。
    await act(async () => {
      await finish();
    });

    const settled = result.current.messages.at(-1)!;
    expect(settled.streaming).toBe(false);
    expect(settled.failed).toBe(true);
    expect(settled.toolStreams).toBeUndefined();
    expect(settled.steps?.find((step) => step.id === "call-1")?.status).toBe(
      "error",
    );
    expect(JSON.stringify(result.current.messages)).not.toContain("half-output");
  });

  it("无 done 提前关闭后，旧流迟到的 tool_update 不复活缓冲", async () => {
    const { result, getHandlers, finish } = setupStreaming();
    await waitFor(() => expect(getHandlers()).toBeDefined());

    act(() => {
      getHandlers().onStep?.({ id: "call-1", tool: "bash", status: "running" });
    });
    await act(async () => {
      await finish();
    });
    expect(result.current.messages.at(-1)!.toolStreams).toBeUndefined();

    // 流已收尾，迟到的增量不得把缓冲写回来。
    act(() => {
      getHandlers().onToolUpdate?.(update(1, "late-output"));
    });
    expect(result.current.messages.at(-1)!.toolStreams).toBeUndefined();
    expect(JSON.stringify(result.current.messages)).not.toContain("late-output");
  });

  it("旧流无 done 收尾被 streamToken 守卫拦截，不误伤切换后加载的消息", async () => {
    vi.spyOn(api, "messages").mockResolvedValue([
      { id: "m-1", role: "assistant", content: "历史回答" } as ChatMessage,
    ]);
    vi.spyOn(api, "conversationStatus").mockResolvedValue({
      running: false,
      finished: true,
      last_seq: 0,
      pending_interactions: [],
      session_approval_rules: [],
    });
    let captured!: ChatStreamHandlers;
    let release!: () => void;
    vi.spyOn(api, "chatStream").mockImplementation(
      async (_wsId, _body, handlers) => {
        captured = handlers;
        await new Promise<void>((resolve) => {
          release = resolve;
        });
      },
    );
    const { result } = renderHook(() => useChatSession("ws-1"), {
      wrapper: createTestWrapper(),
    });
    let sendPromise!: Promise<void>;
    act(() => {
      sendPromise = result.current.send("请回答");
    });
    await waitFor(() => expect(captured).toBeDefined());

    // 旧流先完成一个回合，气泡 id 已被服务端 id 取代。
    act(() => {
      captured.onTurnDone?.({
        conversation_id: "conv-1",
        message_id: "m-1",
        citations: [],
        content: "旧回答",
      });
    });

    // 用户新建会话（streamToken++），再切换会话加载出同 id 的历史消息。
    act(() => {
      result.current.startNewSession();
    });
    await act(async () => {
      expect(await result.current.openConversation("conv-2")).toBe(true);
    });
    expect(result.current.messages.at(-1)).toMatchObject({
      id: "m-1",
      content: "历史回答",
    });

    // 旧流此刻才以“无 done”关闭：守卫必须拦住它，不能把新加载的消息标记失败。
    await act(async () => {
      release();
      await sendPromise;
    });
    expect(result.current.messages.at(-1)).toMatchObject({
      id: "m-1",
      content: "历史回答",
    });
    expect(result.current.messages.at(-1)!.failed).toBeFalsy();
    expect(result.current.messages.at(-1)!.streaming).toBeFalsy();
  });
});

describe("工具实时输出的轻量 UI", () => {
  it("流式状态下按 stdout / stderr 分区展示增量文本", () => {
    useLocaleStore.setState({ locale: "zh" });
    render(
      <MessageRow
        message={{
          id: "msg-1",
          role: "assistant",
          content: "",
          streaming: true,
          toolStreams: {
            "call-1": {
              toolName: "bash",
              chunks: [
                { sequence: 1, text: "out-1", stream: "stdout" },
                { sequence: 2, text: "err-1", stream: "stderr" },
              ],
            },
          },
        }}
        onCitation={vi.fn()}
        onOpenFile={vi.fn()}
        onOpenRun={vi.fn()}
      />,
    );

    expect(screen.getByTestId("tool-live-output")).toHaveTextContent("bash");
    expect(screen.getByTestId("tool-live-stdout")).toHaveTextContent("out-1");
    expect(screen.getByTestId("tool-live-stderr")).toHaveTextContent("err-1");
  });
});
