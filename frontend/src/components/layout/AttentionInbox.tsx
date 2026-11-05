import { useEffect, useRef, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  CheckCircle2,
  ChevronRight,
  Database,
  FlaskConical,
  Inbox,
  ShieldCheck,
  Workflow,
  X,
} from "lucide-react";
import { useNavigate } from "react-router-dom";

import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { AgentRun, IndexJob, TestRun } from "@/lib/types";
import { cn, timeAgo } from "@/lib/utils";
import { useSettingsStore } from "@/store/settings";

const RECENT_MS = 7 * 24 * 60 * 60 * 1000;

function isRecent(value?: string | null) {
  return value ? Date.now() - new Date(value).getTime() <= RECENT_MS : true;
}

function Group({
  icon: Icon,
  label,
  tone,
  count,
  children,
}: {
  icon: typeof ShieldCheck;
  label: string;
  tone: string;
  count: number;
  children: ReactNode;
}) {
  return (
    <section className="border-b border-line last:border-b-0">
      <div className="flex items-center gap-1.5 px-2.5 pb-1 pt-2">
        <Icon className={cn("h-3 w-3 shrink-0", tone)} />
        <span className="font-mono text-tiny uppercase tracking-[0.12em] text-slate-500">
          {label}
        </span>
        <span className="ml-auto font-mono text-tiny text-slate-600">{count}</span>
      </div>
      <div className="pb-1">{children}</div>
    </section>
  );
}

function Row({
  title,
  meta,
  tone,
  onClick,
}: {
  title: string;
  meta: string;
  tone: string;
  onClick: () => void;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      className="group flex w-full items-start gap-2 rounded-lg px-2.5 py-1.5 text-left transition hover:bg-white/[0.045]"
    >
      <span className={cn("mt-1 h-1.5 w-1.5 shrink-0 rounded-full", tone)} />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-meta leading-snug text-slate-300 group-hover:text-slate-100">
          {title}
        </span>
        <span className="mt-0.5 block truncate font-mono text-tiny text-slate-600">
          {meta}
        </span>
      </span>
      <ChevronRight className="mt-1 h-3 w-3 shrink-0 text-slate-700 transition group-hover:text-accent" />
    </button>
  );
}

