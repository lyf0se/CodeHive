import { useEffect, useState } from "react";
import {
  AlertTriangle,
  ChevronDown,
  ChevronUp,
  FileDiff,
  FolderGit2,
  GitBranch,
  GitMerge,
  Trash2,
  X,
} from "lucide-react";
import { toast } from "sonner";

import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { useI18n } from "@/i18n";
import { api, type ConversationWorktreeStatus } from "@/lib/api";
import { cn } from "@/lib/utils";

export interface WorktreeBarProps {
  workspaceId: string;
  conversationId: string;
  status: ConversationWorktreeStatus | null | undefined;
  disabled?: boolean;
  onStatusChanged: () => void;
}

type WorktreeAction = "enable" | "merge" | "discard";

/** 根据 Git 变更状态码返回文件徽标配色。 */
function fileStatusTone(status: string): string {
  const code = status.trim().toUpperCase();
  if (code.includes("D")) {
    return "border-rose/30 bg-rose/10 text-rose";
  }
  if (code.includes("A") || code === "?" || code === "??") {
    return "border-mint/30 bg-mint/10 text-mint";
  }
  return "border-amber/30 bg-amber/10 text-amber";
}

/** 安全提取可读错误详情，避免非 Error 抛出物破坏界面展示。 */
function extractErrorMessage(error: unknown, fallback: string): string {
  if (error instanceof Error && error.message.trim()) {
    return error.message.trim();
  }
  if (typeof error === "string" && error.trim()) {
    return error.trim();
  }
  return fallback;
}

/**
 * 会话级 Git Worktree 隔离控制条：
 * - 未激活时展示紧凑开启入口；
 * - 激活后展示隔离分支、变更计数、Diff 预览以及合入/丢弃操作。
 */
