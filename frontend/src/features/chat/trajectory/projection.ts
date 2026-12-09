import type { ChatStep } from "@/lib/api";
import type {
  ConversationTrace,
  TraceEntry,
  TraceEntryKind,
  TraceToolSchema,
} from "@/lib/types";
import type { UiMessage } from "../useChatSession";
import type {
  LedgerRow,
  TimelineMode,
  TimelineModel,
  TimelineSpan,
  TimelineTurnBoundary,
  TimeRange,
} from "./types";

const MAX_PREVIEW_CHARS = 220;

export function clipSingleLine(raw: unknown, limit = MAX_PREVIEW_CHARS): string {
  const cleaned = String(raw ?? "").replace(/\s+/g, " ").trim();
  if (cleaned.length <= limit) return cleaned;
  return `${cleaned.slice(0, Math.max(0, limit - 1))}…`;
}

export function formatCompactJson(value: unknown, limit = MAX_PREVIEW_CHARS): string {
  if (value == null || value === "") return "";
  if (typeof value === "string") return clipSingleLine(value, limit);
  try {
    return clipSingleLine(JSON.stringify(value), limit);
  } catch {
    return clipSingleLine(String(value), limit);
  }
}

export function tryParseJsonContainer(raw: unknown): unknown {
  if (raw == null) return undefined;
  if (typeof raw === "object") return raw;
  if (typeof raw !== "string") return undefined;
  const trimmed = raw.trim();
  if (!trimmed || (!trimmed.startsWith("{") && !trimmed.startsWith("["))) {
    return undefined;
  }
  try {
    const parsed: unknown = JSON.parse(trimmed);
    return parsed !== null && typeof parsed === "object" ? parsed : undefined;
  } catch {
    return undefined;
  }
}

/** 将毫秒格式化为千分位整数字符串（如 `18,719 毫秒` 风格的数值部分）。 */
export function formatIntegerMs(ms: number): string {
  return Math.max(0, Math.round(ms)).toLocaleString("en-US");
}

/** 格式化为 DSH 检查器样式的本地时间戳：`YYYY-MM-DD HH:mm:ss.SSS`。 */
export function formatLocalTimestamp(ms: number | null | undefined): string | null {
  if (typeof ms !== "number" || !Number.isFinite(ms)) return null;
  const d = new Date(ms);
  const two = (n: number) => String(n).padStart(2, "0");
  const three = (n: number) => String(n).padStart(3, "0");
  return `${d.getFullYear()}-${two(d.getMonth() + 1)}-${two(d.getDate())} ${two(d.getHours())}:${two(d.getMinutes())}:${two(d.getSeconds())}.${three(d.getMilliseconds())}`;
}

function summarizeStepOutput(step: ChatStep): string {
  const raw = step.output ?? step.summary ?? "";
  const parsed = tryParseJsonContainer(raw);
  if (parsed && !Array.isArray(parsed)) {
    const obj = parsed as Record<string, unknown>;
    for (const key of ["error", "blocked_reason", "summary", "content", "stdout", "message"]) {
      const val = obj[key];
      if (typeof val === "string" && val.trim()) return clipSingleLine(val);
    }
  }
  return clipSingleLine(raw);
}

function liveToolStreamText(msg: UiMessage, callId: string): string | undefined {
  const stream = msg.toolStreams?.[callId];
  if (!stream || stream.chunks.length === 0) return undefined;
  return stream.chunks.map((c) => c.text).join("");
}

