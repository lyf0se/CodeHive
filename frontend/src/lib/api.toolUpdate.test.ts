import { describe, expect, it, vi } from "vitest";

import { _consumeChatStreamResponse } from "@/lib/api";

/** 用自定义 ReadableStream 喂入任意 SSE 帧。 */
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

describe("聊天 SSE 的 tool_update 分发", () => {
  it("透传完整字段并把 stream 归一化为 stdout / stderr", async () => {
    const onToolUpdate = vi.fn();
    const response = makeSseResponse([
      'event: tool_update\ndata: {"tool_call_id":"call-1","tool_name":"bash","partial_output":"hello","sequence":3,"stream":"stdout"}\n\n',
      'event: tool_update\ndata: {"tool_call_id":"call-1","tool_name":"bash","partial_output":"oops","sequence":4,"stream":"stderr"}\n\n',
    ]);

    await _consumeChatStreamResponse(response, { onToolUpdate });

    expect(onToolUpdate).toHaveBeenNthCalledWith(1, {
      tool_call_id: "call-1",
      tool_name: "bash",
      partial_output: "hello",
      sequence: 3,
      stream: "stdout",
    });
    expect(onToolUpdate).toHaveBeenNthCalledWith(2, {
      tool_call_id: "call-1",
      tool_name: "bash",
      partial_output: "oops",
      sequence: 4,
      stream: "stderr",
    });
  });

  it("非法 stream 一律归为 stdout，数字 / 字符串字段做安全默认", async () => {
    const onToolUpdate = vi.fn();
    const response = makeSseResponse([
      'event: tool_update\ndata: {"tool_call_id":"call-2","tool_name":"run_tests","partial_output":"x","sequence":7,"stream":"weird"}\n\n',
      'event: tool_update\ndata: {"tool_call_id":12,"tool_name":null,"partial_output":42,"sequence":"8"}\n\n',
      'event: tool_update\ndata: {"sequence":"not-a-number"}\n\n',
    ]);

    await _consumeChatStreamResponse(response, { onToolUpdate });

    expect(onToolUpdate).toHaveBeenNthCalledWith(1, {
      tool_call_id: "call-2",
      tool_name: "run_tests",
      partial_output: "x",
      sequence: 7,
      stream: "stdout",
    });
    expect(onToolUpdate).toHaveBeenNthCalledWith(2, {
      tool_call_id: "",
      tool_name: "",
      partial_output: "",
      sequence: 8,
      stream: "stdout",
    });
    expect(onToolUpdate).toHaveBeenNthCalledWith(3, {
      tool_call_id: "",
      tool_name: "",
      partial_output: "",
      sequence: 0,
      stream: "stdout",
    });
  });

  it("data: null 归一化为空对象，未知事件安全忽略且不中断后续帧", async () => {
    const onToolUpdate = vi.fn();
    const onDelta = vi.fn();
    const response = makeSseResponse([
      "event: tool_update\ndata: null\n\n",
      'event: brand_new_event\ndata: {"foo":"bar"}\n\n',
      'event: delta\ndata: {"text":"后续"}\n\n',
    ]);

    await _consumeChatStreamResponse(response, { onToolUpdate, onDelta });

    expect(onToolUpdate).toHaveBeenCalledWith({
      tool_call_id: "",
      tool_name: "",
      partial_output: "",
      sequence: 0,
      stream: "stdout",
    });
    expect(onDelta).toHaveBeenCalledWith("后续");
  });
});
