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
});

/** 启动一次挂起的聊天流，返回捕获的处理器与手动收尾函数。 */
function setupStreaming() {
  let captured: ChatStreamHandlers | undefined;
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
});
