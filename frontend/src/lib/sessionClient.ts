/**
 * H2/H5 收口：Browser `SessionClient`（纯状态机，与 transport 完全解耦）。
 *
 * 依据 docs/25 §6.3（Host/Client 边界）与 §9.3：
 *
 * > Browser `SessionClient` 只维护 `eventWindow + cursor + generation +
 * > projectionBaseline`，负责 baseline/replace/append/prepend/gap repair；
 * > 组件不接触 raw event 或 transport。
 *
 * 本文件只做「帧 → 窗口状态」的纯转换，**不 fetch、不 import `api.ts` / `sse.ts`**，
 * 也不依赖 DOM / 计时器，便于在 Vitest 里直接单测。真正的 `follow` / `page` 网络
 * 与重连属于后续切片，不在本模块内。
 *
 * 服务端帧契约（以 `backend/app/harness/sse_compat.py` 为准）：
 *
 * - `baseline_frame`（follow 首帧）：`{ stream_id, generation, cursor, tail_page,
 *   projection_baseline, header? }`，`tail_page` 每项是 `to_event_item` 的形状
 *   `{ seq, event_id, type, supported, event, data }`；
 * - `page_frame`（follow 的 `append` 帧 / page 接口）：`{ stream_id, cursor,
 *   events: [...], gap?: boolean }`。
 *
 * 因此 `toView` 同时接受 `payload`（ledger 原始形状）与 `data`（v1 翻译条目
 * 形状），把两种来源都收成统一的 `LedgerEventView`。
 */

/** 组件渲染用的事件视图：只暴露已翻译/已定型的数据，不含 transport 细节。 */
export interface LedgerEventView {
  /** ledger 内单调递增的事件序号（窗口内唯一、升序）。 */
  seq: number;
  /** ledger 事件 id（服务端稳定标识）。 */
  event_id: string;
  /** ledger 事件 discriminator，如 `user/message`、`tool/result`。 */
  type: string;
  /** 事件载荷（深拷贝后持有，外部改动不影响窗口）。 */
  payload: Record<string, unknown>;
  /** 是否进入模型上下文（服务端给定时透传，未给则不带该键）。 */
  model_visible?: boolean;
}

/** `snapshot()` / `window()` 的返回：全部为副本，供组件安全渲染。 */
export interface SessionSnapshot {
  eventWindow: LedgerEventView[];
  cursor: string;
  generation: number;
  projectionBaseline: unknown | null;
  gapPending: boolean;
}

/** `applyAppend` 的结果：`gap=true` 表示检测到跳号、该批已整体丢弃。 */
export interface AppendResult {
  /** 是否检测到 seq 不连续（需要 gap repair）。 */
  gap: boolean;
  /** 实际追加进窗口的事件条数（gap 时为 0）。 */
  appended: number;
}

/** 允许 `applyBaseline` / `applyAppend` 收到的帧形态（宽松输入，运行期校验）。 */
export type FrameInput = unknown;

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** 深拷贝：优先 `structuredClone`，退化到 JSON；都不是对象时原样返回。 */
function deepClone<T>(value: T): T {
  if (value === null || typeof value !== "object") return value;
  if (typeof structuredClone === "function") {
    try {
      return structuredClone(value);
    } catch {
      // 含不可克隆值（函数等）时退回 JSON。
    }
  }
  try {
    return JSON.parse(JSON.stringify(value)) as T;
  } catch {
    return value;
  }
}

/** 解析服务端游标 `"<generation>:<seq>"`；非法返回 `null`（不抛）。 */
export function parseCursor(raw: unknown): { generation: number; seq: number } | null {
  if (typeof raw !== "string") return null;
  const match = /^(\d+):(\d+)$/.exec(raw.trim());
  if (!match) return null;
  return { generation: Number(match[1]), seq: Number(match[2]) };
}

/** 拼出 `"<generation>:<seq>"` 游标，与后端 `sse_compat.make_cursor` 同形。 */
export function makeCursor(generation: number, seq: number): string {
  return `${generation}:${seq}`;
}

/**
 * 把一条服务端条目收成 `LedgerEventView`；无法识别时返回 `null`（跳过，不猜）。
 *
 * - `seq` 必须是 >= 0 的整数（其余字段容错为默认值）；
 * - 载荷优先 `payload`（ledger 形状），否则 `data`（v1 条目形状），都没有则 `{}`；
 * - `model_visible` 仅在服务端显式给布尔值时透传。
 */
