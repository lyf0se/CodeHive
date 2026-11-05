import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowUpRight, Clock3, Play, Plus, Workflow } from "lucide-react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";

import { useWorkspaceContext } from "@/app/context";
import { StatusBadge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { Label, Textarea } from "@/components/ui/Field";
import { Modal } from "@/components/ui/Modal";
import { PageLoading } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import { cn, formatDuration, timeAgo } from "@/lib/utils";

const TASK_TYPES = [
  { key: "analysis", labelKey: "runs.typeAnalysis", hintKey: "runs.typeAnalysisHint" },
  { key: "change", labelKey: "runs.typeChange", hintKey: "runs.typeChangeHint" },
];

const AGENT_MODES = [
  { key: "multi", labelKey: "runs.modeMulti", hintKey: "runs.modeMultiHint" },
  { key: "single", labelKey: "runs.modeSingle", hintKey: "runs.modeSingleHint" },
  { key: "supervisor", labelKey: "runs.modeSupervisor", hintKey: "runs.modeSupervisorHint" },
] as const;

export default function RunsPage() {
  const { t } = useI18n();
  const { workspace } = useWorkspaceContext();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [goal, setGoal] = useState("");
  const [taskType, setTaskType] = useState("analysis");
  const [agentMode, setAgentMode] = useState<"multi" | "single" | "supervisor">("multi");
  const [worktreePath, setWorktreePath] = useState("");
  const workspaceId = workspace?.id;

  const runs = useQuery({
    queryKey: ["runs", workspaceId],
    queryFn: () => api.listRuns(workspaceId!),
    enabled: Boolean(workspaceId),
    refetchInterval: 4000,
  });
  const worktrees = useQuery({
    queryKey: ["worktrees", workspaceId],
    queryFn: () => api.worktrees(workspaceId!),
    enabled: Boolean(workspaceId && open),
  });

  const create = useMutation({
    mutationFn: async () => {
      let targetWorkspaceId = workspaceId!;
      if (worktreePath) {
        const worktreeWorkspace = await api.openWorktree(
          workspaceId!,
          worktreePath,
        );
        targetWorkspaceId = worktreeWorkspace.id;
        queryClient.invalidateQueries({ queryKey: ["workspaces"] });
      }
      const run = await api.createRun(targetWorkspaceId, {
        goal: goal.trim(),
        task_type: taskType,
        agent_mode: agentMode,
      });
      return { run, targetWorkspaceId };
    },
    onSuccess: ({ run, targetWorkspaceId }) => {
      toast.success(t("runs.submitted"), { description: t("runs.plannerWorking") });
      queryClient.invalidateQueries({ queryKey: ["runs", targetWorkspaceId] });
      setOpen(false);
      setGoal("");
      setWorktreePath("");
      navigate(`/w/${targetWorkspaceId}/runs/${run.id}`);
    },
    onError: (error: Error) => toast.error(t("runs.createFailed"), { description: error.message }),
  });

  if (!workspace) return <PageLoading label={t("common.loading")} />;

  const items = runs.data ?? [];
  const completed = items.filter((run) => run.status === "completed").length;
  const waiting = items.filter((run) => run.status === "waiting_approval").length;
  const managedWorktrees = (worktrees.data ?? []).filter(
    (item) => item.managed && !item.primary,
  );

  return (
    <div className="h-full overflow-y-auto">
      <div className="mx-auto max-w-[1200px] space-y-4 p-4 sm:p-6">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h1 className="text-xl font-semibold tracking-tight text-slate-100">
              {t("nav.runs")}
            </h1>
          </div>
          <Button variant="primary" onClick={() => setOpen(true)}>
            <Plus className="h-4 w-4" />
            {t("runs.newRun")}
          </Button>
        </div>

        <div className="grid grid-cols-3 gap-3">
          {[
            { label: t("runs.totalRuns"), value: items.length, tone: "text-slate-100" },
            { label: t("runs.completed"), value: completed, tone: "text-mint" },
            { label: t("runs.awaiting"), value: waiting, tone: "text-amber" },
          ].map((item) => (
            <div key={item.label} className="panel px-4 py-3">
              <div className="mono-label">{item.label}</div>
              <div className={cn("mt-1 font-mono text-xl", item.tone)}>{item.value}</div>
            </div>
          ))}
        </div>

        <div className="panel overflow-hidden">
          <div className="flex items-center justify-between border-b border-line px-4 py-3">
            <span className="mono-label">{t("runs.history")}</span>
            <span className="font-mono text-micro text-slate-600">
              {runs.isFetching ? t("runs.syncing") : t("runs.live")}
            </span>
          </div>

          {runs.isLoading ? (
            <PageLoading label={t("common.loading")} />
          ) : items.length === 0 ? (
            <div className="p-6">
              <EmptyState
                icon={Workflow}
                title={t("runs.emptyTitle")}
                description={t("runs.emptyDesc")}
                action={
                  <Button variant="secondary" onClick={() => setOpen(true)}>
                    <Play className="h-3.5 w-3.5" />
                    {t("runs.emptyAction")}
                  </Button>
                }
              />
            </div>
          ) : (
            <div className="divide-y divide-line">
              {items.map((run) => {
                const duration =
                  run.started_at && run.finished_at
                    ? new Date(run.finished_at).getTime() - new Date(run.started_at).getTime()
                    : null;
                return (
                  <button
                    key={run.id}
                    onClick={() => navigate(`/w/${workspace.id}/runs/${run.id}`)}
                    className="group flex w-full items-center gap-3 px-4 py-3.5 text-left transition hover:bg-white/[0.025]"
                  >
                    <StatusBadge status={run.status} />
                    <div className="min-w-0 flex-1">
                      <div className="truncate text-ui text-slate-300 group-hover:text-slate-100">
                        {run.goal}
                      </div>
                      <div className="mt-1 flex items-center gap-3 font-mono text-micro text-slate-600">
                        <span>{run.task_type}</span>
                        <span>{t("runs.planSteps", { count: run.plan.length })}</span>
                        <span className="inline-flex items-center gap-1">
                          <Clock3 className="h-2.5 w-2.5" />
                          {timeAgo(run.created_at)}
                        </span>
                        {duration ? <span>{formatDuration(duration)}</span> : null}
                      </div>
                    </div>
                    <ArrowUpRight className="h-4 w-4 shrink-0 text-slate-700 transition group-hover:text-accent" />
                  </button>
                );
              })}
            </div>
          )}
        </div>
      </div>

      <Modal
        open={open}
        onOpenChange={setOpen}
        title={t("runs.dialogTitle")}
        description={t("runs.dialogDesc")}
        footer={
          <>
            <Button variant="ghost" onClick={() => setOpen(false)}>
              {t("common.cancel")}
            </Button>
            <Button
              variant="primary"
              loading={create.isPending}
              disabled={goal.trim().length < 4}
              onClick={() => create.mutate()}
            >
              <Play className="h-3.5 w-3.5" />
              {t("runs.startRun")}
            </Button>
          </>
        }
      >
        <div className="space-y-4">
          <div>
            <Label hint={`${goal.length}/8000`}>{t("runs.goal")}</Label>
            <Textarea
              autoFocus
              value={goal}
              onChange={(event) => setGoal(event.target.value)}
              placeholder={t("runs.goalPlaceholder")}
              className="min-h-28"
            />
          </div>

          <div>
            <Label>{t("runs.location")}</Label>
            <select
              value={worktreePath}
              onChange={(event) => setWorktreePath(event.target.value)}
              className="mt-1 h-9 w-full rounded-lg border border-line bg-ink-950/40 px-2 text-ui text-slate-300 outline-none"
            >
              <option value="">{t("runs.locationMain")}</option>
              {managedWorktrees.map((item) => (
                <option key={item.path} value={item.path}>
                  {item.branch || item.name} — {item.path}
                </option>
              ))}
            </select>
            <p className="mt-1 text-micro leading-relaxed text-slate-600">
              {t("runs.locationHint")}
            </p>
          </div>

          <div>
            <Label>{t("runs.type")}</Label>
            <div className="grid grid-cols-2 gap-2">
              {TASK_TYPES.map((item) => (
                <button
                  key={item.key}
                  onClick={() => setTaskType(item.key)}
                  className={cn(
                    "rounded-lg border p-3 text-left transition",
                    taskType === item.key
                      ? "border-accent/40 bg-accent/[0.06]"
                      : "border-line bg-white/[0.02] hover:border-line-strong",
                  )}
                >
                  <div className="text-ui text-slate-200">{t(item.labelKey)}</div>
                  <div className="mt-0.5 text-micro leading-relaxed text-slate-500">
                    {t(item.hintKey)}
                  </div>
                </button>
              ))}
            </div>
          </div>

          <div>
            <Label>{t("runs.mode")}</Label>
            <div className="grid grid-cols-3 gap-2">
              {AGENT_MODES.map((item) => (
                <button
                  key={item.key}
                  onClick={() => setAgentMode(item.key)}
                  className={cn(
                    "rounded-lg border p-3 text-left transition",
                    agentMode === item.key
                      ? "border-accent/40 bg-accent/[0.06]"
                      : "border-line bg-white/[0.02] hover:border-line-strong",
                  )}
                >
                  <div className="text-ui text-slate-200">{t(item.labelKey)}</div>
                  <div className="mt-0.5 text-micro leading-relaxed text-slate-500">
                    {t(item.hintKey)}
                  </div>
                </button>
              ))}
            </div>
          </div>

          <div className="rounded-lg border border-line bg-ink-950/40 px-3 py-2 text-meta leading-relaxed text-slate-500">
            {t("runs.note")}
          </div>
        </div>
      </Modal>
    </div>
  );
}
