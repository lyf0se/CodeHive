import { describe, expect, it } from "vitest";

import { makeCursor, parseCursor, SessionClient } from "./sessionClient";

/**
 * 构造服务端 `to_event_item` 形状的条目（v1 翻译条目，载荷在 `data` 里）。
 * 用它来顺带验证 SessionClient 能同时吃 `data` 与 `payload` 两种帧形状。
 */
function item(seq: number, type = "assistant/delta", data: Record<string, unknown> = {}) {
  return { seq, event_id: `evt-${seq}`, type, supported: true, event: "delta", data };
}

/** 构造一个 baseline 帧（follow 首帧形状）。 */
function baseline(
  generation: number,
  tail: ReturnType<typeof item>[],
  projection: unknown = null,
  cursor?: string,
) {
  const lastSeq = tail.length ? tail[tail.length - 1].seq : 0;
  return {
    stream_id: "s1",
    generation,
    cursor: cursor ?? makeCursor(generation, lastSeq),
    tail_page: tail,
    projection_baseline: projection,
    header: null,
  };
}

/** 构造一个合法的 `LedgerEventView`（用于验证副本语义时向副本里塞脏数据）。 */
function view(seq: number) {
  return { seq, event_id: `evt-${seq}`, type: "assistant/delta", payload: {} };
}

function seqs(client: SessionClient): number[] {
  return client.window().map((view) => view.seq);
}

describe("SessionClient.applyBaseline", () => {
  it("新 generation 原子替换整个窗口", () => {
    const client = new SessionClient();
    client.applyBaseline(baseline(1, [item(1), item(2), item(3)]));
    expect(seqs(client)).toEqual([1, 2, 3]);

    const result = client.applyBaseline(baseline(2, [item(1), item(2)]));
    expect(result).toEqual({ generation: 2, replaced: true });
    expect(seqs(client)).toEqual([1, 2]); // 旧窗口 3 条被整体替换，不是合并
    expect(client.generation).toBe(2);
    expect(client.cursor).toBe("2:2");
  });

  it("同 generation 合并去重（不重复、保持升序）", () => {
    const client = new SessionClient();
    client.applyBaseline(baseline(1, [item(1), item(2), item(3)]));
    const result = client.applyBaseline(baseline(1, [item(2), item(3), item(4)]));
    expect(result.replaced).toBe(false);
    expect(seqs(client)).toEqual([1, 2, 3, 4]);
    expect(client.cursor).toBe("1:4");
  });

  it("同 generation 重复 baseline 不会清掉 gap 标记以外的既有事件", () => {
    const client = new SessionClient();
    client.applyBaseline(baseline(1, [item(1), item(2)]));
    client.applyBaseline(baseline(1, [item(1)]));
    expect(seqs(client)).toEqual([1, 2]);
  });
});

describe("SessionClient.applyAppend", () => {
  it("连续追加：窗口增长、cursor 更新", () => {
    const client = new SessionClient();
    client.applyBaseline(baseline(1, [item(1), item(2)]));
    const result = client.applyAppend({ events: [item(3), item(4)] });
    expect(result).toEqual({ gap: false, appended: 2 });
    expect(seqs(client)).toEqual([1, 2, 3, 4]);
    expect(client.cursor).toBe("1:4");
    expect(client.needsGapRepair()).toBe(false);
  });

  it("重复追加（幂等）不会产生重复事件", () => {
    const client = new SessionClient();
    client.applyBaseline(baseline(1, [item(1), item(2)]));
    expect(client.applyAppend([item(2), item(3)])).toEqual({ gap: false, appended: 1 });
    expect(seqs(client)).toEqual([1, 2, 3]);
  });

  it("跳号：置 gapPending、整批丢弃、窗口不被污染", () => {
    const client = new SessionClient();
    client.applyBaseline(baseline(1, [item(1), item(2), item(3)]));
    const result = client.applyAppend({ events: [item(5), item(6)] });

    expect(result).toEqual({ gap: true, appended: 0 });
    expect(client.needsGapRepair()).toBe(true);
    // 窗口完全不变：没有乱序、没有重复、没有半截拼入
    expect(seqs(client)).toEqual([1, 2, 3]);
    expect(client.cursor).toBe("1:3");
  });

  it("批次内部跳号（首条连续、后续跳）也整批丢弃", () => {
    const client = new SessionClient();
    client.applyBaseline(baseline(1, [item(1), item(2)]));
    const result = client.applyAppend({ events: [item(3), item(5)] });
    expect(result).toEqual({ gap: true, appended: 0 });
    expect(seqs(client)).toEqual([1, 2]);
    expect(client.needsGapRepair()).toBe(true);
  });
});

