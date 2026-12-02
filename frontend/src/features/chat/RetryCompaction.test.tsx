import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, render, renderHook, screen, waitFor } from "@testing-library/react";
import type { ReactNode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";

import { useLocaleStore } from "@/i18n";
import {
  _consumeChatStreamResponse,
  api,
  type ChatStreamHandlers,
} from "@/lib/api";
import { CompactionHint } from "./CompactionHint";
import { AutoRetryHint } from "./AutoRetryHint";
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
  window.localStorage.clear();
  vi.spyOn(api, "conversations").mockResolvedValue([]);
});

describe("聊天 SSE 的 retry / compaction 分发", () => {
  it("透传 retry 与 compaction 字段，未知事件被安全忽略且不中断后续帧", async () => {
    const onRetry = vi.fn();
    const onCompaction = vi.fn();
    const onDelta = vi.fn();
    const response = makeSseResponse([
      'event: retry\ndata: {"reason":"overflow","attempt":2}\n\n',
      'event: compaction\ndata: {"status":"start","reason":"overflow","applied":false,"tokens_before":1200,"tokens_after":0,"detail":"overflow"}\n\n',
      // 后端未来新增的未知事件：应静默忽略，不影响后续帧。
      'event: brand_new_event\ndata: {"foo":"bar"}\n\n',
      'event: compaction\ndata: {"status":"end","reason":"overflow","applied":true,"tokens_before":1200,"tokens_after":300,"detail":""}\n\n',
      'event: delta\ndata: {"text":"继续"}\n\n',
    ]);

    await _consumeChatStreamResponse(response, {
      onRetry,
      onCompaction,
      onDelta,
    });

    expect(onRetry).toHaveBeenCalledWith({ reason: "overflow", attempt: 2 });
    expect(onCompaction).toHaveBeenNthCalledWith(1, {
      status: "start",
      reason: "overflow",
      applied: false,
      tokens_before: 1200,
      tokens_after: 0,
      detail: "overflow",
    });
    expect(onCompaction).toHaveBeenNthCalledWith(2, {
      status: "end",
      reason: "overflow",
      applied: true,
      tokens_before: 1200,
      tokens_after: 300,
      detail: "",
    });
    expect(onDelta).toHaveBeenCalledWith("继续");
  });

  it("compaction payload 缺字段时退回安全默认值", async () => {
    const onCompaction = vi.fn();
    const response = makeSseResponse([
      'event: compaction\ndata: {"status":"weird"}\n\n',
    ]);

    await _consumeChatStreamResponse(response, { onCompaction });

    expect(onCompaction).toHaveBeenCalledWith({
      status: "start",
      reason: "",
      applied: false,
      tokens_before: 0,
      tokens_after: 0,
      detail: "",
    });
  });

  it("data: null 时 retry / compaction 使用安全默认值且不中断后续帧", async () => {
    const onCompaction = vi.fn();
    const onRetry = vi.fn();
    const onDelta = vi.fn();
    const response = makeSseResponse([
      "event: compaction\ndata: null\n\n",
      "event: retry\ndata: null\n\n",
      'event: delta\ndata: {"text":"后续"}\n\n',
    ]);

    await _consumeChatStreamResponse(response, {
      onCompaction,
      onRetry,
      onDelta,
    });

    expect(onCompaction).toHaveBeenCalledWith({
      status: "start",
      reason: "",
      applied: false,
      tokens_before: 0,
      tokens_after: 0,
      detail: "",
    });
    expect(onRetry).toHaveBeenCalledWith({ reason: "", attempt: 1 });
    expect(onDelta).toHaveBeenCalledWith("后续");
  });

  it("分发 auto_retry_start / auto_retry_end 并归一化非法字段与 data: null", async () => {
    const onAutoRetryStart = vi.fn();
    const onAutoRetryEnd = vi.fn();
    const response = makeSseResponse([
      'event: auto_retry_start\ndata: {"attempt":2,"max_attempts":3,"delay_s":1.5,"reason":"stream_error"}\n\n',
      'event: auto_retry_end\ndata: {"attempt":2,"status":"succeeded","error":""}\n\n',
      'event: auto_retry_end\ndata: {"attempt":3,"status":"unknown"}\n\n',
      "event: auto_retry_start\ndata: null\n\n",
      "event: auto_retry_end\ndata: null\n\n",
    ]);

    await _consumeChatStreamResponse(response, {
      onAutoRetryStart,
      onAutoRetryEnd,
    });

    expect(onAutoRetryStart).toHaveBeenNthCalledWith(1, {
      attempt: 2,
      max_attempts: 3,
      delay_s: 1.5,
      reason: "stream_error",
    });
    expect(onAutoRetryStart).toHaveBeenNthCalledWith(2, {
      attempt: 0,
      max_attempts: 0,
      delay_s: 0,
      reason: "",
    });
    expect(onAutoRetryEnd).toHaveBeenNthCalledWith(1, {
      attempt: 2,
      status: "succeeded",
      error: "",
    });
    expect(onAutoRetryEnd).toHaveBeenNthCalledWith(2, {
      attempt: 3,
      status: "succeeded",
      error: "",
    });
    expect(onAutoRetryEnd).toHaveBeenNthCalledWith(3, {
      attempt: 0,
      status: "succeeded",
      error: "",
    });
  });
});