function toView(item: unknown): LedgerEventView | null {
  if (!isRecord(item)) return null;
  const seq = item.seq;
  if (typeof seq !== "number" || !Number.isInteger(seq) || seq < 0) return null;
  const payloadSource = isRecord(item.payload)
    ? item.payload
    : isRecord(item.data)
      ? item.data
      : {};
  const view: LedgerEventView = {
    seq,
    event_id: typeof item.event_id === "string" ? item.event_id : "",
    type: typeof item.type === "string" ? item.type : "",
    payload: deepClone(payloadSource),
  };
  if (typeof item.model_visible === "boolean") view.model_visible = item.model_visible;
  return view;
}

/**
 * 从任意输入中取出事件数组并规范化：
 *
 * - 数组 → 直接用；
 * - 对象 → 取 `events` / `tail_page`（服务端两种帧的字段名）；
 * - 其它 / 缺失 → 空数组（不抛）。
 *
 * 规范化后按 `seq` 升序、同 `seq` 去重（保留后出现者），保证窗口不变量。
 */
function normaliseEvents(input: FrameInput): LedgerEventView[] {
  let raw: unknown[] = [];
  if (Array.isArray(input)) {
    raw = input;
  } else if (isRecord(input)) {
    const candidate = input.events ?? input.tail_page;
    if (Array.isArray(candidate)) raw = candidate;
  }
  const bySeq = new Map<number, LedgerEventView>();
  for (const item of raw) {
    const view = toView(item);
    if (view) bySeq.set(view.seq, view);
  }
  return [...bySeq.values()].sort((a, b) => a.seq - b.seq);
}

/** 拷贝一个视图（数组元素副本，防止外部改 payload）。 */
function cloneView(view: LedgerEventView): LedgerEventView {
  return { ...view, payload: deepClone(view.payload) };
}

/**
 * Browser 侧的会话窗口状态机。
 *
 * 不变量：
 *
 * - `eventWindow` 始终按 `seq` 严格升序、无重复；
 * - `cursor === "<generation>:<head_seq>"`，`head_seq` 是窗口末条 seq（空窗口为 0）；
 * - `gapPending` 一旦置真，窗口保持最后一次「可信」的内容不变，直到 `clearGap()`
 *   且用连续事件补齐；跳号批次整体丢弃，绝不半截拼入。
 */
export class SessionClient {
  private windowValue: LedgerEventView[] = [];
  private cursorValue = "";
  private generationValue = 0;
  private projectionBaselineValue: unknown | null = null;
  private gapPendingValue = false;
  private baselineApplied = false;

  /** 当前 window 代次（未收到 baseline 前为 0）。 */
  get generation(): number {
    return this.generationValue;
  }

  /** 当前游标 `"<generation>:<seq>"`（未收到 baseline 前为空串）。 */
  get cursor(): string {
    return this.cursorValue;
  }

  /** 当前投影基线（未设置时为 `null`）。 */
  get projectionBaseline(): unknown | null {
    return this.projectionBaselineValue;
  }

  /**
   * 应用 opening baseline 帧。
   *
   * - **新 generation（或首次 baseline）**：原子替换整个 `eventWindow`，并整体替换
   *   `projectionBaseline`（即使新值为 `null`），同时清掉 `gapPending`——baseline
   *   是权威快照；
   * - **同 generation**：按 `seq` 合并去重（已有事件保留，新 seq 追加），
   *   `projectionBaseline` 仅在帧里带该键时更新。
   *
   * 空帧 / 未知帧不抛，返回 `replaced=false` 且状态不变（首次空帧会建立 gen）。
   */
  applyBaseline(frame: FrameInput): { generation: number; replaced: boolean } {
    const source = isRecord(frame) ? frame : {};
    const rawGeneration = source.generation;
    const generation =
      typeof rawGeneration === "number" && Number.isInteger(rawGeneration) && rawGeneration >= 0
        ? rawGeneration
        : this.generationValue;
    const incoming = normaliseEvents(source.tail_page ?? source.events ?? []);
    const replaced = !this.baselineApplied || generation !== this.generationValue;

    if (replaced) {
      this.windowValue = incoming;
      this.generationValue = generation;
      // 新 generation：投影基线整体替换为新值（缺键即 null），不做残留合并。
      this.projectionBaselineValue =
        "projection_baseline" in source ? (source.projection_baseline ?? null) : null;
      this.gapPendingValue = false;
      this.baselineApplied = true;
    } else {
      const seen = new Set(this.windowValue.map((view) => view.seq));
      const merged = this.windowValue.slice();
      for (const view of incoming) {
        if (seen.has(view.seq)) continue;
        merged.push(view);
        seen.add(view.seq);
      }
      merged.sort((a, b) => a.seq - b.seq);
      this.windowValue = merged;
      if ("projection_baseline" in source) {
        this.projectionBaselineValue = source.projection_baseline ?? null;
      }
    }

    this.cursorValue = this.cursorFor(source.cursor);
    return { generation: this.generationValue, replaced };
  }