export function WorktreeBar({
  workspaceId,
  conversationId,
  status,
  disabled = false,
  onStatusChanged,
}: WorktreeBarProps) {
  const { t } = useI18n();
  const [busyAction, setBusyAction] = useState<WorktreeAction | null>(null);
  const [diffOpen, setDiffOpen] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);

  useEffect(() => {
    setDiffOpen(false);
    setErrorText(null);
  }, [conversationId]);

  useEffect(() => {
    if (!status?.active) {
      setDiffOpen(false);
    }
  }, [status?.active]);

  const active = Boolean(status?.active);
  const changedFiles = status?.changed_files ?? [];
  const diffText = status?.diff ?? "";
  const hasDiffContent = changedFiles.length > 0 || diffText.trim().length > 0;
  const actionsDisabled = disabled || busyAction !== null;

  const runAction = async (
    action: WorktreeAction,
    fallbackErrorKey: string,
    task: () => Promise<void>,
  ) => {
    if (actionsDisabled) return;
    setBusyAction(action);
    setErrorText(null);
    try {
      await task();
    } catch (error) {
      const message = extractErrorMessage(error, t(fallbackErrorKey));
      setErrorText(message);
      toast.error(message);
    } finally {
      setBusyAction(null);
    }
  };

  const handleEnable = () =>
    runAction("enable", "chat.worktreeEnableFailed", async () => {
      await api.enableConversationWorktree(workspaceId, conversationId);
      toast.success(t("chat.worktreeEnabled"));
      onStatusChanged();
    });

  const handleMerge = () =>
    runAction("merge", "chat.worktreeMergeFailed", async () => {
      const result = await api.mergeConversationWorktree(workspaceId, conversationId);
      if (result.merged) {
        toast.success(
          t("chat.worktreeMerged", { count: result.changed_files.length }),
        );
      } else {
        toast.info(t("chat.worktreeMergeNothing"));
      }
      setDiffOpen(false);
      onStatusChanged();
    });

  const handleDiscard = () =>
    runAction("discard", "chat.worktreeDiscardFailed", async () => {
      await api.discardConversationWorktree(workspaceId, conversationId);
      toast.success(t("chat.worktreeDiscarded"));
      setDiffOpen(false);
      onStatusChanged();
    });

  return (
    <div
      data-testid="worktree-bar"
      className="shrink-0 border-b border-line bg-[var(--surface-hover)]"
    >
      {!active ? (
        <div className="flex flex-wrap items-center justify-between gap-2 px-2.5 py-1.5">
          <div className="flex min-w-0 items-center gap-1.5 text-micro text-slate-400">
            <FolderGit2 className="h-3.5 w-3.5 shrink-0 text-slate-500" />
            <span className="truncate">{t("chat.worktreeMainMode")}</span>
          </div>
          <Button
            type="button"
            variant="secondary"
            size="sm"
            loading={busyAction === "enable"}
            disabled={actionsDisabled}
            onClick={() => void handleEnable()}
            className="h-6 px-2 text-micro"
          >
            {busyAction === "enable" ? null : <GitBranch className="h-3 w-3" />}
            <span>
              {busyAction === "enable"
                ? t("chat.worktreeEnabling")
                : t("chat.worktreeEnable")}
            </span>
          </Button>
        </div>
      ) : (
        <div className="space-y-1.5 px-2.5 py-1.5">
          <div className="flex flex-wrap items-center justify-between gap-1.5">
            <div className="flex min-w-0 flex-wrap items-center gap-1.5">
              <Badge
                dot
                tone="border-mint/25 bg-mint/10 text-mint"
                className="shrink-0"
              >
                {t("chat.worktreeActiveBadge")}
              </Badge>
              <span
                title={status?.root_path ?? ""}
                className="inline-flex min-w-0 max-w-[180px] items-center gap-1 rounded border border-line bg-[var(--surface-sunken)] px-1.5 py-0.5 font-mono text-micro text-slate-200"
              >
                <GitBranch className="h-2.5 w-2.5 shrink-0 text-mint" />
                <span className="truncate">{status?.branch ?? ""}</span>
              </span>
              <Badge
                tone={
                  changedFiles.length > 0
                    ? "border-amber/25 bg-amber/10 text-amber"
                    : "border-line bg-[var(--surface-sunken)] text-slate-400"
                }
                className="shrink-0"
              >
                {t("chat.worktreeChangesCount", { count: changedFiles.length })}
              </Badge>
            </div>

            <div className="flex flex-wrap items-center gap-1">
              <Button
                type="button"
                variant="ghost"
                size="sm"
                aria-expanded={diffOpen}
                disabled={!hasDiffContent}
                onClick={() => setDiffOpen((prev) => !prev)}
                className="h-6 px-2 text-micro text-slate-300"
              >
                <FileDiff className="h-3 w-3" />
                <span>
                  {diffOpen ? t("chat.worktreeHideDiff") : t("chat.worktreeViewDiff")}
                </span>
                {diffOpen ? (
                  <ChevronUp className="h-3 w-3" />
                ) : (
                  <ChevronDown className="h-3 w-3" />
                )}
              </Button>
              <Button
                type="button"
                variant="outline"
                size="sm"
                loading={busyAction === "merge"}
                disabled={actionsDisabled}
                onClick={() => void handleMerge()}
                className="h-6 border-mint/30 bg-mint/10 px-2 text-micro text-mint hover:border-mint/50 hover:bg-mint/15 hover:text-mint"
              >
                {busyAction === "merge" ? null : <GitMerge className="h-3 w-3" />}
                <span>
                  {busyAction === "merge"
                    ? t("chat.worktreeMerging")
                    : t("chat.worktreeMerge")}
                </span>
              </Button>
              <Button
                type="button"
                variant="danger"
                size="sm"
                loading={busyAction === "discard"}
                disabled={actionsDisabled}
                onClick={() => void handleDiscard()}
                className="h-6 px-2 text-micro"
              >
                {busyAction === "discard" ? null : <Trash2 className="h-3 w-3" />}
                <span>
                  {busyAction === "discard"
                    ? t("chat.worktreeDiscarding")
                    : t("chat.worktreeDiscard")}
                </span>
              </Button>
            </div>
          </div>

          {diffOpen ? (
            <div
              data-testid="worktree-diff-panel"
              className="space-y-1.5 rounded-lg border border-line bg-[var(--surface-sunken)] p-2"
            >
              {changedFiles.length > 0 ? (
                <div className="space-y-1">
                  <div className="mono-label text-slate-500">
                    {t("chat.worktreeFilesHeading")}
                  </div>
                  <div className="flex flex-wrap gap-1">
                    {changedFiles.map((file) => (
                      <div
                        key={`${file.status}-${file.path}`}
                        className="inline-flex max-w-full items-center gap-1 rounded border border-line bg-[var(--surface-sunken)] px-1.5 py-0.5 font-mono text-micro text-slate-300"
                      >
                        <Badge
                          tone={fileStatusTone(file.status)}
                          className="px-1 py-0 text-micro"
                        >
                          {file.status}
                        </Badge>
                        <span className="truncate">{file.path}</span>
                        {file.committed ? (
                          <span className="shrink-0 text-micro text-slate-500">
                            · {t("chat.worktreeCommittedTag")}
                          </span>
                        ) : null}
                      </div>
                    ))}
                  </div>
                </div>
              ) : null}

              {diffText.trim().length > 0 ? (
                <pre className="max-h-56 overflow-auto rounded-md border border-line bg-ink-950 p-2 font-mono text-micro leading-relaxed text-slate-300 whitespace-pre">
                  {diffText}
                </pre>
              ) : (
                <p className="text-micro text-slate-500">
                  {t("chat.worktreeDiffEmpty")}
                </p>
              )}

              {status?.diff_truncated ? (
                <div className="flex items-center gap-1.5 rounded border border-amber/30 bg-amber/10 px-2 py-1 text-micro text-amber">
                  <AlertTriangle className="h-3 w-3 shrink-0" />
                  <span>{t("chat.worktreeDiffTruncated")}</span>
                </div>
              ) : null}
            </div>
          ) : null}
        </div>
      )}

      {errorText ? (
        <div
          role="alert"
          className={cn(
            "mx-2.5 mb-2 flex items-start gap-2 rounded-lg border border-rose/35 bg-rose/10 px-2.5 py-2 text-micro text-rose",
            !active && "mt-0.5",
          )}
        >
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-rose" />
          <div className="min-w-0 flex-1 space-y-0.5">
            <div className="break-words font-medium">{errorText}</div>
            {active ? (
              <p className="text-slate-300/90">{t("chat.worktreeErrorHint")}</p>
            ) : null}
          </div>
          <button
            type="button"
            onClick={() => setErrorText(null)}
            aria-label={t("chat.worktreeDismissError")}
            title={t("chat.worktreeDismissError")}
            className="shrink-0 rounded p-0.5 text-rose/75 transition-colors hover:bg-white/10 hover:text-rose"
          >
            <X className="h-3 w-3" />
          </button>
        </div>
      ) : null}
    </div>
  );
}
