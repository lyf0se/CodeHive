import type { TraceEntry, TraceEntryKind } from "@/lib/types";

/** 时间线横轴映射模式：equal-width 操作顺序 vs 压缩空闲间隙后的实际时长。 */
export type TimelineMode = "sequence" | "duration";

/** 时间线选中闭区间。 */
export interface TimeRange {
  start: number;
  end: number;
}

/** 投影到 3 泳道时间线上的单个跨度条。 */
export interface TimelineSpan {
  entryId: string;
  index: number;
  kind: TraceEntryKind;
  isError: boolean;
  label: string;
  lane: 0 | 1 | 2;
  start: number;
  end: number;
  startedAtMs?: number | null;
  durationMs?: number | null;
  ttftMs?: number | null;
  decodingMs?: number | null;
}

/** 时间线上的轮次分隔线。 */
export interface TimelineTurnBoundary {
  turn: number;
  time: number;
}

/** 时间线完整投影模型。 */
export interface TimelineModel {
  start: number;
  end: number;
  spans: TimelineSpan[];
  turnBoundaries: TimelineTurnBoundary[];
}

/** 右侧检查器支持的标签页标识。 */
export type InspectorTab =
  | "overview"
  | "input"
  | "output"
  | "schema"
  | "timing"
  | "preview"
  | "raw"
  | "usage";

/** 账本中可见行类型：正常记录或三类折叠摘要行。 */
export type LedgerRow =
  | {
      type: "record";
      entry: TraceEntry;
      turnStart: boolean;
      turnEnd: boolean;
      stepStart: boolean;
      hasSubtools: boolean;
      subtoolsCollapsed: boolean;
      callsCollapsed: boolean;
    }
  | {
      type: "collapsed-turn";
      key: string;
      turn: number;
      count: number;
      firstEntryId: string;
    }
  | {
      type: "collapsed-assistant";
      key: string;
      assistantId: string;
      turn: number | null;
      count: number;
    }
  | {
      type: "collapsed-tool";
      key: string;
      toolId: string;
      turn: number | null;
      count: number;
    };