/** 活动栏底部的“待处理”收件箱：汇总待审批运行、失败运行 / 测试 / 索引。 */
export function AttentionInbox({ workspaceId }: { workspaceId?: string }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const openSettings = useSettingsStore((state) => state.openSettings);
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  const runs = useQuery({
    queryKey: ["runs", workspaceId],
    queryFn: () => api.listRuns(workspaceId!),
    enabled: Boolean(workspaceId),
    refetchInterval: 5_000,
  });
  const tests = useQuery({
    queryKey: ["side-tests", workspaceId],
    queryFn: () => api.listTests(workspaceId!),
    enabled: Boolean(workspaceId),
    refetchInterval: 5_000,
  });
  const jobs = useQuery({
    queryKey: ["index-jobs", workspaceId],
    queryFn: () => api.indexJobs(workspaceId!),
    enabled: Boolean(workspaceId),
    refetchInterval: 5_000,
  });

  useEffect(() => {
    if (!open) return;
    const handlePointer = (event: PointerEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    const handleKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    document.addEventListener("pointerdown", handlePointer);
    document.addEventListener("keydown", handleKey);
    return () => {
      document.removeEventListener("pointerdown", handlePointer);
      document.removeEventListener("keydown", handleKey);
    };
  }, [open]);

  if (!workspaceId) return null;

  const runList = Array.isArray(runs.data) ? runs.data : [];
  const testList = Array.isArray(tests.data) ? tests.data : [];
  const jobList = Array.isArray(jobs.data) ? jobs.data : [];

  const approvals: AgentRun[] = runList
    .filter((run) => run.status === "waiting_approval")
    .slice(0, 5);
  const failedRuns: AgentRun[] = runList
    .filter((run) => run.status === "failed" && isRecent(run.created_at))
    .slice(0, 3);
  const failedTests: TestRun[] = testList
    .filter(
      (run) =>
        ["failed", "error", "timeout"].includes(run.status) &&
        isRecent(run.created_at),
    )
    .slice(0, 3);
  const latestJob: IndexJob | undefined = jobList[0];
  const failedJob = latestJob?.status === "failed" ? latestJob : null;
  const total =
    approvals.length + failedRuns.length + failedTests.length + (failedJob ? 1 : 0);

  const openRun = (runId: string) => {
    setOpen(false);
    navigate(`/w/${workspaceId}/runs/${runId}`);
  };
  const openTests = () => {
    setOpen(false);
    navigate(`/w/${workspaceId}/tests`);
  };
  const openKnowledge = () => {
    setOpen(false);
    openSettings("knowledge");
  };

  return (
    <div ref={rootRef} className="relative">
      <button
        type="button"
        onClick={() => setOpen((value) => !value)}
        title={t("attention.title")}
        aria-label={t("attention.title")}
        aria-expanded={open}
        aria-haspopup="dialog"
        className={cn(
          "relative flex h-9 w-9 items-center justify-center rounded-lg text-slate-500 transition hover:bg-white/[0.05] hover:text-slate-200",
          open && "bg-accent/10 text-accent-soft",
        )}
      >
        <Inbox className="h-[17px] w-[17px]" />
        {total ? (
          <span className="absolute -right-0.5 -top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-rose px-1 font-mono text-tiny leading-none text-white">
            {total > 9 ? "9+" : total}
          </span>
        ) : null}
      </button>

      {open ? (
        <div
          role="dialog"
          aria-label={t("attention.title")}
          className="absolute bottom-0 left-full z-50 ml-2 flex max-h-[min(440px,70vh)] w-[340px] max-w-[calc(100vw-4rem)] flex-col overflow-hidden rounded-xl border border-line bg-ink-900 shadow-2xl"
        >
          <div className="flex shrink-0 items-center gap-2 border-b border-line px-2.5 py-2">
            <Inbox className="h-3.5 w-3.5 text-accent" />
            <span className="mono-label">{t("attention.title")}</span>
            <span className="font-mono text-tiny text-slate-500">
              {t("attention.count", { count: total })}
            </span>
            <button
              type="button"
              onClick={() => setOpen(false)}
              aria-label={t("common.close")}
              className="ml-auto rounded p-0.5 text-slate-600 transition hover:text-slate-200"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>

          <div className="min-h-0 flex-1 overflow-y-auto">
            {total === 0 ? (
              <div className="flex flex-col items-center gap-1.5 px-4 py-8 text-center">
                <CheckCircle2 className="h-5 w-5 text-mint" />
                <p className="text-meta text-slate-400">{t("attention.empty")}</p>
                <p className="text-micro leading-relaxed text-slate-600">
                  {t("attention.emptyHint")}
                </p>
              </div>
            ) : null}

            {approvals.length ? (
              <Group
                icon={ShieldCheck}
                label={t("attention.approval")}
                tone="text-amber"
                count={approvals.length}
              >
                {approvals.map((run) => (
                  <Row
                    key={run.id}
                    title={run.goal}
                    meta={timeAgo(run.created_at)}
                    tone="bg-amber"
                    onClick={() => openRun(run.id)}
                  />
                ))}
              </Group>
            ) : null}

            {failedRuns.length ? (
              <Group
                icon={Workflow}
                label={t("attention.runFailed")}
                tone="text-rose"
                count={failedRuns.length}
              >
                {failedRuns.map((run) => (
                  <Row
                    key={run.id}
                    title={run.goal}
                    meta={timeAgo(run.created_at)}
                    tone="bg-rose"
                    onClick={() => openRun(run.id)}
                  />
                ))}
              </Group>
            ) : null}

            {failedTests.length ? (
              <Group
                icon={FlaskConical}
                label={t("attention.testFailed")}
                tone="text-rose"
                count={failedTests.length}
              >
                {failedTests.map((run) => (
                  <Row
                    key={run.id}
                    title={run.command || t("nav.tests")}
                    meta={`${timeAgo(run.created_at)}${
                      run.summary?.failed
                        ? ` · ${t("attention.failedCount", { count: run.summary.failed })}`
                        : ""
                    }`}
                    tone="bg-rose"
                    onClick={openTests}
                  />
                ))}
              </Group>
            ) : null}

            {failedJob ? (
              <Group
                icon={Database}
                label={t("attention.indexFailed")}
                tone="text-rose"
                count={1}
              >
                <Row
                  title={failedJob.error_message || t("attention.indexFailed")}
                  meta={timeAgo(failedJob.created_at)}
                  tone="bg-rose"
                  onClick={openKnowledge}
                />
              </Group>
            ) : null}
          </div>
        </div>
      ) : null}
    </div>
  );
}
