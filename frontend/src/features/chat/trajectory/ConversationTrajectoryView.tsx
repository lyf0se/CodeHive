import { useCallback, useEffect, useMemo, useState } from "react";
import { createPortal } from "react-dom";
import { useQuery } from "@tanstack/react-query";
import { Activity } from "lucide-react";

import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { TraceEntry } from "@/lib/types";
import type { UiMessage } from "../useChatSession";
import {
  buildLedgerRows,
  deriveTimeline,
  focusEntryIdsInRange,
  mergeLiveTrace,
  searchTraceEntries,
} from "./projection";
import { TrajectoryInspector } from "./TrajectoryInspector";
import { TrajectoryLedger } from "./TrajectoryLedger";
import { TrajectoryTimeline } from "./TrajectoryTimeline";
import { TrajectoryToolbar } from "./TrajectoryToolbar";
import type { TimelineMode, TimeRange } from "./types";
import css from "./Trajectory.module.css";

export interface ConversationTrajectoryViewProps {
  workspaceId: string;
  conversationId: string | null;
  messages: readonly UiMessage[];
  pending: boolean;
  onSwitchToChat: () => void;
}

/**
 * DSH 风格轨迹视图主容器：
 * 1. 顶部 `对话 | 轨迹` 视图切换栏 + 运行模型摘要；
 * 2. 工具栏（时长、轮次/调用/子调用折叠、全文搜索、全屏开关）；
 * 3. 三泳道（输入 / 模型 / 工具）交互式时间线概览；
 * 4. 分栏账本 + 右侧可调宽事件检查器（宽屏并排，窄侧栏自动浮层抽出）。
 */