describe("SessionClient.applyPrepend", () => {
  it("向前插入历史页：有序去重", () => {
    const client = new SessionClient();
    client.applyBaseline(baseline(1, [item(5), item(6)]));
    const result = client.applyPrepend([item(3), item(4), item(5)]);
    expect(result).toEqual({ prepended: 2 });
    expect(seqs(client)).toEqual([3, 4, 5, 6]);
    // 追加语义仍以 head 为准，cursor 不因 prepend 回退
    expect(client.cursor).toBe("1:6");
  });
});

describe("SessionClient gap repair", () => {
  it("clearGap 后重新 append 连续事件即恢复", () => {
    const client = new SessionClient();
    client.applyBaseline(baseline(1, [item(1), item(2), item(3)]));
    expect(client.applyAppend([item(6)]).gap).toBe(true);
    expect(client.needsGapRepair()).toBe(true);

    client.clearGap();
    expect(client.needsGapRepair()).toBe(false);
    // 用 page(after_seq=3) 补齐的连续缺段重新 append
    expect(client.applyAppend([item(4), item(5), item(6)])).toEqual({
      gap: false,
      appended: 3,
    });
    expect(seqs(client)).toEqual([1, 2, 3, 4, 5, 6]);
    expect(client.cursor).toBe("1:6");
  });

  it("needsGapRepair 初始为 false", () => {
    const client = new SessionClient();
    expect(client.needsGapRepair()).toBe(false);
    expect(client.snapshot().gapPending).toBe(false);
  });
});

describe("SessionClient 副本与容错", () => {
  it("snapshot()/window() 返回副本，外部修改不影响内部", () => {
    const client = new SessionClient();
    client.applyBaseline(baseline(1, [item(1, "assistant/delta", { text: "hi" })]));

    const snap = client.snapshot();
    snap.eventWindow.push(view(99));
    snap.eventWindow[0].payload.text = "tampered";

    const win = client.window();
    win.push(view(100));
    win[0].payload.text = "also-tampered";

    const fresh = client.snapshot();
    expect(fresh.eventWindow).toHaveLength(1);
    expect(fresh.eventWindow[0].payload.text).toBe("hi");
  });

  it("空输入 / 未知帧容错，不抛异常", () => {
    const client = new SessionClient();
    expect(() => client.applyBaseline(null)).not.toThrow();
    expect(() => client.applyBaseline({})).not.toThrow();
    expect(() => client.applyBaseline("garbage")).not.toThrow();
    expect(() => client.applyAppend(null)).not.toThrow();
    expect(() => client.applyAppend([])).not.toThrow();
    expect(() => client.applyAppend({ events: [null, 42, { seq: "bad" }] })).not.toThrow();
    expect(() => client.applyPrepend(undefined)).not.toThrow();
    expect(() => client.mergeProjectionBaseline(undefined)).not.toThrow();

    expect(client.window()).toEqual([]);
    expect(client.needsGapRepair()).toBe(false);
  });

  it("generation 变化时 projectionBaseline 被替换为新值", () => {
    const client = new SessionClient();
    client.applyBaseline(
      baseline(1, [item(1)], { last_seq: 1, schema_version: 1, snapshot: { a: 1 } }),
    );
    expect(client.projectionBaseline).toEqual({
      last_seq: 1,
      schema_version: 1,
      snapshot: { a: 1 },
    });

    client.applyBaseline(
      baseline(2, [item(1)], { last_seq: 1, schema_version: 2, snapshot: { b: 2 } }),
    );
    expect(client.projectionBaseline).toEqual({
      last_seq: 1,
      schema_version: 2,
      snapshot: { b: 2 },
    });
  });

  it("cursor 解析/拼接与后端契约同形", () => {
    expect(makeCursor(3, 42)).toBe("3:42");
    expect(parseCursor("3:42")).toEqual({ generation: 3, seq: 42 });
    expect(parseCursor("bad")).toBeNull();
    expect(parseCursor(undefined)).toBeNull();
  });
});

describe("SessionClient 规模 sanity", () => {
  it("1000 条连续事件顺序追加（性能不脆弱，仅做功能+宽松上界）", () => {
    const client = new SessionClient();
    client.applyBaseline(baseline(1, [item(1)]));
    const batch = Array.from({ length: 1000 }, (_, index) => item(index + 2));

    const started = Date.now();
    const result = client.applyAppend({ events: batch });
    const elapsed = Date.now() - started;

    expect(result).toEqual({ gap: false, appended: 1000 });
    expect(client.window()).toHaveLength(1001);
    expect(client.cursor).toBe("1:1001");
    expect(elapsed).toBeLessThan(3000); // 宽松上界，避免机器抖动导致 flaky
  });
});