  /**
   * 追加一帧（`{events}`）或一批事件（`LedgerEventView[]` 原始条目）。
   *
   * 只接受与窗口**严格连续**的事件：期望 `last_seq + 1`。一旦发现跳号，
   * 置 `gapPending=true` 并**整体丢弃该批**（不追加任何一条，避免半截错序污染），
   * 返回 `{ gap: true, appended: 0 }`。重复（seq ≤ 窗口末条）自动跳过。
   *
   * 空窗口时以本批第一条 seq 为起点（无 baseline 时的合法起点）。
   */
  applyAppend(frameOrEvents: FrameInput): AppendResult {
    const incoming = normaliseEvents(frameOrEvents);
    if (incoming.length === 0) return { gap: false, appended: 0 };

    const lastSeq = this.windowValue.length
      ? this.windowValue[this.windowValue.length - 1].seq
      : null;
    let expected = lastSeq === null ? incoming[0].seq : lastSeq + 1;
    const added: LedgerEventView[] = [];

    for (const view of incoming) {
      if (lastSeq !== null && view.seq <= lastSeq) continue; // 已存在的重复，跳过
      if (view.seq !== expected) {
        // 跳号：整批丢弃，标记待修复，窗口保持不可信前的旧内容。
        this.gapPendingValue = true;
        return { gap: true, appended: 0 };
      }
      added.push(view);
      expected += 1;
    }

    if (added.length === 0) return { gap: false, appended: 0 };

    this.windowValue = this.windowValue.concat(added);
    this.cursorValue = makeCursor(
      this.generationValue,
      this.windowValue[this.windowValue.length - 1].seq,
    );
    return { gap: false, appended: added.length };
  }

  /**
   * 向窗口前插入更早的历史页（向上翻页），按 `seq` 有序去重。
   *
   * 重复 `seq` 保留窗口内已有版本；不移动 `cursor`（cursor 指向 head）。
   */
  applyPrepend(events: FrameInput): { prepended: number } {
    const incoming = normaliseEvents(events);
    if (incoming.length === 0) return { prepended: 0 };

    const seen = new Set(this.windowValue.map((view) => view.seq));
    const merged = this.windowValue.slice();
    let prepended = 0;
    for (const view of incoming) {
      if (seen.has(view.seq)) continue;
      merged.push(view);
      seen.add(view.seq);
      prepended += 1;
    }
    merged.sort((a, b) => a.seq - b.seq);
    this.windowValue = merged;
    return { prepended };
  }

  /** 是否需要 gap repair（append 时检测到跳号且尚未修复）。 */
  needsGapRepair(): boolean {
    return this.gapPendingValue;
  }

  /** 清空 gap 标记；通常在用 `page(after_seq)` 补齐缺段后、重新 append 前调用。 */
  clearGap(): void {
    this.gapPendingValue = false;
  }

  /** 合并/替换投影基线（H5 投影接口的 `state`）。 */
  mergeProjectionBaseline(projection: unknown): void {
    this.projectionBaselineValue = projection == null ? null : deepClone(projection);
  }

  /** 返回 `eventWindow` 的副本（元素 payload 也深拷贝），供组件渲染。 */
  window(): LedgerEventView[] {
    return this.windowValue.map(cloneView);
  }

  /** 返回完整状态副本（窗口、游标、代次、投影基线、gap 标记）。 */
  snapshot(): SessionSnapshot {
    return {
      eventWindow: this.window(),
      cursor: this.cursorValue,
      generation: this.generationValue,
      projectionBaseline: deepClone(this.projectionBaselineValue),
      gapPending: this.gapPendingValue,
    };
  }

  /**
   * 计算游标：优先采用帧内 `cursor`（且其 generation 与当前一致、seq 不小于窗口
   * 末条），否则用 `"<generation>:<窗口末条 seq | 0>"`。
   */
  private cursorFor(rawCursor: unknown): string {
    const lastSeq = this.windowValue.length
      ? this.windowValue[this.windowValue.length - 1].seq
      : 0;
    const parsed = parseCursor(rawCursor);
    if (parsed && parsed.generation === this.generationValue && parsed.seq >= lastSeq) {
      return makeCursor(this.generationValue, parsed.seq);
    }
    return makeCursor(this.generationValue, lastSeq);
  }
}
