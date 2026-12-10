import { memo, useEffect, useMemo, useRef, useState } from "react";
import { toast } from "sonner";
import { api, chatAttachmentSrc } from "@/lib/api";
import { useSmoothText } from "@/lib/useSmoothText";

import {
  AlertTriangle,
  ArrowUpRight,
  Bot,
  Brain,
  Check,
  ChevronDown,
  ChevronRight,
  Clock3,
  Copy,
  Crosshair,
  Database,
  FileCode2,
  FileDiff,
  Files,
  FlaskConical,
  Folder,
  Globe,
  ListTodo,
  Loader2,
  Pencil,
  Redo2,
  RefreshCw,
  Search,
  ShieldCheck,
  Sparkles,
  Terminal,
  Undo2,
  Workflow,
  Wrench,
  X,
} from "lucide-react";



import { StatusBadge } from "@/components/ui/Badge";

import { Markdown } from "@/components/ui/Markdown";

import { useI18n } from "@/i18n";

import type { ChatStep } from "@/lib/api";

import type { Citation } from "@/lib/types";

import { cn, formatDuration } from "@/lib/utils";

import { useUiPrefs } from "@/store/uiPrefs";

import { TurnReviewModal, type TurnReviewRestoreEvent } from "./TurnReviewModal";
import type { UiMessage } from "./useChatSession";



function changedFileTone(status: string) {
  const code = status[0] ?? "M";
  if (status === "??" || code === "A") return "text-mint";
  if (code === "D") return "text-rose";
  if (code === "R" || code === "C") return "text-accent-soft";
  return "text-amber";
}

function splitDisplayPath(filePath: string): { name: string; dir: string } {
  const norm = filePath.replace(/\\/g, "/");
  const idx = norm.lastIndexOf("/");
  if (idx < 0) return { name: norm, dir: "" };
  return { name: norm.slice(idx + 1), dir: norm.slice(0, idx) };
}

function fileExtensionTone(filePath: string, status: string): string {
  if ((status[0] ?? "M") === "D") return "text-rose";
  const lower = filePath.toLowerCase();
  if (lower.endsWith(".py")) return "text-mint";
  if (/\.(tsx?|jsx?|mjs|cjs)$/.test(lower)) return "text-accent";
  if (/\.(html?|svg|css|scss)$/.test(lower)) return "text-amber";
  return "text-slate-400";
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
  if (tool.includes("todo")) {
    return <ListTodo className="h-3 w-3 shrink-0 text-accent/80" />;
  }
  if (tool.includes("memory") || tool === "remember") {
    return <Database className="h-3 w-3 shrink-0 text-violet/80" />;
  }
  if (tool.startsWith("lsp_")) {
    return <Crosshair className="h-3 w-3 shrink-0 text-accent/80" />;
  }
  if (tool === "web_fetch") {
    return <Globe className="h-3 w-3 shrink-0 text-cyan-400/80" />;
  }
  if (tool === "glob") {
    return <Files className="h-3 w-3 shrink-0 text-amber/80" />;
  }
  if (tool.includes("test")) {
    return <FlaskConical className="h-3 w-3 shrink-0 text-mint/80" />;
  }
  if (tool.includes("dir") || tool.includes("tree")) {
    return <Folder className="h-3 w-3 shrink-0 text-amber/80" />;
  }
  if (tool.includes("file") || tool.includes("patch")) {
    return <FileCode2 className="h-3 w-3 shrink-0 text-accent/80" />;
  }
  if (tool.includes("search") || tool.includes("grep") || tool.includes("explore")) {
    return <Search className="h-3 w-3 shrink-0 text-accent/80" />;
  }
  if (tool.includes("subagent")) {
    return <Bot className="h-3 w-3 shrink-0 text-violet" />;
  }
  if (tool === "bash" || tool.includes("command") || tool.includes("shell")) {
    return <Terminal className="h-3 w-3 shrink-0 text-mint/80" />;
  }
  return <Wrench className="h-3 w-3 shrink-0 text-slate-400" />;
}

function getToolRoleTag(tool: string, isDocker = false): { label: string; className: string } | null {
  if (tool === "run_tests") {
    return {
      label: isDocker ? "沙箱测试" : "本地测试",
      className: "border-mint/20 bg-mint/10 text-mint",
    };
  }
  if (tool === "apply_patch") {
    return {
      label: "补丁落盘",
      className: "border-accent/20 bg-accent/10 text-accent-soft",
    };
  }
  if (tool === "edit_file") {
    return {
      label: "精确编辑",
      className: "border-violet/20 bg-violet/10 text-violet",
    };
  }
  if (tool === "write_file") {
    return {
      label: "全量写入",
      className: "border-accent/20 bg-accent/10 text-accent",
    };
  }
  if (tool === "bash" || tool === "run_command" || tool === "pwsh") {
    return {
      label: "终端指令",
      className: "border-mint/20 bg-mint/10 text-mint",
    };
  }
  if (tool === "web_fetch") {
    return {
      label: "网页抓取",
      className: "border-cyan-500/20 bg-cyan-500/10 text-cyan-400",
    };
  }
  if (tool === "lsp_definition" || tool === "lsp_references") {
    return {
      label: "符号跳转",
      className: "border-accent/20 bg-accent/10 text-accent",
    };
  }
  return null;
}

const LiveTimer = memo(function LiveTimer({
  active,
  className,
}: {
  active: boolean;
  className?: string;
}) {
  const startRef = useRef<number | null>(null);
  const [elapsedMs, setElapsedMs] = useState(0);

  useEffect(() => {
    if (!active) {
      startRef.current = null;
      setElapsedMs(0);
      return;
    }
    if (startRef.current === null) {
      startRef.current = performance.now();
    }
    const timer = window.setInterval(() => {
      if (startRef.current !== null) {
        setElapsedMs(Math.round(performance.now() - startRef.current));
      }
    }, 150);
    return () => window.clearInterval(timer);
  }, [active]);

  if (!active || elapsedMs <= 0) return null;
  return <span className={className}>{formatDuration(elapsedMs)}</span>;
});

