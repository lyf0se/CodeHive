import { useEffect, useRef } from "react";
import {
  Info,
  Minimize2,
  Settings,
  Sparkles,
  User,
  Wrench,
} from "lucide-react";

import { useI18n } from "@/i18n";
import type { TraceEntry, TraceEntryKind } from "@/lib/types";
import type { LedgerRow } from "./types";
import css from "./Trajectory.module.css";

function KindIcon({ kind }: { kind: TraceEntryKind }) {
  switch (kind) {
    case "user":
      return <User className="h-3 w-3" />;
    case "context":
      return <Info className="h-3 w-3" />;
    case "system":
      return <Settings className="h-3 w-3" />;
    case "compacted":
      return <Minimize2 className="h-3 w-3" />;
    case "message":
      return <Sparkles className="h-3 w-3" />;
    case "tool":
    case "subtool":
      return <Wrench className="h-3 w-3" />;
  }
}

function kindTagClass(kind: TraceEntryKind, isError: boolean): string {
  if (isError && (kind === "message" || kind === "tool" || kind === "subtool")) {
    return `${css.kindTag} ${css.kindError}`;
  }
  switch (kind) {
    case "user":
      return `${css.kindTag} ${css.kindUser}`;
    case "system":
      return `${css.kindTag} ${css.kindSystem}`;
    case "context":
      return `${css.kindTag} ${css.kindContext}`;
    case "compacted":
      return `${css.kindTag} ${css.kindCompacted}`;
    case "message":
      return `${css.kindTag} ${css.kindAssistant}`;
    case "tool":
      return `${css.kindTag} ${css.kindTool}`;
    case "subtool":
      return `${css.kindTag} ${css.kindSubtool}`;
  }
}

function kindLabel(entry: TraceEntry, t: ReturnType<typeof useI18n>["t"]): string {
  switch (entry.kind) {
    case "user":
      return t("traj.kind.user");
    case "system":
      return t("traj.kind.system");
    case "context":
      return t("traj.kind.context");
    case "compacted":
      return t("traj.kind.compacted");
    case "message":
      return t("traj.kind.message");
    case "tool":
      return t("traj.kind.tool");
    case "subtool":
      return t("traj.kind.subtool");
  }
}

export interface TrajectoryLedgerProps {
  rows: readonly LedgerRow[];
  selectedEntryId: string | null;
  focusIds: ReadonlySet<string> | null;
  scrollToEntryId: string | null;
  onSelectEntry: (entryId: string) => void;
  onExpandTurn: (turn: number) => void;
  onExpandAssistant: (assistantId: string) => void;
  onExpandTool: (toolId: string) => void;
}

