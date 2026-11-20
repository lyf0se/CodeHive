import { toast } from "sonner";
import { api } from "@/lib/api";
import { useMemo, useState } from "react";



import {

  AlertTriangle,
  Undo2,

  ArrowUpRight,

  Bot,

  Brain,

  CheckCircle2,

  ChevronRight,

  Clock3,

  FileCode2,

  FileDiff,

  Folder,

  Loader2,

  Pencil,

  RefreshCw,

  Search,

  Sparkles,

  Terminal,

  User,

  Workflow,

  Wrench,

} from "lucide-react";



import { StatusBadge } from "@/components/ui/Badge";

import { Markdown } from "@/components/ui/Markdown";

import { useI18n } from "@/i18n";

import type { ChatStep } from "@/lib/api";

import type { Citation } from "@/lib/types";

import { cn, formatDuration } from "@/lib/utils";

import { useUiPrefs } from "@/store/uiPrefs";

import {

  processTitle,

  summarizeSteps,

  type ProcessKind,

} from "./processSummary";

import type { UiMessage } from "./useChatSession";



function changedFileTone(status: string) {

  const code = status[0] ?? "M";

  if (status === "??" || code === "A") return "text-mint";

  if (code === "D") return "text-rose";

  if (code === "R" || code === "C") return "text-accent-soft";

  return "text-amber";

}



function extractStepPath(step: ChatStep): string | null {

  if (typeof step.args === "object" && step.args !== null) {

    const p =

      (step.args as Record<string, unknown>).path ||

      (step.args as Record<string, unknown>).file_path;

    if (typeof p === "string" && p) return p;

  }

  if (typeof step.args === "string" && step.args) {

    const match = /(?:path|file_path)=([^\s,]+)/.exec(step.args);

    if (match) return match[1];

  }

  return null;

}



function getToolIcon(tool: string) {

  if (tool.includes("dir") || tool.includes("tree")) {

    return <Folder className="h-3 w-3 shrink-0 text-amber/80" />;

  }

  if (tool.includes("file") || tool.includes("patch")) {

    return <FileCode2 className="h-3 w-3 shrink-0 text-accent/80" />;

  }

  if (tool.includes("search") || tool.includes("grep") || tool.includes("explore")) {

    return <Search className="h-3 w-3 shrink-0 text-sky-400/80" />;

  }

  if (tool.includes("subagent")) {
    return <Bot className="h-3 w-3 shrink-0 text-purple-400" />;
  }
  if (tool.includes("command") || tool.includes("shell") || tool.includes("test")) {
    return <Terminal className="h-3 w-3 shrink-0 text-emerald-400/80" />;
  }

  return <Wrench className="h-3 w-3 shrink-0 text-slate-400" />;

}



