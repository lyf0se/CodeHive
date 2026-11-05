import { useMemo, useState } from "react";

import { processTitle, summarizeSteps, type ProcessKind } from "./processSummary";
import {
  AlertTriangle,
  ArrowUpRight,
  Bot,
  Brain,
  CheckCircle2,
  ChevronRight,
  Clock3,
  FileCode2,
  FileDiff,
  Loader2,
  Pencil,
  RefreshCw,
  Sparkles,
  User,
  Workflow,
  Wrench,
} from "lucide-react";

import { StatusBadge } from "@/components/ui/Badge";
import { Markdown } from "@/components/ui/Markdown";
import { useI18n } from "@/i18n";
import type { Citation } from "@/lib/types";
import { cn, formatDuration } from "@/lib/utils";
import { useUiPrefs } from "@/store/uiPrefs";
import type { UiMessage } from "./useChatSession";

function changedFileTone(status: string) {
  const code = status[0] ?? "M";
  if (status === "??" || code === "A") return "text-mint";
  if (code === "D") return "text-rose";
  if (code === "R" || code === "C") return "text-accent-soft";
  return "text-amber";
}

export function MessageRow({
  message,
  onCitation,
  onRegenerate,
  onEdit,
  onOpenFile,
  onOpenRun,
  hideTodos,
}: {
  message: UiMessage;
  onCitation: (citation: Citation) => void;
  onRegenerate?: () => void;
  onEdit?: () => void;
  onOpenFile?: (path: string) => void;
  onOpenRun?: (runId: string) => void;
  hideTodos?: boolean;
}) {
  const { t } = useI18n();
  const workSteps = useUiPrefs((state) => state.workSteps);
  const collapseTiming = useUiPrefs((state) => state.collapseTiming);
  const showCodeWork = useUiPrefs((state) => state.showCodeWork);
  const [processOpen, setProcessOpen] = useState(false);
  // 思考过程：流式时在 message.reasoning 上累积；历史消息从 thinking 步骤恢复。
  const persistedReasoning = useMemo(() => {
    for (const step of message.steps ?? []) {
      if (step.tool === "thinking") {
        const args = step.args;
        const text =
          typeof args === "object" && args !== null ? args.text : undefined;
        if (text) return String(text);
        if (step.summary) return String(step.summary);
      }
    }
    return "";
  }, [message.steps]);
  const reasoning = (message.reasoning ?? "") || persistedReasoning;
  const streaming = Boolean(message.streaming);
  // 过程行：思考 + 工具调用合并成一条（对照 DSH 的 turn-process 设计）。
  // 交错渲染用的有序片段；旧消息只有 reasoning 字段时补一个思考块。
  const orderedParts = useMemo(() => {
    const steps = message.steps ?? [];
    const hasKind = steps.some((step) => step.kind === "reasoning" || step.kind === "text");
    if (!hasKind && persistedReasoning) {
      return [{ id: "legacy-reasoning", tool: "thinking", kind: "reasoning" as const, text: persistedReasoning, status: "done" as const }];
    }
    return steps;
  }, [message.steps, persistedReasoning]);

  const summary = useMemo(
    () => summarizeSteps(message.steps, Boolean(reasoning)),
    [message.steps, reasoning],
  );
  const doneLabels = useMemo(
    () => ({
      thinking: t("chat.kind.thinking"),
      read: t("chat.kind.read"),
      write: t("chat.kind.write"),
      search: t("chat.kind.search"),
      edit: t("chat.kind.edit"),
      commands: t("chat.kind.commands"),
      code: t("chat.kind.code"),
      memory: t("chat.kind.memory"),
      subagents: t("chat.kind.subagents"),
      plan: t("chat.kind.plan"),
      tools: t("chat.kind.tools"),
    }) as Record<ProcessKind, string>,
    [t],
  );
  const runningLabels = useMemo(
    () => ({
      thinking: t("chat.kindRunning.thinking"),
      read: t("chat.kindRunning.read"),
      write: t("chat.kindRunning.write"),
      search: t("chat.kindRunning.search"),
      edit: t("chat.kindRunning.edit"),
      commands: t("chat.kindRunning.commands"),
      code: t("chat.kindRunning.code"),
      memory: t("chat.kindRunning.memory"),
      subagents: t("chat.kindRunning.subagents"),
      plan: t("chat.kindRunning.plan"),
      tools: t("chat.kindRunning.tools"),
    }) as Record<ProcessKind, string>,
    [t],
  );
  // 流式中显示"正在做什么"；结束后像参考实现那样收成"已完成 + 用时"。
  const processLabel = summary.running
    ? runningLabels[summary.running]
    : streaming
      ? processTitle(summary, doneLabels, (rest) => t("chat.processMore", { rest }))
      : t("chat.processDone");
  const hasProcess = summary.total > 0 || Boolean(reasoning);
  // 展示策略（对照 DSH「工作步骤展示 / 收起时机」两项设置）：
  // - concise：只保留汇总行，不自动展开
  // - standard：回答正文出现前展开，正文出现后自动收起（afterAnswer）
  // - detailed：始终展开
  const autoOpen =
    workSteps === "detailed" ||
    (workSteps === "standard" &&
      streaming &&
      !message.content &&
      (collapseTiming === "afterAnswer" || !message.content));
  const showProcess = hasProcess && (autoOpen || processOpen);
  if (message.role === "user") {
    return (
      <div className="group">
        <div
          data-testid="user-message"
          className="rounded-xl border border-accent/15 border-l-2 border-l-accent/60 bg-accent/[0.06] px-2.5 py-2"
        >
          <div className="mb-1 flex items-center gap-1.5">
            <User className="h-2.5 w-2.5 shrink-0 text-accent-soft/80" />
            <span className="font-mono text-tiny uppercase tracking-[0.12em] text-accent-soft/80">
              {t("chat.you")}
            </span>
            {onEdit ? (
              <button
                type="button"
                onClick={onEdit}
                title={t("chat.editMessage")}
                aria-label={t("chat.editMessage")}
                className="ml-auto rounded-md p-0.5 text-slate-600 opacity-0 transition hover:text-slate-200 group-hover:opacity-100"
              >
                <Pencil className="h-3 w-3" />
              </button>
            ) : null}
          </div>
          <div className="whitespace-pre-wrap text-ui leading-relaxed text-slate-100">
            {message.content}
          </div>
        </div>
      </div>
    );
  }

  return (
    <div className="flex gap-2">
      <div className="mt-0.5 flex h-6 w-6 shrink-0 items-center justify-center rounded-md border border-accent/20 bg-accent/10">
        <Bot className="h-3 w-3 text-accent" />
      </div>
      <div className="min-w-0 flex-1">
        {message.agentRunId ? (
          <div className="mb-2 flex flex-wrap items-center gap-2 rounded-lg border border-accent/20 bg-accent/[0.04] px-2 py-1">
            <Workflow className="h-3 w-3 shrink-0 text-accent" />
            <span className="font-mono text-tiny uppercase tracking-[0.1em] text-accent-soft">
              {t("chat.runMessage")}
            </span>
            <StatusBadge status={message.runStatus ?? "pending"} />
            {onOpenRun ? (
              <button
                type="button"
                onClick={() => onOpenRun(message.agentRunId!)}
                className="ml-auto inline-flex items-center gap-0.5 text-tiny text-slate-500 transition hover:text-accent-soft"
              >
                {t("chat.openRun")}
                <ArrowUpRight className="h-2.5 w-2.5" />
              </button>
            ) : null}
          </div>
        ) : null}
        {hasProcess ? (
          <div className="mb-2 rounded-lg border border-line bg-white/[0.02]">
            <button
              type="button"
              onClick={() => setProcessOpen((value) => !value)}
              aria-expanded={showProcess}
              aria-label={t("chat.toggleSteps")}
              className="flex w-full items-center gap-1.5 px-2 py-1 text-left font-mono text-tiny text-slate-500 transition hover:border-accent/25 hover:text-slate-300"
            >
              {streaming && !message.content ? (
                <Loader2 className="h-2.5 w-2.5 shrink-0 animate-spin text-accent" />
              ) : summary.running ? (
                <Loader2 className="h-2.5 w-2.5 shrink-0 animate-spin text-accent" />
              ) : (
                <Wrench className="h-2.5 w-2.5 shrink-0" />
              )}
              <span className="shrink-0">{processLabel}</span>
              <span className="flex-1" />
              {message.elapsedMs ? (
                <span className="shrink-0 text-slate-600">
                  {formatDuration(message.elapsedMs)}
                </span>
              ) : null}
              {message.citations?.length ? (
                <>
                  <span className="text-slate-700">·</span>
                  <span className="shrink-0">
                    {t("chat.citationCount", { count: message.citations.length })}
                  </span>
                </>
              ) : null}
              <ChevronRight
                className={cn("h-3 w-3 shrink-0 transition", showProcess && "rotate-90")}
              />
            </button>

            {showProcess ? (
              <div className="space-y-2 border-t border-line/60 px-2 py-1.5">
                {/* 有序执行过程：思考 / 中间发言 / 工具调用 按发生顺序交错渲染 */}
                {orderedParts.map((step, index) =>
                  step.kind === "reasoning" ? (
                    <div key={`p-${index}`}>
                      <div className="mb-0.5 flex items-center gap-1 font-mono text-tiny uppercase tracking-[0.08em] text-violet/80">
                        <Brain className="h-2.5 w-2.5" />
                        {t("chat.thinking")}
                      </div>
                      <div className="max-h-56 overflow-y-auto whitespace-pre-wrap text-micro leading-relaxed text-slate-400">
                        {step.text}
                      </div>
                    </div>
                  ) : step.kind === "text" ? (
                    <p
                      key={`p-${index}`}
                      className="whitespace-pre-wrap text-ui leading-relaxed text-slate-300"
                    >
                      {step.text}
                    </p>
                  ) : (
                    <div key={step.id} className="flex items-start gap-1.5 text-micro leading-relaxed">
                      <span className="w-3 shrink-0 text-right font-mono text-tiny text-slate-700">
                        {index + 1}
                      </span>
                      <span
                        className={cn(
                          "mt-0.5 shrink-0",
                          step.status === "running"
                            ? "text-accent"
                            : step.status === "error"
                              ? "text-rose"
                              : "text-slate-600",
                        )}
                      >
                        {step.status === "running" ? (
                          <Loader2 className="h-2.5 w-2.5 animate-spin" />
                        ) : step.status === "error" ? (
                          <AlertTriangle className="h-2.5 w-2.5" />
                        ) : (
                          <CheckCircle2 className="h-2.5 w-2.5" />
                        )}
                      </span>
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center gap-1 font-mono text-tiny">
                          <span
                            className={cn(
                              step.status === "error"
                                ? "text-rose"
                                : step.status === "running"
                                  ? "text-accent"
                                  : "text-slate-300",
                            )}
                          >
                            {step.tool}
                          </span>
                          {step.summary ? (
                            <span className="min-w-0 truncate text-slate-500" title={step.summary}>
                              · {step.summary}
                            </span>
                          ) : null}
                        </div>
                        {typeof step.args === "string" && step.args ? (
                          <div
                            className="mt-0.5 truncate font-mono text-tiny text-slate-600"
                            title={step.args}
                          >
                            {step.args}
                          </div>
                        ) : null}
                      </div>
                    </div>
                  ),
                )}
              </div>

            ) : null}
          </div>
        ) : null}
        {message.todos?.length && !hideTodos ? (
          <div className="mb-2 space-y-1 rounded-lg border border-line bg-white/[0.02] p-2">
            {message.todos.map((item, index) => (
              <div key={index} className="flex items-start gap-1.5 text-micro leading-relaxed">
                <span
                  className={cn(
                    "mt-0.5 h-2 w-2 shrink-0 rounded-full border",
                    item.status === "completed"
                      ? "border-mint bg-mint"
                      : item.status === "in_progress"
                        ? "border-accent bg-accent/40"
                        : "border-slate-600",
                  )}
                />
                <span
                  className={cn(
                    item.status === "completed"
                      ? "text-slate-600 line-through"
                      : "text-slate-300",
                  )}
                >
                  {item.content}
                </span>
              </div>
            ))}
          </div>
        ) : null}
        {message.skill ? (
          <div className="mb-1 inline-flex items-center gap-1 rounded border border-accent/25 bg-accent/10 px-1.5 py-0.5 font-mono text-tiny text-accent-soft">
            <Sparkles className="h-2.5 w-2.5" />
            {message.skill}
          </div>
        ) : null}
        {message.streaming && !message.content ? (
          <div className="flex items-center gap-1.5 text-micro text-slate-500">
            {[0, 1, 2].map((index) => (
              <span
                key={index}
                className="h-1 w-1 animate-bounce rounded-full bg-accent/70"
                style={{ animationDelay: `${index * 120}ms` }}
              />
            ))}
            <span className="ml-0.5">{t("chat.retrieving")}</span>
          </div>
        ) : (
          <Markdown
            content={message.content}
            streaming={message.streaming}
            className={cn(
              "chat-body",
              message.failed ? "text-rose" : "text-slate-300",
            )}
          />
        )}
        {message.citations?.length ? (
          <div className="mt-2 flex flex-wrap gap-1">
            {message.citations.map((citation, index) => (
              <button
                key={`${citation.path}-${citation.start_line}-${index}`}
                type="button"
                onClick={() => onCitation(citation)}
                title={t("chat.sources")}
                className="inline-flex max-w-full items-center gap-1 rounded border border-line bg-white/[0.02] px-1.5 py-0.5 font-mono text-tiny text-slate-500 transition hover:border-accent/30 hover:text-accent-soft"
              >
                <span className="truncate">
                  {citation.path.split("/").pop()}:{citation.start_line}
                </span>
              </button>
            ))}
          </div>
        ) : null}
        {showCodeWork && message.changedFiles?.length ? (
          <div
            data-testid="turn-changes"
            className="mt-2 rounded-lg border border-line bg-white/[0.02] px-2 py-1.5"
          >
            <div className="flex items-center gap-1 font-mono text-tiny text-slate-500">
              <FileDiff className="h-2.5 w-2.5" />
              {t("chat.turnChanges")}
            </div>
            <div className="mt-1 flex flex-wrap gap-1">
              {message.changedFiles.map((file) => (
                <button
                  key={`${file.path}-${file.status}`}
                  type="button"
                  onClick={() => {
                    if (message.agentRunId && onOpenRun) {
                      onOpenRun(message.agentRunId);
                    } else {
                      onOpenFile?.(file.path);
                    }
                  }}
                  disabled={message.agentRunId ? !onOpenRun : !onOpenFile}
                  title={
                    message.agentRunId
                      ? t("chat.openRunDiff")
                      : t("chat.openDiff")
                  }
                  className="inline-flex max-w-full items-center gap-1 rounded border border-line bg-ink-950/40 px-1.5 py-0.5 font-mono text-tiny transition hover:border-accent/30 disabled:cursor-default"
                >
                  <span className={cn("shrink-0", changedFileTone(file.status))}>
                    {file.status}
                  </span>
                  <span className="max-w-[220px] truncate text-slate-400">
                    {file.path}
                  </span>
                </button>
              ))}
            </div>
          </div>
        ) : null}
        {message.injection?.length ? (
          <div
            className="mt-1.5 flex items-start gap-1 text-micro leading-relaxed text-amber/90"
            title={message.injection.join(", ")}
          >
            <AlertTriangle className="mt-0.5 h-2.5 w-2.5 shrink-0" />
            <span>{t("chat.injection", { count: message.injection.length })}</span>
          </div>
        ) : null}
        {message.unverified?.length ? (
          <div
            className="mt-1.5 flex items-start gap-1 text-micro leading-relaxed text-amber/90"
            title={message.unverified.join(", ")}
          >
            <AlertTriangle className="mt-0.5 h-2.5 w-2.5 shrink-0" />
            <span>{t("chat.unverified", { count: message.unverified.length })}</span>
          </div>
        ) : null}
        {!message.streaming &&
        (message.citations?.length ||
          (showCodeWork && message.changedFiles?.length) ||
          message.elapsedMs) ? (
          <div className="mt-2 flex flex-wrap items-center gap-3 font-mono text-tiny text-slate-600">
            {message.citations?.length ? (
              <span className="flex items-center gap-1">
                <FileCode2 className="h-2.5 w-2.5" />
                {t("chat.turnRefs", { count: message.citations.length })}
              </span>
            ) : null}
            {showCodeWork && message.changedFiles?.length ? (
              <span className="flex items-center gap-1">
                <FileDiff className="h-2.5 w-2.5" />
                {t("chat.turnFiles", { count: message.changedFiles.length })}
              </span>
            ) : null}
            {message.elapsedMs ? (
              <span className="flex items-center gap-1">
                <Clock3 className="h-2.5 w-2.5" />
                {formatDuration(message.elapsedMs)}
              </span>
            ) : null}
          </div>
        ) : null}
        {onRegenerate ? (
          <button
            type="button"
            onClick={onRegenerate}
            className="mt-2 inline-flex items-center gap-1 rounded border border-line bg-white/[0.02] px-1.5 py-0.5 text-micro text-slate-500 transition hover:border-accent/30 hover:text-accent-soft"
          >
            <RefreshCw className="h-2.5 w-2.5" />
            {t("chat.regenerate")}
          </button>
        ) : null}
      </div>
    </div>
  );
}