function formatCompactDuration(seconds?: number): string {
  if (typeof seconds !== "number" || !Number.isFinite(seconds) || seconds <= 0) return "";
  if (seconds < 60) {
    return seconds >= 10 ? `${Math.round(seconds)}s` : `${seconds.toFixed(seconds < 1 ? 2 : 1)}s`;
  }
  const mins = Math.floor(seconds / 60);
  const secs = Math.round(seconds % 60);
  return `${mins}m ${secs}s`;
}

function summarizeStepCompactTarget(step: ChatStep, stepPath: string | null): string {
  if (typeof step.args === "string" && step.args.trim()) {
    const cleaned = step.args.trim();
    const cmdMatch = /(?:^|,\s*)command=([^,]+)/.exec(cleaned);
    if (cmdMatch && cmdMatch[1]) return cmdMatch[1].trim();
    const qMatch = /(?:^|,\s*)query=([^,]+)/.exec(cleaned);
    if (qMatch && qMatch[1]) return qMatch[1].trim();
    const urlMatch = /(?:^|,\s*)url=([^,]+)/.exec(cleaned);
    if (urlMatch && urlMatch[1]) return urlMatch[1].trim();
    if (!stepPath) return cleaned;
  }
  if (stepPath) return stepPath;
  if (typeof step.args === "object" && step.args !== null) {
    const raw = JSON.stringify(step.args);
    if (raw !== "{}") return raw;
  }
  return step.summary ?? "";
}

const ThinkingStepRow = memo(function ThinkingStepRow({
  text,
  durationS,
  streaming,
  expanded,
  onToggle,
}: {
  text: string;
  durationS?: number;
  streaming: boolean;
  expanded: boolean;
  onToggle: () => void;
}) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const smoothText = useSmoothText(text, streaming);
  const durLabel = formatCompactDuration(durationS);

  useEffect(() => {
    if (!streaming || !expanded || !scrollRef.current) return;
    scrollRef.current.scrollTop = scrollRef.current.scrollHeight;
  }, [smoothText, streaming, expanded]);

  return (
    <div className="my-0.5">
      <button
        type="button"
        onClick={onToggle}
        aria-expanded={expanded}
        className="group/think inline-flex max-w-full items-center gap-1.5 rounded-md px-1 py-0.5 text-left text-meta text-slate-500 transition-colors hover:bg-[var(--surface-hover)] hover:text-slate-300"
      >
        <Brain
          className={cn(
            "h-3.5 w-3.5 shrink-0",
            streaming ? "animate-pulse text-violet" : "text-slate-500 group-hover/think:text-violet",
          )}
        />
        <span className="font-normal">
          {streaming
            ? "正在思考..."
            : durLabel
              ? `思考了 ${durLabel}`
              : "思考过程"}
        </span>
        <ChevronRight
          className={cn(
            "h-3 w-3 shrink-0 text-slate-600 transition-transform duration-150 group-hover/think:text-slate-400",
            expanded && "rotate-90",
          )}
        />
      </button>

      {expanded && smoothText ? (
        <div
          ref={scrollRef}
          className="mt-1 ml-1.5 max-h-56 overflow-y-auto border-l border-violet/25 pl-2.5 whitespace-pre-wrap font-mono text-micro leading-relaxed text-slate-400 selection:bg-violet/25"
        >
          {smoothText}
          {streaming ? (
            <span className="ml-0.5 inline-block h-3 w-0.5 animate-pulse rounded-full bg-violet align-middle" />
          ) : null}
        </div>
      ) : null}
    </div>
  );
});



