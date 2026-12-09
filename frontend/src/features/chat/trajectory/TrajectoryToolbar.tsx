import { Clock3, Maximize2, Minimize2, Search, X } from "lucide-react";

import { useI18n } from "@/i18n";
import css from "./Trajectory.module.css";

function FoldBoxIcon({ collapsed }: { collapsed: boolean }) {
  return (
    <svg
      width="12"
      height="12"
      viewBox="0 0 16 16"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.35"
      aria-hidden="true"
    >
      <rect x="2.25" y="2.25" width="11.5" height="11.5" rx="2" />
      <path d="M5.25 8h5.5" strokeLinecap="round" />
      {collapsed ? <path d="M8 5.25v5.5" strokeLinecap="round" /> : null}
    </svg>
  );
}

export interface TrajectoryToolbarProps {
  actualDuration: boolean;
  onActualDurationChange: (next: boolean) => void;
  allTurnsCollapsed: boolean;
  onToggleAllTurns: () => void;
  allCallsCollapsed: boolean;
  onToggleAllCalls: () => void;
  allSubCallsCollapsed: boolean;
  onToggleAllSubCalls: () => void;
  searchQuery: string;
  onSearchQueryChange: (query: string) => void;
  fullscreen: boolean;
  onToggleFullscreen: () => void;
}

/** 复刻 DSH TrajectoryToolbar：时长模式、轮次/调用/子调用折叠、搜索框与全屏开关。 */
export function TrajectoryToolbar({
  actualDuration,
  onActualDurationChange,
  allTurnsCollapsed,
  onToggleAllTurns,
  allCallsCollapsed,
  onToggleAllCalls,
  allSubCallsCollapsed,
  onToggleAllSubCalls,
  searchQuery,
  onSearchQueryChange,
  fullscreen,
  onToggleFullscreen,
}: TrajectoryToolbarProps) {
  const { t } = useI18n();

  return (
    <div className={css.toolbar} role="toolbar" aria-label={t("traj.view.trajectory")}>
      <div className={css.toolbarInner}>
        <div className={css.toolbarActions}>
          <button
            type="button"
            className={css.toolbarBtn}
            aria-pressed={actualDuration}
            title={
              actualDuration
                ? t("traj.toolbar.useEqualWidth")
                : t("traj.toolbar.useActualDuration")
            }
            onClick={() => onActualDurationChange(!actualDuration)}
          >
            <Clock3 className="h-3 w-3 shrink-0" />
            <span>{t("traj.toolbar.duration")}</span>
          </button>

          <button
            type="button"
            className={css.toolbarBtn}
            aria-pressed={allTurnsCollapsed}
            title={
              allTurnsCollapsed
                ? t("traj.toolbar.expandTurns")
                : t("traj.toolbar.collapseTurns")
            }
            onClick={onToggleAllTurns}
          >
            <FoldBoxIcon collapsed={allTurnsCollapsed} />
            <span>{t("traj.toolbar.turns")}</span>
          </button>

          <button
            type="button"
            className={css.toolbarBtn}
            aria-pressed={allCallsCollapsed}
            title={
              allCallsCollapsed
                ? t("traj.toolbar.expandCalls")
                : t("traj.toolbar.collapseCalls")
            }
            onClick={onToggleAllCalls}
          >
            <FoldBoxIcon collapsed={allCallsCollapsed} />
            <span>{t("traj.toolbar.calls")}</span>
          </button>

          <button
            type="button"
            className={css.toolbarBtn}
            aria-pressed={allSubCallsCollapsed}
            title={
              allSubCallsCollapsed
                ? t("traj.toolbar.expandSubCalls")
                : t("traj.toolbar.collapseSubCalls")
            }
            onClick={onToggleAllSubCalls}
          >
            <FoldBoxIcon collapsed={allSubCallsCollapsed} />
            <span>{t("traj.toolbar.subCalls")}</span>
          </button>
        </div>

        <div className={css.toolbarRight}>
          <div className={css.searchBox}>
            <Search className="h-3 w-3 shrink-0" />
            <input
              type="search"
              className={css.searchInput}
              aria-label={t("traj.toolbar.search")}
              placeholder={t("traj.toolbar.search")}
              value={searchQuery}
              onChange={(event) => onSearchQueryChange(event.currentTarget.value)}
            />
            {searchQuery ? (
              <button
                type="button"
                className={css.searchClear}
                aria-label={t("traj.toolbar.clearSearch")}
                onClick={() => onSearchQueryChange("")}
              >
                <X className="h-3 w-3" />
              </button>
            ) : null}
          </div>

          <button
            type="button"
            className={css.toolbarBtn}
            aria-label={
              fullscreen
                ? t("traj.toolbar.exitFullscreen")
                : t("traj.toolbar.expandFullscreen")
            }
            title={
              fullscreen
                ? t("traj.toolbar.exitFullscreen")
                : t("traj.toolbar.expandFullscreen")
            }
            onClick={onToggleFullscreen}
          >
            {fullscreen ? (
              <Minimize2 className="h-3.5 w-3.5" />
            ) : (
              <Maximize2 className="h-3.5 w-3.5" />
            )}
          </button>
        </div>
      </div>
    </div>
  );
}
