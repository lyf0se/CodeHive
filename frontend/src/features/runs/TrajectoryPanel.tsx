import { Activity } from "lucide-react";

import { Badge } from "@/components/ui/Badge";
import { EmptyState } from "@/components/ui/EmptyState";
import type { TrajectoryProjectionState } from "@/lib/types";
import { cn } from "@/lib/utils";

/**
 * Harness v2 H5 第一刀（docs/54）：Run 轨迹（trajectory projection）只读面板。
 *
 * **props-only**：组件自己不发请求——`state` / `lastSeq` / `isLoading` 由父级
 * （RunDetailPage 的 useQuery）注入，便于测试与复用。后端数据源是
 * `GET /api/harness/streams/{run_id}/projection/trajectory`
 * （state 形状见 `backend/app/harness/projections.py` 的 `trajectory_fold`）。
 *
 * 已知事实（binding）：生产路径尚未把 RunEngineCore 接进 orchestrator，现有
 * run 的 ledger 流为空，projection 会返回空 state（`status: null`、
 * `nodes: {}`）。因此本组件把「空 state」视为**合法状态**而非错误：渲染指定
 * 空态文案，不崩、不报错。
 *
 * 文案暂用字面量而不进 i18n messages：本刀交付物限定文件清单，避免越界改动
 * `src/i18n/messages.ts`；后续切片接入真实数据时可一并补 key。
 */

/** run 状态徽章色调（与 statusTone 风格一致，补齐 Harness v2 专属终态）。 */
const RUN_TONE: Record<string, string> = {
  running: "text-accent border-accent/25 bg-accent/10",
  completed: "text-mint border-mint/25 bg-mint/10",
  failed: "text-rose border-rose/25 bg-rose/10",
  cancelled: "text-slate-400 border-line bg-[var(--surface-hover)]",
  superseded: "text-slate-400 border-line bg-[var(--surface-hover)]",
  needs_human: "text-amber border-amber/25 bg-amber/10",
};

/** 节点状态色调（trajectory_fold 的节点 status 取值）。 */
const NODE_TONE: Record<string, string> = {
  pending: "text-slate-400 border-line bg-[var(--surface-hover)]",
  running: "text-accent border-accent/25 bg-accent/10",
  completed: "text-mint border-mint/25 bg-mint/10",
  failed: "text-rose border-rose/25 bg-rose/10",
  cancelled: "text-slate-400 border-line bg-[var(--surface-hover)]",
  blocked: "text-amber border-amber/25 bg-amber/10",
  superseded: "text-slate-400 border-line bg-[var(--surface-hover)]",
  needs_human: "text-amber border-amber/25 bg-amber/10",
};

/** 空态文案（本刀指定语义：面板就绪、数据待 engine 接线后填充）。 */
const EMPTY_TITLE = "Harness v2 运行轨迹暂无事件（引擎接线后填充）";

export function TrajectoryPanel({
  state,
  lastSeq,
  isLoading,
}: {
  state: TrajectoryProjectionState | null;
  lastSeq: number;
  isLoading: boolean;
}) {
  // 防御：fold 初始 state 一定带 nodes，但旧 schema 快照可能缺字段，不猜不崩。
  const nodes = Object.entries(state?.nodes ?? {});
  const isEmpty = !isLoading && (!state || (state.status == null && nodes.length === 0));
  const settlement = state?.settlement ?? null;
  const settlementSeq = settlement?._seq ?? null;
  const settlementSummary = settlement
    ? Object.fromEntries(Object.entries(settlement).filter(([key]) => key !== "_seq"))
    : null;

  return (
    <section className="panel p-4" data-testid="trajectory-panel">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <Activity className="h-3.5 w-3.5 text-accent" />
          <span className="mono-label">Harness v2 轨迹</span>
          {state?.status ? (
            <Badge tone={RUN_TONE[state.status] ?? NODE_TONE.pending} dot>
              {state.status}
            </Badge>
          ) : null}
        </div>
        <span className="font-mono text-micro text-slate-600">last_seq {lastSeq}</span>
      </div>

      {isLoading ? (
        <div className="mt-3 space-y-2" data-testid="trajectory-skeleton">
          {[0, 1, 2].map((row) => (
            <div
              key={row}
              className="h-6 animate-pulse rounded bg-[var(--surface-hover)]"
              style={{ width: `${92 - row * 18}%` }}
            />
          ))}
        </div>
      ) : isEmpty ? (
        <EmptyState
          icon={Activity}
          className="mt-3 py-8"
          title={EMPTY_TITLE}
          description="trajectory projection 就绪；RunEngineCore 接入 ledger 流后此处将展示节点轨迹与结算信息。"
        />
      ) : (
        <>
          {state?.run_id ? (
            <div className="mt-2 font-mono text-micro text-slate-600">
              run {state.run_id}
            </div>
          ) : null}

          {nodes.length ? (
            <div className="mt-3 overflow-x-auto">
              <table className="w-full border-collapse text-left font-mono text-micro">
                <thead>
                  <tr className="border-b border-line text-slate-600">
                    <th className="py-1.5 pr-3 font-normal">node_id</th>
                    <th className="py-1.5 pr-3 font-normal">status</th>
                    <th className="py-1.5 pr-3 font-normal">attempts</th>
                    <th className="py-1.5 pr-3 font-normal">finished_seq</th>
                    <th className="py-1.5 font-normal">error</th>
                  </tr>
                </thead>
                <tbody>
                  {nodes.map(([nodeId, node]) => (
                    <tr key={nodeId} className="border-b border-line/50 align-top">
                      <td className="max-w-[180px] truncate py-1.5 pr-3 text-slate-300" title={nodeId}>
                        {nodeId}
                      </td>
                      <td className="py-1.5 pr-3">
                        <Badge
                          tone={NODE_TONE[node.status] ?? NODE_TONE.pending}
                          dot
                          className="tracking-[0.06em]"
                        >
                          {node.status}
                        </Badge>
                      </td>
                      <td className="py-1.5 pr-3 text-slate-400">
                        ×{node.attempts ?? 0}
                      </td>
                      <td className="py-1.5 pr-3 text-slate-600">
                        {node.finished_seq ?? "—"}
                      </td>
                      <td
                        className={cn(
                          "max-w-[240px] break-words py-1.5",
                          node.error ? "text-rose" : "text-slate-600",
                        )}
                      >
                        {node.error ?? "—"}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          ) : null}

          {settlementSummary && Object.keys(settlementSummary).length ? (
            <details className="group mt-3 border-t border-line pt-2">
              <summary className="flex cursor-pointer list-none items-center gap-1 font-mono text-micro text-slate-600 transition-colors hover:text-slate-400">
                settlement
                <span className="ml-auto font-mono text-micro text-slate-700">
                  _seq {String(settlementSeq ?? "—")}
                </span>
              </summary>
              <pre className="mt-1.5 max-h-40 w-full max-w-full overflow-auto whitespace-pre-wrap rounded-lg border border-line bg-[var(--surface-sunken)] p-2.5 font-mono text-micro leading-relaxed text-slate-400">
                {JSON.stringify(settlementSummary, null, 2)}
              </pre>
            </details>
          ) : null}
        </>
      )}
    </section>
  );
}