/** 无后端 /trace 响应时，从本地消息列表投影出完整的 DSH 风格轨迹记录。 */
export function projectMessagesToTrace(messages: readonly UiMessage[]): TraceEntry[] {
  const entries: TraceEntry[] = [];
  let turn = 0;
  let reqIdx = 0;
  let seq = 1;

  for (const msg of messages) {
    if (msg.role === "user") {
      turn += 1;
      const attachments = (msg.attachments ?? []).map((att) => ({
        id: att.id,
        name: att.name,
        mime_type: att.mime_type,
        size_bytes: att.size_bytes,
      }));
      const line = clipSingleLine(msg.content);
      const label = attachments.length
        ? line
          ? `图片 ×${attachments.length} · ${line}`
          : `图片 ×${attachments.length}`
        : line || "（空消息）";
      entries.push({
        id: `user-${msg.id}`,
        index: seq++,
        turn,
        step: 0,
        kind: "user",
        status: "completed",
        label,
        args_preview: "",
        output_preview: "",
        output_detail: msg.content || null,
        is_error: false,
        attachments,
      });
      continue;
    }

    turn = Math.max(turn, 1);
    const steps = msg.steps ?? [];
    const thinkingParts: string[] = [];
    const noteParts: string[] = [];
    const toolSteps: ChatStep[] = [];

    for (const step of steps) {
      if (step.kind === "reasoning" || step.tool === "thinking") {
        const text =
          step.text ??
          (typeof step.args === "object" && step.args !== null ? step.args.text : "") ??
          "";
        if (text.trim()) thinkingParts.push(text.trim());
      } else if (step.kind === "text" || step.tool === "text") {
        if (step.text?.trim()) noteParts.push(step.text.trim());
      } else {
        toolSteps.push(step);
      }
    }

    const fullThinking = [msg.reasoning?.trim(), ...thinkingParts]
      .filter((part): part is string => Boolean(part))
      .join("\n\n");
    const fullText = msg.content.trim() || noteParts.join("\n\n");
    reqIdx += 1;

    const asstId = `asst-${msg.id}`;
    const asstLabel = fullText
      ? clipSingleLine(fullText)
      : fullThinking
        ? clipSingleLine(fullThinking)
        : toolSteps.length > 0
          ? "（仅工具调用）"
          : msg.streaming
            ? "生成中…"
            : "（无内容）";

    entries.push({
      id: asstId,
      index: seq++,
      turn,
      step: 1,
      kind: "message",
      status: msg.failed ? "error" : msg.streaming ? "running" : "completed",
      label: asstLabel,
      args_preview: "",
      output_preview: "",
      output_detail: fullText || null,
      thinking: fullThinking || null,
      is_error: Boolean(msg.failed),
      duration_ms: msg.elapsedMs ?? null,
      request_index: reqIdx,
    });

    for (const step of toolSteps) {
      const streamOutput = liveToolStreamText(msg, step.id);
      const outputDetail = step.output ?? streamOutput ?? step.summary ?? null;
      const parsedArgs = tryParseJsonContainer(step.args) ?? step.args ?? null;
      entries.push({
        id: `tool-${msg.id}-${step.id}`,
        index: seq++,
        turn,
        step: 1,
        kind: "tool",
        status:
          step.status === "error"
            ? "error"
            : step.status === "running"
              ? "running"
              : "completed",
        label: step.tool,
        args_preview: formatCompactJson(step.args),
        output_preview: streamOutput ? clipSingleLine(streamOutput) : summarizeStepOutput(step),
        input_detail: parsedArgs,
        output_detail: outputDetail,
        tool_name: step.tool,
        tool_call_id: step.id,
        parent_id: asstId,
        is_error: step.status === "error",
        duration_ms:
          typeof step.duration_s === "number" ? Math.max(0, Math.round(step.duration_s * 1000)) : null,
      });
    }
  }

  return entries;
}

/**
 * 合并服务端 `/trace` 与前端实时流状态：
 * - 无服务端记录时完全基于本地 messages 投影；
 * - 流式生成进行中（pending）时保留历史已持久化记录，并用本地进行中的最后回合增量覆盖尾部。
 */
