import {
  memo,
  useEffect,
  useMemo,
  useRef,
  useState,
  type CSSProperties,
  type PointerEvent,
} from "react";

import { useI18n } from "@/i18n";
import type { TraceEntryKind } from "@/lib/types";
import { formatIntegerMs, formatLocalTimestamp } from "./projection";
import type { TimelineMode, TimelineModel, TimelineSpan, TimeRange } from "./types";
import css from "./Trajectory.module.css";

const MIN_DRAG_PX = 3;

function clampFraction(value: number): number {
  return Math.min(1, Math.max(0, value));
}

function orderedRange(a: number, b: number): TimeRange {
  return a <= b ? { start: a, end: b } : { start: b, end: a };
}

function kindLabel(
  kind: TraceEntryKind,
  t: ReturnType<typeof useI18n>["t"],
): string {
  switch (kind) {
    case "system":
      return t("traj.kind.system");
    case "user":
      return t("traj.kind.user");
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

export interface TrajectoryTimelineProps {
  model: TimelineModel | null;
  mode: TimelineMode;
  range: TimeRange | null;
  selectedEntryId: string | null;
  focusIds: ReadonlySet<string> | null;
  searchMatchIds: ReadonlySet<string> | null;
  onRangeChange: (range: TimeRange | null) => void;
  onSelectEntry: (entryId: string) => void;
}

/** 复刻 DSH 三泳道（输入 / 模型 / 工具）交互式概览时间线。 */
export const TrajectoryTimeline = memo(function TrajectoryTimeline({
  model,
  mode,
  range,
  selectedEntryId,
  focusIds,
  searchMatchIds,
  onRangeChange,
  onSelectEntry,
}: TrajectoryTimelineProps) {
  const { t } = useI18n();
  const rootRef = useRef<HTMLElement | null>(null);
  const trackRef = useRef<HTMLDivElement | null>(null);
  const dragRef = useRef<{
    pointerId: number;
    anchorTime: number;
    anchorClientX: number;
    entryId: string | null;
  } | null>(null);
  const panRef = useRef<{
    pointerId: number;
    anchorClientX: number;
    anchorStart: number;
    moved: boolean;
    pannable: boolean;
  } | null>(null);

  const [draft, setDraft] = useState<TimeRange | null>(null);
  const [viewport, setViewport] = useState<TimeRange | null>(null);
  const [panning, setPanning] = useState(false);
  const [hoverInfo, setHoverInfo] = useState<{
    fraction: number;
    span: TimelineSpan | null;
  } | null>(null);

  const fullDuration = Math.max(1, (model?.end ?? 1) - (model?.start ?? 0));
  const viewportDuration = Math.min(
    fullDuration,
    Math.max(1, (viewport?.end ?? 0) - (viewport?.start ?? 0)),
  );
  const domainStart =
    model === null || viewport === null
      ? model?.start ?? 0
      : Math.min(Math.max(viewport.start, model.start), model.end - viewportDuration);
  const domainDuration = viewport === null ? fullDuration : viewportDuration;

  useEffect(() => {
    if (!model) {
      setViewport(null);
      return;
    }
    setViewport((curr) =>
      curr !== null && (curr.end < model.start || curr.start > model.end) ? null : curr,
    );
  }, [model]);

  useEffect(() => {
    const root = rootRef.current;
    if (!root) return;
    const onWheel = (event: globalThis.WheelEvent) => {
      const track = trackRef.current;
      if (!track || !model) return;
      event.preventDefault();
      const rect = track.getBoundingClientRect();
      const anchorFraction = clampFraction((event.clientX - rect.left) / Math.max(1, rect.width));
      const minDur = Math.min(mode === "sequence" ? 4 : 50, fullDuration);
      const nextDuration = Math.min(
        fullDuration,
        Math.max(minDur, domainDuration * Math.exp(event.deltaY * 0.0015)),
      );
      if (nextDuration >= fullDuration * 0.999) {
        setViewport(null);
        return;
      }
      const anchorTime = domainStart + anchorFraction * domainDuration;
      const nextStart = Math.min(
        Math.max(anchorTime - anchorFraction * nextDuration, model.start),
        model.end - nextDuration,
      );
      setViewport({ start: nextStart, end: nextStart + nextDuration });
    };
    root.addEventListener("wheel", onWheel, { passive: false });
    return () => root.removeEventListener("wheel", onWheel);
  }, [domainDuration, domainStart, fullDuration, mode, model]);

  const domainStyle = useMemo<CSSProperties | undefined>(() => {
    if (!model) return undefined;
    return {
      "--trajectory-domain-left": `${-((domainStart - model.start) / domainDuration) * 100}%`,
      "--trajectory-domain-width": `${(fullDuration / domainDuration) * 100}%`,
    } as CSSProperties;
  }, [domainDuration, domainStart, fullDuration, model]);

  const activeRange = draft ?? range;
  const selectionStyle = useMemo<CSSProperties | undefined>(() => {
    if (!model || !activeRange) return undefined;
    const boundedStart = Math.min(model.end, Math.max(model.start, activeRange.start));
    const boundedEnd = Math.min(model.end, Math.max(model.start, activeRange.end));
    const left = ((boundedStart - domainStart) / domainDuration) * 100;
    const width = Math.max(0.2, ((boundedEnd - boundedStart) / domainDuration) * 100);
    return {
      "--trajectory-selection-left": `${left}%`,
      "--trajectory-selection-width": `${width}%`,
    } as CSSProperties;
  }, [activeRange, domainDuration, domainStart, model]);

  if (!model) {
    return (
      <section ref={rootRef} className={css.timelineRoot} aria-label={t("traj.timeline.aria")}>
        <div className={css.timelinePlot}>
          <div className={css.timelineLabels} aria-hidden="true">
            <span>{t("traj.lane.input")}</span>
            <span>{t("traj.lane.model")}</span>
            <span>{t("traj.lane.tools")}</span>
          </div>
          <div className={css.timelineTrack}>
            <span className={css.timelineEmpty}>{t("traj.timeline.noTimingData")}</span>
          </div>
        </div>
      </section>
    );
  }

  const fractionAt = (event: PointerEvent<HTMLDivElement>) => {
    const rect = event.currentTarget.getBoundingClientRect();
    return clampFraction((event.clientX - rect.left) / Math.max(1, rect.width));
  };

  const entryIdAt = (event: PointerEvent<HTMLDivElement>): string | null => {
    const target = event.target instanceof HTMLElement ? event.target : null;
    return target?.closest<HTMLElement>("[data-timeline-entry-id]")?.dataset.timelineEntryId ?? null;
  };

  const onPointerDown = (event: PointerEvent<HTMLDivElement>) => {
    if (event.button === 2) {
      panRef.current = {
        pointerId: event.pointerId,
        anchorClientX: event.clientX,
        anchorStart: domainStart,
        moved: false,
        pannable: viewport !== null,
      };
      setPanning(true);
      event.currentTarget.setPointerCapture?.(event.pointerId);
      return;
    }
    if (event.button !== 0) return;
    const anchor = fractionAt(event);
    dragRef.current = {
      pointerId: event.pointerId,
      anchorTime: domainStart + anchor * domainDuration,
      anchorClientX: event.clientX,
      entryId: entryIdAt(event),
    };
    event.currentTarget.setPointerCapture?.(event.pointerId);
  };

  const onPointerMove = (event: PointerEvent<HTMLDivElement>) => {
    if (panRef.current && panRef.current.pointerId === event.pointerId) {
      const rect = event.currentTarget.getBoundingClientRect();
      const deltaPx = event.clientX - panRef.current.anchorClientX;
      if (Math.abs(deltaPx) >= MIN_DRAG_PX) panRef.current.moved = true;
      if (panRef.current.pannable && panRef.current.moved) {
        const deltaDomain = (deltaPx / Math.max(1, rect.width)) * domainDuration;
        const nextStart = Math.min(
          Math.max(panRef.current.anchorStart - deltaDomain, model.start),
          model.end - domainDuration,
        );
        setViewport({ start: nextStart, end: nextStart + domainDuration });
      }
      return;
    }

    const drag = dragRef.current;
    const frac = fractionAt(event);
    const id = entryIdAt(event);
    const matchedSpan = id ? model.spans.find((s) => s.entryId === id) ?? null : null;
    setHoverInfo({ fraction: frac, span: matchedSpan });

    if (drag && drag.pointerId === event.pointerId) {
      if (Math.abs(event.clientX - drag.anchorClientX) >= MIN_DRAG_PX) {
        const currTime = domainStart + frac * domainDuration;
        setDraft(orderedRange(drag.anchorTime, currTime));
      }
    }
  };

  const onPointerUp = (event: PointerEvent<HTMLDivElement>) => {
    if (panRef.current && panRef.current.pointerId === event.pointerId) {
      const moved = panRef.current.moved;
      panRef.current = null;
      setPanning(false);
      if (!moved) {
        onRangeChange(null);
      }
      return;
    }
    const drag = dragRef.current;
    if (!drag || drag.pointerId !== event.pointerId) return;
    dragRef.current = null;

    if (Math.abs(event.clientX - drag.anchorClientX) >= MIN_DRAG_PX) {
      const endFrac = fractionAt(event);
      onRangeChange(orderedRange(drag.anchorTime, domainStart + endFrac * domainDuration));
      setDraft(null);
      return;
    }
    setDraft(null);
    if (drag.entryId) {
      onSelectEntry(drag.entryId);
    } else if (range) {
      onRangeChange(null);
    }
  };

  const hoveredTooltip = (() => {
    if (!hoverInfo?.span) return null;
    const span = hoverInfo.span;
    const heading = kindLabel(span.kind, t);
    const startText = formatLocalTimestamp(span.startedAtMs);
    const durText =
      typeof span.durationMs === "number"
        ? t("traj.unit.ms", { value: formatIntegerMs(span.durationMs) })
        : null;
    const lines = [heading];
    if (startText) lines.push(startText);
    if (durText) lines.push(`${t("traj.field.duration")}: ${durText}`);
    return lines.join("\n");
  })();

  return (
    <section ref={rootRef} className={css.timelineRoot} aria-label={t("traj.timeline.aria")}>
      <div className={css.timelinePlot}>
        <div className={css.timelineLabels} aria-hidden="true">
          <span>{t("traj.lane.input")}</span>
          <span>{t("traj.lane.model")}</span>
          <span>{t("traj.lane.tools")}</span>
        </div>

        <div
          ref={trackRef}
          className={css.timelineTrack}
          data-panning={panning ? "true" : undefined}
          onPointerDown={onPointerDown}
          onPointerMove={onPointerMove}
          onPointerUp={onPointerUp}
          onPointerCancel={() => {
            dragRef.current = null;
            panRef.current = null;
            setDraft(null);
            setPanning(false);
          }}
          onPointerLeave={() => setHoverInfo(null)}
          onContextMenu={(event) => event.preventDefault()}
        >
          {selectionStyle ? (
            <>
              <div className={css.timelineSelection} style={selectionStyle} />
              <div className={css.timelineSelectionEdges} style={selectionStyle} />
            </>
          ) : null}

          <div className={css.timelineTurnBoundaries} style={domainStyle}>
            {model.turnBoundaries.map((boundary) => (
              <span
                key={`tb-${boundary.turn}-${boundary.time}`}
                className={css.timelineTurnBoundary}
                style={
                  {
                    "--trajectory-turn-left": `${((boundary.time - model.start) / fullDuration) * 100}%`,
                  } as CSSProperties
                }
              />
            ))}
          </div>

          <div className={css.timelineLanes} style={domainStyle}>
            {model.spans.map((span) => {
              const leftPct = ((span.start - model.start) / fullDuration) * 100;
              const widthPct = ((span.end - span.start) / fullDuration) * 100;
              const isSelected = span.entryId === selectedEntryId;
              const outsideRange = focusIds !== null && !focusIds.has(span.entryId);
              const searchMiss = searchMatchIds !== null && !searchMatchIds.has(span.entryId);
              const spanStyle: CSSProperties = {
                "--trajectory-span-lane": String(span.lane),
                "--trajectory-span-left": `${leftPct}%`,
                "--trajectory-span-width": `${widthPct}%`,
              } as CSSProperties;

              // 助手条如带真实 TTFT 与解码拆分耗时，复刻 DSH 渐变配色区分首包与生成段
              if (
                span.kind === "message" &&
                !span.isError &&
                typeof span.ttftMs === "number" &&
                typeof span.decodingMs === "number" &&
                span.ttftMs + span.decodingMs > 0
              ) {
                const ttftPct = Math.round(
                  (span.ttftMs / (span.ttftMs + span.decodingMs)) * 100,
                );
                spanStyle.background = `linear-gradient(to right, color-mix(in srgb, var(--color-violet) 52%, transparent) 0%, color-mix(in srgb, var(--color-violet) 52%, transparent) ${ttftPct}%, var(--color-violet) ${ttftPct}%, var(--color-violet) 100%)`;
              }

              return (
                <span
                  key={span.entryId}
                  data-timeline-entry-id={span.entryId}
                  data-kind={span.kind}
                  data-error={span.isError ? "true" : undefined}
                  data-current={isSelected ? "true" : undefined}
                  data-outside-range={outsideRange ? "true" : undefined}
                  data-search-miss={searchMiss ? "true" : undefined}
                  className={css.timelineSpan}
                  style={spanStyle}
                />
              );
            })}
          </div>

          {hoverInfo ? (
            <div
              className={css.timelineHoverLine}
              style={{ "--trajectory-hover-left": `${hoverInfo.fraction * 100}%` } as CSSProperties}
            />
          ) : null}
        </div>
      </div>

      {hoverInfo && hoveredTooltip ? (
        <div
          className={css.timelineTooltip}
          style={{
            left: `clamp(48px, calc(44px + ${hoverInfo.fraction * 100}%), calc(100% - 260px))`,
          }}
        >
          {hoveredTooltip}
        </div>
      ) : null}
    </section>
  );
});
