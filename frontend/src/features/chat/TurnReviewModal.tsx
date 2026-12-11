import { lazy, Suspense, useEffect, useMemo, useState } from "react";
import {
  Check,
  Columns2,
  ExternalLink,
  FileCode2,
  FileDiff,
  Redo2,
  Rows2,
  Terminal,
  Undo2,
} from "lucide-react";
import { toast } from "sonner";

import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { Modal } from "@/components/ui/Modal";
import { PageLoading } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api, type CheckpointDiffFile, type CheckpointDiffResponse } from "@/lib/api";
import type { ChangedFile } from "@/lib/types";
import { cn, languageForPath } from "@/lib/utils";
import { useChatDraftStore } from "@/store/chatDraft";
import { useDiffPreferences } from "@/store/diff";

const DiffViewer = lazy(() =>
  import("@/components/code/DiffViewer").then((module) => ({ default: module.DiffViewer })),
);

export interface TurnReviewRestoreEvent {
  kind: "undo-all" | "undo-file" | "redo";
  restored: string[];
  redoCheckpointId: string | null;
}

function normalizePath(filePath: string): string {
  return filePath.replace(/\\/g, "/").replace(/^\.\//, "");
}

function splitPath(filePath: string): { name: string; dir: string } {
  const norm = normalizePath(filePath);
  const idx = norm.lastIndexOf("/");
  if (idx < 0) return { name: norm, dir: "" };
  return { name: norm.slice(idx + 1), dir: norm.slice(0, idx) };
}

function statusBadgeMeta(
  status: string,
  t: (key: string) => string,
): { label: string; tone: string } {
  switch (status) {
    case "added":
      return {
        label: t("chat.reviewTurnStatusAdded"),
        tone: "border-mint/35 bg-mint/10 text-mint",
      };
    case "deleted":
      return {
        label: t("chat.reviewTurnStatusDeleted"),
        tone: "border-rose/35 bg-rose/10 text-rose",
      };
    case "unchanged":
      return {
        label: t("chat.reviewTurnStatusUnchanged"),
        tone: "border-line bg-[var(--surface-sunken)] text-slate-400",
      };
    default:
      return {
        label: t("chat.reviewTurnStatusModified"),
        tone: "border-amber/35 bg-amber/10 text-amber",
      };
  }
}

/**
 * 本轮多文件变更审查弹窗：直接基于后端写前快照（Checkpoint）与当前磁盘文件做对比，
 * 不依赖 Git 仓库即可展示本轮精确 Diff，并支持单文件撤回、整轮两步确认撤回与 Redo 恢复。
 */
export function TurnReviewModal({
  open,
  onOpenChange,
  workspaceId,
  conversationId,
  checkpointId,
  initialPath,
  fallbackChangedFiles = [],
  redoCheckpointId = null,
  onOpenFile,
  onAfterRestore,
}: {
  open: boolean;
  onOpenChange: (open: boolean) => void;
  workspaceId: string;
  conversationId: string;
  checkpointId: string;
  initialPath?: string;
  fallbackChangedFiles?: ChangedFile[];
  redoCheckpointId?: string | null;
  onOpenFile?: (path: string) => void;
  onAfterRestore?: (event: TurnReviewRestoreEvent) => void;
}) {
  const { t } = useI18n();
  const layout = useDiffPreferences((state) => state.layout);
  const setLayout = useDiffPreferences((state) => state.setLayout);
  const hideUnchanged = useDiffPreferences((state) => state.hideUnchanged);
  const toggleHideUnchanged = useDiffPreferences((state) => state.toggleHideUnchanged);
  const setChatDraft = useChatDraftStore((state) => state.setDraft);

  const [diffData, setDiffData] = useState<CheckpointDiffResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [reloadRev, setReloadRev] = useState(0);
  const [selectedPath, setSelectedPath] = useState<string>("");
  const [confirmUndoAll, setConfirmUndoAll] = useState(false);
  const [busyAction, setBusyAction] = useState<"undo-all" | "undo-file" | "redo" | null>(null);

  useEffect(() => {
    if (!open) {
      setConfirmUndoAll(false);
      return;
    }
    let cancelled = false;
    setLoading(true);
    setErrorMsg(null);
    api
      .getCheckpointDiff(workspaceId, conversationId, checkpointId)
      .then((res) => {
        if (cancelled) return;
        setDiffData(res);
        setSelectedPath((prev) => {
          const files = res.files ?? [];
          if (prev && files.some((item) => item.path === prev)) return prev;
          if (initialPath) {
            const normInit = normalizePath(initialPath);
            const matched = files.find((item) => normalizePath(item.path) === normInit);
            if (matched) return matched.path;
          }
          const firstChanged = files.find((item) => item.status !== "unchanged");
          return firstChanged?.path ?? files[0]?.path ?? "";
        });
      })
      .catch((err) => {
        if (cancelled) return;
        setErrorMsg(err instanceof Error ? err.message : String(err));
      })
      .finally(() => {
        if (!cancelled) setLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [open, workspaceId, conversationId, checkpointId, initialPath, reloadRev]);

  useEffect(() => {
    if (!confirmUndoAll) return;
    const timer = window.setTimeout(() => setConfirmUndoAll(false), 6000);
    return () => window.clearTimeout(timer);
  }, [confirmUndoAll]);

  const files = useMemo(() => diffData?.files ?? [], [diffData?.files]);
  const selectedFile: CheckpointDiffFile | undefined = useMemo(
    () => files.find((item) => item.path === selectedPath) ?? files[0],
    [files, selectedPath],
  );

  // 计算未纳入写前快照的本轮变更文件（例如由终端命令直接写入或删改的文件）
  const nonSnapshotFiles = useMemo(() => {
    const snapshotSet = new Set(files.map((item) => normalizePath(item.path)));
    return fallbackChangedFiles.filter((item) => !snapshotSet.has(normalizePath(item.path)));
  }, [files, fallbackChangedFiles]);

  const handleUndoFile = async (filePath: string) => {
    setBusyAction("undo-file");
    try {
      const res = await api.restoreCheckpoint(workspaceId, conversationId, checkpointId, {
        paths: [filePath],
      });
      const restored = res.restored ?? res.restored_files ?? [];
      toast.success("已恢复单文件快照", {
        description: `成功回滚 ${restored.join(", ") || filePath}`,
      });
      setConfirmUndoAll(false);
      setReloadRev((value) => value + 1);
      onAfterRestore?.({
        kind: "undo-file",
        restored,
        redoCheckpointId: res.redo_checkpoint_id ?? null,
      });
    } catch (err) {
      toast.error("回滚快照失败", {
        description: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setBusyAction(null);
    }
  };

  const handleUndoAll = async () => {
    setBusyAction("undo-all");
    try {
      const res = await api.restoreCheckpoint(workspaceId, conversationId, checkpointId);
      const restored = res.restored ?? res.restored_files ?? [];
      toast.success("已恢复代码快照", {
        description: `成功回滚 ${restored.join(", ") || "文件"} 到该步骤`,
      });
      setConfirmUndoAll(false);
      setReloadRev((value) => value + 1);
      onAfterRestore?.({
        kind: "undo-all",
        restored,
        redoCheckpointId: res.redo_checkpoint_id ?? null,
      });
    } catch (err) {
      toast.error("回滚快照失败", {
        description: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setBusyAction(null);
    }
  };

  const handleRedo = async () => {
    if (!redoCheckpointId) return;
    setBusyAction("redo");
    try {
      const res = await api.restoreCheckpoint(workspaceId, conversationId, redoCheckpointId);
      const restored = res.restored ?? res.restored_files ?? [];
      toast.success("已恢复本轮改动", {
        description: `已重新应用 ${restored.join(", ") || "文件"}`,
      });
      setConfirmUndoAll(false);
      setReloadRev((value) => value + 1);
      onAfterRestore?.({
        kind: "redo",
        restored,
        redoCheckpointId: null,
      });
    } catch (err) {
      toast.error("恢复改动失败", {
        description: err instanceof Error ? err.message : String(err),
      });
    } finally {
      setBusyAction(null);
    }
  };

  const handleOpenInEditor = (targetPath: string) => {
    onOpenChange(false);
    onOpenFile?.(targetPath);
  };

  return (
    <Modal
      open={open}
      onOpenChange={onOpenChange}
      title={t("chat.reviewTurnTitle")}
      description={t("chat.reviewTurnSubtitle")}
      className="flex h-[82vh] w-[calc(100vw-3rem)] max-w-6xl flex-col"
      bodyClassName="flex min-h-0 flex-1 flex-col overflow-hidden p-0"
    >
      <div
        data-testid="turn-review-modal"
        className="flex min-h-0 flex-1 flex-col"
      >
        <div className="flex flex-wrap items-center justify-between gap-2 border-b border-line bg-[var(--surface-sunken)]/70 px-4 py-2.5">
          <div className="flex items-center gap-2 text-meta">
            {diffData ? (
              diffData.changed_count > 0 ? (
                <>
                  <span className="font-medium text-slate-100">
                    {t("chat.reviewTurnDiffSummary", { count: diffData.changed_count })}
                  </span>
                  <span className="flex items-center gap-1 font-mono tabular-nums">
                    <span className="text-mint">+{diffData.total_additions}</span>
                    <span className="text-rose">-{diffData.total_deletions}</span>
                  </span>
                </>
              ) : (
                <span className="inline-flex items-center gap-1.5 text-mint">
                  <Check className="h-3.5 w-3.5" />
                  <span>{t("chat.reviewTurnNoChanges")}</span>
                </span>
              )
            ) : null}
          </div>

          <div className="flex flex-wrap items-center gap-1.5">
            <div className="inline-flex rounded-md border border-line bg-[var(--surface-raised)] p-0.5">
              <button
                type="button"
                onClick={() => setLayout("split")}
                className={cn(
                  "inline-flex cursor-pointer items-center gap-1 rounded px-2 py-1 text-micro transition-colors",
                  layout === "split"
                    ? "bg-[var(--surface-hover)] font-medium text-slate-100"
                    : "text-slate-400 hover:text-slate-200",
                )}
              >
                <Columns2 className="h-3 w-3" />
                <span>{t("chat.reviewTurnLayoutSplit")}</span>
              </button>
              <button
                type="button"
                onClick={() => setLayout("inline")}
                className={cn(
                  "inline-flex cursor-pointer items-center gap-1 rounded px-2 py-1 text-micro transition-colors",
                  layout === "inline"
                    ? "bg-[var(--surface-hover)] font-medium text-slate-100"
                    : "text-slate-400 hover:text-slate-200",
                )}
              >
                <Rows2 className="h-3 w-3" />
                <span>{t("chat.reviewTurnLayoutInline")}</span>
              </button>
            </div>

            <Button
              size="sm"
              variant={hideUnchanged ? "secondary" : "ghost"}
              onClick={toggleHideUnchanged}
              className="h-7 px-2 text-micro"
            >
              {t("scm.hideUnchanged")}
            </Button>

            {selectedFile && onOpenFile ? (
              <Button
                size="sm"
                variant="secondary"
                onClick={() => handleOpenInEditor(selectedFile.path)}
                className="h-7 px-2 text-micro"
              >
                <ExternalLink className="h-3 w-3" />
                <span>{t("chat.reviewTurnOpenFile")}</span>
              </Button>
            ) : null}

            {selectedFile && selectedFile.status !== "unchanged" ? (
              <Button
                size="sm"
                variant="secondary"
                disabled={busyAction !== null}
                onClick={() => void handleUndoFile(selectedFile.path)}
                className="h-7 border-rose/35 bg-rose/10 px-2 text-micro text-rose hover:bg-rose/20"
              >
                <Undo2 className="h-3 w-3" />
                <span>{t("chat.reviewTurnUndoFile")}</span>
              </Button>
            ) : null}

            {diffData && diffData.changed_count > 0 ? (
              confirmUndoAll ? (
                <div className="inline-flex items-center gap-1">
                  <Button
                    size="sm"
                    variant="secondary"
                    disabled={busyAction !== null}
                    onClick={() => void handleUndoAll()}
                    className="h-7 border-rose/50 bg-rose/20 px-2.5 text-micro font-medium text-rose hover:bg-rose/30"
                  >
                    <Undo2 className="h-3 w-3" />
                    <span>
                      {busyAction === "undo-all"
                        ? t("chat.undoTurnChangesRestoring")
                        : t("chat.undoTurnConfirm")}
                    </span>
                  </Button>
                  <Button
                    size="sm"
                    variant="ghost"
                    disabled={busyAction !== null}
                    onClick={() => setConfirmUndoAll(false)}
                    className="h-7 px-2 text-micro"
                  >
                    {t("chat.undoTurnCancel")}
                  </Button>
                </div>
              ) : (
                <Button
                  size="sm"
                  variant="secondary"
                  disabled={busyAction !== null}
                  onClick={() => setConfirmUndoAll(true)}
                  className="h-7 border-rose/35 bg-rose/10 px-2.5 text-micro text-rose hover:bg-rose/20"
                >
                  <Undo2 className="h-3 w-3" />
                  <span>{t("chat.undoTurnChanges")}</span>
                </Button>
              )
            ) : null}

            {redoCheckpointId ? (
              <Button
                size="sm"
                variant="secondary"
                disabled={busyAction !== null}
                onClick={() => void handleRedo()}
                className="h-7 border-accent/35 bg-accent/10 px-2.5 text-micro text-accent-soft hover:bg-accent/20"
              >
                <Redo2 className="h-3 w-3" />
                <span>
                  {busyAction === "redo"
                    ? t("chat.redoTurnChangesRestoring")
                    : t("chat.redoTurnChanges")}
                </span>
              </Button>
            ) : null}
          </div>
        </div>

        {loading && !diffData ? (
          <div className="flex flex-1 items-center justify-center">
            <PageLoading label={t("scm.loadingDiff")} />
          </div>
        ) : errorMsg ? (
          <div className="flex flex-1 items-center justify-center p-6">
            <EmptyState
              icon={FileDiff}
              title={t("chat.reviewTurnLoadFailed")}
              description={errorMsg}
            />
          </div>
        ) : (
          <div className="flex min-h-0 flex-1">
            <aside className="flex w-64 shrink-0 flex-col overflow-y-auto border-r border-line bg-[var(--surface-sunken)]/40">
              <div className="divide-y divide-line/40 py-1">
                {files.map((file) => {
                  const { name, dir } = splitPath(file.path);
                  const badge = statusBadgeMeta(file.status, t);
                  const active = selectedFile?.path === file.path;
                  return (
                    <button
                      key={file.path}
                      type="button"
                      onClick={() => setSelectedPath(file.path)}
                      className={cn(
                        "flex w-full cursor-pointer items-center gap-2 px-3 py-2 text-left transition-colors",
                        active
                          ? "bg-[var(--surface-hover)] text-slate-50"
                          : "text-slate-300 hover:bg-[var(--surface-hover)]/60",
                      )}
                    >
                      <FileCode2 className="h-3.5 w-3.5 shrink-0 text-slate-400" />
                      <div className="min-w-0 flex-1">
                        <div className="flex items-center justify-between gap-1.5">
                          <span className="truncate text-meta font-medium">{name}</span>
                          <span
                            className={cn(
                              "shrink-0 rounded border px-1 py-0.2 text-[10px] font-medium",
                              badge.tone,
                            )}
                          >
                            {badge.label}
                          </span>
                        </div>
                        <div className="mt-0.5 flex items-center justify-between gap-2 font-mono text-[11px] text-slate-500">
                          <span className="truncate">{dir || "."}</span>
                          {!file.binary && file.status !== "unchanged" ? (
                            <span className="flex shrink-0 items-center gap-1 tabular-nums">
                              <span className="text-mint">+{file.additions}</span>
                              <span className="text-rose">-{file.deletions}</span>
                            </span>
                          ) : null}
                        </div>
                      </div>
                    </button>
                  );
                })}
              </div>

              {nonSnapshotFiles.length > 0 ? (
                <div className="mt-2 border-t border-line px-3 py-2.5">
                  <div className="flex items-center gap-1.5 text-[11px] font-medium text-slate-400">
                    <Terminal className="h-3 w-3 text-amber" />
                    <span>{t("chat.reviewTurnNoSnapshotGroup")}</span>
                  </div>
                  <p className="mt-1 text-[11px] leading-relaxed text-slate-500">
                    {t("chat.reviewTurnNoSnapshotHint")}
                  </p>
                  <div className="mt-1.5 space-y-1">
                    {nonSnapshotFiles.map((item) => (
                      <button
                        key={item.path}
                        type="button"
                        onClick={() => handleOpenInEditor(item.path)}
                        disabled={!onOpenFile}
                        className="flex w-full cursor-pointer items-center justify-between gap-2 rounded px-2 py-1 text-left font-mono text-[11px] text-slate-300 transition-colors hover:bg-[var(--surface-hover)] disabled:cursor-default"
                      >
                        <span className="truncate">{item.path}</span>
                        <span className="shrink-0 text-slate-500">{item.status}</span>
                      </button>
                    ))}
                  </div>
                </div>
              ) : null}
            </aside>

            <section className="flex min-w-0 flex-1 flex-col">
              {!selectedFile ? (
                <div className="flex flex-1 items-center justify-center p-6">
                  <EmptyState icon={FileDiff} title={t("chat.reviewTurnNoChanges")} />
                </div>
              ) : (
                <>
                  <div className="flex items-center justify-between gap-2 border-b border-line bg-[var(--surface-raised)] px-4 py-2 text-micro">
                    <span className="truncate font-mono text-slate-200">{selectedFile.path}</span>
                    <span className="shrink-0 text-slate-500">{t("chat.reviewTurnSnapshotNote")}</span>
                  </div>

                  {selectedFile.status === "unchanged" ? (
                    <div className="border-b border-line bg-[var(--surface-sunken)] px-4 py-1.5 text-micro text-slate-400">
                      {t("chat.reviewTurnUnchangedBanner")}
                    </div>
                  ) : null}

                  {selectedFile.binary ? (
                    <div className="flex flex-1 items-center justify-center p-6">
                      <EmptyState
                        icon={FileDiff}
                        title={t("ex.binary")}
                        description={t("ex.binaryDesc")}
                        action={
                          onOpenFile ? (
                            <Button
                              size="sm"
                              variant="secondary"
                              onClick={() => handleOpenInEditor(selectedFile.path)}
                            >
                              <ExternalLink className="h-3.5 w-3.5" />
                              <span>{t("chat.reviewTurnOpenFile")}</span>
                            </Button>
                          ) : undefined
                        }
                      />
                    </div>
                  ) : (
                    <div className="min-h-0 flex-1">
                      <Suspense fallback={<PageLoading label={t("scm.loadingDiff")} />}>
                        <DiffViewer
                          original={selectedFile.original}
                          modified={selectedFile.modified}
                          language={languageForPath(selectedFile.path)}
                          path={selectedFile.path}
                          workspaceId={workspaceId}
                          layout={layout}
                          hideUnchanged={hideUnchanged}
                          onAskAI={(selection) => {
                            setChatDraft(selection);
                            onOpenChange(false);
                          }}
                        />
                      </Suspense>
                    </div>
                  )}
                </>
              )}
            </section>
          </div>
        )}
      </div>
    </Modal>
  );
}