export function mergeLiveTrace(
  serverTrace: ConversationTrace | undefined,
  messages: readonly UiMessage[],
  pending: boolean,
): { entries: TraceEntry[]; toolSchemas: Record<string, TraceToolSchema> } {
  const toolSchemas = serverTrace?.tool_schemas ?? {};
  const serverEntries = serverTrace?.entries ?? [];
  if (serverEntries.length === 0) {
    return { entries: projectMessagesToTrace(messages), toolSchemas };
  }
  if (!pending) {
    return { entries: serverEntries, toolSchemas };
  }

  // 会话仍在流式执行：如果末尾消息尚未出现在服务端持久化 trace 中，则用本地最后一轮投影补齐尾部。
  const lastUserIdx = (() => {
    for (let i = messages.length - 1; i >= 0; i -= 1) {
      if (messages[i]?.role === "user") return i;
    }
    return -1;
  })();
  if (lastUserIdx < 0) return { entries: serverEntries, toolSchemas };

  const liveTailMessages = messages.slice(lastUserIdx);
  const liveHasStreaming = liveTailMessages.some(
    (m) => m.streaming || m.steps?.some((s) => s.status === "running"),
  );
  if (!liveHasStreaming) {
    return { entries: serverEntries, toolSchemas };
  }

  const maxServerTurn = serverEntries.reduce(
    (acc, item) => (item.turn != null && item.turn > acc ? item.turn : acc),
    0,
  );
  const lastServerUser = [...serverEntries].reverse().find((item) => item.kind === "user");
  const tailUser = liveTailMessages[0];
  const sameLatestTurn =
    Boolean(lastServerUser && tailUser) &&
    clipSingleLine(tailUser.content) !== "" &&
    lastServerUser!.label.includes(clipSingleLine(tailUser.content, 40));

  const keptServer = sameLatestTurn && lastServerUser?.turn != null
    ? serverEntries.filter((e) => (e.turn ?? 0) < lastServerUser.turn!)
    : serverEntries;
  const baseTurn = sameLatestTurn && lastServerUser?.turn != null
    ? lastServerUser.turn - 1
    : maxServerTurn;
  const baseReq = keptServer.reduce(
    (acc, item) => (item.request_index != null && item.request_index > acc ? item.request_index : acc),
    0,
  );

  const projectedTail = projectMessagesToTrace(liveTailMessages).map((entry) => ({
    ...entry,
    turn: entry.turn != null ? entry.turn + baseTurn : null,
    request_index: entry.request_index != null ? entry.request_index + baseReq : null,
  }));

  const merged = [...keptServer, ...projectedTail].map((entry, idx) => ({
    ...entry,
    index: idx + 1,
  }));
  return { entries: merged, toolSchemas };
}

function laneForKind(kind: TraceEntryKind): 0 | 1 | 2 {
  if (kind === "tool" || kind === "subtool") return 2;
  if (kind === "message" || kind === "compacted") return 1;
  return 0;
}

/** 将轨迹记录列表投影到 3 泳道时间线模型（支持 sequence 等宽与 duration 实际时长）。 */
export function deriveTimeline(
  entries: readonly TraceEntry[],
  mode: TimelineMode,
): TimelineModel | null {
  if (entries.length === 0) return null;

  if (mode === "sequence") {
    const spans: TimelineSpan[] = [];
    const turnBoundaries: TimelineTurnBoundary[] = [];
    let lastTurn: number | null = null;

    entries.forEach((entry, pos) => {
      if (entry.turn != null && entry.turn !== lastTurn) {
        turnBoundaries.push({ turn: entry.turn, time: pos });
        lastTurn = entry.turn;
      }
      spans.push({
        entryId: entry.id,
        index: entry.index,
        kind: entry.kind,
        isError: entry.is_error || entry.status === "error",
        label: entry.label || entry.tool_name || entry.kind,
        lane: laneForKind(entry.kind),
        start: pos,
        end: pos + 1,
        startedAtMs: entry.started_at_ms,
        durationMs: entry.duration_ms,
        ttftMs: entry.ttft_ms,
        decodingMs: entry.decoding_ms,
      });
    });

    return {
      start: 0,
      end: Math.max(1, spans.length),
      spans,
      turnBoundaries,
    };
  }

  // duration 模式：只取有真实时间戳的记录并压缩长空闲等待间隔
  const rawSpans = entries
    .filter((entry) => typeof entry.started_at_ms === "number" && Number.isFinite(entry.started_at_ms))
    .map((entry) => {
      const start = entry.started_at_ms as number;
      const dur = typeof entry.duration_ms === "number" && entry.duration_ms > 0 ? entry.duration_ms : 1;
      return { entry, start, end: start + dur };
    });

  if (rawSpans.length === 0) {
    return null;
  }

  const removedById = new Map<string, number>();
  let removedIdle = 0;
  let coveredUntil: number | null = null;
  for (const item of [...rawSpans].sort((a, b) => a.start - b.start || a.end - b.end)) {
    if (coveredUntil !== null && item.start > coveredUntil) {
      removedIdle += item.start - coveredUntil;
    }
    removedById.set(item.entry.id, removedIdle);
    coveredUntil = coveredUntil === null ? item.end : Math.max(coveredUntil, item.end);
  }

  const spans: TimelineSpan[] = [];
  const turnBoundaries: TimelineTurnBoundary[] = [];
  let lastTurn: number | null = null;

  for (const item of rawSpans) {
    const offset = removedById.get(item.entry.id) ?? 0;
    const start = item.start - offset;
    const end = item.end - offset;
    if (item.entry.turn != null && item.entry.turn !== lastTurn) {
      turnBoundaries.push({ turn: item.entry.turn, time: start });
      lastTurn = item.entry.turn;
    }
    spans.push({
      entryId: item.entry.id,
      index: item.entry.index,
      kind: item.entry.kind,
      isError: item.entry.is_error || item.entry.status === "error",
      label: item.entry.label || item.entry.tool_name || item.entry.kind,
      lane: laneForKind(item.entry.kind),
      start,
      end: Math.max(start + 1, end),
      startedAtMs: item.entry.started_at_ms,
      durationMs: item.entry.duration_ms,
      ttftMs: item.entry.ttft_ms,
      decodingMs: item.entry.decoding_ms,
    });
  }

  const minStart = Math.min(...spans.map((s) => s.start));
  const maxEnd = Math.max(...spans.map((s) => s.end));
  return {
    start: minStart,
    end: Math.max(minStart + 1, maxEnd),
    spans,
    turnBoundaries,
  };
}