export function MessageRow({

  message,

  onCitation,

  onRegenerate,

  onEdit,

  onOpenFile,

  onOpenRun,

  onProceedPlan,

  hideTodos,
  workspaceId,
  conversationId,
  onRestoreCheckpoint,
  canApprovePlan = false,
}: {

  message: UiMessage;

  onCitation: (citation: Citation) => void;

  onRegenerate?: () => void;

  onEdit?: () => void;

  onOpenFile?: (path: string) => void;

  onOpenRun?: (runId: string) => void;

  onProceedPlan?: (planText: string) => void;

  hideTodos?: boolean;
  workspaceId?: string;
  conversationId?: string;
  onRestoreCheckpoint?: (checkpointId: string) => void;
  canApprovePlan?: boolean;
}) {

  const { t } = useI18n();

  const workSteps = useUiPrefs((state) => state.workSteps);

  const collapseTiming = useUiPrefs((state) => state.collapseTiming);

  const showCodeWork = useUiPrefs((state) => state.showCodeWork);

  const [userToggled, setUserToggled] = useState<Map<string, boolean>>(new Map());
  const [diffOpenSteps, setDiffOpenSteps] = useState<Set<string>>(new Set());
  const [restoringCheckpointId, setRestoringCheckpointId] = useState<string | null>(null);

  const toggleStepDiff = (stepId: string) => {
    setDiffOpenSteps((prev) => {
      const next = new Set(prev);
      if (next.has(stepId)) next.delete(stepId);
      else next.add(stepId);
      return next;
    });
  };

  const handleRestore = async (checkpointId: string) => {
    if (!workspaceId || !conversationId) {
      toast.error("无法回滚：缺少工作区或会话标识");
      return;
    }
    setRestoringCheckpointId(checkpointId);
    try {
      const res = await api.restoreCheckpoint(workspaceId, conversationId, checkpointId);
      const restoredFiles = res.restored ?? res.restored_files ?? [];
      toast.success("已恢复代码快照", {
        description: `成功回滚 ${restoredFiles.join(", ") || "文件"} 到该步骤`,
      });
      onRestoreCheckpoint?.(checkpointId);
    } catch (err) {
      toast.error("回滚快照失败", {
        description: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setRestoringCheckpointId(null);
    }
  };



  const kindLabels = useMemo<Record<ProcessKind, string>>(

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

    }),

    [t],

  );



  const kindRunningLabels = useMemo<Record<ProcessKind, string>>(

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

    }),

    [t],

  );



  const streaming = Boolean(message.streaming);

  const isPlanMessage = useMemo(() => {
    if (streaming || message.role !== "assistant" || !message.content.trim()) {
      return false;
    }
    if (canApprovePlan) return true;
    const lower = message.content.toLowerCase();
    if (
      message.content.includes("## 计划") ||
      message.content.includes("# 计划") ||
      message.content.includes("## 实施方案") ||
      message.content.includes("## 执行计划") ||
      message.content.includes("## 改造方案") ||
      message.content.includes("## 方案") ||
      message.content.includes("# 方案") ||
      lower.includes("implementation plan") ||
      lower.includes("## plan") ||
      lower.includes("# plan")
    ) {
      return true;
    }
    if (
      /^#{1,6}\s+(?:step\s*\d+|phase\s*\d+|阶段\s*\d+|第\s*[一二三四五六七八九十百千万\d]+\s*[步阶段])/im.test(
        message.content,
      )
    ) {
      return true;
    }
    const checkboxSteps = message.content.match(
      /^\s*(?:[-*+]|\d+[.)])\s+\[[ xX]\]\s+.+$/gm,
    );
    if (checkboxSteps && checkboxSteps.length >= 2) {
      return true;
    }
    return (
      /^\s*1[.)]\s+\S+/m.test(message.content) &&
      /^\s*2[.)]\s+\S+/m.test(message.content)
    );
  }, [canApprovePlan, message.content, message.role, streaming]);

  const canUndoTurn = Boolean(
    !streaming &&
      message.turnCheckpointId &&
      (message.changedFiles?.length ?? 0) > 0 &&
      workspaceId &&
      conversationId,
  );

  const undoTurnButton = canUndoTurn ? (
    <button
      type="button"
      disabled={restoringCheckpointId === message.turnCheckpointId}
      onClick={() => void handleRestore(message.turnCheckpointId!)}
      className="inline-flex items-center gap-1 rounded border border-rose-500/30 bg-rose-500/10 px-2 py-0.5 font-mono text-tiny text-rose-300 transition hover:bg-rose-500/20 disabled:opacity-50"
      title={t("chat.undoTurnChanges")}
    >
      <Undo2 className="h-2.5 w-2.5" />
      <span>
        {restoringCheckpointId === message.turnCheckpointId
          ? t("chat.undoTurnChangesRestoring")
          : t("chat.undoTurnChanges")}
      </span>
    </button>
  ) : null;



  // 结构化执行时间线：整合思考、工具调用与中间过渡

  const processData = useMemo(() => {

    const rawSteps = message.steps ?? [];

    const normalized: ChatStep[] = rawSteps.map((step) => {

      if (step.tool === "thinking" && !step.kind) {

        const text =

          typeof step.args === "object" && step.args !== null

            ? (step.args as Record<string, unknown>).text

            : step.summary ?? "";

        return {

          ...step,

          kind: "reasoning" as const,

          text: String(text || ""),

        };

      }

      return step;

    });



    const steps = [...normalized];

    if (message.reasoning) {

      const allStepReasoning = normalized

        .filter((s) => s.kind === "reasoning" || s.tool === "thinking")

        .map((s) => s.text || s.summary || "")

        .join("\n");

      if (!allStepReasoning.includes(message.reasoning.trim())) {

        const last = steps[steps.length - 1];

        if (last && (last.kind === "reasoning" || last.tool === "thinking")) {

          last.text = message.reasoning;

        } else {

          steps.push({

            id: "stream-reasoning",
            tool: "thinking",

            kind: "reasoning",

            text: message.reasoning,

            status: streaming ? "running" : "done",

          });

        }

      }

    }



    const thinkingSteps = steps.filter(

      (s) => s.kind === "reasoning" || s.tool === "thinking"

    );

    const toolSteps = steps.filter(

      (s) => s.tool && s.tool !== "thinking" && s.kind !== "reasoning" && s.kind !== "text"

    );

    const errorSteps = toolSteps.filter((s) => s.status === "error");

    const isInterrupted = !streaming && Boolean(message.failed || message.content?.includes("连接中断") || steps.some((s) => s.status === "running"));
    const isRunning = Boolean(streaming && (steps.some((s) => s.status === "running") || !message.content));



    return {

      steps,

      thinkingCount: thinkingSteps.length,

      toolCount: toolSteps.length,

      errorCount: errorSteps.length,

      isRunning,

      isInterrupted,
      hasProcess: steps.length > 0 || Boolean(message.reasoning),

    };

  }, [message.steps, message.reasoning, streaming]);



  const isProcessOpen = useMemo(() => {

    if (userToggled.has("unified-process")) {

      return userToggled.get("unified-process")!;

    }

    if (workSteps === "detailed") return true;

    if (workSteps === "concise") return false;

    // 回答生成完毕后默认折叠，保持最终方案文档的主体视觉

    if (!streaming && Boolean(message.content)) return false;

    // 正在生成时默认展开

    return streaming;

  }, [userToggled, workSteps, streaming, message.content]);



  const toggleProcess = () => {

    setUserToggled((prev) => {

      const next = new Map(prev);

      next.set("unified-process", !isProcessOpen);

      return next;

    });

  };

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



        {/* 统一思考与执行过程折叠卡片 */}
        {processData.hasProcess ? (
          <div
            className={cn(
              "mb-3 overflow-hidden rounded-xl border transition-all duration-200 shadow-sm",
              processData.isInterrupted
                ? "border-amber-500/40 bg-amber-500/[0.04]"
                : processData.errorCount > 0
                ? "border-rose-300 dark:border-rose-500/30 bg-rose-500/[0.04] dark:bg-rose-950/[0.12]"
                : processData.isRunning
                ? "border-accent/40 bg-accent/[0.03] dark:border-accent/30"
                : "border-line bg-ink-900/40 dark:bg-white/[0.02]",
            )}
          >
            <button
              type="button"
              onClick={toggleProcess}
              aria-expanded={isProcessOpen}
              aria-label={t("chat.toggleSteps")}
              className="flex w-full items-center gap-2 px-3 py-1.5 text-left font-mono text-tiny text-slate-600 dark:text-slate-300 transition hover:bg-black/[0.03] dark:hover:bg-white/[0.04]"
            >
              {processData.isRunning ? (
                <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-accent" />
              ) : processData.isInterrupted || processData.errorCount > 0 ? (
                <AlertTriangle className="h-3.5 w-3.5 shrink-0 text-amber-500 dark:text-amber-400" />
              ) : (
                <Brain className="h-3.5 w-3.5 shrink-0 text-violet-500 dark:text-violet-400" />
              )}
              <span className="shrink-0 font-medium tracking-wide">
                {processData.isRunning
                  ? processData.toolCount > 0
                    ? "正在思考与执行工具..."
                    : "正在思考..."
                  : processData.isInterrupted
                  ? `执行已中断 · 共 ${processData.toolCount} 个工具 (${processData.steps.length} 步)`
                  : processData.errorCount > 0
                  ? `执行过程 · ${processData.toolCount} 个工具 (${processData.errorCount} 个失败)`
                  : processData.toolCount > 0
                  ? `思考与执行过程 · ${processData.toolCount} 个工具 (${processData.steps.length} 步)`
                  : t("chat.thinking")}
              </span>
              <span className="flex-1" />
              <ChevronRight
                className={cn(
                  "h-3.5 w-3.5 shrink-0 text-slate-400 dark:text-slate-500 transition-transform duration-200",
                  isProcessOpen && "rotate-90",
                )}
              />
            </button>

            {isProcessOpen ? (
              <div className="space-y-2 border-t border-line bg-ink-900/30 dark:bg-black/30 px-3 py-2.5">
                {processData.steps.map((step, idx) => {
                  if (step.kind === "reasoning" || step.tool === "thinking") {
                    const isLastStep = idx === processData.steps.length - 1;
                    const isStepStreaming = processData.isRunning && isLastStep;
                    return (
                      <div
                        key={step.id || `reasoning-${idx}`}
                        className="rounded-lg border border-violet-200 dark:border-violet-500/25 bg-violet-500/[0.05] dark:bg-violet-950/[0.25] p-2.5 shadow-sm"
                      >
                        <div className="mb-1.5 flex items-center gap-1.5 font-mono text-tiny font-semibold text-violet-600 dark:text-violet-400">
                          <Brain className="h-3 w-3 shrink-0" />
                          <span>{t("chat.thinking")}</span>
                          {isStepStreaming ? (
                            <span className="ml-1 inline-flex items-center gap-1 text-micro text-violet-600 dark:text-violet-400">
                              <span className="h-1.5 w-1.5 animate-ping rounded-full bg-violet-500" />
                              思考流式推进中
                            </span>
                          ) : null}
                        </div>
                        <div className="max-h-60 overflow-y-auto whitespace-pre-wrap font-mono text-micro leading-relaxed text-slate-700 dark:text-slate-200 selection:bg-violet-200 dark:selection:bg-violet-900/40">
                          {step.text || step.summary}
                          {isStepStreaming ? (
                            <span className="ml-0.5 inline-block h-3.5 w-1.5 animate-pulse bg-violet-500 align-middle" />
                          ) : null}
                        </div>
                      </div>
                    );
                  }

                  if (step.kind === "text") {
                    return (
                      <div
                        key={step.id || `note-${idx}`}
                        className="flex items-start gap-1.5 rounded-lg border border-line bg-ink-950 dark:bg-white/[0.04] px-2.5 py-1.5 font-mono text-micro text-slate-700 dark:text-slate-200 shadow-sm"
                      >
                        <span className="shrink-0 font-bold text-accent">⚡</span>
                        <span className="leading-relaxed font-medium">{step.text}</span>
                      </div>
                    );
                  }

                  // 工具调用
                  const stepPath = extractStepPath(step);
                  const isError = step.status === "error" || (!streaming && step.status === "running");
                  const isRunning = Boolean(streaming && step.status === "running");

                  return (
                    <div
                      key={step.id || `tool-${idx}`}
                      className={cn(
                        "rounded-lg border p-2 text-micro transition shadow-sm",
                        isError
                          ? "border-rose-300 dark:border-rose-500/30 bg-rose-500/[0.08] dark:bg-rose-500/[0.05]"
                          : "border-line bg-ink-950 dark:bg-white/[0.03] hover:border-line-strong",
                      )}
                    >
                      <div className="flex items-center gap-1.5">
                        <span
                          className={cn(
                            "shrink-0",
                            isRunning
                              ? "text-accent"
                              : isError
                                ? "text-rose-500 dark:text-rose-400"
                                : "text-emerald-600 dark:text-emerald-400",
                          )}
                        >
                          {isRunning ? (
                            <Loader2 className="h-3 w-3 animate-spin" />
                          ) : isError ? (
                            <AlertTriangle className="h-3 w-3" />
                          ) : (
                            <CheckCircle2 className="h-3 w-3" />
                          )}
                        </span>

                        <div className="flex items-center gap-1 font-mono text-tiny">
                          {getToolIcon(step.tool)}
                          <span
                            className={cn(
                              "font-semibold",
                              isError ? "text-rose-600 dark:text-rose-300" : "text-slate-900 dark:text-slate-100",
                            )}
                          >
                            {step.tool}
                          </span>
                          {step.agent_type ? (
                            <span
                              className={cn(
                                "rounded px-1.5 py-0.5 font-mono text-tiny font-medium",
                                step.agent_type === "locator"
                                  ? "border border-sky-500/25 bg-sky-500/10 text-sky-400"
                                  : step.agent_type === "verifier"
                                  ? "border border-amber-500/25 bg-amber-500/10 text-amber-400"
                                  : "border border-purple-500/25 bg-purple-500/10 text-purple-400",
                              )}
                            >
                              {step.agent_type === "locator"
                                ? "Locator 定位"
                                : step.agent_type === "verifier"
                                ? "Verifier 检验"
                                : "Explorer 探索"}
                            </span>
                          ) : null}
                          {step.metrics?.compression_ratio ? (
                            <span className="rounded border border-mint/25 bg-mint/10 px-1.5 py-0.5 font-mono text-tiny text-mint">
                              ⚡ {step.metrics.compression_ratio} 压缩
                            </span>
                          ) : null}
                          {step.tool === "run_tests" ? (
                            <span className="rounded border border-emerald-500/25 bg-emerald-500/10 px-1.5 py-0.5 font-mono text-tiny text-emerald-400">
                              🧪 沙箱测试
                            </span>
                          ) : null}
                          {step.tool === "apply_patch" ? (
                            <span className="rounded border border-accent/25 bg-accent/10 px-1.5 py-0.5 font-mono text-tiny text-accent-soft">
                              ⚡ 补丁落盘
                            </span>
                          ) : null}
                          {step.tool === "edit_file" ? (
                            <span className="rounded border border-indigo-500/25 bg-indigo-500/10 px-1.5 py-0.5 font-mono text-tiny text-indigo-400">
                              ✏️ 精确编辑
                            </span>
                          ) : null}
                          {step.tool === "write_file" ? (
                            <span className="rounded border border-blue-500/25 bg-blue-500/10 px-1.5 py-0.5 font-mono text-tiny text-blue-400">
                              📝 全量写入
                            </span>
                          ) : null}
                          {step.tool === "run_command" ? (
                            <span className="rounded border border-emerald-500/25 bg-emerald-500/10 px-1.5 py-0.5 font-mono text-tiny text-emerald-400">
                              ⌨️ 终端指令
                            </span>
                          ) : null}
                          {step.enforcement ? (
                            <span className="rounded border border-line bg-ink-900 px-1 py-0.5 font-mono text-micro text-slate-400">
                              {step.enforcement === "docker" ? "🐳 Docker" : "⚡ Host"}
                            </span>
                          ) : null}
                          {typeof step.duration_s === "number" ? (
                            <span className="font-mono text-micro text-slate-500">
                              {step.duration_s.toFixed(2)}s
                            </span>
                          ) : null}
                        </div>

                        {stepPath && onOpenFile ? (
                          <button
                            type="button"
                            onClick={() => onOpenFile(stepPath)}
                            title={stepPath}
                            className="inline-flex max-w-[200px] truncate rounded border border-line bg-ink-900 px-1 py-0.5 font-mono text-micro text-slate-700 dark:text-slate-300 transition hover:border-accent/40 hover:text-accent-soft"
                          >
                            {stepPath}
                          </button>
                        ) : null}

                        {step.summary ? (
                          <span
                            className={cn(
                              "ml-auto max-w-[240px] truncate text-right font-mono text-tiny",
                              isError
                                ? "font-medium text-rose-600 dark:text-rose-400"
                                : "text-slate-500 dark:text-slate-400",
                            )}
                            title={step.summary}
                          >
                            {step.summary}
                          </span>
                        ) : null}
                      </div>

                      {typeof step.args === "string" && step.args && !stepPath ? (
                        <div
                          className="mt-1 truncate font-mono text-tiny text-slate-600 dark:text-slate-400"
                          title={step.args}
                        >
                          {step.args}
                        </div>
                      ) : null}

                      {/* AST 实时诊断徽标 */}
                      {step.diagnostics && step.diagnostics.length > 0 ? (
                        <div className="mt-1.5 flex items-center gap-1.5 rounded border border-amber-500/25 bg-amber-500/10 px-2 py-1 font-mono text-micro text-amber-300">
                          <AlertTriangle className="h-3 w-3 shrink-0 text-amber-400" />
                          <span>
                            AST 捕获 {step.diagnostics.length} 处语法问题: {step.diagnostics[0]?.message} (行 {step.diagnostics[0]?.line})
                          </span>
                        </div>
                      ) : null}

                      {/* 时光机快照回滚与 Diff 折叠控制栏 */}
                      {(step.diff || step.checkpoint_id) ? (
                        <div className="mt-1.5 flex items-center gap-2">
                          {step.diff ? (
                            <button
                              type="button"
                              onClick={() => toggleStepDiff(step.id)}
                              className="inline-flex items-center gap-1 rounded border border-line bg-ink-900 px-1.5 py-0.5 font-mono text-micro text-slate-300 hover:border-accent/40 hover:text-accent-soft transition"
                            >
                              <FileDiff className="h-3 w-3 text-accent-soft" />
                              <span>{diffOpenSteps.has(step.id) ? "收起改动" : "查看内联改动"}</span>
                            </button>
                          ) : null}

                          {step.checkpoint_id && workspaceId && conversationId ? (
                            <button
                              type="button"
                              disabled={restoringCheckpointId === step.checkpoint_id}
                              onClick={() => void handleRestore(step.checkpoint_id!)}
                              className="inline-flex items-center gap-1 rounded border border-accent/30 bg-accent/10 px-1.5 py-0.5 font-mono text-micro text-accent-soft hover:bg-accent/20 transition disabled:opacity-50"
                              title="一键将工作区文件回滚至该步骤执行前的快照"
                            >
                              <Undo2 className="h-2.5 w-2.5" />
                              <span>{restoringCheckpointId === step.checkpoint_id ? "回滚中..." : "↩ 回滚至此步"}</span>
                            </button>
                          ) : null}
                        </div>
                      ) : null}

                      {/* 内联 Diff 展开抽屉 */}
                      {step.diff && diffOpenSteps.has(step.id) ? (
                        <div className="mt-2 max-h-60 overflow-auto rounded-md border border-line bg-ink-950/95 p-2 font-mono text-tiny">
                          {step.diff.split("\n").map((line, idx) => {
                            const isAdd = line.startsWith("+") && !line.startsWith("+++");
                            const isDel = line.startsWith("-") && !line.startsWith("---");
                            const isHunk = line.startsWith("@@");
                            return (
                              <div
                                key={idx}
                                className={cn(
                                  "px-1 py-0.5 leading-tight",
                                  isAdd && "bg-emerald-500/15 text-emerald-300",
                                  isDel && "bg-rose-500/15 text-rose-300",
                                  isHunk && "bg-sky-500/15 font-semibold text-sky-300",
                                  !isAdd && !isDel && !isHunk && "text-slate-400"
                                )}
                              >
                                {line || " "}
                              </div>
                            );
                          })}
                        </div>
                      ) : null}
                    </div>
                  );
                })}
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

          <>

            <Markdown

              content={message.content}

              streaming={message.streaming}

              className={cn(

                "chat-body",

                message.failed ? "text-rose" : "text-slate-300",

              )}

            />

            {isPlanMessage && onProceedPlan ? (

              <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-accent/30 bg-accent/[0.08] p-3 shadow-sm">

                <div className="min-w-0 flex-1">

                  <div className="font-medium text-slate-100 text-[13px] flex items-center gap-1.5">

                    <Sparkles className="h-4 w-4 text-accent shrink-0" />

                    <span>{t("chat.planProceedHint")}</span>

                  </div>

                </div>

                <button

                  type="button"

                  onClick={() => onProceedPlan(message.content)}

                  className="inline-flex items-center gap-1.5 rounded-lg bg-accent px-3 py-1.5 text-xs font-semibold text-ink-950 transition hover:bg-accent-soft active:scale-[0.98]"

                >

                  <ArrowUpRight className="h-3.5 w-3.5" />

                  {t("chat.planProceed")}

                </button>

              </div>

            ) : null}

          </>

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

            <div className="flex flex-wrap items-center justify-between gap-2">

              <div className="flex items-center gap-1 font-mono text-tiny text-slate-500">

                <FileDiff className="h-2.5 w-2.5" />

                {t("chat.turnChanges")}

              </div>

              {undoTurnButton}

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

        ) : undoTurnButton ? (

          <div className="mt-2 flex items-center">{undoTurnButton}</div>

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

