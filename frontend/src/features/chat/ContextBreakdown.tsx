import { useI18n } from "@/i18n";
import type { ContextStats } from "@/lib/types";
import { formatNumber } from "@/lib/utils";

const CTX_ROWS: { key: string; color: string }[] = [
  { key: "history", color: "#58a6ff" },
  { key: "retrieval", color: "#39c5cf" },
  { key: "system_tools", color: "#3fb950" },
  { key: "mcp_tools", color: "#f0883e" },
  { key: "system_prompt", color: "#d29922" },
  { key: "skills", color: "#db61a2" },
  { key: "instructions", color: "#8b949e" },
  { key: "memory_core", color: "#a371f7" },
  { key: "memory_retrieved", color: "#c297ff" },
  { key: "memory", color: "#a371f7" },
  { key: "user_message", color: "#79c0ff" },
];

/** 上下文用量明细（Claude 式的分类条形图）。 */
export function ContextBreakdown({ stats }: { stats: ContextStats }) {
  const { t } = useI18n();
  const limit = stats.limit || 1;
  const known = new Set(CTX_ROWS.map((row) => row.key));
  const rows = [
    ...CTX_ROWS.map((row) => ({ ...row, tokens: stats.breakdown[row.key] ?? 0 })),
    ...Object.entries(stats.breakdown)
      .filter(([key, value]) => !known.has(key) && value > 0)
      .map(([key, value]) => ({ key, color: "#6e7681", tokens: value })),
  ].filter((row) => row.tokens > 0);
  const free = Math.max(0, limit - stats.used);
  const pct = (value: number) => (value / limit) * 100;

  return (
    <div className="space-y-3">
      <div className="flex items-baseline justify-between">
        <span className="text-ui text-slate-200">
          {formatNumber(stats.used)} / {formatNumber(limit)} tokens
        </span>
        <span className="font-mono text-micro text-slate-500">
          {((stats.used / limit) * 100).toFixed(1)}%
        </span>
      </div>
      <div className="flex h-2 overflow-hidden rounded-full bg-[var(--surface-active)]">
        {rows.map((row) => (
          <div
            key={row.key}
            className="h-full"
            style={{ width: `${pct(row.tokens)}%`, backgroundColor: row.color }}
          />
        ))}
        <div className="h-full flex-1 bg-[var(--surface-hover)]" />
      </div>
      <div className="space-y-1">
        {rows.map((row) => (
          <div key={row.key} className="flex items-center gap-2 text-meta">
            <span className="h-2 w-2 rounded-sm" style={{ backgroundColor: row.color }} />
            <span className="text-slate-400">
              {(() => {
                const key = `ctx.${row.key}`;
                const label = t(key);
                return label === key ? row.key : label;
              })()}
            </span>
            <span className="ml-auto font-mono text-micro text-slate-500">
              {formatNumber(row.tokens)}
            </span>
            <span className="w-10 text-right font-mono text-micro text-slate-600">
              {pct(row.tokens).toFixed(1)}%
            </span>
          </div>
        ))}
        <div className="flex items-center gap-2 border-t border-line pt-1 text-meta">
          <span className="h-2 w-2 rounded-sm bg-white/10" />
          <span className="text-slate-500">{t("ctx.free")}</span>
          <span className="ml-auto font-mono text-micro text-slate-500">{formatNumber(free)}</span>
          <span className="w-10 text-right font-mono text-micro text-slate-600">
            {pct(free).toFixed(1)}%
          </span>
        </div>
      </div>
      {(stats.cache_read_tokens ?? 0) > 0 || (stats.cost_usd ?? 0) > 0 ? (
        <div className="flex flex-wrap items-center justify-between gap-2 border-t border-line/60 pt-1.5 font-mono text-micro text-slate-400">
          {(stats.cache_read_tokens ?? 0) > 0 ? (
            <span>
              {t("ctx.cacheRead")}: {formatNumber(stats.cache_read_tokens ?? 0)}
            </span>
          ) : null}
          {(stats.cost_usd ?? 0) > 0 ? (
            <span data-testid="context-cost-usd" className="text-slate-300">
              {t("ctx.cost")}: ${(stats.cost_usd ?? 0).toFixed(4)}
            </span>
          ) : null}
        </div>
      ) : null}
      <p className="font-mono text-micro text-slate-600">
        {stats.model || "—"} · {stats.conversation_id.slice(0, 8)}
      </p>
    </div>
  );
}
