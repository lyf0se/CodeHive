import { useMemo } from "react";
import { useQuery } from "@tanstack/react-query";
import { Activity, FlaskConical, Workflow } from "lucide-react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  Pie,
  PieChart,
  ResponsiveContainer,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { Link } from "react-router-dom";

import { useWorkspaceContext } from "@/app/context";
import { StatusBadge } from "@/components/ui/Badge";
import { PageLoading } from "@/components/ui/Spinner";
import { StatCard } from "@/components/ui/StatCard";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { BenchmarkRun } from "@/lib/types";
import { formatDuration, formatNumber, languageLabel, timeAgo } from "@/lib/utils";
import { CHART_PALETTE, useThemeStore } from "@/store/theme";

const BENCHMARKS = [
  { key: "A", nameKey: "me.a", metric: "Recall@k · MRR" },
  { key: "B", nameKey: "me.b", metric: "Precision · Recall" },
  { key: "C", nameKey: "me.c", metric: "Precision · adoption" },
  { key: "D", nameKey: "me.d", metric: "Pass@1 · coverage" },
  { key: "E", nameKey: "me.e", metric: "completion · interventions" },
];

function benchmarkSummary(run: { suite: string; metrics: Record<string, number | string | null> }): string {
  const value = (key: string) => Number(run.metrics?.[key] ?? 0);
  if (run.suite === "A") return `MRR ${value("mrr").toFixed(3)}`;
  if (run.suite === "B") return `F1 ${value("f1").toFixed(3)}`;
  if (run.suite === "D") return `pass ${value("success_rate").toFixed(3)}`;
  if (run.suite === "E") return `success ${value("success_rate").toFixed(3)}`;
  return "";
}

const ABLATION_KEYS = ["me.ab1", "me.ab2", "me.ab3", "me.ab4", "me.ab5", "me.ab6"];