/** 复刻 DSH Trajectory 事件账本列表：轮次轨道、步骤圆点、自适应胶囊/图标列、折叠摘要。 */
export function TrajectoryLedger({
  rows,
  selectedEntryId,
  focusIds,
  scrollToEntryId,
  onSelectEntry,
  onExpandTurn,
  onExpandAssistant,
  onExpandTool,
}: TrajectoryLedgerProps) {
  const { t } = useI18n();
  const rowRefs = useRef<Map<string, HTMLTableRowElement>>(new Map());

  useEffect(() => {
    if (!scrollToEntryId) return;
    const tr = rowRefs.current.get(scrollToEntryId);
    tr?.scrollIntoView({ block: "nearest" });
  }, [scrollToEntryId]);

  const selectableIds = rows
    .filter((row): row is Extract<LedgerRow, { type: "record" }> => row.type === "record")
    .map((row) => row.entry.id);

  const handleRowKeyDown = (event: React.KeyboardEvent<HTMLTableRowElement>, entryId: string) => {
    if (event.key === "ArrowDown" || event.key === "ArrowUp") {
      const idx = selectableIds.indexOf(entryId);
      if (idx < 0) return;
      const nextIdx =
        event.key === "ArrowDown"
          ? Math.min(selectableIds.length - 1, idx + 1)
          : Math.max(0, idx - 1);
      const nextId = selectableIds[nextIdx];
      if (nextId && nextId !== entryId) {
        event.preventDefault();
        onSelectEntry(nextId);
        rowRefs.current.get(nextId)?.focus();
      }
    }
  };

  return (
    <div className={css.tablePane}>
      <table className={css.table} role="grid">
        <colgroup>
          <col className={css.eventColumn} />
          <col className={css.contentColumn} />
        </colgroup>
        <tbody>
          {rows.map((row) => {
            if (row.type === "collapsed-turn") {
              return (
                <tr
                  key={row.key}
                  data-collapsed-summary="turn"
                  tabIndex={0}
                  onClick={() => onExpandTurn(row.turn)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      onExpandTurn(row.turn);
                    }
                  }}
                >
                  <td className={css.eventCell}>
                    <span className={css.turnRail} aria-hidden="true" />
                  </td>
                  <td className={css.contentCell}>
                    <div className={css.collapsedSummaryContent}>
                      <span className={css.collapsedEllipsis}>…</span>
                      <span>{t("traj.collapsed.turn", { count: row.count })}</span>
                    </div>
                  </td>
                </tr>
              );
            }

            if (row.type === "collapsed-assistant") {
              return (
                <tr
                  key={row.key}
                  data-collapsed-summary="assistant"
                  tabIndex={0}
                  onClick={() => onExpandAssistant(row.assistantId)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      onExpandAssistant(row.assistantId);
                    }
                  }}
                >
                  <td className={css.eventCell}>
                    <span className={css.turnRail} aria-hidden="true" />
                  </td>
                  <td className={css.contentCell}>
                    <div className={css.collapsedSummaryContent}>
                      <span className={css.collapsedEllipsis}>…</span>
                      <span>{t("traj.collapsed.assistant", { count: row.count })}</span>
                    </div>
                  </td>
                </tr>
              );
            }

            if (row.type === "collapsed-tool") {
              return (
                <tr
                  key={row.key}
                  data-collapsed-summary="tool"
                  tabIndex={0}
                  onClick={() => onExpandTool(row.toolId)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      onExpandTool(row.toolId);
                    }
                  }}
                >
                  <td className={css.eventCell}>
                    <span className={css.turnRail} aria-hidden="true" />
                  </td>
                  <td className={css.contentCell}>
                    <div className={css.collapsedSummaryContent}>
                      <span className={css.collapsedEllipsis}>…</span>
                      <span>{t("traj.collapsed.tool", { count: row.count })}</span>
                    </div>
                  </td>
                </tr>
              );
            }

            const { entry, turnStart, turnEnd, stepStart } = row;
            const isSelected = entry.id === selectedEntryId;
            const outsideFocus = focusIds !== null && !focusIds.has(entry.id);
            const isToolLike = entry.kind === "tool" || entry.kind === "subtool";

            return (
              <tr
                key={entry.id}
                ref={(el) => {
                  if (el) rowRefs.current.set(entry.id, el);
                  else rowRefs.current.delete(entry.id);
                }}
                tabIndex={0}
                data-entry-id={entry.id}
                data-kind={entry.kind}
                data-selected={isSelected ? "true" : undefined}
                data-error={entry.is_error || entry.status === "error" ? "true" : undefined}
                data-turn-start={turnStart ? "true" : undefined}
                data-turn-end={turnEnd ? "true" : undefined}
                data-timeline-focus={outsideFocus ? "outside" : undefined}
                onClick={() => onSelectEntry(entry.id)}
                onKeyDown={(e) => handleRowKeyDown(e, entry.id)}
              >
                <td className={css.eventCell}>
                  {entry.turn != null ? <span className={css.turnRail} aria-hidden="true" /> : null}
                  {isSelected ? <span className={css.selectionRail} aria-hidden="true" /> : null}
                  {turnStart && entry.turn != null ? (
                    <span
                      className={
                        isSelected ? `${css.turnLabel} ${css.turnLabelActive}` : css.turnLabel
                      }
                    >
                      <span className={css.turnLabelFull}>
                        {t("traj.turn.label", { turn: entry.turn })}
                      </span>
                      <span className={css.turnLabelCompact}>
                        {t("traj.turn.compactLabel", { turn: entry.turn })}
                      </span>
                    </span>
                  ) : null}
                  {stepStart ? (
                    <span
                      className={css.stepDot}
                      data-error={entry.is_error || entry.status === "error" ? "true" : undefined}
                      title={
                        entry.request_index != null
                          ? t("traj.request.label", { request: entry.request_index })
                          : undefined
                      }
                    />
                  ) : null}

                  <div className={css.eventInner}>
                    <span
                      className={kindTagClass(entry.kind, entry.is_error || entry.status === "error")}
                      title={kindLabel(entry, t)}
                    >
                      <span className={css.kindTagIcon} aria-hidden="true">
                        <KindIcon kind={entry.kind} />
                      </span>
                      <span className={css.kindTagLabel}>{kindLabel(entry, t)}</span>
                    </span>
                  </div>
                </td>

                <td className={css.contentCell}>
                  {isToolLike ? (
                    <div className={css.resultPreview}>
                      <div className={css.resultRequest}>
                        <span className={css.toolName}>{entry.tool_name || entry.label}</span>
                        {entry.args_preview ? (
                          <span className={css.toolArgs}>{entry.args_preview}</span>
                        ) : null}
                      </div>
                      <div className={css.inlineResult}>
                        {entry.output_preview ? (
                          <>
                            <span className={css.arrow} aria-hidden="true">
                              →
                            </span>
                            <span
                              className={
                                entry.is_error
                                  ? `${css.inlineResultText} ${css.errorText}`
                                  : css.inlineResultText
                              }
                            >
                              {entry.output_preview}
                            </span>
                          </>
                        ) : entry.status === "running" ? (
                          <>
                            <span className={css.arrow} aria-hidden="true">
                              →
                            </span>
                            <span className={css.inlineResultText}>{t("traj.status.running")}</span>
                          </>
                        ) : null}
                      </div>
                    </div>
                  ) : (
                    <span
                      className={
                        entry.label === "（仅工具调用）"
                          ? `${css.contentText} ${css.toolCallOnly}`
                          : css.contentText
                      }
                    >
                      {entry.label}
                    </span>
                  )}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