/** 计算与选中时间范围相交的记录 ID 集合。 */
export function focusEntryIdsInRange(
  model: TimelineModel | null,
  range: TimeRange | null,
): Set<string> | null {
  if (!model || !range) return null;
  const ids = new Set<string>();
  for (const span of model.spans) {
    if (span.start <= range.end && span.end >= range.start) {
      ids.add(span.entryId);
    }
  }
  return ids;
}

/** 对轨迹全字段（含已折叠子调用与 Schema 描述）进行即时搜索匹配。 */
export function searchTraceEntries(
  entries: readonly TraceEntry[],
  toolSchemas: Record<string, TraceToolSchema>,
  query: string,
): Set<string> | null {
  const normalized = query.trim().toLowerCase();
  if (!normalized) return null;
  const matched = new Set<string>();
  for (const entry of entries) {
    const schemaDesc = entry.tool_name ? toolSchemas[entry.tool_name]?.description ?? "" : "";
    const haystack = [
      entry.label,
      entry.tool_name ?? "",
      entry.args_preview,
      entry.output_preview,
      typeof entry.input_detail === "string"
        ? entry.input_detail
        : entry.input_detail != null
          ? JSON.stringify(entry.input_detail)
          : "",
      entry.output_detail ?? "",
      entry.thinking ?? "",
      schemaDesc,
    ]
      .join("\n")
      .toLowerCase();
    if (haystack.includes(normalized)) {
      matched.add(entry.id);
    }
  }
  return matched;
}