export function ConversationTrajectoryView({
  workspaceId,
  conversationId,
  messages,
  pending,
  onSwitchToChat,
}: ConversationTrajectoryViewProps) {
  const { t } = useI18n();
  const [actualDuration, setActualDuration] = useState(false);
  const [collapsedTurns, setCollapsedTurns] = useState<Set<number>>(new Set());
  const [collapsedAssistants, setCollapsedAssistants] = useState<Set<string>>(new Set());
  const [collapsedTools, setCollapsedTools] = useState<Set<string>>(new Set());
  const [searchQuery, setSearchQuery] = useState("");
  const [range, setRange] = useState<TimeRange | null>(null);
  const [selectedEntryId, setSelectedEntryId] = useState<string | null>(null);
  const [scrollToEntryId, setScrollToEntryId] = useState<string | null>(null);
  const [fullscreen, setFullscreen] = useState(false);

  const canQueryTrace =
    Boolean(conversationId) && typeof api.conversationTrace === "function";

  const traceQuery = useQuery({
    queryKey: ["conversation-trace", workspaceId, conversationId],
    queryFn: () => api.conversationTrace(workspaceId, conversationId!),
    enabled: canQueryTrace,
    refetchInterval: pending ? 1500 : false,
    staleTime: 3000,
  });

  // 回合结束或消息条数变化时主动刷新持久轨迹
  const { refetch } = traceQuery;
  useEffect(() => {
    if (!canQueryTrace) return;
    void refetch();
  }, [canQueryTrace, messages.length, pending, refetch]);

  // 会话切换时重置选中与折叠态
  useEffect(() => {
    setSelectedEntryId(null);
    setScrollToEntryId(null);
    setRange(null);
    setSearchQuery("");
    setCollapsedTurns(new Set());
    setCollapsedAssistants(new Set());
    setCollapsedTools(new Set());
  }, [conversationId]);

  // Esc 快捷键：优先关闭检查器，其次清除时间区间选区，再退出全屏
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      if (selectedEntryId) {
        setSelectedEntryId(null);
      } else if (range) {
        setRange(null);
      } else if (fullscreen) {
        setFullscreen(false);
      }
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [fullscreen, range, selectedEntryId]);

  const { entries, toolSchemas } = useMemo(
    () => mergeLiveTrace(traceQuery.data, messages, pending),
    [messages, pending, traceQuery.data],
  );

  const entryById = useMemo(() => {
    const map = new Map<string, TraceEntry>();
    for (const item of entries) map.set(item.id, item);
    return map;
  }, [entries]);

  const turnIds = useMemo(() => {
    const set = new Set<number>();
    const counts = new Map<number, number>();
    for (const e of entries) {
      if (e.turn != null) {
        counts.set(e.turn, (counts.get(e.turn) ?? 0) + 1);
      }
    }
    for (const [turn, count] of counts) {
      if (count > 1) set.add(turn);
    }
    return set;
  }, [entries]);

  const collapsibleAssistantIds = useMemo(() => {
    const set = new Set<string>();
    for (const e of entries) {
      if (e.kind === "tool" && e.parent_id) set.add(e.parent_id);
    }
    return set;
  }, [entries]);

  const collapsibleToolIds = useMemo(() => {
    const set = new Set<string>();
    for (const e of entries) {
      if (e.kind === "subtool" && e.parent_id) set.add(e.parent_id);
    }
    return set;
  }, [entries]);

  const allTurnsCollapsed =
    turnIds.size > 0 && [...turnIds].every((turn) => collapsedTurns.has(turn));
  const allCallsCollapsed =
    collapsibleAssistantIds.size > 0 &&
    [...collapsibleAssistantIds].every((id) => collapsedAssistants.has(id));
  const allSubCallsCollapsed =
    collapsibleToolIds.size > 0 &&
    [...collapsibleToolIds].every((id) => collapsedTools.has(id));

  const timelineMode: TimelineMode = actualDuration ? "duration" : "sequence";
  const timelineModel = useMemo(
    () => deriveTimeline(entries, timelineMode),
    [entries, timelineMode],
  );
  const focusIds = useMemo(
    () => focusEntryIdsInRange(timelineModel, range),
    [range, timelineModel],
  );
  const searchMatchIds = useMemo(
    () => searchTraceEntries(entries, toolSchemas, searchQuery),
    [entries, searchQuery, toolSchemas],
  );

  const rows = useMemo(
    () =>
      buildLedgerRows(entries, {
        collapsedTurns,
        collapsedAssistants,
        collapsedTools,
        searchMatchIds,
      }),
    [collapsedAssistants, collapsedTools, collapsedTurns, entries, searchMatchIds],
  );

  const selectedEntry = selectedEntryId ? entryById.get(selectedEntryId) : undefined;
  const selectedParent =
    selectedEntry?.parent_id ? entryById.get(selectedEntry.parent_id) : undefined;

  const handleSelectEntry = useCallback(
    (entryId: string) => {
      const target = entryById.get(entryId);
      if (target) {
        // 如果点击来自时间线并指向被折叠节点，自动展开所属层级
        if (target.turn != null && collapsedTurns.has(target.turn)) {
          setCollapsedTurns((prev) => {
            const next = new Set(prev);
            next.delete(target.turn!);
            return next;
          });
        }
        if (target.parent_id && collapsedAssistants.has(target.parent_id)) {
          setCollapsedAssistants((prev) => {
            const next = new Set(prev);
            next.delete(target.parent_id!);
            return next;
          });
        }
        if (target.parent_id && collapsedTools.has(target.parent_id)) {
          setCollapsedTools((prev) => {
            const next = new Set(prev);
            next.delete(target.parent_id!);
            return next;
          });
        }
      }
      setSelectedEntryId(entryId);
      setScrollToEntryId(entryId);
    },
    [collapsedAssistants, collapsedTools, collapsedTurns, entryById],
  );

  const viewContent = (
    <div className={css.root} data-testid="conversation-trajectory-view">
      <div className={css.modeHeader}>
        <div className={css.modeTabs} role="tablist" aria-label={t("traj.view.trajectory")}>
          <button
            type="button"
            role="tab"
            aria-selected={false}
            className={css.modeTab}
            onClick={() => {
              setFullscreen(false);
              onSwitchToChat();
            }}
          >
            {t("traj.view.chat")}
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={true}
            className={`${css.modeTab} ${css.modeTabActive}`}
          >
            {t("traj.view.trajectory")}
          </button>
        </div>

        <div className={css.headerMeta}>
          {traceQuery.data?.model ? (
            <span className={css.headerModelBadge} title={traceQuery.data.model}>
              {traceQuery.data.model}
            </span>
          ) : null}
        </div>
      </div>

      <TrajectoryToolbar
        actualDuration={actualDuration}
        onActualDurationChange={setActualDuration}
        allTurnsCollapsed={allTurnsCollapsed}
        onToggleAllTurns={() =>
          setCollapsedTurns((prev) =>
            allTurnsCollapsed ? new Set() : new Set([...prev, ...turnIds]),
          )
        }
        allCallsCollapsed={allCallsCollapsed}
        onToggleAllCalls={() =>
          setCollapsedAssistants((prev) =>
            allCallsCollapsed ? new Set() : new Set([...prev, ...collapsibleAssistantIds]),
          )
        }
        allSubCallsCollapsed={allSubCallsCollapsed}
        onToggleAllSubCalls={() =>
          setCollapsedTools((prev) =>
            allSubCallsCollapsed ? new Set() : new Set([...prev, ...collapsibleToolIds]),
          )
        }
        searchQuery={searchQuery}
        onSearchQueryChange={setSearchQuery}
        fullscreen={fullscreen}
        onToggleFullscreen={() => setFullscreen((v) => !v)}
      />

      <TrajectoryTimeline
        model={timelineModel}
        mode={timelineMode}
        range={range}
        selectedEntryId={selectedEntryId}
        focusIds={focusIds}
        searchMatchIds={searchMatchIds}
        onRangeChange={setRange}
        onSelectEntry={handleSelectEntry}
      />

      <div className={css.split}>
        {entries.length === 0 ? (
          <div className={css.emptyState}>
            <Activity className="mb-2 h-6 w-6 text-slate-500" />
            <div className="text-[13px] font-medium text-slate-200">{t("traj.empty.title")}</div>
            <p className="mt-1 max-w-xs text-[12px] text-slate-400">{t("traj.empty.desc")}</p>
          </div>
        ) : rows.length === 0 ? (
          <div className={css.emptyState}>
            <div className="text-[12.5px] text-slate-400">{t("traj.empty.filtered")}</div>
          </div>
        ) : (
          <TrajectoryLedger
            rows={rows}
            selectedEntryId={selectedEntryId}
            focusIds={focusIds}
            scrollToEntryId={scrollToEntryId}
            onSelectEntry={handleSelectEntry}
            onExpandTurn={(turn) =>
              setCollapsedTurns((prev) => {
                const next = new Set(prev);
                next.delete(turn);
                return next;
              })
            }
            onExpandAssistant={(assistantId) =>
              setCollapsedAssistants((prev) => {
                const next = new Set(prev);
                next.delete(assistantId);
                return next;
              })
            }
            onExpandTool={(toolId) =>
              setCollapsedTools((prev) => {
                const next = new Set(prev);
                next.delete(toolId);
                return next;
              })
            }
          />
        )}

        {selectedEntry ? (
          <TrajectoryInspector
            entry={selectedEntry}
            parentEntry={selectedParent}
            toolSchema={
              selectedEntry.tool_name ? toolSchemas[selectedEntry.tool_name] : undefined
            }
            workspaceId={workspaceId}
            onSelectEntry={handleSelectEntry}
            onClose={() => setSelectedEntryId(null)}
          />
        ) : null}
      </div>
    </div>
  );

  if (fullscreen && typeof document !== "undefined") {
    return createPortal(
      <div
        className={css.fullscreenBackdrop}
        onClick={(event) => {
          if (event.target === event.currentTarget) setFullscreen(false);
        }}
      >
        <div className={css.fullscreenFrame}>{viewContent}</div>
      </div>,
      document.body,
    );
  }

  return viewContent;
}
