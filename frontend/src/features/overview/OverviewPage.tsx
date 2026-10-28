import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowUpRight,
  Boxes,
  Braces,
  Database,
  FileCode2,
  GitBranch,
  Layers,
  MessageSquareCode,
  Play,
  RefreshCw,
  ShieldCheck,
  Sparkles,
  Workflow,
} from "lucide-react";
import { Link, useNavigate } from "react-router-dom";
import { toast } from "sonner";

import { useWorkspaceContext } from "@/app/context";
import { Badge, StatusBadge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { PageLoading } from "@/components/ui/Spinner";
import { StatCard } from "@/components/ui/StatCard";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import { cn, formatNumber, languageLabel, timeAgo } from "@/lib/utils";

export default function OverviewPage() {
  const { t } = useI18n();
  const { workspace } = useWorkspaceContext();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const workspaceId = workspace?.id;

  const stats = useQuery({
    queryKey: ["index", workspaceId],
    queryFn: () => api.indexStats(workspaceId!),
    enabled: Boolean(workspaceId),
  });
  const overview = useQuery({
    queryKey: ["overview", workspaceId],
    queryFn: () => api.overview(workspaceId),
    enabled: Boolean(workspaceId),
  });
  const runs = useQuery({
    queryKey: ["runs", workspaceId],
    queryFn: () => api.listRuns(workspaceId!),
    enabled: Boolean(workspaceId),
    refetchInterval: 4000,
  });

  const startIndex = useMutation({
    mutationFn: () => api.startIndex(workspaceId!),
    onSuccess: () => {
      toast.success(t("ws.toastIndexStarted"));
      queryClient.invalidateQueries({ queryKey: ["index", workspaceId] });
      queryClient.invalidateQueries({ queryKey: ["index-jobs", workspaceId] });
    },
    onError: (error: Error) => toast.error(t("ws.toastIndexFailed"), { description: error.message }),
  });

  if (!workspace) return <PageLoading label={t("common.loading")} />;

  const active = stats.data;
  const hasIndex = Boolean(workspace.active_index_job_id);
  const relationTotal = active?.relations ?? 0;
  const resolvedRatio = relationTotal ? (active?.resolved ?? 0) / relationTotal : 0;

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto max-w-[1420px] space-y-4 p-4 sm:p-6">
        <section className="panel relative overflow-hidden p-5 sm:p-6">
          <div className="pointer-events-none absolute inset-0 grid-bg opacity-40" />
          <div className="pointer-events-none absolute -right-16 -top-24 h-64 w-64 rounded-full bg-accent/[0.07] blur-[80px]" />
          <div className="relative flex flex-col gap-5 lg:flex-row lg:items-center">
            <div className="min-w-0 flex-1">
              <div className="mono-label flex items-center gap-2">
                <span className={cn("h-1.5 w-1.5 rounded-full", hasIndex ? "bg-mint" : "bg-amber")} />
                {workspace.source_type === "git" ? t("ov.gitWorkspace") : t("ov.localWorkspace")} ·{" "}
                {hasIndex ? t("ov.kbLive") : t("ov.indexNotBuilt")}
              </div>
              <h1 className="mt-2 truncate text-2xl font-semibold tracking-tight text-slate-50 sm:text-[28px]">
                {workspace.name}
              </h1>
              <div className="mt-1.5 flex flex-wrap items-center gap-x-3 gap-y-1 font-mono text-[11px] text-slate-500">
                <span className="truncate">{workspace.root_path}</span>
                {workspace.git_branch ? (
                  <span className="inline-flex items-center gap-1">
                    <GitBranch className="h-3 w-3" /> {workspace.git_branch}
                  </span>
                ) : null}
              </div>
              <div className="mt-3 flex flex-wrap items-center gap-1.5">
                <Badge tone="border-accent/25 bg-accent/10 text-accent-soft">
                  {languageLabel(workspace.primary_language)}
                </Badge>
                {workspace.languages.slice(1).map((language) => (
                  <Badge key={language}>{language}</Badge>
                ))}
                {active?.finished_at ? (
                  <span className="ml-1 text-[11px] text-slate-600">
                    {t("ov.indexedAt", { time: timeAgo(active.finished_at) })}
                  </span>
                ) : null}
              </div>

              <div className="mt-5 flex flex-wrap items-center gap-2">
                <Button variant="primary" onClick={() => navigate(`/w/${workspace.id}/code`)}>
                  <FileCode2 className="h-4 w-4" />
                  {t("ov.openExplorer")}
                </Button>
                <Button variant="secondary" onClick={() => navigate(`/w/${workspace.id}/chat`)}>
                  <MessageSquareCode className="h-4 w-4" />
                  {t("ov.askCodebase")}
                </Button>
                <Button
                  variant="ghost"
                  onClick={() => startIndex.mutate()}
                  loading={startIndex.isPending}
                >
                  <RefreshCw className="h-3.5 w-3.5" />
                  {hasIndex ? t("ov.reindex") : t("set.build")}
                </Button>
              </div>
            </div>

            <IndexGauge
              value={hasIndex ? Math.max(resolvedRatio, 0.02) : 0}
              symbols={active?.symbols ?? 0}
              status={active?.status ?? "none"}
            />
          </div>
        </section>

        {!hasIndex ? (
          <section className="panel flex flex-col items-center gap-3 border-dashed p-6 text-center sm:flex-row sm:text-left">
            <div className="rounded-xl border border-amber/20 bg-amber/10 p-3 text-amber">
              <Database className="h-5 w-5" />
            </div>
            <div className="flex-1">
              <div className="text-sm font-medium text-slate-200">{t("ov.setupTitle")}</div>
              <p className="mt-1 text-xs leading-relaxed text-slate-500">{t("ov.setupBody")}</p>
            </div>
            <Button variant="primary" onClick={() => startIndex.mutate()} loading={startIndex.isPending}>
              <Sparkles className="h-3.5 w-3.5" />
              {t("ov.startIndex")}
            </Button>
          </section>
        ) : null}

        <section className="grid grid-cols-2 gap-3 lg:grid-cols-4">
          <StatCard label={t("set.files")} value={formatNumber(active?.files)} hint={t("ov.filesHint")} icon={FileCode2} />
          <StatCard label={t("set.symbols")} value={formatNumber(active?.symbols)} hint={t("ov.symbolsHint")} icon={Braces} accent="text-violet" />
          <StatCard label={t("set.chunks")} value={formatNumber(active?.chunks)} hint={t("ov.chunksHint")} icon={Layers} accent="text-mint" />
          <StatCard
            label={t("set.relations")}
            value={formatNumber(active?.relations)}
            hint={`${(resolvedRatio * 100).toFixed(0)}% ${t("ov.resolved").toLowerCase()}`}
            icon={Workflow}
            accent="text-amber"
          />
        </section>

        <section className="grid gap-4 lg:grid-cols-3">
          <div className="panel p-5 lg:col-span-2">
            <div className="flex items-center justify-between">
              <div>
                <div className="mono-label">{t("ov.symbolGraph")}</div>
                <h2 className="mt-1 text-sm font-medium text-slate-200">{t("ov.relations")}</h2>
              </div>
              <Link
                to={`/w/${workspace.id}/code`}
                className="text-[11px] text-slate-500 transition hover:text-accent"
              >
                {t("ov.viewCode")}
              </Link>
            </div>

            <div className="mt-5 flex h-2.5 overflow-hidden rounded-full bg-white/[0.04]">
              <div className="h-full bg-mint" style={{ width: `${relationTotal ? (active!.resolved / relationTotal) * 100 : 0}%` }} />
              <div className="h-full bg-amber" style={{ width: `${relationTotal ? (active!.ambiguous / relationTotal) * 100 : 0}%` }} />
              <div className="h-full bg-rose/70" style={{ width: `${relationTotal ? (active!.unresolved / relationTotal) * 100 : 0}%` }} />
            </div>

            <div className="mt-4 grid grid-cols-3 gap-3">
              {[
                { label: t("ov.resolved"), value: active?.resolved ?? 0, tone: "text-mint", dot: "bg-mint" },
                { label: t("ov.ambiguous"), value: active?.ambiguous ?? 0, tone: "text-amber", dot: "bg-amber" },
                { label: t("ov.unresolved"), value: active?.unresolved ?? 0, tone: "text-rose", dot: "bg-rose" },
              ].map((item) => (
                <div key={item.label} className="rounded-lg border border-line bg-white/[0.02] p-3">
                  <div className="flex items-center gap-1.5">
                    <span className={cn("h-1.5 w-1.5 rounded-full", item.dot)} />
                    <span className="mono-label">{item.label}</span>
                  </div>
                  <div className={cn("mt-1.5 font-mono text-lg", item.tone)}>
                    {formatNumber(item.value)}
                  </div>
                </div>
              ))}
            </div>

            <p className="mt-4 flex items-start gap-2 text-[11px] leading-relaxed text-slate-600">
              <ShieldCheck className="mt-0.5 h-3.5 w-3.5 shrink-0 text-slate-500" />
              {t("ov.relationsNote")}
            </p>
          </div>

          <div className="panel p-5">
            <div className="mono-label">{t("ov.languageMix")}</div>
            <h2 className="mt-1 text-sm font-medium text-slate-200">{t("ov.languages")}</h2>
            <div className="mt-4 space-y-3">
              {Object.entries(active?.languages ?? {}).length ? (
                Object.entries(active?.languages ?? {}).map(([language, count]) => {
                  const total = Object.values(active?.languages ?? {}).reduce((sum, value) => sum + value, 0);
                  const ratio = total ? count / total : 0;
                  return (
                    <div key={language}>
                      <div className="mb-1 flex items-center justify-between text-[11px]">
                        <span className="text-slate-300">{languageLabel(language)}</span>
                        <span className="font-mono text-slate-500">{t("ov.filesCount", { count })}</span>
                      </div>
                      <div className="h-1.5 overflow-hidden rounded-full bg-white/[0.04]">
                        <div
                          className={cn("h-full rounded-full", language === "java" ? "bg-amber" : "bg-accent")}
                          style={{ width: `${Math.max(ratio * 100, 2)}%` }}
                        />
                      </div>
                    </div>
                  );
                })
              ) : (
                <EmptyState icon={Boxes} title={t("ov.noData")} className="border-0 py-6" />
              )}
            </div>
          </div>
        </section>

        <section className="grid gap-4 lg:grid-cols-3">
          <div className="panel p-5 lg:col-span-2">
            <div className="flex items-center justify-between">
              <div>
                <div className="mono-label">{t("ov.agentActivity")}</div>
                <h2 className="mt-1 text-sm font-medium text-slate-200">{t("ov.recentRuns")}</h2>
              </div>
              <Link
                to={`/w/${workspace.id}/runs`}
                className="flex items-center gap-1 text-[11px] text-slate-500 transition hover:text-accent"
              >
                {t("ov.allRuns")} <ArrowUpRight className="h-3 w-3" />
              </Link>
            </div>

            <div className="mt-3 divide-y divide-line">
              {(runs.data ?? []).slice(0, 5).map((run) => (
                <Link
                  key={run.id}
                  to={`/w/${workspace.id}/runs/${run.id}`}
                  className="group flex items-center gap-3 py-3 transition hover:bg-white/[0.02]"
                >
                  <StatusBadge status={run.status} />
                  <span className="min-w-0 flex-1 truncate text-[12px] text-slate-300 group-hover:text-slate-100">
                    {run.goal}
                  </span>
                  <span className="hidden font-mono text-[10px] text-slate-600 sm:inline">
                    {timeAgo(run.created_at)}
                  </span>
                  <ArrowUpRight className="h-3.5 w-3.5 text-slate-700 transition group-hover:text-accent" />
                </Link>
              ))}
              {!runs.data?.length ? (
                <div className="py-2">
                  <EmptyState
                    icon={Play}
                    title={t("ov.noRuns")}
                    description={t("ov.noRunsDesc")}
                    action={
                      <Button size="sm" variant="secondary" onClick={() => navigate(`/w/${workspace.id}/runs`)}>
                        {t("ov.startTask")}
                      </Button>
                    }
                  />
                </div>
              ) : null}
            </div>
          </div>

          <div className="panel p-5">
            <div className="mono-label">{t("ov.quickActions")}</div>
            <h2 className="mt-1 text-sm font-medium text-slate-200">{t("ov.continue")}</h2>
            <div className="mt-3 space-y-2">
              {[
                { label: t("ov.goExplorer"), icon: FileCode2, to: "code" },
                { label: t("ov.goChat"), icon: MessageSquareCode, to: "chat" },
                { label: t("ov.goTests"), icon: ShieldCheck, to: "tests" },
                { label: t("ov.goMetrics"), icon: Workflow, to: "metrics" },
              ].map((item) => (
                <button
                  key={item.to}
                  onClick={() => navigate(`/w/${workspace.id}/${item.to}`)}
                  className="flex w-full items-center gap-2.5 rounded-lg border border-line bg-white/[0.02] px-3 py-2.5 text-left text-[12px] text-slate-300 transition hover:border-accent/25 hover:bg-accent/[0.04]"
                >
                  <item.icon className="h-4 w-4 text-slate-500" />
                  {item.label}
                  <ArrowUpRight className="ml-auto h-3.5 w-3.5 text-slate-600" />
                </button>
              ))}
            </div>
            <div className="mt-4 rounded-lg border border-line bg-ink-950/50 px-3 py-2.5">
              <div className="mono-label">{t("ov.tests")}</div>
              <div className="mt-1 flex items-baseline gap-2">
                <span className="font-mono text-lg text-slate-200">
                  {((overview.data?.tests.pass_rate ?? 0) * 100).toFixed(0)}%
                </span>
                <span className="text-[10px] text-slate-600">
                  {t("ov.passed", {
                    passed: overview.data?.tests.passed ?? 0,
                    total: overview.data?.tests.total ?? 0,
                  })}
                </span>
              </div>
            </div>
          </div>
        </section>
      </div>
    </div>
  );
}