/** 将扁平轨迹按折叠状态与搜索过滤转为账本展示行列表。 */
export function buildLedgerRows(
  entries: readonly TraceEntry[],
  opts: {
    collapsedTurns: ReadonlySet<number>;
    collapsedAssistants: ReadonlySet<string>;
    collapsedTools: ReadonlySet<string>;
    searchMatchIds: ReadonlySet<string> | null;
  },
): LedgerRow[] {
  const { collapsedTurns, collapsedAssistants, collapsedTools, searchMatchIds } = opts;
  const activeSearch = searchMatchIds !== null;

  // 若启用搜索：保留命中的条目以及其所属轮次首条（或直接展示命中项并保持父上下文可识别）
  const filtered = activeSearch
    ? entries.filter((entry) => searchMatchIds.has(entry.id))
    : [...entries];

  // 统计每个 assistant 下包含多少 tool，每个 tool 下包含多少 subtool
  const toolChildrenByAsst = new Map<string, TraceEntry[]>();
  const subtoolChildrenByTool = new Map<string, TraceEntry[]>();
  for (const entry of filtered) {
    if (entry.kind === "tool" && entry.parent_id) {
      const list = toolChildrenByAsst.get(entry.parent_id) ?? [];
      list.push(entry);
      toolChildrenByAsst.set(entry.parent_id, list);
    }
    if (entry.kind === "subtool" && entry.parent_id) {
      const list = subtoolChildrenByTool.get(entry.parent_id) ?? [];
      list.push(entry);
      subtoolChildrenByTool.set(entry.parent_id, list);
    }
  }

  // 按轮次分块，计算 turnStart / turnEnd / stepStart
  const entriesByTurn = new Map<number, TraceEntry[]>();
  for (const entry of filtered) {
    if (entry.turn != null) {
      const arr = entriesByTurn.get(entry.turn) ?? [];
      arr.push(entry);
      entriesByTurn.set(entry.turn, arr);
    }
  }

  const rows: LedgerRow[] = [];
  const emittedCollapsedTurns = new Set<number>();
  const emittedCollapsedAssts = new Set<string>();
  const emittedCollapsedTools = new Set<string>();

  for (let i = 0; i < filtered.length; i += 1) {
    const entry = filtered[i];
    const prev = i > 0 ? filtered[i - 1] : undefined;
    const next = i + 1 < filtered.length ? filtered[i + 1] : undefined;
    const turn = entry.turn;
    const turnStart = turn != null && prev?.turn !== turn;
    const turnEnd = turn != null && next?.turn !== turn;
    const stepStart =
      entry.kind === "message" &&
      (prev?.turn !== turn || prev?.step !== entry.step || prev?.kind === "user");

    // 搜索状态下强制展开，确保折叠的子调用直接可见
    const isTurnFolded = !activeSearch && turn != null && collapsedTurns.has(turn);
    if (isTurnFolded && !turnStart) {
      if (!emittedCollapsedTurns.has(turn)) {
        emittedCollapsedTurns.add(turn);
        const turnEntries = entriesByTurn.get(turn) ?? [];
        const hiddenCount = Math.max(1, turnEntries.length - 1);
        rows.push({
          type: "collapsed-turn",
          key: `collapsed-turn-${turn}`,
          turn,
          count: hiddenCount,
          firstEntryId: turnEntries[0]?.id ?? entry.id,
        });
      }
      continue;
    }

    const isAsstFolded =
      !activeSearch &&
      entry.kind === "tool" &&
      Boolean(entry.parent_id) &&
      collapsedAssistants.has(entry.parent_id!);
    if (isAsstFolded) {
      const parentId = entry.parent_id!;
      if (!emittedCollapsedAssts.has(parentId)) {
        emittedCollapsedAssts.add(parentId);
        const siblingTools = toolChildrenByAsst.get(parentId) ?? [];
        rows.push({
          type: "collapsed-assistant",
          key: `collapsed-asst-${parentId}`,
          assistantId: parentId,
          turn,
          count: siblingTools.length,
        });
      }
      continue;
    }

    const isSubtoolFolded =
      !activeSearch &&
      entry.kind === "subtool" &&
      Boolean(entry.parent_id) &&
      (collapsedTools.has(entry.parent_id!) ||
        Boolean(
          filtered.find((p) => p.id === entry.parent_id)?.parent_id &&
            collapsedAssistants.has(
              filtered.find((p) => p.id === entry.parent_id)!.parent_id!,
            ),
        ));
    if (isSubtoolFolded) {
      const parentToolId = entry.parent_id!;
      const parentTool = filtered.find((p) => p.id === parentToolId);
      const grandAsstFolded =
        Boolean(parentTool?.parent_id) && collapsedAssistants.has(parentTool!.parent_id!);
      if (!grandAsstFolded && !emittedCollapsedTools.has(parentToolId)) {
        emittedCollapsedTools.add(parentToolId);
        const subs = subtoolChildrenByTool.get(parentToolId) ?? [];
        rows.push({
          type: "collapsed-tool",
          key: `collapsed-tool-${parentToolId}`,
          toolId: parentToolId,
          turn,
          count: subs.length,
        });
      }
      continue;
    }

    rows.push({
      type: "record",
      entry,
      turnStart,
      turnEnd,
      stepStart,
      hasSubtools: (subtoolChildrenByTool.get(entry.id)?.length ?? 0) > 0,
      subtoolsCollapsed: collapsedTools.has(entry.id),
      callsCollapsed: collapsedAssistants.has(entry.id),
    });
  }

  return rows;
}