export const MessageRow = memo(function MessageRow({

  message,

  onCitation,

  onRegenerate,

  onEdit,

  onRewind,

  onOpenFile,

  onPreviewFile,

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

  onRewind?: () => void;

  onOpenFile?: (path: string) => void;

  onPreviewFile?: (path: string) => void;

  onOpenRun?: (runId: string) => void;

  onProceedPlan?: (planText: string) => void;

  hideTodos?: boolean;
  workspaceId?: string;
  conversationId?: string;
  onRestoreCheckpoint?: (checkpointId: string) => void;
  canApprovePlan?: boolean;
}) {

  const { t, locale } = useI18n();
  const [userCopied, setUserCopied] = useState(false);

  const workSteps = useUiPrefs((state) => state.workSteps);

  const collapseTiming = useUiPrefs((state) => state.collapseTiming);

  const showCodeWork = useUiPrefs((state) => state.showCodeWork);

  const [userToggled, setUserToggled] = useState<Map<string, boolean>>(new Map());
  const [diffOpenSteps, setDiffOpenSteps] = useState<Set<string>>(new Set());
  const [changesOpen, setChangesOpen] = useState(true);
  const [restoringCheckpointId, setRestoringCheckpointId] = useState<string | null>(null);
  const [confirmingUndo, setConfirmingUndo] = useState(false);
  const [turnUndone, setTurnUndone] = useState(false);
  const [redoCheckpointId, setRedoCheckpointId] = useState<string | null>(null);
  const [reviewOpen, setReviewOpen] = useState(false);
  const [reviewInitialPath, setReviewInitialPath] = useState<string | undefined>(undefined);

  useEffect(() => {
    if (!confirmingUndo) return;
    const timer = window.setTimeout(() => setConfirmingUndo(false), 6000);
    return () => window.clearTimeout(timer);
  }, [confirmingUndo]);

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
      setConfirmingUndo(false);
      setTurnUndone(true);
      setRedoCheckpointId(res.redo_checkpoint_id ?? null);
      onRestoreCheckpoint?.(checkpointId);
    } catch (err) {
      toast.error("回滚快照失败", {
        description: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setRestoringCheckpointId(null);
    }
  };

  const handleRedoTurn = async () => {
    if (!workspaceId || !conversationId || !redoCheckpointId) return;
    setRestoringCheckpointId(redoCheckpointId);
    try {
      const res = await api.restoreCheckpoint(workspaceId, conversationId, redoCheckpointId);
      const restoredFiles = res.restored ?? res.restored_files ?? [];
      toast.success("已恢复本轮改动", {
        description: `已重新应用 ${restoredFiles.join(", ") || "文件"}`,
      });
      setTurnUndone(false);
      setRedoCheckpointId(null);
      onRestoreCheckpoint?.(redoCheckpointId);
    } catch (err) {
      toast.error("恢复改动失败", {
        description: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setRestoringCheckpointId(null);
    }
  };

  const handleModalAfterRestore = (event: TurnReviewRestoreEvent) => {
    if (event.kind === "undo-all") {
      setConfirmingUndo(false);
      setTurnUndone(true);
      setRedoCheckpointId(event.redoCheckpointId);
    } else if (event.kind === "undo-file") {
      setRedoCheckpointId(event.redoCheckpointId);
    } else if (event.kind === "redo") {
      setTurnUndone(false);
      setRedoCheckpointId(null);
    }
    if (resolvedTurnCheckpointId) {
      onRestoreCheckpoint?.(resolvedTurnCheckpointId);
    }
  };

  const streaming = Boolean(message.streaming);

  const isPlanMessage = Boolean(
    !streaming &&
      message.role === "assistant" &&
      message.content.trim() &&
      canApprovePlan,
  );

  const resolvedTurnCheckpointId =
    message.turnCheckpointId ||
    [...(message.steps ?? [])]
      .reverse()
      .find((step) => typeof step.checkpoint_id === "string" && step.checkpoint_id)
      ?.checkpoint_id;

  const canUndoTurn = Boolean(
    !streaming &&
      resolvedTurnCheckpointId &&
      (message.changedFiles?.length ?? 0) > 0 &&
      workspaceId &&
      conversationId,
  );

  const canCheckpointReview = Boolean(
    !streaming &&
      !message.agentRunId &&
      resolvedTurnCheckpointId &&
      workspaceId &&
      conversationId,
  );

  const undoTurnButton = canUndoTurn ? (
    turnUndone ? (
      <div className="inline-flex items-center gap-1.5">
        <span className="inline-flex items-center gap-1 rounded border border-mint/35 bg-mint/10 px-2 py-0.5 font-mono text-micro text-mint">
          <Check className="h-2.5 w-2.5" />
          <span>{t("chat.undoTurnDone")}</span>
        </span>
        {redoCheckpointId ? (
          <button
            type="button"
            disabled={restoringCheckpointId === redoCheckpointId}
            onClick={() => void handleRedoTurn()}
            className="inline-flex cursor-pointer items-center gap-1 rounded border border-accent/35 bg-accent/10 px-2 py-0.5 font-mono text-micro text-accent-soft transition-colors hover:bg-accent/20 disabled:opacity-50"
            title={t("chat.redoTurnChanges")}
          >
            <Redo2 className="h-2.5 w-2.5" />
            <span>
              {restoringCheckpointId === redoCheckpointId
                ? t("chat.redoTurnChangesRestoring")
                : t("chat.redoTurnChanges")}
            </span>
          </button>
        ) : null}
      </div>
    ) : confirmingUndo ? (
      <div className="inline-flex items-center gap-1">
        <button
          type="button"
          disabled={restoringCheckpointId === resolvedTurnCheckpointId}
          onClick={() => void handleRestore(resolvedTurnCheckpointId!)}
          className="inline-flex cursor-pointer items-center gap-1 rounded border border-rose/55 bg-rose/20 px-2 py-0.5 font-mono text-micro font-medium text-rose transition-colors hover:bg-rose/30 disabled:opacity-50"
          title={t("chat.undoTurnConfirm")}
        >
          <Undo2 className="h-2.5 w-2.5" />
          <span>
            {restoringCheckpointId === resolvedTurnCheckpointId
              ? t("chat.undoTurnChangesRestoring")
              : t("chat.undoTurnConfirm")}
          </span>
        </button>
        <button
          type="button"
          disabled={restoringCheckpointId === resolvedTurnCheckpointId}
          onClick={() => setConfirmingUndo(false)}
          className="inline-flex cursor-pointer items-center rounded border border-line bg-[var(--surface-raised)] px-1.5 py-0.5 font-mono text-micro text-slate-300 transition-colors hover:bg-[var(--surface-hover)] disabled:opacity-50"
        >
          {t("chat.undoTurnCancel")}
        </button>
      </div>
    ) : (
      <button
        type="button"
        disabled={restoringCheckpointId === resolvedTurnCheckpointId}
        onClick={() => setConfirmingUndo(true)}
        className="inline-flex cursor-pointer items-center gap-1 rounded border border-rose/35 bg-rose/10 px-2 py-0.5 font-mono text-micro text-rose transition-colors hover:bg-rose/20 disabled:opacity-50"
        title={t("chat.undoTurnChanges")}
      >
        <Undo2 className="h-2.5 w-2.5" />
        <span>{t("chat.undoTurnChanges")}</span>
      </button>
    )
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

          steps[steps.length - 1] = { ...last, text: message.reasoning };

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
    const activeStep = [...steps].reverse().find((s) => s.status === "running");

    const hasInterruptedStep = steps.some(
      (s) =>
        s.status === "running" ||
        (s.status === "error" &&
          (s.kind === "reasoning" || s.tool === "thinking" || !message.content.trim())),
    );
    const isInterrupted =
      !streaming &&
      Boolean(message.failed || message.content?.includes("连接中断") || hasInterruptedStep);
    const isRunning = Boolean(streaming && (steps.some((s) => s.status === "running") || !message.content));

    return {
      steps,
      thinkingCount: thinkingSteps.length,
      toolCount: toolSteps.length,
      errorCount: errorSteps.length,
      activeStep,
      isRunning,
      isInterrupted,
      hasProcess: steps.length > 0 || Boolean(message.reasoning),
    };

  }, [message.content, message.failed, message.reasoning, message.steps, streaming]);



  const isProcessOpen = useMemo(() => {

    if (userToggled.has("unified-process")) {

      return userToggled.get("unified-process")!;

    }

    if (workSteps === "detailed") return true;

    if (workSteps === "concise") return false;

    if (!streaming && Boolean(message.content) && collapseTiming === "manual") {

      return true;

    }

    // 回答生成完毕后默认折叠，保持最终方案文档的主体视觉

    if (!streaming && Boolean(message.content)) return false;

    // 正在生成时默认展开

    return streaming;

  }, [userToggled, workSteps, collapseTiming, streaming, message.content]);



  const toggleProcess = () => {

    setUserToggled((prev) => {

      const next = new Map(prev);

      next.set("unified-process", !isProcessOpen);

      return next;

    });

  };

  const [previewImg, setPreviewImg] = useState<{ src: string; name: string } | null>(null);

  useEffect(() => {
    if (!previewImg) return;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setPreviewImg(null);
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [previewImg]);

  if (message.role === "user") {
    const hasAttachments = Boolean(message.attachments && message.attachments.length > 0);
    const hasContent = Boolean(message.content);
    const timeLabel = (() => {
      if (!message.createdAt) return null;
      const ms = Date.parse(message.createdAt);
      if (!Number.isFinite(ms)) return null;
      const diffMin = Math.max(0, Math.floor((Date.now() - ms) / 60_000));
      if (diffMin < 1) return locale === "zh" ? "刚刚" : "Just now";
      if (diffMin < 60) return locale === "zh" ? `${diffMin} 分钟前` : `${diffMin}m ago`;
      const diffHour = Math.floor(diffMin / 60);
      if (diffHour < 24) return locale === "zh" ? `${diffHour} 小时前` : `${diffHour}h ago`;
      const diffDay = Math.floor(diffHour / 24);
      return locale === "zh" ? `${diffDay} 天前` : `${diffDay}d ago`;
    })();
    const showActionBar = Boolean(timeLabel || hasContent || onRewind || onEdit);

    return (
      <div className="group flex flex-col items-end gap-1.5" data-testid="user-message">
        {hasAttachments ? (
          <div className="flex w-full items-center justify-end gap-1.5">
            <div className="flex max-w-[85%] flex-wrap items-center justify-end gap-2">
              {message.attachments!.map((att) => {
                const imgSrc = att.preview_url || chatAttachmentSrc(att.url);
                return (
                  <button
                    key={att.id}
                    type="button"
                    data-testid="message-attachment-img-btn"
                    onClick={() => setPreviewImg({ src: imgSrc, name: att.name })}
                    className="group/img relative overflow-hidden rounded-xl border border-line/80 bg-[var(--surface-raised)] shadow-[0_1px_3px_rgba(15,23,42,0.06)] transition-colors hover:border-accent/50"
                    title={att.name}
                  >
                    <img
                      data-testid="message-attachment-img"
                      src={imgSrc}
                      alt={att.name}
                      className="block max-h-36 max-w-[180px] object-cover transition-colors group-hover/img:scale-[1.02]"
                    />
                  </button>
                );
              })}
            </div>
          </div>
        ) : null}

        {hasContent ? (
          <div className="flex w-full items-center justify-end">
            {/*
              用户气泡：琥珀调的实底气泡，与助手回复（无气泡的正文）形成明确的主客体区分。
              圆角用不对称处理 —— 右上角收紧，像对话气泡的「尖角」朝向自己。
            */}
            <div
              data-testid="user-message-bubble"
              className="max-w-[85%] rounded-2xl rounded-tr-md border border-accent/20 bg-[var(--surface-selected)] px-4 py-2.5 text-left"
            >
              <div className="whitespace-pre-wrap break-words text-ui leading-relaxed text-slate-100">
                {message.content}
              </div>
            </div>
          </div>
        ) : null}

        {showActionBar ? (
          <div
            data-testid="user-message-actions"
            className="flex items-center justify-end gap-1.5 pr-1 text-micro text-slate-500"
          >
            {message.interjectStatus === "pending" ? (
              <span
                data-testid="user-interject-status"
                className="inline-flex items-center gap-1 rounded-full border border-amber/35 bg-amber/10 px-2 py-0.5 text-[11px] font-medium text-amber"
              >
                <Clock3 className="h-2.5 w-2.5" />
                <span>{t("chat.interjectStatusPending")}</span>
              </span>
            ) : message.interjectStatus === "applied" ? (
              <span
                data-testid="user-interject-status"
                className="inline-flex items-center gap-1 rounded-full border border-mint/35 bg-mint/10 px-2 py-0.5 text-[11px] font-medium text-mint"
              >
                <Check className="h-2.5 w-2.5" />
                <span>{t("chat.interjectStatusApplied")}</span>
              </span>
            ) : null}
            {timeLabel ? (
              <span title={message.createdAt} className="select-none tabular-nums">
                {timeLabel}
              </span>
            ) : null}
            {hasContent ? (
              <button
                type="button"
                onClick={() => {
                  void navigator.clipboard?.writeText(message.content).then(() => {
                    setUserCopied(true);
                    window.setTimeout(() => setUserCopied(false), 1500);
                  });
                }}
                title={userCopied ? t("chat.copiedMessage") : t("chat.copyMessage")}
                aria-label={t("chat.copyMessage")}
                className="inline-flex h-5 w-5 cursor-pointer items-center justify-center rounded text-slate-500 transition-colors hover:bg-[var(--surface-active)] hover:text-slate-100"
              >
                {userCopied ? (
                  <Check className="h-3 w-3 text-mint" />
                ) : (
                  <Copy className="h-3 w-3" />
                )}
              </button>
            ) : null}
            {onRewind ? (
              <button
                type="button"
                onClick={onRewind}
                title={t("chat.rewindToHere")}
                aria-label={t("chat.rewindToHere")}
                className="inline-flex h-5 w-5 cursor-pointer items-center justify-center rounded text-slate-500 transition-colors hover:bg-[var(--surface-active)] hover:text-slate-100"
              >
                <Undo2 className="h-3 w-3" />
              </button>
            ) : null}
            {onEdit ? (
              <button
                type="button"
                onClick={onEdit}
                title={t("chat.editMessage")}
                aria-label={t("chat.editMessage")}
                className="inline-flex h-5 w-5 cursor-pointer items-center justify-center rounded text-slate-500 transition-colors hover:bg-[var(--surface-active)] hover:text-slate-100"
              >
                <Pencil className="h-3 w-3" />
              </button>
            ) : null}
          </div>
        ) : null}

        {previewImg ? (
          <div
            data-testid="image-lightbox-overlay"
            onClick={() => setPreviewImg(null)}
            className="fixed inset-0 z-50 flex items-center justify-center bg-black/80 p-6"
          >
            <button
              type="button"
              data-testid="image-lightbox-close"
              aria-label={t("chat.imagePreviewClose")}
              onClick={() => setPreviewImg(null)}
              className="absolute right-5 top-5 flex h-9 w-9 items-center justify-center rounded-full bg-white/10 text-white transition-colors hover:bg-white/20"
            >
              <X className="h-5 w-5" />
            </button>
            <img
              src={previewImg.src}
              alt={previewImg.name}
              onClick={(event) => event.stopPropagation()}
              className="max-h-[85vh] max-w-[90vw] rounded-lg border border-white/15 object-contain shadow-2xl"
            />
          </div>
        ) : null}
      </div>
    );
  }



  return (

    <div className="min-w-0">

        {message.agentRunId ? (

          <div className="mb-2 flex flex-wrap items-center gap-2 rounded-lg border border-accent/20 bg-accent/[0.04] px-2 py-1">

            <Workflow className="h-3 w-3 shrink-0 text-accent" />

            <span className="font-mono text-micro text-accent-soft">

              {t("chat.runMessage")}

            </span>

            <StatusBadge status={message.runStatus ?? "pending"} />

            {onOpenRun ? (

              <button

                type="button"

                onClick={() => onOpenRun(message.agentRunId!)}

                className="ml-auto inline-flex items-center gap-0.5 text-micro text-slate-500 transition-colors hover:text-accent-soft"

              >

                {t("chat.openRun")}

                <ArrowUpRight className="h-2.5 w-2.5" />

              </button>

            ) : null}

          </div>

        ) : null}



        {/* 参考图风格交错工作流：思考 + 过渡叙述 + 可独立展开工具，完成后整体可折叠 */}
        {processData.hasProcess ? (
          <div className="mb-3">
            <button
              type="button"
              onClick={toggleProcess}
              aria-expanded={isProcessOpen}
              aria-label={t("chat.toggleSteps")}
              className="group/proc inline-flex max-w-full items-center gap-1.5 rounded-md py-0.5 pr-1.5 text-left text-meta text-slate-500 transition-colors hover:text-slate-200"
            >
              {processData.isRunning ? (
                <Loader2 className="h-3 w-3 shrink-0 animate-spin text-accent" />
              ) : processData.isInterrupted || processData.errorCount > 0 ? (
                <AlertTriangle className="h-3 w-3 shrink-0 text-amber" />
              ) : null}
              <span className="truncate font-normal">
                {processData.isRunning ? (
                  <>
                    工作了 <LiveTimer active={streaming} className="font-mono text-slate-300" />
                    {processData.activeStep?.tool &&
                    processData.activeStep.tool !== "thinking" &&
                    processData.activeStep.kind !== "reasoning" ? (
                      <span className="ml-1.5 text-micro text-slate-400">
                        · {processData.activeStep.tool}
                      </span>
                    ) : null}
                  </>
                ) : processData.isInterrupted ? (
                  `已中断 · 共 ${processData.toolCount} 个工具`
                ) : processData.errorCount > 0 ? (
                  `执行完成（${processData.errorCount} 步失败）`
                ) : message.elapsedMs ? (
                  `工作了 ${formatDuration(message.elapsedMs)}`
                ) : processData.toolCount > 0 ? (
                  `工作过程 · ${processData.toolCount} 个工具`
                ) : (
                  t("chat.thinking")
                )}
              </span>
              <ChevronDown
                className={cn(
                  "h-3.5 w-3.5 shrink-0 text-slate-500 transition-transform duration-150 group-hover/proc:text-slate-300",
                  !isProcessOpen && "-rotate-90",
                )}
              />
            </button>

            {processData.isRunning ? (
              <div className="stream-progress-bar mt-1 rounded-full" aria-hidden="true" />
            ) : null}

            {isProcessOpen ? (
              <div className="mt-2 ml-1.5 space-y-2 border-l border-line pl-3 pb-3">
                {processData.steps.map((step, idx) => {
                  const stepKey = step.id || `step-${idx}`;

                  if (step.kind === "reasoning" || step.tool === "thinking") {
                    const isLastStep = idx === processData.steps.length - 1;
                    const isStepStreaming = Boolean(
                      streaming && (step.status === "running" || (processData.isRunning && isLastStep)),
                    );
                    const thinkExpanded = userToggled.has(`think:${stepKey}`)
                      ? userToggled.get(`think:${stepKey}`)!
                      : isStepStreaming;
                    return (
                      <ThinkingStepRow
                        key={stepKey}
                        text={step.text || step.summary || ""}
                        durationS={step.duration_s}
                        streaming={isStepStreaming}
                        expanded={thinkExpanded}
                        onToggle={() =>
                          setUserToggled((prev) => {
                            const next = new Map(prev);
                            next.set(`think:${stepKey}`, !thinkExpanded);
                            return next;
                          })
                        }
                      />
                    );
                  }

                  if (step.kind === "text") {
                    const noteText = (step.text || "").trim();
                    if (!noteText) return null;
                    return (
                      <div key={stepKey} className="py-0.5">
                        <Markdown
                          content={noteText}
                          className="chat-body text-ui leading-relaxed text-slate-300"
                        />
                      </div>
                    );
                  }

                  // 工具调用：参考图极简单行可独立展开
                  const stepPath = extractStepPath(step);
                  const isError = step.status === "error" || (!streaming && step.status === "running");
                  const isRunning = Boolean(streaming && step.status === "running");
                  const isDocker = step.enforcement === "full" || step.enforcement === "docker";
                  const roleTag = getToolRoleTag(step.tool, isDocker);
                  const compactTarget = summarizeStepCompactTarget(step, stepPath);
                  const detailExpanded = userToggled.has(`tool:${stepKey}`)
                    ? userToggled.get(`tool:${stepKey}`)!
                    : Boolean(isError || (step.diagnostics && step.diagnostics.length > 0));
                  const toggleToolDetail = () =>
                    setUserToggled((prev) => {
                      const next = new Map(prev);
                      next.set(`tool:${stepKey}`, !detailExpanded);
                      return next;
                    });
                  const previewOutput = step.output || step.summary || "";

                  return (
                    <div key={stepKey} className="my-0.5">
                      <button
                        type="button"
                        onClick={toggleToolDetail}
                        aria-expanded={detailExpanded}
                        className={cn(
                          "group/tool flex w-full items-center gap-1.5 rounded-md px-1.5 py-1 text-left transition-colors",
                          isError
                            ? "bg-rose/[0.06] hover:bg-rose/[0.1]"
                            : isRunning
                              ? "bg-accent/[0.05] hover:bg-accent/[0.08]"
                              : "hover:bg-[var(--surface-hover)]",
                        )}
                      >
                        <span className="shrink-0">{getToolIcon(step.tool)}</span>

                        <span
                          className={cn(
                            "shrink-0 font-mono text-micro font-medium",
                            isError ? "text-rose" : "text-slate-300",
                          )}
                        >
                          {step.tool}
                        </span>

                        {compactTarget ? (
                          <span className="min-w-0 flex-1 truncate font-mono text-micro text-slate-500 group-hover/tool:text-slate-400">
                            {compactTarget}
                          </span>
                        ) : (
                          <span className="flex-1" />
                        )}

                        {step.agent_type ? (
                          <span className="shrink-0 rounded border border-violet/25 bg-violet/10 px-1 py-0.5 font-mono text-micro text-violet">
                            {step.agent_type}
                          </span>
                        ) : null}

                        {/* 状态簇：图标 → 耗时 → 展开箭头，三者是一个整体，间距收紧 */}
                        <span className="inline-flex shrink-0 items-center gap-1.5 font-mono text-micro text-slate-500">
                          {isRunning ? (
                            <Loader2 className="h-3 w-3 animate-spin text-accent" />
                          ) : isError ? (
                            <AlertTriangle className="h-3 w-3 text-rose" />
                          ) : (
                            <Check className="h-3 w-3 text-mint" />
                          )}
                          {typeof step.duration_s === "number" ? (
                            <span className="tabular-nums">{formatCompactDuration(step.duration_s)}</span>
                          ) : null}
                          <ChevronRight
                            className={cn(
                              "h-3 w-3 text-slate-500 transition-transform duration-150 group-hover/tool:text-slate-300",
                              detailExpanded && "rotate-90",
                            )}
                          />
                        </span>
                      </button>

                      {detailExpanded ? (
                        <div className="mt-1 ml-2.5 space-y-1.5 border-l border-line pl-3 pb-1 text-micro">
                          <div className="flex flex-wrap items-center gap-1.5 font-mono text-micro">
                            {roleTag ? (
                              <span className={cn("rounded border px-1.5 py-0.5", roleTag.className)}>
                                {roleTag.label}
                              </span>
                            ) : null}
                            {step.metrics?.compression_ratio ? (
                              <span className="rounded border border-mint/20 bg-mint/10 px-1.5 py-0.5 text-mint">
                                压缩 {step.metrics.compression_ratio}
                              </span>
                            ) : null}
                            {step.enforcement ? (
                              <span className="inline-flex items-center gap-0.5 rounded border border-line bg-ink-900 px-1.5 py-0.5 text-slate-400">
                                {isDocker ? <ShieldCheck className="h-2.5 w-2.5 text-accent" /> : null}
                                {isDocker ? "Docker" : "Host"}
                              </span>
                            ) : null}
                            {stepPath && onOpenFile ? (
                              <button
                                type="button"
                                onClick={() => onOpenFile(stepPath)}
                                className="inline-flex max-w-[260px] truncate rounded border border-line bg-ink-900 px-1.5 py-0.5 text-slate-300 transition-colors hover:border-accent/40 hover:text-accent-soft"
                              >
                                打开 {stepPath}
                              </button>
                            ) : null}
                          </div>

                          {typeof step.args === "string" && step.args ? (
                            <div className="break-all font-mono text-micro text-slate-400">
                              <span className="text-slate-500">参数：</span>
                              {step.args}
                            </div>
                          ) : null}

                          {previewOutput ? (
                            <pre className="max-h-48 overflow-auto whitespace-pre-wrap break-words rounded-md border border-line bg-terminal p-2 font-mono text-micro leading-relaxed text-slate-300">
                              {previewOutput}
                            </pre>
                          ) : null}

                          {step.diagnostics && step.diagnostics.length > 0 ? (
                            <div className="flex items-center gap-1.5 rounded border border-amber/30 bg-amber/10 px-2 py-1 font-mono text-micro text-amber">
                              <AlertTriangle className="h-3 w-3 shrink-0 text-amber" />
                              <span>
                                AST 捕获 {step.diagnostics.length} 处语法问题: {step.diagnostics[0]?.message} (行 {step.diagnostics[0]?.line})
                              </span>
                            </div>
                          ) : null}

                          {step.diff || step.checkpoint_id ? (
                            <div className="flex items-center gap-2 pt-0.5">
                              {step.diff ? (
                                <button
                                  type="button"
                                  onClick={() => toggleStepDiff(step.id)}
                                  className="inline-flex items-center gap-1 rounded border border-line bg-ink-900 px-1.5 py-0.5 font-mono text-micro text-slate-300 transition-colors hover:border-accent/40 hover:text-accent-soft"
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
                                  className="inline-flex items-center gap-1 rounded border border-accent/30 bg-accent/10 px-1.5 py-0.5 font-mono text-micro text-accent-soft transition-colors hover:bg-accent/20 disabled:opacity-50"
                                  title="一键将工作区文件回滚至该步骤执行前的快照"
                                >
                                  <Undo2 className="h-2.5 w-2.5" />
                                  <span>{restoringCheckpointId === step.checkpoint_id ? "回滚中..." : "↩ 回滚至此步"}</span>
                                </button>
                              ) : null}
                            </div>
                          ) : null}

                          {step.diff && diffOpenSteps.has(step.id) ? (
                            <div className="max-h-60 overflow-auto rounded-md border border-line bg-[var(--surface-sunken)] p-2 font-mono text-micro">
                              {step.diff.split("\n").map((line, lineIdx) => {
                                const isAdd = line.startsWith("+") && !line.startsWith("+++");
                                const isDel = line.startsWith("-") && !line.startsWith("---");
                                const isHunk = line.startsWith("@@");
                                return (
                                  <div
                                    key={lineIdx}
                                    className={cn(
                                      "px-1 py-0.5 leading-tight",
                                      isAdd && "bg-mint/15 text-mint",
                                      isDel && "bg-rose/15 text-rose",
                                      isHunk && "bg-accent/15 font-semibold text-accent",
                                      !isAdd && !isDel && !isHunk && "text-slate-400",
                                    )}
                                  >
                                    {line || " "}
                                  </div>
                                );
                              })}
                            </div>
                          ) : null}
                        </div>
                      ) : null}
                    </div>
                  );
                })}
              </div>
            ) : null}
          </div>
        ) : null}

        {/* 工具执行期实时增量输出（bash / run_tests），不阻塞输入；结束后由 step.output 摘要接管。 */}
        {streaming && message.toolStreams && Object.keys(message.toolStreams).length > 0 ? (
          <div className="mb-3 ml-1.5 space-y-2" data-testid="tool-live-outputs">
            {Object.entries(message.toolStreams).map(([callId, state]) => {
              if (state.chunks.length === 0) return null;
              const stdout = state.chunks
                .filter((chunk) => chunk.stream === "stdout")
                .map((chunk) => chunk.text)
                .join("");
              const stderr = state.chunks
                .filter((chunk) => chunk.stream === "stderr")
                .map((chunk) => chunk.text)
                .join("");
              return (
                <div
                  key={callId}
                  className="rounded-md border border-accent/20 bg-terminal p-2 font-mono text-micro"
                  data-testid="tool-live-output"
                >
                  <div className="mb-1 flex items-center gap-1.5 text-accent-soft">
                    <Loader2 className="h-3 w-3 animate-spin" />
                    <span>{state.toolName}</span>
                    <span className="text-slate-500">· {t("chat.toolLiveOutput")}</span>
                  </div>
                  {stdout ? (
                    <div data-testid="tool-live-stdout">
                      <span className="text-slate-500">{t("chat.toolStdout")}: </span>
                      <pre className="whitespace-pre-wrap break-words text-slate-300">{stdout}</pre>
                    </div>
                  ) : null}
                  {stderr ? (
                    <div data-testid="tool-live-stderr">
                      <span className="text-amber">{t("chat.toolStderr")}: </span>
                      <pre className="whitespace-pre-wrap break-words text-amber">{stderr}</pre>
                    </div>
                  ) : null}
                </div>
              );
            })}
          </div>
        ) : null}

        {message.todos?.length && !hideTodos ? (

          <div className="mb-2 space-y-1 rounded-lg border border-line bg-[var(--surface-sunken)] p-2">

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

          <div className="mb-1 inline-flex items-center gap-1 rounded border border-accent/25 bg-accent/10 px-1.5 py-0.5 font-mono text-micro text-accent-soft">

            <Sparkles className="h-2.5 w-2.5" />

            {message.skill}

          </div>

        ) : null}



        {message.streaming && !message.content ? (
          processData.hasProcess ? (
            <div className="space-y-1.5 py-0.5" aria-live="polite">
              <div className="skeleton h-2.5 w-3/4 rounded-full" />
              <div className="skeleton h-2.5 w-1/2 rounded-full" />
            </div>
          ) : (
            <div className="space-y-2 py-0.5" aria-live="polite">
              <div className="flex items-center gap-2 font-mono text-micro text-slate-400">
                <span className="live-dot h-1.5 w-1.5 rounded-full bg-accent" />
                <span>{t("chat.retrieving")}</span>
              </div>
              <div className="space-y-1.5">
                <div className="skeleton h-2.5 w-4/5 rounded-full" />
                <div className="skeleton h-2.5 w-3/5 rounded-full" />
              </div>
            </div>
          )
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

              <div className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-lg border border-accent/30 bg-accent/[0.08] p-3 shadow-sm">

                <div className="min-w-0 flex-1">

                  <div className="font-medium text-slate-100 text-ui flex items-center gap-1.5">

                    <Sparkles className="h-4 w-4 text-accent shrink-0" />

                    <span>{t("chat.planProceedHint")}</span>

                  </div>

                </div>

                <button

                  type="button"

                  onClick={() => onProceedPlan(message.content)}

                  className="inline-flex items-center gap-1.5 rounded-lg bg-accent px-3 py-1.5 text-meta font-semibold text-white transition-colors hover:bg-accent-soft active:scale-[0.98]"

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

                className="inline-flex max-w-full items-center gap-1 rounded border border-line bg-[var(--surface-sunken)] px-1.5 py-0.5 font-mono text-micro text-slate-500 transition-colors hover:border-accent/30 hover:text-accent-soft"

              >

                <span className="truncate">

                  {citation.path.split("/").pop()}:{citation.start_line}

                </span>

              </button>

            ))}

          </div>

        ) : null}



        {showCodeWork && message.changedFiles?.length ? (() => {
          const changedFiles = message.changedFiles;
          const hasLineStats = changedFiles.some(
            (file) =>
              typeof file.additions === "number" || typeof file.deletions === "number",
          );
          const totalAdditions = changedFiles.reduce(
            (sum, file) => sum + (file.additions ?? 0),
            0,
          );
          const totalDeletions = changedFiles.reduce(
            (sum, file) => sum + (file.deletions ?? 0),
            0,
          );
          const canReview = Boolean(
            canCheckpointReview ||
              (message.agentRunId && onOpenRun) ||
              (!message.agentRunId && onOpenFile),
          );
          const firstFile = changedFiles[0];
          const openChangedTarget = (filePath: string) => {
            if (message.agentRunId && onOpenRun) {
              onOpenRun(message.agentRunId);
            } else {
              onOpenFile?.(filePath);
            }
          };
          const handleReviewClick = (filePath: string) => {
            if (canCheckpointReview) {
              setReviewInitialPath(filePath);
              setReviewOpen(true);
              return;
            }
            openChangedTarget(filePath);
          };

          return (
            <div
              data-testid="turn-changes"
              className="mt-3 overflow-hidden rounded-xl border border-line bg-[var(--surface-raised)] shadow-[0_1px_2px_rgba(15,23,42,0.04)]"
            >
              <div
                className={cn(
                  "flex flex-wrap items-center justify-between gap-2 bg-[var(--surface-sunken)]/70 px-3 py-2",
                  changesOpen && "border-b border-line/70",
                )}
              >
                <button
                  type="button"
                  data-testid="turn-changes-toggle"
                  data-expanded={changesOpen}
                  onClick={() => setChangesOpen((open) => !open)}
                  className="flex min-w-0 cursor-pointer items-center gap-1.5 text-left text-meta font-medium text-slate-200 transition-colors hover:text-slate-50"
                >
                  <span className="truncate">
                    {t("chat.turnChangesCount", { count: changedFiles.length })}
                  </span>
                  {hasLineStats ? (
                    <span
                      data-testid="turn-changes-totals"
                      className="flex shrink-0 items-center gap-1 font-mono text-meta font-medium tabular-nums"
                    >
                      <span className="text-mint">+{totalAdditions}</span>
                      <span className="text-rose">-{totalDeletions}</span>
                    </span>
                  ) : null}
                  <ChevronDown
                    className={cn(
                      "h-3.5 w-3.5 shrink-0 text-slate-400 transition-transform duration-150",
                      !changesOpen && "-rotate-90",
                    )}
                  />
                </button>

                <div className="flex shrink-0 items-center gap-1.5">
                  {undoTurnButton}
                  {canReview && firstFile ? (
                    <button
                      type="button"
                      data-testid="turn-changes-review-btn"
                      onClick={() => handleReviewClick(firstFile.path)}
                      title={
                        canCheckpointReview
                          ? t("chat.reviewTurnTitle")
                          : message.agentRunId
                            ? t("chat.openRunDiff")
                            : t("chat.openDiff")
                      }
                      className="inline-flex cursor-pointer items-center gap-1.5 rounded-lg border border-line bg-[var(--surface-raised)] px-2.5 py-1 text-micro font-medium text-slate-200 shadow-[0_1px_2px_rgba(15,23,42,0.04)] transition-colors hover:border-line-strong hover:bg-[var(--surface-hover)]"
                    >
                      <FileDiff className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                      <span>{t("chat.reviewChanges")}</span>
                    </button>
                  ) : null}
                </div>
              </div>

              {changesOpen ? (
                <div data-testid="turn-changes-list" className="divide-y divide-line/40 py-0.5">
                  {changedFiles.map((file) => {
                    const { name, dir } = splitDisplayPath(file.path);
                    const hasFileStats =
                      hasLineStats ||
                      typeof file.additions === "number" ||
                      typeof file.deletions === "number";
                    const canPreviewHtml =
                      Boolean(onPreviewFile) &&
                      /\.(?:html|htm)$/i.test(file.path) &&
                      file.status !== "D";
                    return (
                      <div
                        key={`${file.path}-${file.status}`}
                        className="flex w-full items-center gap-1 transition-colors hover:bg-[var(--surface-hover)]"
                      >
                        <button
                          type="button"
                          onClick={() => openChangedTarget(file.path)}
                          disabled={!canReview}
                          title={
                            message.agentRunId
                              ? t("chat.openRunDiff")
                              : t("chat.openDiff")
                          }
                          className="flex min-w-0 flex-1 cursor-pointer items-center gap-2 px-3 py-1.5 text-left disabled:cursor-default"
                        >
                          <FileCode2
                            className={cn(
                              "h-3.5 w-3.5 shrink-0",
                              fileExtensionTone(file.path, file.status),
                            )}
                          />
                          <span className="shrink-0 text-meta font-medium text-slate-100">
                            {name}
                          </span>
                          {dir ? (
                            <span className="min-w-0 flex-1 truncate font-mono text-micro text-slate-500">
                              {dir}
                            </span>
                          ) : (
                            <span className="flex-1" />
                          )}
                          {hasFileStats ? (
                            <span className="flex shrink-0 items-center gap-1.5 font-mono text-micro tabular-nums">
                              <span className="text-mint">+{file.additions ?? 0}</span>
                              <span className="text-rose">-{file.deletions ?? 0}</span>
                            </span>
                          ) : (
                            <span
                              className={cn(
                                "shrink-0 font-mono text-micro",
                                changedFileTone(file.status),
                              )}
                            >
                              {file.status}
                            </span>
                          )}
                        </button>
                        {canPreviewHtml ? (
                          <button
                            type="button"
                            data-testid="turn-change-preview-btn"
                            onClick={() => onPreviewFile?.(file.path)}
                            title={t("chat.previewHtmlTitle")}
                            className="mr-2 shrink-0 cursor-pointer rounded-md border border-accent/40 bg-accent/[0.1] px-2 py-0.5 text-micro font-medium text-accent-soft transition-colors hover:bg-accent/[0.2]"
                          >
                            {t("chat.previewHtml")}
                          </button>
                        ) : null}
                      </div>
                    );
                  })}
                </div>
              ) : null}
            </div>
          );
        })() : undoTurnButton ? (
          <div className="mt-2 flex items-center">{undoTurnButton}</div>
        ) : null}

        {canCheckpointReview && reviewOpen && workspaceId && conversationId && resolvedTurnCheckpointId ? (
          <TurnReviewModal
            open={reviewOpen}
            onOpenChange={setReviewOpen}
            workspaceId={workspaceId}
            conversationId={conversationId}
            checkpointId={resolvedTurnCheckpointId}
            initialPath={reviewInitialPath}
            fallbackChangedFiles={message.changedFiles ?? []}
            redoCheckpointId={redoCheckpointId}
            onOpenFile={onOpenFile}
            onAfterRestore={handleModalAfterRestore}
          />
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

          <div className="mt-2 flex flex-wrap items-center gap-3 font-mono text-micro text-slate-600">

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
            className="mt-2 inline-flex items-center gap-1 rounded border border-line bg-[var(--surface-sunken)] px-1.5 py-0.5 text-micro text-slate-500 transition-colors hover:border-accent/30 hover:text-accent-soft"
          >
            <RefreshCw className="h-2.5 w-2.5" />
            {t("chat.regenerate")}
          </button>
        ) : null}

    </div>

  );

});