function IndexGauge({ value, symbols, status }: { value: number; symbols: number; status: string }) {
  const { t } = useI18n();
  const radius = 46;
  const circumference = 2 * Math.PI * radius;
  const clamped = Math.min(Math.max(value, 0), 1);

  return (
    <div className="relative flex h-[150px] w-[150px] shrink-0 items-center justify-center self-center">
      <svg viewBox="0 0 120 120" className="h-full w-full -rotate-90">
        <circle
          cx="60"
          cy="60"
          r={radius}
          fill="none"
          stroke="var(--color-line-strong)"
          strokeWidth="5"
        />
        <circle
          cx="60"
          cy="60"
          r={radius}
          fill="none"
          stroke="var(--color-accent)"
          strokeWidth="5"
          strokeLinecap="round"
          strokeDasharray={circumference}
          strokeDashoffset={circumference * (1 - clamped)}
          className="transition-all duration-700"
        />
      </svg>
      <div className="absolute flex flex-col items-center">
        <span className="font-mono text-xl font-semibold text-slate-100">{formatNumber(symbols)}</span>
        <span className="mono-label mt-0.5">{t("set.symbols")}</span>
        <span className="mt-1 font-mono text-[9px] uppercase tracking-[0.12em] text-accent/70">
          {status}
        </span>
      </div>
    </div>
  );
}
