import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  ArrowLeft,
  ArrowUpRight,
  Check,
  ChevronDown,
  Clock3,
  Coins,
  FileCode2,
  FileDiff,
  FlaskConical,
  Network,
  RotateCcw,
  ShieldCheck,
  X,
} from "lucide-react";
import { Link, useNavigate, useParams } from "react-router-dom";
import { toast } from "sonner";

import { AgentFlow } from "@/components/agents/AgentFlow";
import { Badge, StatusBadge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { Modal } from "@/components/ui/Modal";
import { PageLoading } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { Citation, RunDetail } from "@/lib/types";
import { cn, formatDuration, timeAgo } from "@/lib/utils";

interface ResultCitation extends Citation {}

function reviewTone(value?: string): string {
  if (value === "pass") return "border-mint/25 bg-mint/10 text-mint";
  if (value === "revise") return "border-amber/25 bg-amber/10 text-amber";
  return "border-line bg-white/[0.03] text-slate-500";
}

function severityTone(severity?: string): string {
  if (severity === "critical") return "border-rose/30 bg-rose/10 text-rose";
  if (severity === "important") return "border-amber/30 bg-amber/10 text-amber";
  return "border-line bg-white/[0.03] text-slate-500";
}

function ledgerTone(value?: string): string {
  if (value === "completed" || value === "waiting_approval") {
    return reviewTone("pass");
  }
  if (value === "failed" || value === "cancelled") {
    return reviewTone("revise");
  }
  return "border-line bg-white/[0.03] text-slate-500";
}

function shortSha(value?: string): string {
  return value ? value.slice(0, 8) : "—";
}

export default function RunDetailPage() {
  const { t } = useI18n();
  const { workspaceId, runId } = useParams();
  const [applyOpen, setApplyOpen] = useState(false);
  const navigate = useNavigate();
  const queryClient = useQueryClient();

  const run = useQuery({
    queryKey: ["run", runId],
    queryFn: () => api.getRun(runId!),
    enabled: Boolean(runId),
    refetchInterval: (query) => {
      const status = query.state.data?.status;
      return status && ["pending", "running", "waiting_approval"].includes(status) ? 1800 : false;
    },
  });

  const diff = useQuery({
    queryKey: ["run-diff", runId],
    queryFn: () => api.getRunDiff(runId!),
    enabled: Boolean(runId),
  });

  const tests = useQuery({
    queryKey: ["run-tests", runId],
    queryFn: () => api.getRunTests(runId!),
    enabled: Boolean(runId),
  });

  const approve = useMutation({
    mutationFn: (payload: { approve: boolean; gate: "plan" | "diff" }) =>
      api.approveRun(runId!, payload.approve, undefined, payload.gate),
    onSuccess: (_, variables) => {
      toast.success(variables.approve ? t("rd.approved") : t("rd.rejected"));
      queryClient.invalidateQueries({ queryKey: ["run", runId] });
      queryClient.invalidateQueries({ queryKey: ["run-diff", runId] });
      queryClient.invalidateQueries({ queryKey: ["run-tests", runId] });
      queryClient.invalidateQueries({ queryKey: ["runs", workspaceId] });
    },
    onError: (error: Error) => toast.error(t("rd.approveFailed"), { description: error.message }),
  });

  const applyDiff = useMutation({
    mutationFn: () => api.applyRunDiff(runId!),
    onSuccess: (data) => {
      toast.success(t("rd.diffApplied", { count: data.files.length }));
      setApplyOpen(false);
      queryClient.invalidateQueries({ queryKey: ["run", runId] });
      queryClient.invalidateQueries({ queryKey: ["run-diff", runId] });
    },
    onError: (error: Error) =>
      toast.error(t("rd.applyDiffFailed"), { description: error.message }),
  });

  const resume = useMutation({
    mutationFn: () => api.resumeRun(runId!),
    onSuccess: () => {
      toast.success("Run resumed");
      // 后端在 background task 里改状态；先乐观置为 running，让轮询继续。
      queryClient.setQueryData<RunDetail>(["run", runId], (old) =>
        old ? { ...old, status: "running" } : old,
      );
      queryClient.invalidateQueries({ queryKey: ["run-diff", runId] });
      queryClient.invalidateQueries({ queryKey: ["run-tests", runId] });
      queryClient.invalidateQueries({ queryKey: ["runs", workspaceId] });
    },
    onError: (error: Error) =>
      toast.error("Resume failed", { description: error.message }),
  });

  if (run.isLoading) return <PageLoading label={t("common.loading")} />;
  if (run.isError || !run.data) {
    return (
      <div className="flex h-full items-center justify-center p-6">
        <EmptyState
          icon={ShieldCheck}
          title={t("rd.loadFailed")}
          description={run.error instanceof Error ? run.error.message : undefined}
          action={
            <Button variant="secondary" onClick={() => navigate(`/w/${workspaceId}/runs`)}>
              {t("rd.back")}
            </Button>
          }
        />
      </div>
    );
  }

  const detail = run.data;
  const answer = typeof detail.result.answer === "string" ? detail.result.answer : "";
  const citations = Array.isArray(detail.result.citations)
    ? (detail.result.citations as ResultCitation[])
    : [];
  const unverifiedRefs = Array.isArray(detail.result.unverified_refs)
    ? (detail.result.unverified_refs as string[])
    : [];
  const approvalGate = detail.result.approval_gate === "diff" ? "diff" : "plan";
  const delegations = detail.steps.filter(
    (step) =>
      step.output &&
      typeof step.output === "object" &&
      (step.output as Record<string, unknown>).kind === "delegation",
  );
  const diffInfo = diff.data;
  const testInfo = tests.data;
  const review = (detail.result.review ?? {}) as {
    verdict?: string;
    spec_compliance?: string;
    code_quality?: string;
    findings?: Array<{
      category?: string;
      severity?: string;
      issue?: string;
      evidence?: string;
      suggestion?: string;
    }>;
    issues?: string[];
    suggestions?: string[];
  };
  const findingIssues = new Set(
    (review.findings ?? [])
      .map((finding) => finding.issue)
      .filter((issue): issue is string => Boolean(issue)),
  );
  const extraSuggestions = (review.suggestions ?? []).filter(
    (suggestion) => !findingIssues.has(suggestion),
  );
  const spec = (detail.result.spec ?? {}) as {
    goal?: string;
    non_goals?: string[];
    acceptance?: Array<{ behavior?: string; test?: string }>;
    constraints?: string[];
    likely_files?: { create?: string[]; modify?: string[]; tests?: string[] };
    review_focus?: Array<{ input_or_condition?: string; expected?: string }>;
  };
  const specFiles = [
    ...(spec.likely_files?.create ?? []),
    ...(spec.likely_files?.modify ?? []),
    ...(spec.likely_files?.tests ?? []),
  ];
  const hasSpec = Boolean(
    spec.goal ||
      spec.non_goals?.length ||
      spec.acceptance?.length ||
      spec.constraints?.length ||
      specFiles.length ||
      spec.review_focus?.length,
  );
  const ledger = (detail.result.ledger ?? {}) as {
    status?: string;
    phase?: string;
    base_sha?: string;
    head_sha?: string;
    resume_count?: number;
    tasks?: Array<{
      id?: string;
      title?: string;
      agent?: string;
      status?: string;
    }>;
    rulings?: Array<{ decision?: string; why?: string; cost_if_wrong?: string }>;
    events?: Array<{ at?: string; kind?: string }>;
  };
  const hasLedger = Boolean(
    ledger.status || ledger.phase || ledger.tasks?.length || ledger.events?.length,
  );
  const tokens = detail.steps.reduce(
    (total, step) => total + step.tokens_in + step.tokens_out,
    0,
  );
  const duration =
    detail.started_at && detail.finished_at
      ? new Date(detail.finished_at).getTime() - new Date(detail.started_at).getTime()
      : null;

  return (
    <div className="h-full overflow-y-auto overflow-x-hidden">
      <div className="mx-auto max-w-[1280px] @container space-y-4 p-4 sm:p-6">
        <Link
          to={`/w/${workspaceId}/runs`}
          className="inline-flex items-center gap-1.5 text-meta text-slate-500 transition hover:text-accent"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          {t("nav.runs")}
        </Link>

        <section className="panel p-5">
          <div className="flex flex-wrap items-start gap-3">
            <div className="min-w-0 flex-1">
              <div className="flex items-center gap-2">
                <StatusBadge status={detail.status} />
                <Badge>{detail.task_type}</Badge>
                <Badge>{detail.agent_mode}</Badge>
                <span className="font-mono text-micro text-slate-600">
                  id {detail.id.slice(0, 8)}
                </span>
              </div>
              <h1 className="mt-2 text-lg font-medium leading-relaxed text-slate-100">
                {detail.goal}
              </h1>
              <div className="mt-3 flex flex-wrap items-center gap-4 font-mono text-micro text-slate-600">
                <span className="inline-flex items-center gap-1">
                  <Clock3 className="h-3 w-3" /> {timeAgo(detail.created_at)}
                </span>
                <span className="inline-flex items-center gap-1">
                  <Coins className="h-3 w-3" /> {t("rd.tokens", { count: tokens })}
                </span>
                {duration ? <span>{formatDuration(duration)}</span> : null}
                <span>{t("rd.steps", { count: detail.steps.length })}</span>
              </div>
            </div>

            {detail.status === "waiting_approval" ? (
              <div className="flex flex-wrap items-center justify-end gap-2">
                <span className="font-mono text-tiny uppercase tracking-[0.08em] text-amber/80">
                  {approvalGate === "diff" ? t("rd.gateDiff") : t("rd.gatePlan")}
                </span>
                <Button
                  variant="danger"
                  onClick={() => approve.mutate({ approve: false, gate: approvalGate })}
                  loading={approve.isPending}
                >
                  <X className="h-3.5 w-3.5" />
                  {t("rd.reject")}
                </Button>
                <Button
                  variant="primary"
                  onClick={() => approve.mutate({ approve: true, gate: approvalGate })}
                  loading={approve.isPending}
                >
                  <Check className="h-3.5 w-3.5" />
                  {approvalGate === "diff" ? t("rd.applyAndApprove") : t("rd.approve")}
                </Button>
              </div>
            ) : null}

            {detail.status === "failed" ? (
              <div className="flex flex-wrap items-center justify-end gap-2">
                <span className="font-mono text-tiny uppercase tracking-[0.08em] text-rose/80">
                  failed
                </span>
                <Button
                  variant="secondary"
                  onClick={() => resume.mutate()}
                  loading={resume.isPending}
                >
                  <RotateCcw className="h-3.5 w-3.5" />
                  Resume
                </Button>
              </div>
            ) : null}
          </div>
        </section>

        <div className="grid gap-4 @5xl:grid-cols-[minmax(0,1fr)_340px]">
          <div className="min-w-0 space-y-4">
            <AgentFlow steps={detail.steps} status={detail.status} />

            {delegations.length ? (
              <section className="panel p-5">
                <div className="flex items-center gap-2">
                  <Network className="h-4 w-4 text-accent" />
                  <span className="mono-label">{t("rd.delegations")}</span>
                  <span className="ml-auto font-mono text-tiny text-slate-600">
                    {t("rd.delegationCount", { count: delegations.length })}
                  </span>
                </div>
                <div className="mt-3 space-y-2">
                  {delegations.map((step) => {
                    const output = step.output as {
                      arguments?: { role?: string; goal?: string };
                      result?: { summary?: string; citations?: unknown[] };
                      parent_step?: number;
                    };
                    const role = output.arguments?.role ?? step.agent;
                    const citations = Array.isArray(output.result?.citations)
                      ? output.result?.citations.length
                      : 0;
                    return (
                      <div
                        key={step.id}
                        className="rounded-lg border border-line bg-white/[0.02] p-3"
                      >
                        <div className="flex flex-wrap items-center gap-2">
                          <Badge>{role}</Badge>
                          <span className="font-mono text-tiny text-slate-600">
                            {t("rd.parentStep", {
                              index: output.parent_step ?? step.step_index,
                            })}
                          </span>
                          {citations ? (
                            <span className="ml-auto font-mono text-tiny text-slate-600">
                              {t("rd.delegationCitations", { count: citations })}
                            </span>
                          ) : null}
                        </div>
                        {output.arguments?.goal ? (
                          <div className="mt-1.5 text-meta leading-relaxed text-slate-300">
                            {output.arguments.goal}
                          </div>
                        ) : null}
                        <p className="mt-1 max-h-24 overflow-hidden whitespace-pre-wrap text-meta leading-relaxed text-slate-500">
                          {output.result?.summary || "-"}
                        </p>
                      </div>
                    );
                  })}
                </div>
              </section>
            ) : null}

            {diffInfo && diffInfo.status !== "none" ? (
              <section className="panel p-5">
                <div className="flex flex-wrap items-center gap-2">
                  <FileDiff className="h-4 w-4 text-accent" />
                  <span className="mono-label">{t("rd.diff")}</span>
                  <Badge
                    tone={
                      diffInfo.status === "applied"
                        ? "border-mint/25 bg-mint/10 text-mint"
                        : diffInfo.status === "rejected"
                          ? "border-rose/25 bg-rose/10 text-rose"
                          : "border-amber/25 bg-amber/10 text-amber"
                    }
                  >
                    {t(`rd.diffStatus.${diffInfo.status}`)}
                  </Badge>
                  {diffInfo.status === "proposed" ? (
                    <Button
                      size="sm"
                      variant="secondary"
                      onClick={() => setApplyOpen(true)}
                    >
                      <Check className="h-3.5 w-3.5" />
                      {t("rd.applyDiff")}
                    </Button>
                  ) : null}
                  <span className="ml-auto font-mono text-tiny text-slate-600">
                    {t("rd.diffFiles", { count: diffInfo.files.length })} ·{" "}
                    {t("rd.iterations", { count: diffInfo.iterations })}
                  </span>
                </div>
                {diffInfo.files.length ? (
                  <div className="mt-2 flex flex-wrap gap-1">
                    {diffInfo.files.map((file) =>
                      diffInfo.status === "applied" ? (
                        <button
                          key={file}
                          type="button"
                          title={t("rd.openInEditor")}
                          onClick={() =>
                            navigate(
                              `/w/${workspaceId}/code?path=${encodeURIComponent(file)}&diff=1`,
                            )
                          }
                          className="max-w-full truncate rounded border border-line bg-white/[0.03] px-1.5 py-0.5 font-mono text-tiny text-slate-400 transition hover:border-accent/30 hover:text-accent-soft"
                        >
                          {file}
                        </button>
                      ) : (
                        <span
                          key={file}
                          title={file}
                          className="max-w-full truncate rounded border border-line bg-white/[0.03] px-1.5 py-0.5 font-mono text-tiny text-slate-400"
                        >
                          {file}
                        </span>
                      ),
                    )}
                  </div>
                ) : null}
                <pre className="mt-3 max-h-[420px] w-full max-w-full overflow-auto whitespace-pre rounded-lg border border-line bg-ink-950/70 p-3 font-mono text-micro leading-relaxed text-slate-300">
                  {diffInfo.diff}
                </pre>
                {diffInfo.note ? (
                  <p className="mt-2 text-meta leading-relaxed text-amber/90">{diffInfo.note}</p>
                ) : null}
              </section>
            ) : null}

            {testInfo && testInfo.status !== "none" ? (
              <section className="panel p-5">
                <div className="flex flex-wrap items-center gap-2">
                  <FlaskConical className="h-4 w-4 text-accent" />
                  <span className="mono-label">{t("rd.testReport")}</span>
                  <Badge
                    tone={
                      testInfo.passed
                        ? "border-mint/25 bg-mint/10 text-mint"
                        : "border-rose/25 bg-rose/10 text-rose"
                    }
                  >
                    {testInfo.status}
                  </Badge>
                  <span className="ml-auto font-mono text-tiny text-slate-600">
                    {testInfo.language} · {testInfo.duration_ms}ms
                    {testInfo.exit_code !== null ? ` · exit ${testInfo.exit_code}` : ""}
                  </span>
                </div>
                <div className="mt-2 flex flex-wrap gap-3 font-mono text-micro text-slate-500">
                  <span>passed {String(testInfo.summary.passed ?? 0)}</span>
                  <span>failed {String(testInfo.summary.failed ?? 0)}</span>
                  <span>errors {String(testInfo.summary.errors ?? 0)}</span>
                </div>
                {testInfo.affected_tests?.length ? (
                  <div className="mt-3 rounded-lg border border-line/70 p-2.5">
                    <div className="mono-label">
                      {t("rd.affectedTests", { count: testInfo.affected_tests.length })}
                    </div>
                    <ul className="mt-1.5 space-y-1">
                      {testInfo.affected_tests.slice(0, 6).map((item) => (
                        <li key={`${item.path}:${item.distance}`}>
                          <button
                            type="button"
                            onClick={() =>
                              navigate(
                                `/w/${workspaceId}/code?path=${encodeURIComponent(item.path)}`,
                              )
                            }
                            className="flex w-full items-center justify-between gap-2 rounded px-1 py-0.5 text-left transition hover:bg-white/[0.04]"
                          >
                            <span className="truncate font-mono text-micro text-slate-400">
                              {item.path}
                            </span>
                            <span className="shrink-0 font-mono text-tiny text-slate-600">
                              d{item.distance}
                            </span>
                          </button>
                        </li>
                      ))}
                    </ul>
                    {testInfo.test_target ? (
                      <div className="mt-1.5 font-mono text-tiny text-slate-600">
                        {t("rd.testTarget", { target: testInfo.test_target })}
                      </div>
                    ) : null}
                  </div>
                ) : null}
                {testInfo.stdout || testInfo.stderr ? (
                  <details className="group mt-3">
                    <summary className="flex cursor-pointer list-none items-center gap-1 text-micro text-slate-600 transition hover:text-slate-400">
                      <ChevronDown className="h-3 w-3 transition group-open:rotate-180" />
                      {t("rd.testOutput")}
                    </summary>
                    <pre className="mt-1.5 max-h-72 w-full max-w-full overflow-auto whitespace-pre-wrap rounded-lg border border-line bg-ink-950/70 p-3 font-mono text-micro leading-relaxed text-slate-400">
                      {testInfo.stderr || testInfo.stdout}
                    </pre>
                  </details>
                ) : null}
              </section>
            ) : null}

            {answer ? (
              <section className="panel p-5">
                <div className="flex items-center gap-2">
                  <ShieldCheck className="h-4 w-4 text-accent" />
                  <span className="mono-label">{t("rd.conclusion")}</span>
                </div>
                <div className="mt-3 whitespace-pre-wrap text-[13px] leading-[1.8] text-slate-300">
                  {answer}
                </div>
                {unverifiedRefs.length ? (
                  <div
                    className="mt-2 flex items-start gap-1.5 text-meta leading-relaxed text-amber/90"
                    title={unverifiedRefs.join(", ")}
                  >
                    <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" />
                    {t("rd.unverifiedRefs", { count: unverifiedRefs.length })}
                  </div>
                ) : null}
              </section>
            ) : null}

            <section className="panel p-5">
              <div className="mono-label">{t("rd.trace")}</div>
              <div className="mt-4 space-y-0">
                {detail.steps.map((step, index) => (
                  <div key={step.id} className="relative flex gap-3 pb-5">
                    {index < detail.steps.length - 1 ? (
                      <span className="absolute left-[7px] top-4 h-full w-px bg-line" />
                    ) : null}
                    <span
                      className={cn(
                        "relative mt-0.5 h-[15px] w-[15px] shrink-0 rounded-full border-2 bg-ink-950",
                        step.status === "completed"
                          ? "border-mint"
                          : step.status === "skipped"
                            ? "border-slate-600"
                            : step.status === "failed"
                              ? "border-rose"
                              : "border-accent",
                      )}
                    />
                    <div className="min-w-0 flex-1">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-ui font-medium capitalize text-slate-200">
                          {step.agent}
                        </span>
                        <StatusBadge status={step.status} />
                        <span className="font-mono text-tiny text-slate-600">
                          {t("rd.tokens", { count: step.tokens_in + step.tokens_out })}
                        </span>
                        <span className="ml-auto font-mono text-tiny text-slate-700">
                          {t("rd.step", { index: step.step_index })}
                        </span>
                      </div>
                      <p className="mt-1 line-clamp-2 break-words text-meta leading-relaxed text-slate-500">
                        {step.input_summary}
                      </p>
                      {Object.keys(step.output ?? {}).length ? (
                        <details className="group mt-2">
                          <summary className="flex cursor-pointer list-none items-center gap-1 text-micro text-slate-600 transition hover:text-slate-400">
                            <ChevronDown className="h-3 w-3 transition group-open:rotate-180" />
                            {t("rd.structured")}
                          </summary>
                          <pre className="mt-1.5 max-h-64 w-full max-w-full overflow-auto rounded-lg border border-line bg-ink-950/70 p-3 font-mono text-micro leading-relaxed text-slate-400">
                            {JSON.stringify(step.output, null, 2)}
                          </pre>
                        </details>
                      ) : null}
                    </div>
                  </div>
                ))}
                {detail.steps.length === 0 ? (
                  <div className="py-4 text-center text-meta text-slate-500">
                    {detail.status === "pending" ? t("rd.queued") : t("rd.noSteps")}
                  </div>
                ) : null}
              </div>
            </section>
          </div>

          <div className="space-y-4">
            {hasSpec ? (
              <section className="panel p-4">
                <div className="flex items-center gap-2">
                  <FileCode2 className="h-3.5 w-3.5 text-accent" />
                  <span className="mono-label">Spec</span>
                </div>
                {spec.goal ? (
                  <p className="mt-2 text-meta leading-relaxed text-slate-300">
                    {spec.goal}
                  </p>
                ) : null}
                {spec.acceptance?.length ? (
                  <div className="mt-3">
                    <div className="font-mono text-tiny uppercase tracking-wide text-slate-600">
                      Acceptance
                    </div>
                    <ul className="mt-1 space-y-1 text-micro leading-relaxed text-slate-400">
                      {spec.acceptance.map((item, index) => (
                        <li key={index}>
                          · {item.behavior ?? ""}
                          {item.test ? (
                            <span className="text-slate-600"> — {item.test}</span>
                          ) : null}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}
                {specFiles.length ? (
                  <div className="mt-3">
                    <div className="font-mono text-tiny uppercase tracking-wide text-slate-600">
                      Files
                    </div>
                    <div className="mt-1 flex flex-wrap gap-1">
                      {specFiles.map((file, index) => (
                        <span
                          key={`${file}-${index}`}
                          className="max-w-full truncate rounded border border-line bg-white/[0.03] px-1.5 py-0.5 font-mono text-tiny text-slate-400"
                        >
                          {file}
                        </span>
                      ))}
                    </div>
                  </div>
                ) : null}
                {spec.review_focus?.length ? (
                  <div className="mt-3">
                    <div className="font-mono text-tiny uppercase tracking-wide text-slate-600">
                      Review focus
                    </div>
                    <ul className="mt-1 space-y-1 text-micro leading-relaxed text-slate-400">
                      {spec.review_focus.map((item, index) => (
                        <li key={index}>
                          · {item.input_or_condition ?? ""}
                          {item.expected ? (
                            <span className="text-slate-600"> → {item.expected}</span>
                          ) : null}
                        </li>
                      ))}
                    </ul>
                  </div>
                ) : null}
                {spec.non_goals?.length || spec.constraints?.length ? (
                  <details className="group mt-3 border-t border-line pt-2">
                    <summary className="flex cursor-pointer list-none items-center gap-1 text-micro text-slate-600 transition hover:text-slate-400">
                      <ChevronDown className="h-3 w-3 transition group-open:rotate-180" />
                      Constraints & non-goals
                    </summary>
                    <div className="mt-1.5 space-y-1 text-micro leading-relaxed text-slate-500">
                      {spec.non_goals?.map((item, index) => (
                        <div key={`non-goal-${index}`}>· Non-goal: {item}</div>
                      ))}
                      {spec.constraints?.map((item, index) => (
                        <div key={`constraint-${index}`}>· Constraint: {item}</div>
                      ))}
                    </div>
                  </details>
                ) : null}
              </section>
            ) : null}

            <section className="panel p-4">
              <div className="mono-label">{t("rd.plan")}</div>
              <div className="mt-3 space-y-2">
                {detail.plan.map((step, index) => (
                  <div key={index} className="flex gap-2.5">
                    <span className="mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded border border-line bg-white/[0.03] font-mono text-tiny text-slate-500">
                      {index + 1}
                    </span>
                    <div>
                      <div className="text-meta leading-relaxed text-slate-300">
                        {String(step.title ?? step.detail ?? "step")}
                      </div>
                      <div className="font-mono text-tiny uppercase tracking-wide text-slate-600">
                        {String(step.agent ?? "")}
                      </div>
                    </div>
                  </div>
                ))}
                {!detail.plan.length ? (
                  <div className="text-meta text-slate-600">{t("rd.noPlan")}</div>
                ) : null}
              </div>
            </section>

            {hasLedger ? (
              <section className="panel p-4">
                <div className="flex items-center justify-between gap-2">
                  <span className="mono-label">Ledger</span>
                  <Badge tone={ledgerTone(ledger.status)}>
                    {ledger.status ?? "running"}
                  </Badge>
                </div>
                <div className="mt-2 flex flex-wrap gap-x-3 gap-y-1 font-mono text-tiny text-slate-600">
                  <span>phase {ledger.phase || "—"}</span>
                  <span>base {shortSha(ledger.base_sha)}</span>
                  <span>head {shortSha(ledger.head_sha)}</span>
                  {ledger.resume_count ? (
                    <span>resume ×{ledger.resume_count}</span>
                  ) : null}
                </div>
                {ledger.tasks?.length ? (
                  <div className="mt-3 space-y-1.5">
                    {ledger.tasks.map((task, index) => (
                      <div
                        key={`${task.id ?? index}`}
                        className="flex items-center gap-2"
                      >
                        <span
                          className={cn(
                            "h-1.5 w-1.5 shrink-0 rounded-full",
                            task.status === "done"
                              ? "bg-mint"
                              : task.status === "failed"
                                ? "bg-rose"
                                : "bg-slate-600",
                          )}
                        />
                        <span className="min-w-0 flex-1 truncate text-micro text-slate-400">
                          {task.title || task.id}
                        </span>
                        <span className="font-mono text-tiny uppercase text-slate-600">
                          {task.agent || task.status}
                        </span>
                      </div>
                    ))}
                  </div>
                ) : null}
                {ledger.rulings?.length ? (
                  <details className="group mt-3 border-t border-line pt-2">
                    <summary className="flex cursor-pointer list-none items-center gap-1 text-micro text-slate-600 transition hover:text-slate-400">
                      <ChevronDown className="h-3 w-3 transition group-open:rotate-180" />
                      Rulings ({ledger.rulings.length})
                    </summary>
                    <div className="mt-1.5 space-y-1 text-micro leading-relaxed text-slate-500">
                      {ledger.rulings.map((ruling, index) => (
                        <div key={index}>
                          · {ruling.decision}
                          {ruling.why ? (
                            <span className="text-slate-600"> — {ruling.why}</span>
                          ) : null}
                        </div>
                      ))}
                    </div>
                  </details>
                ) : null}
              </section>
            ) : null}

            <section className="panel p-4">
              <div className="flex items-center justify-between">
                <span className="mono-label">{t("rd.evidence")}</span>
                <span className="font-mono text-tiny text-slate-600">
                  {t("rd.sources", { count: citations.length })}
                </span>
              </div>
              <div className="mt-2 space-y-1">
                {citations.map((citation, index) => (
                  <button
                    key={`${citation.path}-${index}`}
                    onClick={() =>
                      navigate(
                        `/w/${workspaceId}/code?path=${encodeURIComponent(citation.path)}&line=${citation.start_line}`,
                      )
                    }
                    className="group flex w-full items-start gap-2 rounded-lg px-2 py-1.5 text-left transition hover:bg-white/[0.04]"
                  >
                    <FileCode2 className="mt-0.5 h-3.5 w-3.5 shrink-0 text-accent/60" />
                    <div className="min-w-0 flex-1">
                      <div className="truncate font-mono text-micro text-slate-300">
                        {citation.path}:{citation.start_line}-{citation.end_line}
                      </div>
                      {citation.symbol_name ? (
                        <div className="truncate font-mono text-tiny text-slate-600">
                          {citation.symbol_name}
                        </div>
                      ) : null}
                    </div>
                    <ArrowUpRight className="h-3 w-3 text-slate-700 transition group-hover:text-accent" />
                  </button>
                ))}
                {!citations.length ? (
                  <div className="py-2 text-meta text-slate-600">{t("rd.noCitations")}</div>
                ) : null}
              </div>
            </section>

            <section className="panel p-4">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="mono-label">Reviewer</span>
                <div className="flex flex-wrap items-center justify-end gap-1">
                  {review.spec_compliance ? (
                    <Badge tone={reviewTone(review.spec_compliance)}>
                      spec {review.spec_compliance}
                    </Badge>
                  ) : null}
                  {review.code_quality ? (
                    <Badge tone={reviewTone(review.code_quality)}>
                      quality {review.code_quality}
                    </Badge>
                  ) : null}
                  <Badge tone={reviewTone(review.verdict)}>
                    {review.verdict ?? "pending"}
                  </Badge>
                </div>
              </div>
              {review.findings?.length ? (
                <ul className="mt-2 space-y-2">
                  {review.findings.map((finding, index) => (
                    <li
                      key={index}
                      className="rounded-lg border border-line bg-white/[0.02] p-2"
                    >
                      <div className="flex flex-wrap items-center gap-1.5">
                        <Badge tone={severityTone(finding.severity)}>
                          {finding.severity ?? "minor"}
                        </Badge>
                        {finding.category ? (
                          <span className="font-mono text-tiny uppercase tracking-wide text-slate-600">
                            {finding.category}
                          </span>
                        ) : null}
                      </div>
                      <p className="mt-1 text-meta leading-relaxed text-slate-300">
                        {finding.issue}
                      </p>
                      {finding.evidence ? (
                        <p className="mt-1 break-words font-mono text-tiny leading-relaxed text-slate-500">
                          {finding.evidence}
                        </p>
                      ) : null}
                      {finding.suggestion ? (
                        <p className="mt-1 text-micro leading-relaxed text-slate-500">
                          {finding.suggestion}
                        </p>
                      ) : null}
                    </li>
                  ))}
                </ul>
              ) : review.issues?.length ? (
                <ul className="mt-2 space-y-1 text-meta leading-relaxed text-amber/90">
                  {review.issues.map((issue, index) => (
                    <li key={index}>· {issue}</li>
                  ))}
                </ul>
              ) : (
                <p className="mt-2 text-meta leading-relaxed text-slate-600">
                  {detail.status === "completed" ? t("rd.reviewOk") : t("rd.reviewPending")}
                </p>
              )}
              {extraSuggestions.length ? (
                <div className="mt-3 border-t border-line pt-2">
                  <div className="mono-label mb-1">{t("rd.suggestions")}</div>
                  <ul className="space-y-1 text-meta leading-relaxed text-slate-500">
                    {extraSuggestions.map((suggestion, index) => (
                      <li key={index}>· {suggestion}</li>
                    ))}
                  </ul>
                </div>
              ) : null}
            </section>

            <section className="panel p-4">
              <div className="mono-label">{t("rd.budget")}</div>
              <pre className="mt-2 w-full max-w-full overflow-auto rounded-lg border border-line bg-ink-950/60 p-2.5 font-mono text-micro leading-relaxed text-slate-500">
                {JSON.stringify(detail.budget ?? {}, null, 2)}
              </pre>
            </section>
          </div>
        </div>
      </div>

      <Modal
        open={applyOpen}
        onOpenChange={setApplyOpen}
        title={t("rd.applyDiffTitle")}
        description={t("rd.applyDiffBody")}
        footer={
          <>
            <Button variant="ghost" onClick={() => setApplyOpen(false)}>
              {t("common.cancel")}
            </Button>
            <Button loading={applyDiff.isPending} onClick={() => applyDiff.mutate()}>
              {t("rd.applyDiff")}
            </Button>
          </>
        }
      >
        <pre className="max-h-60 overflow-auto whitespace-pre-wrap font-mono text-micro text-slate-400">
          {(diffInfo?.files ?? []).join("\n")}
        </pre>
      </Modal>
    </div>
  );
}
