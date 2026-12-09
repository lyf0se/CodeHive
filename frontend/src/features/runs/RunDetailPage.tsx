import { useQuery } from "@tanstack/react-query";
import { AlertTriangle, ArrowLeft } from "lucide-react";
import { Link, useParams } from "react-router-dom";

import { StatusBadge } from "@/components/ui/Badge";
import { EmptyState } from "@/components/ui/EmptyState";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import { TrajectoryPanel } from "./TrajectoryPanel";

/** trajectory projection 的 run 终态（trajectory_fold 白名单），终态后停止轮询。 */
const TRAJECTORY_TERMINAL = ["completed", "failed", "cancelled", "superseded", "needs_human"];

/**
 * Harness v2 H5（docs/61）：trajectory 投影轮询节奏。
 *
 * - 非终态（`running` / `pending` 等进行中状态，或 `null`）→ 1.8s 继续轮询；
 * - 进入终态（`completed` / `failed` / `cancelled` / `superseded` / `needs_human`）→
 *   返回 `false` 停止 refetch，避免 run 结束后空转。
 *
 * 抽成纯函数便于单测覆盖「终态停止 refetch」而不依赖假计时器。
 */
export function trajectoryRefetchInterval(
  status: string | null | undefined,
): number | false {
  return status && TRAJECTORY_TERMINAL.includes(status) ? false : 1800;
}

/** Harness v2 H5 只读轨迹查看页：仅消费 `/harness/streams/{runId}/projection/trajectory`。 */
export default function RunDetailPage() {
  const { t } = useI18n();
  const { workspaceId, runId } = useParams();

  const trajectory = useQuery({
    queryKey: ["trajectory", runId],
    queryFn: () => api.harnessProjection(runId!, "trajectory"),
    enabled: Boolean(runId),
    refetchInterval: (query) => trajectoryRefetchInterval(query.state.data?.state.status),
  });

  if (!runId) {
    return (
      <div className="flex h-full items-center justify-center p-6">
        <EmptyState icon={AlertTriangle} title={t("rd.loadFailed")} />
      </div>
    );
  }

  const projectionState = trajectory.data?.state ?? null;
  const displayStatus = projectionState?.status ?? "pending";
  const backTarget = workspaceId ? `/w/${workspaceId}/code` : "/workspaces";

  return (
    <div className="workbench-dot-grid h-full overflow-y-auto overflow-x-hidden">
      <div className="mx-auto max-w-[1080px] space-y-4 p-4 sm:p-6">
        <Link
          to={backTarget}
          className="inline-flex items-center gap-1.5 rounded-lg border border-line bg-[var(--surface-hover)] px-2.5 py-1 text-meta text-slate-400 transition-colors hover:border-line-strong hover:text-accent"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          {t("nav.explorer")}
        </Link>

        <section className="panel p-5">
          <div className="flex flex-wrap items-center gap-2">
            <span data-testid="run-status-badge">
              <StatusBadge status={displayStatus} />
            </span>
            <span className="font-mono text-micro text-slate-500" title={runId}>
              id {runId}
            </span>
          </div>
          <h1 className="mt-2 text-lg font-medium leading-relaxed text-slate-100">
            {t("nav.runTrace")}
          </h1>
          {trajectory.isError ? (
            <p className="mt-2 flex items-center gap-1.5 text-meta text-amber/90">
              <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
              {trajectory.error instanceof Error ? trajectory.error.message : t("rd.loadFailed")}
            </p>
          ) : null}
        </section>

        <TrajectoryPanel
          state={projectionState}
          lastSeq={trajectory.data?.last_seq ?? 0}
          isLoading={trajectory.isLoading}
        />
      </div>
    </div>
  );
}
