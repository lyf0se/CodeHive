import { useEffect, useRef, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  CheckCircle2,
  ChevronRight,
  Database,
  FlaskConical,
  Inbox,
  X,
} from "lucide-react";
import { useNavigate } from "react-router-dom";

import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { IndexJob, TestRun } from "@/lib/types";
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
  icon: typeof FlaskConical;
  label: string;
  tone: string;
  count: number;
  children: ReactNode;
}) {
  return (
    <section className="border-b border-line last:border-b-0">
      <div className="flex items-center gap-1.5 px-2.5 pb-1 pt-2">
        <Icon className={cn("h-3 w-3 shrink-0", tone)} />
        <span className="font-mono text-micro text-slate-500">
          {label}
        </span>
        <span className="ml-auto font-mono text-micro text-slate-600">{count}</span>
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
      className="group flex w-full items-start gap-2 rounded-lg px-2.5 py-1.5 text-left transition-colors hover:bg-[var(--surface-hover)]"
    >
      <span className={cn("mt-1 h-1.5 w-1.5 shrink-0 rounded-full", tone)} />
      <span className="min-w-0 flex-1">
        <span className="block truncate text-meta leading-snug text-slate-300 group-hover:text-slate-100">
          {title}
        </span>
        <span className="mt-0.5 block truncate font-mono text-micro text-slate-600">
          {meta}
        </span>
      </span>
      <ChevronRight className="mt-1 h-3 w-3 shrink-0 text-slate-700 transition-colors group-hover:text-accent" />
    </button>
  );
}

/** 活动栏底部的“待处理”收件箱：汇总最近失败的测试与失败的索引任务。 */
export function AttentionInbox({ workspaceId }: { workspaceId?: string }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const openSettings = useSettingsStore((state) => state.openSettings);
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  const tests = useQuery({
    queryKey: ["side-tests", workspaceId],
    queryFn: () => api.listTests(workspaceId!),
    enabled: Boolean(workspaceId),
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

  const testList = Array.isArray(tests.data) ? tests.data : [];
  const jobList = Array.isArray(jobs.data) ? jobs.data : [];

  const failedTests: TestRun[] = testList
    .filter(
      (run) =>
        ["failed", "error", "timeout"].includes(run.status) &&
        isRecent(run.created_at),
    )
    .slice(0, 3);
  const latestJob: IndexJob | undefined = jobList[0];
  const failedJob = latestJob?.status === "failed" ? latestJob : null;
  const total = failedTests.length + (failedJob ? 1 : 0);

  const openTests = () => {
    setOpen(false);
    navigate(`/w/${workspaceId}/code`);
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
          "relative flex h-9 w-9 cursor-pointer items-center justify-center rounded-lg text-slate-500 transition-colors hover:bg-[var(--surface-active)] hover:text-slate-100",
          open && "bg-accent/12 text-accent-soft",
        )}
      >
        <Inbox className="h-[17px] w-[17px]" />
        {total ? (
          <span className="absolute -right-0.5 -top-0.5 flex h-4 min-w-4 items-center justify-center rounded-full bg-rose px-1 font-mono text-micro leading-none text-white shadow-sm">
            {total > 9 ? "9+" : total}
          </span>
        ) : null}
      </button>

      {open ? (
        <div
          role="dialog"
          aria-label={t("attention.title")}
          className="float-surface popover-enter absolute bottom-0 left-full z-50 ml-2 flex max-h-[min(440px,70vh)] w-[340px] max-w-[calc(100vw-4rem)] flex-col overflow-hidden rounded-lg border border-line-strong"
        >
          <div className="flex shrink-0 items-center gap-2 border-b border-line px-2.5 py-2">
            <Inbox className="h-3.5 w-3.5 text-accent" />
            <span className="mono-label">{t("attention.title")}</span>
            <span className="font-mono text-micro text-slate-500">
              {t("attention.count", { count: total })}
            </span>
            <button
              type="button"
              onClick={() => setOpen(false)}
              aria-label={t("common.close")}
              className="ml-auto rounded p-0.5 text-slate-600 transition-colors hover:text-slate-200"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>

          <div className="scroll-list min-h-0 flex-1">
            {total === 0 ? (
              <div className="flex flex-col items-center gap-1.5 px-4 py-8 text-center">
                <CheckCircle2 className="h-5 w-5 text-mint" />
                <p className="text-meta text-slate-400">{t("attention.empty")}</p>
                <p className="text-micro leading-relaxed text-slate-600">
                  {t("attention.emptyHint")}
                </p>
              </div>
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
