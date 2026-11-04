import { describe, expect, it } from "vitest";

import { readSSE } from "@/lib/sse";

/** 用自定义 ReadableStream 喂入任意切分的 chunk 序列。 */
function streamOf(chunks: string[]): Response {
  const encoder = new TextEncoder();
  return {
    body: new ReadableStream<Uint8Array>({
      start(controller) {
        for (const chunk of chunks) controller.enqueue(encoder.encode(chunk));
        controller.close();
      },
    }),
  } as unknown as Response;
}

async function collect(chunks: string[]) {
  const out: { event: string; payload: Record<string, unknown> }[] = [];
  for await (const message of readSSE(streamOf(chunks))) out.push(message);
  return out;
}

describe("readSSE", () => {
  it("parses event + data frames", async () => {
    const frames = await collect([
      'event: meta\ndata: {"a":1}\n\n',
      'event: delta\ndata: {"text":"hi"}\n\n',
    ]);
    expect(frames).toEqual([
      { event: "meta", payload: { a: 1 } },
      { event: "delta", payload: { text: "hi" } },
    ]);
  });

  it("reassembles frames split across chunk boundaries", async () => {
    const whole = 'event: delta\ndata: {"text":"你"}\n\nevent: delta\ndata: {"text":"好"}\n\n';
    // 在每个可能的切分点都不丢帧（覆盖缓冲区拼接逻辑）。
    for (let cut = 1; cut < whole.length; cut += 1) {
      const frames = await collect([whole.slice(0, cut), whole.slice(cut)]);
      expect(frames.map((frame) => frame.payload.text)).toEqual(["你", "好"]);
    }
  });

  it("normalises CRLF line endings", async () => {
    const frames = await collect(['event: delta\r\ndata: {"text":"x"}\r\n\r\n']);
    expect(frames).toEqual([{ event: "delta", payload: { text: "x" } }]);
  });

  it("joins multi-line data payloads", async () => {
    const frames = await collect(['data: {"a":\ndata: 1}\n\n']);
    expect(frames[0].payload).toEqual({ a: 1 });
  });

  it("skips frames without data or with invalid JSON", async () => {
    const frames = await collect([
      "event: ping\n\n",
      "event: delta\ndata: not-json\n\n",
      'event: delta\ndata: {"ok":true}\n\n',
    ]);
    expect(frames).toEqual([{ event: "delta", payload: { ok: true } }]);
  });

  it("flushes a trailing frame without the final blank line", async () => {
    const frames = await collect(['event: done\ndata: {"id":"1"}']);
    expect(frames).toEqual([{ event: "done", payload: { id: "1" } }]);
  });

  it("defaults the event name to message", async () => {
    const frames = await collect(['data: {"x":1}\n\n']);
    expect(frames[0].event).toBe("message");
  });
});