export default function MetricsPage() {
  const { t } = useI18n();
  const { workspace } = useWorkspaceContext();
  const workspaceId = workspace?.id;
  const resolvedTheme = useThemeStore((state) => state.resolved);
  const palette = CHART_PALETTE[resolvedTheme];

  const overview = useQuery({
    queryKey: ["overview", workspaceId],
    queryFn: () => api.overview(workspaceId),
    enabled: Boolean(workspaceId),
  });
  const benchmarkRuns = useQuery({
    queryKey: ["benchmark-runs"],
    queryFn: () => api.benchmarkRuns(),
    staleTime: 60_000,
  });
  const usage = useQuery({
    queryKey: ["usage", workspaceId],
    queryFn: () => api.usage(workspaceId),
    enabled: Boolean(workspaceId),
    staleTime: 60_000,
  });
  const latestBySuite = useMemo(() => {
    const map: Record<string, BenchmarkRun> = {};
    for (const run of benchmarkRuns.data ?? []) {
      const current = map[run.suite];
      if (!current || new Date(run.created_at) > new Date(current.created_at)) {
        map[run.suite] = run;
      }
    }
    return map;
  }, [benchmarkRuns.data]);

  if (!workspace) return <PageLoading label={t("common.loading")} />;
  const data = overview.data;

  const runData = [
    { name: t("runs.completed"), value: data?.runs.completed ?? 0, fill: palette.mint },
    { name: t("runs.awaiting"), value: data?.runs.waiting ?? 0, fill: palette.amber },
    { name: t("me.failed"), value: data?.runs.failed ?? 0, fill: palette.rose },
  ];

  const pieColors = [palette.accent, palette.amber, palette.violet, palette.mint, palette.muted];
  const languageData = Object.entries(data?.languages ?? {}).map(([name, value], index) => ({
    name: languageLabel(name),
    value,
    fill: pieColors[index % pieColors.length],
  }));

  const successRate = data?.runs.total ? data.runs.completed / data.runs.total : 0;

  return (
    <div className="workbench-dot-grid h-full overflow-y-auto">
      <div className="mx-auto max-w-[1280px] space-y-4 p-4 sm:p-6">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2.5">
            <h1 className="text-xl font-semibold tracking-tight text-slate-100">
              {t("nav.metrics")}
            </h1>
            <span className="rounded-md border border-line bg-white/[0.03] px-2 py-0.5 font-mono text-micro text-slate-400">
              {workspace.name}
            </span>
          </div>
        </div>

        <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <StatCard
            label={t("me.agentRuns")}
            value={formatNumber(data?.runs.total)}
            hint={t("me.completedHint", { count: data?.runs.completed ?? 0 })}
            icon={Workflow}
          />
          <StatCard
            label={t("me.successRate")}
            value={`${Math.round(successRate * 100)}%`}
            hint={t("me.successHint")}
            icon={Activity}
            accent="text-mint"
          />
          <StatCard
            label={t("me.testPass")}
            value={`${Math.round((data?.tests.pass_rate ?? 0) * 100)}%`}
            hint={t("me.runsCount", {
              passed: data?.tests.passed ?? 0,
              total: data?.tests.total ?? 0,
            })}
            icon={FlaskConical}
            accent="text-violet"
          />
          <StatCard
            label={t("me.avgTestTime")}
            value={formatDuration(data?.tests.avg_duration_ms ?? 0)}
            hint={t("me.sandboxDuration")}
            icon={Activity}
            accent="text-amber"
          />
        </div>

        <div className="grid gap-4 lg:grid-cols-3">
          <div className="panel p-4 lg:col-span-3">
            <div className="flex flex-wrap items-center justify-between gap-2">
              <div className="mono-label">{t("me.usageTitle")}</div>
              <span className="font-mono text-tiny uppercase tracking-wide text-slate-600">
                {t("me.usageWindow", { days: usage.data?.days ?? 30 })}
              </span>
            </div>
            <div className="mt-3 grid gap-3 sm:grid-cols-3">
              <div className="rounded-xl border border-line bg-ink-950/50 p-3">
                <div className="text-micro uppercase tracking-wide text-slate-500">
                  {t("me.usageIn")}
                </div>
                <div className="mt-1 font-mono text-lg font-semibold text-slate-100">
                  {formatNumber(usage.data?.totals.tokens_in ?? 0)}
                </div>
                <div className="mt-0.5 text-micro text-slate-500">
                  {t("me.usageChatAgent", {
                    chat: formatNumber(usage.data?.chat.tokens_in ?? 0),
                    agent: formatNumber(usage.data?.agent.tokens_in ?? 0),
                  })}
                </div>
              </div>
              <div className="rounded-xl border border-line bg-ink-950/50 p-3">
                <div className="text-micro uppercase tracking-wide text-slate-500">
                  {t("me.usageOut")}
                </div>
                <div className="mt-1 font-mono text-lg font-semibold text-slate-100">
                  {formatNumber(usage.data?.totals.tokens_out ?? 0)}
                </div>
                <div className="mt-0.5 text-micro text-slate-500">
                  {t("me.usageChatAgent", {
                    chat: formatNumber(usage.data?.chat.tokens_out ?? 0),
                    agent: formatNumber(usage.data?.agent.tokens_out ?? 0),
                  })}
                </div>
              </div>
              <div className="rounded-xl border border-accent/25 bg-accent/[0.06] p-3">
                <div className="text-micro uppercase tracking-wide text-accent-soft">
                  {t("me.usageTotal")}
                </div>
                <div className="mt-1 font-mono text-lg font-semibold text-accent">
                  {formatNumber(usage.data?.totals.total ?? 0)}
                </div>
              </div>
            </div>
            {(usage.data?.series.length ?? 0) > 0 ? (
              <div className="mt-3 h-40">
                <ResponsiveContainer width="100%" height="100%">
                  <BarChart
                    data={(usage.data?.series ?? []).map((item) => ({
                      name: item.date.slice(5),
                      in: item.chat_in + item.agent_in,
                      out: item.chat_out + item.agent_out,
                    }))}
                    margin={{ top: 4, right: 8, bottom: 0, left: -18 }}
                  >
                    <CartesianGrid strokeDasharray="3 3" stroke={palette.grid} vertical={false} />
                    <XAxis dataKey="name" tick={{ fontSize: 10 }} stroke={palette.muted} />
                    <YAxis tick={{ fontSize: 10 }} stroke={palette.muted} />
                    <Tooltip
                      cursor={{ fill: palette.cursor }}
                      contentStyle={{
                        background: palette.tooltip,
                        border: `1px solid ${palette.border}`,
                        borderRadius: 8,
                        fontSize: 12,
                        color: palette.tick,
                      }}
                    />
                    <Bar dataKey="in" name={t("me.usageIn")} fill={palette.accent} radius={[2, 2, 0, 0]} />
                    <Bar dataKey="out" name={t("me.usageOut")} fill={palette.mint} radius={[2, 2, 0, 0]} />
                  </BarChart>
                </ResponsiveContainer>
              </div>
            ) : (
              <p className="mt-3 text-meta text-slate-600">{t("me.usageEmpty")}</p>
            )}
          </div>
          <section className="panel p-5 lg:col-span-2">
            <div className="mono-label">{t("me.runOutcomes")}</div>
            <div className="mt-1 text-sm text-slate-200">{t("me.runDist")}</div>
            <div className="mt-4 h-56">
              <ResponsiveContainer width="100%" height="100%">
                <BarChart data={runData} barSize={42}>
                  <CartesianGrid stroke={palette.grid} vertical={false} />
                  <XAxis
                    dataKey="name"
                    tick={{ fill: palette.tick, fontSize: 10, fontFamily: "JetBrains Mono" }}
                    axisLine={{ stroke: palette.grid }}
                    tickLine={false}
                  />
                  <YAxis
                    allowDecimals={false}
                    tick={{ fill: palette.tick, fontSize: 10 }}
                    axisLine={false}
                    tickLine={false}
                  />
                  <Tooltip
                    cursor={{ fill: palette.cursor }}
                    contentStyle={{
                      background: palette.tooltip,
                      border: `1px solid ${palette.border}`,
                      borderRadius: 8,
                      fontSize: 11,
                      color: palette.tick,
                    }}
                  />
                  <Bar dataKey="value" radius={[5, 5, 0, 0]}>
                    {runData.map((entry) => (
                      <Cell key={entry.name} fill={entry.fill} fillOpacity={0.85} />
                    ))}
                  </Bar>
                </BarChart>
              </ResponsiveContainer>
            </div>
          </section>

          <section className="panel p-5">
            <div className="mono-label">{t("ov.languageMix")}</div>
            <div className="mt-1 text-sm text-slate-200">{t("me.langDist")}</div>
            {languageData.length ? (
              <>
                <div className="mt-2 h-40">
                  <ResponsiveContainer width="100%" height="100%">
                    <PieChart>
                      <Pie
                        data={languageData}
                        dataKey="value"
                        nameKey="name"
                        innerRadius={44}
                        outerRadius={66}
                        paddingAngle={3}
                        stroke="none"
                      >
                        {languageData.map((entry) => (
                          <Cell key={entry.name} fill={entry.fill} fillOpacity={0.85} />
                        ))}
                      </Pie>
                      <Tooltip
                        contentStyle={{
                          background: palette.tooltip,
                          border: `1px solid ${palette.border}`,
                          borderRadius: 8,
                          fontSize: 11,
                          color: palette.tick,
                        }}
                      />
                    </PieChart>
                  </ResponsiveContainer>
                </div>
                <div className="mt-1 space-y-1.5">
                  {languageData.map((entry) => (
                    <div key={entry.name} className="flex items-center gap-2 text-meta">
                      <span className="h-1.5 w-1.5 rounded-full" style={{ background: entry.fill }} />
                      <span className="text-slate-400">{entry.name}</span>
                      <span className="ml-auto font-mono text-slate-600">{entry.value}</span>
                    </div>
                  ))}
                </div>
              </>
            ) : (
              <div className="flex h-56 items-center justify-center text-meta text-slate-600">
                {t("me.noData")}
              </div>
            )}
          </section>
        </div>

        <div className="grid gap-4 lg:grid-cols-[minmax(0,1fr)_380px]">
          <section className="panel overflow-hidden">
            <div className="flex items-center justify-between border-b border-line px-4 py-3">
              <span className="mono-label">{t("me.recentRuns")}</span>
              <Link
                to={`/w/${workspace.id}/runs`}
                className="text-micro text-slate-500 transition hover:text-accent"
              >
                {t("common.viewAll")} →
              </Link>
            </div>
            <div className="divide-y divide-line">
              {(data?.recent_runs ?? []).map((run) => (
                <Link
                  key={run.id}
                  to={`/w/${workspace.id}/runs/${run.id}`}
                  className="flex items-center gap-3 px-4 py-3 transition hover:bg-white/[0.025]"
                >
                  <StatusBadge status={run.status} />
                  <span className="min-w-0 flex-1 truncate text-ui text-slate-300">
                    {run.goal}
                  </span>
                  <span className="font-mono text-tiny text-slate-600">
                    {timeAgo(run.created_at)}
                  </span>
                </Link>
              ))}
              {!data?.recent_runs?.length ? (
                <div className="px-4 py-8 text-center text-meta text-slate-600">
                  {t("me.noRuns")}
                </div>
              ) : null}
            </div>
          </section>

          <section className="panel p-5">
            <div className="mono-label">{t("me.paper")}</div>
            <div className="mt-1 text-sm text-slate-200">{t("me.benchmark")}</div>
            <div className="mt-3 space-y-1.5">
              {BENCHMARKS.map((benchmark) => {
                const latest = latestBySuite[benchmark.key];
                return (
                  <div
                    key={benchmark.key}
                    className="flex items-center gap-2 rounded-lg border border-line bg-white/[0.02] px-2.5 py-2"
                  >
                    <span className="flex h-5 w-5 items-center justify-center rounded border border-line font-mono text-tiny text-accent/80">
                      {benchmark.key}
                    </span>
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-meta text-slate-300">{t(benchmark.nameKey)}</div>
                      <div className="truncate font-mono text-tiny text-slate-600">
                        {benchmark.metric}
                      </div>
                    </div>
                    {latest ? (
                      <span className="flex shrink-0 flex-col items-end">
                        <span className="font-mono text-tiny text-mint">{benchmarkSummary(latest)}</span>
                        <span className="font-mono text-tiny text-slate-600">
                          {timeAgo(latest.created_at)}
                        </span>
                      </span>
                    ) : (
                      <span className="shrink-0 font-mono text-tiny uppercase tracking-wide text-slate-600">
                        planned
                      </span>
                    )}
                  </div>
                );
              })}
            </div>
          </section>
        </div>

        <section className="panel p-5">
          <div className="mono-label">Ablation matrix</div>
          <div className="mt-2 flex flex-wrap gap-1.5">
            {ABLATION_KEYS.map((item) => (
              <span
                key={item}
                className="rounded-md border border-line bg-white/[0.025] px-2 py-1 font-mono text-micro text-slate-500"
              >
                {t(item)}
              </span>
            ))}
          </div>
          <p className="mt-3 text-meta leading-relaxed text-slate-600">{t("me.note")}</p>
        </section>
      </div>
    </div>
  );
}