/** 启动一次挂起的聊天流，返回捕获的处理器与手动收尾函数。 */
function setupStreaming() {
  let captured: ChatStreamHandlers | undefined;
  let release!: () => void;
  // 模拟真实 fetch：abort 时流以 AbortError 结束，触发 executeAssistantStream 的收尾。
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
  const { result } = renderHook(() => useChatSession("ws-1"), {
    wrapper: createTestWrapper(),
  });
  let sendPromise!: Promise<void>;
  act(() => {
    sendPromise = result.current.send("请回答");
  });
  return {
    result,
    getHandlers: () => captured!,
    finish: async () => {
      release();
      await sendPromise;
    },
  };
}

describe("useChatSession 消费 retry / compaction", () => {
  it("retry 清空失败尝试的正文与流式片段，重试内容从干净状态开始", async () => {
    const { result, getHandlers, finish } = setupStreaming();
    await waitFor(() => expect(getHandlers()).toBeDefined());

    act(() => {
      getHandlers().onDelta?.("截断片段");
      getHandlers().onPart?.({ kind: "reasoning", text: "失败思考" });
    });

    let streaming = result.current.messages.at(-1)!;
    expect(streaming.content).toBe("截断片段");
    expect(streaming.steps?.some((step) => step.text === "失败思考")).toBe(true);

    act(() => {
      getHandlers().onRetry?.({ reason: "overflow", attempt: 1 });
    });

    streaming = result.current.messages.at(-1)!;
    expect(streaming.content).toBe("");
    expect(streaming.reasoning).toBe("");
    expect(streaming.steps?.some((step) => step.text === "失败思考")).toBe(false);
    // 不得产生重复气泡。
    expect(result.current.messages.filter((item) => item.role === "assistant")).toHaveLength(1);

    act(() => {
      getHandlers().onDelta?.("完整回答");
      getHandlers().onDone?.({
        conversation_id: "conv-1",
        message_id: "m-1",
        citations: [],
        content: "完整回答",
      });
    });
    await act(async () => {
      await finish();
    });

    const final = result.current.messages.at(-1)!;
    expect(final.id).toBe("m-1");
    expect(final.content).toBe("完整回答");
    expect(final.content).not.toContain("截断片段");
    expect(result.current.messages).toHaveLength(2);
  });

  it("compaction 暴露压缩状态，并在回合结束后清理", async () => {
    const { result, getHandlers, finish } = setupStreaming();
    await waitFor(() => expect(getHandlers()).toBeDefined());

    act(() => {
      getHandlers().onCompaction?.({
        status: "start",
        reason: "overflow",
        applied: false,
        tokens_before: 1200,
        tokens_after: 0,
        detail: "",
      });
    });
    expect(result.current.compaction).toMatchObject({ status: "start", tokens_before: 1200 });

    act(() => {
      getHandlers().onCompaction?.({
        status: "end",
        reason: "overflow",
        applied: true,
        tokens_before: 1200,
        tokens_after: 300,
        detail: "",
      });
    });
    expect(result.current.compaction).toMatchObject({
      status: "end",
      applied: true,
      tokens_after: 300,
    });

    act(() => {
      getHandlers().onDelta?.("继续回答");
      getHandlers().onDone?.({
        conversation_id: "conv-1",
        message_id: "m-2",
        citations: [],
        content: "继续回答",
      });
    });
    await act(async () => {
      await finish();
    });
    expect(result.current.compaction).toBeNull();
  });

  it("retry 保留已完成的 tool / think 步骤，只清除 running 的 text 片段", async () => {
    const { result, getHandlers, finish } = setupStreaming();
    await waitFor(() => expect(getHandlers()).toBeDefined());

    act(() => {
      getHandlers().onStep?.({ id: "tool-1", tool: "read_file", status: "running" });
      getHandlers().onStep?.({
        id: "tool-1",
        tool: "read_file",
        status: "done",
        summary: "读取完成",
      });
      getHandlers().onStep?.({
        id: "think-0",
        tool: "thinking",
        kind: "reasoning",
        status: "done",
        text: "已完成的思考",
      });
      getHandlers().onPart?.({ kind: "text", text: "进行中的文本片段" });
      getHandlers().onDelta?.("半截正文");
    });

    act(() => {
      getHandlers().onRetry?.({ reason: "overflow", attempt: 1 });
    });

    const retried = result.current.messages.at(-1)!;
    expect(retried.content).toBe("");
    const steps = retried.steps ?? [];
    expect(steps.map((step) => step.id)).toEqual(
      expect.arrayContaining(["tool-1", "think-0"]),
    );
    expect(steps.find((step) => step.id === "tool-1")).toMatchObject({
      status: "done",
    });
    expect(steps.find((step) => step.id === "think-0")).toMatchObject({
      status: "done",
      text: "已完成的思考",
    });
    expect(steps.some((step) => step.text === "进行中的文本片段")).toBe(false);

    await act(async () => {
      await finish();
    });
  });

  it("已显示 compaction 后调用 openConversation 会立即清空提示", async () => {
    const { result, getHandlers, finish } = setupStreaming();
    await waitFor(() => expect(getHandlers()).toBeDefined());

    act(() => {
      getHandlers().onCompaction?.({
        status: "start",
        reason: "overflow",
        applied: false,
        tokens_before: 1200,
        tokens_after: 0,
        detail: "",
      });
    });
    expect(result.current.compaction).not.toBeNull();

    let openPromise!: Promise<boolean>;
    act(() => {
      openPromise = result.current.openConversation("conv-2");
    });
    expect(result.current.compaction).toBeNull();

    await act(async () => {
      await openPromise;
    });
    // 当前流仍在进行，切换被 pending 拒绝，但旧压缩提示已撤销。
    expect(result.current.pending).toBe(true);
    await act(async () => {
      await finish();
    });
  });

  it("abort 后清空 compaction，旧流迟到的事件被守卫忽略", async () => {
    const { result, getHandlers } = setupStreaming();
    await waitFor(() => expect(getHandlers()).toBeDefined());

    act(() => {
      getHandlers().onCompaction?.({
        status: "start",
        reason: "overflow",
        applied: false,
        tokens_before: 1200,
        tokens_after: 0,
        detail: "",
      });
    });
    expect(result.current.compaction).not.toBeNull();

    act(() => {
      result.current.stop();
    });
    await waitFor(() => expect(result.current.compaction).toBeNull());

    act(() => {
      getHandlers().onCompaction?.({
        status: "end",
        reason: "overflow",
        applied: true,
        tokens_before: 1200,
        tokens_after: 300,
        detail: "",
      });
    });
    expect(result.current.compaction).toBeNull();
  });

  it("流中新建会话后，旧流迟到的 compaction 不会写回", async () => {
    const { result, getHandlers } = setupStreaming();
    await waitFor(() => expect(getHandlers()).toBeDefined());

    act(() => {
      getHandlers().onCompaction?.({
        status: "start",
        reason: "overflow",
        applied: false,
        tokens_before: 1200,
        tokens_after: 0,
        detail: "",
      });
    });
    expect(result.current.compaction).not.toBeNull();

    act(() => {
      result.current.startNewSession();
    });
    expect(result.current.compaction).toBeNull();
    expect(result.current.messages).toHaveLength(0);

    act(() => {
      getHandlers().onCompaction?.({
        status: "end",
        reason: "overflow",
        applied: true,
        tokens_before: 1200,
        tokens_after: 300,
        detail: "",
      });
    });
    expect(result.current.compaction).toBeNull();
  });

  it("切换 workspace 后旧流的 compaction 不会写回", async () => {
    let captured: ChatStreamHandlers | undefined;
    vi.spyOn(api, "chatStream").mockImplementation(async (_ws, _body, handlers) => {
      captured = handlers;
      await new Promise<void>((_resolve, reject) => {
        handlers.signal?.addEventListener(
          "abort",
          () => reject(new DOMException("Aborted", "AbortError")),
          { once: true },
        );
      });
    });

    const { result, rerender } = renderHook(
      ({ ws }: { ws: string }) => useChatSession(ws),
      { wrapper: createTestWrapper(), initialProps: { ws: "ws-1" } },
    );
    let sendPromise!: Promise<void>;
    act(() => {
      sendPromise = result.current.send("请回答");
    });
    await waitFor(() => expect(captured).toBeDefined());

    act(() => {
      captured!.onCompaction?.({
        status: "start",
        reason: "overflow",
        applied: false,
        tokens_before: 1200,
        tokens_after: 0,
        detail: "",
      });
    });
    expect(result.current.compaction).not.toBeNull();

    await act(async () => {
      rerender({ ws: "ws-2" });
    });
    await waitFor(() => expect(result.current.compaction).toBeNull());

    act(() => {
      captured!.onCompaction?.({
        status: "end",
        reason: "overflow",
        applied: true,
        tokens_before: 1200,
        tokens_after: 300,
        detail: "",
      });
    });
    expect(result.current.compaction).toBeNull();
    await act(async () => {
      await sendPromise;
    });
  });

  it("重连流的 compaction 在流结束后清理", async () => {
    vi.spyOn(api, "messages").mockResolvedValue([]);
    vi.spyOn(api, "conversationStatus").mockResolvedValue({
      running: true,
      finished: false,
      last_seq: 0,
      pending_interactions: [],
    });
    let reconnectHandlers: ChatStreamHandlers | undefined;
    let release!: () => void;
    vi.spyOn(api, "reconnectConversationStream").mockImplementation(
      async (_ws, _conv, handlers) => {
        reconnectHandlers = handlers;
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

    const { result } = renderHook(() => useChatSession("ws-1"), {
      wrapper: createTestWrapper(),
    });
    let openPromise!: Promise<boolean>;
    act(() => {
      openPromise = result.current.openConversation("conv-r");
    });
    await waitFor(() => expect(reconnectHandlers).toBeDefined());

    act(() => {
      reconnectHandlers!.onCompaction?.({
        status: "start",
        reason: "overflow",
        applied: false,
        tokens_before: 1200,
        tokens_after: 0,
        detail: "",
      });
    });
    expect(result.current.compaction).not.toBeNull();

    act(() => {
      reconnectHandlers!.onCompaction?.({
        status: "end",
        reason: "overflow",
        applied: true,
        tokens_before: 1200,
        tokens_after: 300,
        detail: "",
      });
      reconnectHandlers!.onDone?.({
        conversation_id: "conv-r",
        message_id: "m-r",
        citations: [],
        content: "ok",
      });
      release();
    });

    await act(async () => {
      await openPromise;
    });
    await waitFor(() => expect(result.current.compaction).toBeNull());
  });

  it("auto_retry_start 清空半截正文并保留已完成的 tool / think 步骤", async () => {
    const { result, getHandlers, finish } = setupStreaming();
    await waitFor(() => expect(getHandlers()).toBeDefined());

    act(() => {
      getHandlers().onStep?.({ id: "tool-2", tool: "bash", status: "running" });
      getHandlers().onStep?.({
        id: "tool-2",
        tool: "bash",
        status: "done",
        summary: "命令完成",
      });
      getHandlers().onStep?.({
        id: "think-1",
        tool: "thinking",
        kind: "reasoning",
        status: "done",
        text: "已完成的思考",
      });
      getHandlers().onPart?.({ kind: "reasoning", text: "失败中的思考" });
      getHandlers().onDelta?.("断流前的半截正文");
    });

    act(() => {
      getHandlers().onAutoRetryStart?.({
        attempt: 2,
        max_attempts: 3,
        delay_s: 1.5,
        reason: "stream_error",
      });
    });

    const msg = result.current.messages.at(-1)!;
    expect(msg.content).toBe("");
    expect(msg.reasoning).toBe("");
    const steps = msg.steps ?? [];
    expect(steps.map((step) => step.id)).toEqual(
      expect.arrayContaining(["tool-2", "think-1"]),
    );
    expect(steps.some((step) => step.text === "失败中的思考")).toBe(false);
    expect(result.current.autoRetry).toMatchObject({
      kind: "start",
      attempt: 2,
      max_attempts: 3,
    });

    await act(async () => {
      await finish();
    });
  });

  it("auto_retry_end 展示结果状态，并在流结束后清理", async () => {
    const { result, getHandlers, finish } = setupStreaming();
    await waitFor(() => expect(getHandlers()).toBeDefined());

    act(() => {
      getHandlers().onAutoRetryStart?.({
        attempt: 1,
        max_attempts: 3,
        delay_s: 0.5,
        reason: "stream_error",
      });
    });
    expect(result.current.autoRetry).toMatchObject({ kind: "start", attempt: 1 });

    act(() => {
      getHandlers().onAutoRetryEnd?.({
        attempt: 1,
        status: "failed",
        error: "boom",
      });
    });
    expect(result.current.autoRetry).toMatchObject({
      kind: "end",
      attempt: 1,
      status: "failed",
    });

    act(() => {
      getHandlers().onDelta?.("重试后的回答");
      getHandlers().onDone?.({
        conversation_id: "conv-1",
        message_id: "m-ar",
        citations: [],
        content: "重试后的回答",
      });
    });
    await act(async () => {
      await finish();
    });

    expect(result.current.autoRetry).toBeNull();
    expect(result.current.messages.at(-1)?.content).toBe("重试后的回答");
  });

  it("新建会话后旧流的 auto_retry 事件被守卫忽略", async () => {
    const { result, getHandlers } = setupStreaming();
    await waitFor(() => expect(getHandlers()).toBeDefined());

    act(() => {
      getHandlers().onAutoRetryStart?.({
        attempt: 1,
        max_attempts: 2,
        delay_s: 0,
        reason: "",
      });
    });
    expect(result.current.autoRetry).not.toBeNull();

    act(() => {
      result.current.startNewSession();
    });
    expect(result.current.autoRetry).toBeNull();

    act(() => {
      getHandlers().onAutoRetryStart?.({
        attempt: 2,
        max_attempts: 2,
        delay_s: 0,
        reason: "",
      });
      getHandlers().onAutoRetryEnd?.({
        attempt: 2,
        status: "succeeded",
        error: "",
      });
    });
    expect(result.current.autoRetry).toBeNull();
  });
});

describe("CompactionHint 状态条", () => {
  it("按生命周期展示进行中 / 已压缩 / 未生效", () => {
    const base = {
      reason: "overflow",
      tokens_before: 1200,
      tokens_after: 0,
      detail: "",
    };
    const { rerender } = render(
      <CompactionHint compaction={{ ...base, status: "start", applied: false }} />,
    );
    expect(screen.getByRole("status")).toHaveTextContent("上下文压缩中…");

    rerender(
      <CompactionHint
        compaction={{ ...base, status: "end", applied: true, tokens_after: 300 }}
      />,
    );
    expect(screen.getByRole("status")).toHaveTextContent("上下文已压缩");

    rerender(
      <CompactionHint compaction={{ ...base, status: "end", applied: false }} />,
    );
    expect(screen.getByRole("status")).toHaveTextContent("上下文压缩未生效");

    rerender(<CompactionHint compaction={null} />);
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("title 只展示 token 数与已知 detail 文案，未知 code 不泄露", () => {
    const { rerender } = render(
      <CompactionHint
        compaction={{
          status: "end",
          reason: "overflow",
          applied: false,
          tokens_before: 1200,
          tokens_after: 900,
          detail: "no_cut_point",
        }}
      />,
    );
    let title = screen.getByRole("status").getAttribute("title");
    expect(title).toContain("未找到可安全截断的位置");
    expect(title).toContain("1200 → 900 tokens");
    expect(title).not.toContain("no_cut_point");

    rerender(
      <CompactionHint
        compaction={{
          status: "end",
          reason: "overflow",
          applied: false,
          tokens_before: 1200,
          tokens_after: 900,
          detail: "internal_secret",
        }}
      />,
    );
    title = screen.getByRole("status").getAttribute("title");
    expect(title).toBe("1200 → 900 tokens");
    expect(title).not.toContain("internal_secret");

    rerender(
      <CompactionHint
        compaction={{
          status: "end",
          reason: "overflow",
          applied: false,
          tokens_before: 0,
          tokens_after: 0,
          detail: "internal_secret",
        }}
      />,
    );
    expect(screen.getByRole("status").getAttribute("title")).toBeNull();
  });
});

describe("AutoRetryHint 状态条", () => {
  it("按自动重试状态展示文案，空状态不渲染", () => {
    const { rerender } = render(
      <AutoRetryHint
        autoRetry={{
          kind: "start",
          attempt: 2,
          max_attempts: 3,
          delay_s: 1.5,
          reason: "stream_error",
        }}
      />,
    );
    expect(screen.getByRole("status")).toHaveTextContent("第 2/3 次");

    rerender(
      <AutoRetryHint
        autoRetry={{ kind: "end", attempt: 2, status: "succeeded", error: "" }}
      />,
    );
    expect(screen.getByRole("status")).toHaveTextContent("已自动重试成功（第 2 次）");

    rerender(
      <AutoRetryHint
        autoRetry={{ kind: "end", attempt: 2, status: "failed", error: "boom" }}
      />,
    );
    expect(screen.getByRole("status")).toHaveTextContent("自动重试失败（第 2 次）");

    rerender(
      <AutoRetryHint
        autoRetry={{ kind: "end", attempt: 2, status: "aborted", error: "" }}
      />,
    );
    expect(screen.getByRole("status")).toHaveTextContent("自动重试已取消");

    rerender(<AutoRetryHint autoRetry={null} />);
    expect(screen.queryByRole("status")).toBeNull();
  });
});
