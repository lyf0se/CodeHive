import { useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  CheckCircle2,
  CircleSlash,
  Clock3,
  FlaskConical,
  Play,
  Terminal,
  Wand2,
} from "lucide-react";
import { toast } from "sonner";

import { useWorkspaceContext } from "@/app/context";
import { Badge, StatusBadge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { Input, Label } from "@/components/ui/Field";
import { PageLoading } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import { cn, formatDuration, timeAgo } from "@/lib/utils";

export default function TestsPage() {
  const { t } = useI18n();
  const { workspace } = useWorkspaceContext();
  const queryClient = useQueryClient();
  const [target, setTarget] = useState("");
  const [timeout, setTimeout] = useState("300");
  const [symbol, setSymbol] = useState("");
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const workspaceId = workspace?.id;

  const tests = useQuery({
    queryKey: ["tests", workspaceId],
    queryFn: () => api.listTests(workspaceId!),
    enabled: Boolean(workspaceId),
    // 运行在后台进行，提交后每 2 秒刷新一次，直到队列清空。
    refetchInterval: (query) => {
      const rows = query.state.data;
      return rows?.some((item) => item.status === "queued" || item.status === "running")
        ? 2000
        : false;
    },
  });

  useEffect(() => {
    if (!selectedId && tests.data?.length) setSelectedId(tests.data[0].id);
  }, [tests.data, selectedId]);

  const run = useMutation({
    mutationFn: () =>
      api.runTests(workspaceId!, {
        target: target.trim() || undefined,
        timeout_seconds: Number(timeout) || 300,
      }),
    onSuccess: (result) => {
      setSelectedId(result.id);
      queryClient.invalidateQueries({ queryKey: ["tests", workspaceId] });
      toast.success(t("te.queued"));
    },
    onError: (error: Error) => toast.error(t("te.startFailed"), { description: error.message }),
  });

  const generate = useMutation({
    mutationFn: () => api.generateTests(workspaceId!, { target: symbol.trim() }),
    onSuccess: (result) => {
      setSelectedId(result.id);
      queryClient.invalidateQueries({ queryKey: ["tests", workspaceId] });
      if (result.status === "passed") toast.success(t("te.genPassed"));
      else toast.error(t("te.genFailed"), { description: t("common.exit", { code: result.exit_code ?? "—" }) });
    },
    onError: (error: Error) => toast.error(t("te.genError"), { description: error.message }),
  });

  if (!workspace) return <PageLoading label={t("common.loading")} />;

  const items = tests.data ?? [];
  const busy = items.some((item) => item.status === "queued" || item.status === "running");
  const selected = items.find((item) => item.id === selectedId) ?? items[0];
  const passed = items.filter((item) => item.status === "passed").length;

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto max-w-[1240px] @container space-y-4 p-4 sm:p-6">
        <div>
          <h1 className="text-xl font-semibold tracking-tight text-slate-100">
            {t("nav.tests")}
          </h1>
        </div>

        <div className="grid gap-3 sm:grid-cols-3">
          {[
            { label: t("te.totalRuns"), value: items.length, icon: FlaskConical, tone: "text-slate-100" },
            { label: t("te.passedCount"), value: passed, icon: CheckCircle2, tone: "text-mint" },
            {
              label: t("te.passRate"),
              value: items.length ? `${Math.round((passed / items.length) * 100)}%` : "—",
              icon: CircleSlash,
              tone: "text-accent",
            },
          ].map((item) => (
            <div key={item.label} className="panel flex items-center gap-3 px-4 py-3">
              <item.icon className={cn("h-4 w-4", item.tone)} />
              <div>
                <div className="mono-label">{item.label}</div>
                <div className={cn("font-mono text-lg", item.tone)}>{item.value}</div>
              </div>
            </div>
          ))}
        </div>

        <div className="grid gap-4 @5xl:grid-cols-[360px_minmax(0,1fr)]">
          <div className="space-y-4">
            <section className="panel p-4">
              <div className="mono-label">{t("te.newRun")}</div>
              <div className="mt-3 space-y-3">
                <div>
                  <Label hint={t("common.optional")}>{t("te.target")}</Label>
                  <Input
                    value={target}
                    onChange={(event) => setTarget(event.target.value)}
                    placeholder={
                      workspace.primary_language === "java"
                        ? "OrderServiceTest"
                        : "tests/test_order.py::test_create"
                    }
                  />
                  <p className="mt-1 text-[10.5px] leading-relaxed text-slate-600">
                    {t("te.targetNote")}
                  </p>
                </div>
                <div>
                  <Label>{t("te.timeoutLabel")}</Label>
                  <Input
                    value={timeout}
                    onChange={(event) => setTimeout(event.target.value)}
                    inputMode="numeric"
                  />
                </div>
                <Button
                  variant="primary"
                  className="w-full"
                  onClick={() => run.mutate()}
                  loading={run.isPending}
                  disabled={busy}
                >
                  <Play className="h-3.5 w-3.5" />
                  {busy ? t("te.running") : t("te.run")}
                </Button>
                <div className="flex items-center gap-2 rounded-lg border border-line bg-ink-950/40 px-2.5 py-2 text-[10.5px] text-slate-500">
                  <Terminal className="h-3.5 w-3.5 text-slate-600" />
                  {workspace.primary_language === "java"
                    ? "mvn -B test"
                    : "python -m pytest"}
                </div>
              </div>
            </section>

            <section className="panel p-4">
              <div className="mono-label flex items-center gap-1.5">
                <Wand2 className="h-3 w-3 text-accent" />
                {t("te.generateTitle")}
              </div>
              <p className="mt-1 text-[10.5px] leading-relaxed text-slate-600">
                {t("te.generateHint")}
              </p>
              <div className="mt-3 space-y-2">
                <Input
                  value={symbol}
                  onChange={(event) => setSymbol(event.target.value)}
                  placeholder={t("te.generatePlaceholder")}
                  className="font-mono text-[11px]"
                  spellCheck={false}
                />
                <Button
                  variant="secondary"
                  className="w-full"
                  onClick={() => generate.mutate()}
                  loading={generate.isPending}
                  disabled={!symbol.trim()}
                >
                  <Wand2 className="h-3.5 w-3.5" />
                  {generate.isPending ? t("te.generating") : t("te.generateRun")}
                </Button>
              </div>
            </section>

            <section className="panel overflow-hidden">
              <div className="border-b border-line px-4 py-3">
                <span className="mono-label">{t("te.history")}</span>
              </div>
              <div className="max-h-[420px] divide-y divide-line overflow-y-auto">
                {tests.isLoading ? (
                  <PageLoading label="loading" />
                ) : items.length ? (
                  items.map((item) => (
                    <button
                      key={item.id}
                      onClick={() => setSelectedId(item.id)}
                      className={cn(
                        "flex w-full items-center gap-2 px-4 py-3 text-left transition hover:bg-white/[0.03]",
                        selected?.id === item.id && "bg-accent/[0.05]",
                      )}
                    >
                      <StatusBadge status={item.status} />
                      <div className="min-w-0 flex-1">
                        <div className="truncate font-mono text-[10.5px] text-slate-300">
                          {item.command}
                        </div>
                        <div className="mt-0.5 flex items-center gap-2 font-mono text-[9.5px] text-slate-600">
                          <span>{item.language}</span>
                          <span>{timeAgo(item.created_at)}</span>
                        </div>
                      </div>
                      <span className="font-mono text-[9.5px] text-slate-600">
                        {formatDuration(item.duration_ms)}
                      </span>
                    </button>
                  ))
                ) : (
                  <div className="px-4 py-6 text-center text-[11px] text-slate-500">
                    {t("te.empty")}
                  </div>
                )}
              </div>
            </section>
          </div>

          <section className="panel flex min-h-[520px] flex-col overflow-hidden">
            {selected ? (
              <>
                <div className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-3">
                  <StatusBadge status={selected.status} />
                  <span className="truncate font-mono text-[11px] text-slate-400">
                    {selected.command}
                  </span>
                  <span className="ml-auto flex items-center gap-1 font-mono text-[10px] text-slate-600">
                    <Clock3 className="h-3 w-3" />
                    {formatDuration(selected.duration_ms)}
                  </span>
                </div>

                <div className="flex flex-wrap items-center gap-2 border-b border-line px-4 py-2">
                  <SummaryChip label={t("te.passedLabel")} value={selected.summary.passed ?? 0} tone="text-mint" />
                  <SummaryChip label={t("te.failedLabel")} value={selected.summary.failed ?? 0} tone="text-rose" />
                  {selected.summary.errors ? (
                    <SummaryChip label={t("te.errorsLabel")} value={selected.summary.errors} tone="text-amber" />
                  ) : null}
                  {selected.summary.skipped ? (
                    <SummaryChip label={t("te.skippedLabel")} value={selected.summary.skipped} tone="text-slate-400" />
                  ) : null}
                  <Badge className="ml-auto">{t("common.exit", { code: selected.exit_code ?? "—" })}</Badge>
                </div>

                {selected.kind === "generated" && selected.artifact?.test_code ? (
                  <div className="border-b border-line bg-ink-900/40 p-4">
                    <div className="flex flex-wrap items-center gap-2">
                      <span className="mono-label">{t("te.testCode")}</span>
                      <span className="truncate font-mono text-[10px] text-slate-600">
                        {selected.artifact.test_path}
                      </span>
                      <Badge className="ml-auto">{t("te.sandboxOnly")}</Badge>
                    </div>
                    <pre className="mt-2 max-h-56 overflow-auto rounded-lg border border-line bg-terminal p-3 font-mono text-[10.5px] leading-relaxed text-slate-300">
                      {selected.artifact.test_code}
                    </pre>
                  </div>
                ) : null}

                <div className="min-h-0 flex-1 overflow-auto bg-terminal p-4">
                  <pre className="whitespace-pre-wrap font-mono text-[11px] leading-[1.7] text-slate-200">
                    {selected.stdout || "(no stdout)"}
                  </pre>
                  {selected.stderr ? (
                    <pre className="mt-3 whitespace-pre-wrap border-t border-rose/15 pt-3 font-mono text-[11px] leading-[1.7] text-rose/80">
                      {selected.stderr}
                    </pre>
                  ) : null}
                </div>
              </>
            ) : (
              <div className="flex flex-1 items-center justify-center p-6">
                <EmptyState
                  icon={FlaskConical}
                  title={t("te.emptyTitle")}
                  description={t("te.emptyDesc")}
                  action={
                    <Button
                      variant="secondary"
                      onClick={() => run.mutate()}
                      loading={run.isPending}
                      disabled={busy}
                    >
                      <Play className="h-3.5 w-3.5" />
                      {busy ? t("te.running") : t("te.runNow")}
                    </Button>
                  }
                />
              </div>
            )}
          </section>
        </div>
      </div>
    </div>
  );
}

function SummaryChip({ label, value, tone }: { label: string; value: number; tone: string }) {
  return (
    <span className="inline-flex items-center gap-1 rounded-md border border-line bg-white/[0.02] px-2 py-0.5 font-mono text-[10px]">
      <span className={tone}>{value}</span>
      <span className="text-slate-600">{label}</span>
    </span>
  );
}
