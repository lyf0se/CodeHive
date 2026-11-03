import { lazy, Suspense, useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeftRight,
  Braces,
  ChevronRight,
  Copy,
  FileCode2,
  MessageSquare,
  Save,
  Send,
  Trash2,
  X,
} from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { toast } from "sonner";

import { useWorkspaceContext } from "@/app/context";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { Markdown } from "@/components/ui/Markdown";
import { PageLoading } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import { cn, formatBytes, languageForPath, languageLabel, shortcut } from "@/lib/utils";
import { useChatDraftStore } from "@/store/chatDraft";
import { commentsFor, useDiffComments, type DiffComment } from "@/store/diffComments";
import { useDiffPreferences, type DiffLayout } from "@/store/diff";
import { useTabsStore } from "@/store/tabs";

const EMPTY_TABS: string[] = [];

const DIFF_LAYOUTS: { value: DiffLayout; labelKey: string }[] = [
  { value: "split", labelKey: "scm.diffSplit" },
  { value: "inline", labelKey: "scm.diffInline" },
];

// Monaco 体积大，编辑器与 diff 只在真正打开文件时加载。
const CodeViewer = lazy(() =>
  import("@/components/code/CodeViewer").then((module) => ({ default: module.CodeViewer })),
);
const DiffViewer = lazy(() =>
  import("@/components/code/DiffViewer").then((module) => ({ default: module.DiffViewer })),
);

export default function CodeExplorerPage() {
  const { t } = useI18n();
  const { workspace } = useWorkspaceContext();
  const queryClient = useQueryClient();
  const [params, setParams] = useSearchParams();
  const path = params.get("path") ?? "";
  const diffMode = params.get("diff") === "1";
  const baseParam = params.get("base") ?? "";
  const isDoc = /\.(md|mdx)$/i.test(path);
  const isContextDoc = [
    "AGENT.md",
    ".codehive/AGENT.md",
    ".codehive/memory.md",
  ].includes(path);
  const docMode = isDoc && params.get("view") !== "source";
  const setDocMode = (mode: "doc" | "source") => {
    const next = new URLSearchParams(params);
    next.set("view", mode);
    setParams(next);
  };
  const lineParam = Number(params.get("line") ?? 0);
  const line = Number.isFinite(lineParam) && lineParam > 0 ? lineParam : undefined;
  const workspaceId = workspace?.id;
  const tabs = useTabsStore((state) => (workspaceId ? state.tabs[workspaceId] : undefined)) ?? EMPTY_TABS;
  const openTab = useTabsStore((state) => state.open);
  const closeTab = useTabsStore((state) => state.close);
  const diffLayout = useDiffPreferences((state) => state.layout);
  const setDiffLayout = useDiffPreferences((state) => state.setLayout);
  const hideUnchanged = useDiffPreferences((state) => state.hideUnchanged);
  const toggleHideUnchanged = useDiffPreferences((state) => state.toggleHideUnchanged);
  const setChatDraft = useChatDraftStore((state) => state.setDraft);
  const comments = useDiffComments((state) => state.comments);
  const removeComment = useDiffComments((state) => state.removeComment);
  const pathComments = useMemo(
    () => commentsFor(comments, workspaceId ?? "", path),
    [comments, workspaceId, path],
  );
  const [commentsOpen, setCommentsOpen] = useState(false);
  const [draft, setDraft] = useState<string | null>(null);

  useEffect(() => {
    setDraft(null);
  }, [path, diffMode]);

  useEffect(() => {
    setCommentsOpen(false);
  }, [path, diffMode]);

  useEffect(() => {
    // diff 是临时视图，不写进编辑器标签页。
    if (workspaceId && path && !diffMode) openTab(workspaceId, path);
  }, [workspaceId, path, diffMode, openTab]);

  const file = useQuery({
    queryKey: ["file", workspaceId, path],
    queryFn: () => api.file(workspaceId!, path),
    enabled: Boolean(workspaceId && path) && !diffMode,
    retry: false,
  });

  const diff = useQuery({
    queryKey: ["git-diff", workspaceId, path, baseParam],
    queryFn: () => api.gitDiff(workspaceId!, path, baseParam || undefined),
    enabled: Boolean(workspaceId && path) && diffMode,
    retry: false,
  });

  const dirty = draft !== null && draft !== (file.data?.content ?? "");

  const save = useMutation({
    mutationFn: () => api.saveFile(workspaceId!, path, draft ?? ""),
    onSuccess: (data) => {
      queryClient.setQueryData(["file", workspaceId, path], data);
      setDraft(null);
      toast.success(t("ex.saved"));
    },
    onError: (error: Error) =>
      toast.error(t("ex.saveFailed"), { description: error.message }),
  });

  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (
        (event.metaKey || event.ctrlKey) &&
        event.key.toLowerCase() === "s" &&
        dirty &&
        !diffMode
      ) {
        event.preventDefault();
        save.mutate();
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [dirty, diffMode, save]);

  const openFile = (nextPath: string, nextLine?: number) => {
    setParams(nextLine ? { path: nextPath, line: String(nextLine) } : { path: nextPath });
  };

  const copyPath = async () => {
    await navigator.clipboard.writeText(path);
    toast.success(t("ex.pathCopied"));
  };

  const handleCloseTab = (tabPath: string) => {
    if (!workspaceId) return;
    const remaining = tabs.filter((item) => item !== tabPath);
    closeTab(workspaceId, tabPath);
    if (tabPath === path) {
      const next = remaining[remaining.length - 1];
      setParams(next ? { path: next } : {});
    }
  };

  const commentRef = (comment: DiffComment) =>
    `${comment.path}:${comment.startLine}${
      comment.endLine === comment.startLine ? "" : `-${comment.endLine}`
    }`;

  const commentCode = (comment: DiffComment) => {
    const fence = comment.code.includes("```") ? "````" : "```";
    return `${fence}${comment.language ?? ""}\n${comment.code}\n${fence}`;
  };

  const sendComment = (comment: DiffComment) => {
    const ref = commentRef(comment);
    const code = commentCode(comment);
    setChatDraft({
      path: comment.path,
      startLine: comment.startLine,
      endLine: comment.endLine,
      code: comment.code,
      language: comment.language,
      prompt: t("chat.commentAskPrompt", { note: comment.note, ref, code }),
    });
    setCommentsOpen(false);
  };

  const sendAllComments = () => {
    if (!pathComments.length) return;
    const items = pathComments
      .map((comment, index) => {
        const ref = commentRef(comment);
        const code = commentCode(comment);
        return `${index + 1}. ${t("diff.commentBlock", {
          ref,
          note: comment.note,
          code,
        })}`;
      })
      .join("\n\n");
    const first = pathComments[0];
    setChatDraft({
      path: first.path,
      startLine: first.startLine,
      endLine: first.endLine,
      code: first.code,
      language: first.language,
      prompt: t("chat.reviewCommentsPrompt", { items }),
    });
    setCommentsOpen(false);
  };

  return (
    <div className="relative flex h-full min-h-0 flex-col">
      {tabs.length > 0 ? (
        <div className="flex h-8 shrink-0 items-stretch overflow-x-auto border-b border-line bg-ink-900/40">
          {tabs.map((tabPath) => {
            const active = tabPath === path;
            return (
              <div
                key={tabPath}
                className={cn(
                  "group flex max-w-[220px] shrink-0 items-center gap-1.5 border-r border-line px-2.5 text-micro",
                  active ? "bg-ink-950 text-slate-200" : "text-slate-500 hover:text-slate-300",
                )}
              >
                <button
                  type="button"
                  onClick={() => openFile(tabPath)}
                  className="min-w-0 truncate font-mono"
                  title={tabPath}
                >
                  {tabPath.split("/").pop()}
                </button>
                <button
                  type="button"
                  aria-label={t("common.close")}
                  onClick={() => handleCloseTab(tabPath)}
                  className="rounded p-0.5 text-slate-600 opacity-0 transition hover:text-slate-200 group-hover:opacity-100"
                >
                  <X className="h-3 w-3" />
                </button>
              </div>
            );
          })}
        </div>
      ) : null}

      <div className="flex h-9 shrink-0 items-center gap-2 border-b border-line px-3">
        {diffMode ? (
          <ArrowLeftRight className="hidden h-3.5 w-3.5 shrink-0 text-amber/80 sm:block" />
        ) : (
          <FileCode2 className="hidden h-3.5 w-3.5 shrink-0 text-accent/70 sm:block" />
        )}
        <div className="flex min-w-0 items-center gap-0.5 overflow-hidden font-mono text-meta">
          {path ? (
            path.split("/").map((part, index, parts) => (
              <span key={`${part}-${index}`} className="flex min-w-0 items-center gap-0.5">
                <span
                  className={cn(
                    "truncate",
                    index === parts.length - 1 ? "text-slate-200" : "text-slate-500",
                  )}
                >
                  {part}
                </span>
                {index < parts.length - 1 ? (
                  <ChevronRight className="h-3 w-3 shrink-0 text-slate-700" />
                ) : null}
              </span>
            ))
          ) : (
            <span className="text-slate-600">{t("ex.selectFile")}</span>
          )}
        </div>

        <div className="ml-auto flex items-center gap-1.5">
          {diffMode ? (
            <>
              <Badge>
                {baseParam
                  ? t("scm.diffBase", { base: baseParam })
                  : t("scm.diffHead")}
              </Badge>
              <div className="flex items-center rounded-md border border-line bg-ink-950/40 p-0.5 font-mono text-tiny">
                {DIFF_LAYOUTS.map((item) => (
                  <button
                    key={item.value}
                    type="button"
                    aria-pressed={diffLayout === item.value}
                    onClick={() => setDiffLayout(item.value)}
                    className={cn(
                      "rounded px-1.5 py-0.5 transition",
                      diffLayout === item.value
                        ? "bg-white/[0.08] text-slate-200"
                        : "text-slate-500 hover:text-slate-300",
                    )}
                  >
                    {t(item.labelKey)}
                  </button>
                ))}
              </div>
              <button
                type="button"
                aria-pressed={hideUnchanged}
                onClick={toggleHideUnchanged}
                title={t(hideUnchanged ? "scm.showUnchanged" : "scm.hideUnchanged")}
                className={cn(
                  "rounded-md border border-line px-1.5 py-0.5 font-mono text-tiny transition",
                  hideUnchanged
                    ? "bg-accent/10 text-accent-soft"
                    : "bg-white/[0.02] text-slate-500 hover:text-slate-300",
                )}
              >
                {t(hideUnchanged ? "scm.hideUnchanged" : "scm.showUnchanged")}
              </button>
              <button
                type="button"
                aria-pressed={commentsOpen}
                aria-label={t("diff.commentsTitle")}
                title={t("diff.commentsTitle")}
                onClick={() => setCommentsOpen((value) => !value)}
                className={cn(
                  "flex items-center gap-1 rounded-md border border-line px-1.5 py-0.5 font-mono text-tiny transition",
                  commentsOpen
                    ? "bg-accent/10 text-accent-soft"
                    : "bg-white/[0.02] text-slate-500 hover:text-slate-300",
                )}
              >
                <MessageSquare className="h-3 w-3" />
                {pathComments.length ? <span>{pathComments.length}</span> : null}
              </button>
              {diff.data?.truncated ? (
                <span className="hidden font-mono text-micro text-amber sm:inline">
                  {t("scm.truncated")}
                </span>
              ) : null}
              <Button size="icon" variant="ghost" onClick={copyPath} title={t("ex.copyPath")}>
                <Copy className="h-3.5 w-3.5" />
              </Button>
            </>
          ) : file.data ? (
            <>
              <Badge>{languageLabel(file.data.language)}</Badge>
              {isDoc ? (
                <>
                  <Badge
                    tone={
                      isContextDoc
                        ? "border-accent/25 bg-accent/10 text-accent-soft"
                        : undefined
                    }
                  >
                    {t(isContextDoc ? "docs.inContext" : "docs.project")}
                  </Badge>
                  <div className="flex items-center rounded-md border border-line bg-ink-950/40 p-0.5 font-mono text-tiny">
                    <button
                      type="button"
                      aria-pressed={docMode}
                      onClick={() => setDocMode("doc")}
                      className={cn(
                        "rounded px-1.5 py-0.5 transition",
                        docMode
                          ? "bg-white/[0.08] text-slate-200"
                          : "text-slate-500 hover:text-slate-300",
                      )}
                    >
                      {t("docs.preview")}
                    </button>
                    <button
                      type="button"
                      aria-pressed={!docMode}
                      onClick={() => setDocMode("source")}
                      className={cn(
                        "rounded px-1.5 py-0.5 transition",
                        !docMode
                          ? "bg-white/[0.08] text-slate-200"
                          : "text-slate-500 hover:text-slate-300",
                      )}
                    >
                      {t("docs.source")}
                    </button>
                  </div>
                </>
              ) : null}
              <span
                className="hidden font-mono text-micro text-slate-600 sm:inline"
                data-presentation-hide
              >
                {t("common.lines", { count: file.data.line_count })} ·{" "}
                {formatBytes(file.data.size_bytes)}
              </span>
              {dirty ? (
                <Button
                  size="sm"
                  variant="primary"
                  loading={save.isPending}
                  onClick={() => save.mutate()}
                  title={t("ex.saveHint")}
                >
                  <Save className="h-3.5 w-3.5" />
                  {t("ex.save")}
                </Button>
              ) : null}
              <Button size="icon" variant="ghost" onClick={copyPath} title={t("ex.copyPath")}>
                <Copy className="h-3.5 w-3.5" />
              </Button>
            </>
          ) : null}
        </div>
      </div>

      <div className="relative min-h-0 flex-1">
        {!path ? (
          <div className="flex h-full items-center justify-center p-6">
            <EmptyState
              icon={FileCode2}
              title={t("ex.openFile")}
              description={t("ex.openFileDesc", { shortcut: shortcut("K") })}
            />
          </div>
        ) : diffMode ? (
          diff.isLoading ? (
            <PageLoading label={t("scm.loadingDiff")} />
          ) : diff.isError ? (
            <div className="flex h-full items-center justify-center p-6">
              <EmptyState
                icon={Braces}
                title={t("scm.diffFailed")}
                description={(diff.error as Error).message}
              />
            </div>
          ) : !diff.data?.available ? (
            <div className="flex h-full items-center justify-center p-6">
              <EmptyState
                icon={Braces}
                title={t("scm.unavailable")}
                description={diff.data?.error || undefined}
              />
            </div>
          ) : diff.data.binary ? (
            <div className="flex h-full items-center justify-center p-6">
              <EmptyState icon={Braces} title={t("ex.binary")} description={t("ex.binaryDesc")} />
            </div>
          ) : (
            <Suspense fallback={<PageLoading label={t("scm.loadingDiff")} />}>
              <DiffViewer
                original={diff.data.original}
                modified={diff.data.modified}
                language={languageForPath(diff.data.path || path)}
                path={diff.data.path || path}
                workspaceId={workspaceId}
                layout={diffLayout}
                hideUnchanged={hideUnchanged}
                onAskAI={setChatDraft}
              />
            </Suspense>
          )
        ) : file.isLoading ? (
          <PageLoading label={t("ex.loadingSource")} />
        ) : file.isError ? (
          <div className="flex h-full items-center justify-center p-6">
            <EmptyState
              icon={Braces}
              title={t("ex.unreadable")}
              description={(file.error as Error).message}
            />
          </div>
        ) : file.data?.is_binary ? (
          <div className="flex h-full items-center justify-center p-6">
            <EmptyState icon={Braces} title={t("ex.binary")} description={t("ex.binaryDesc")} />
          </div>
        ) : isDoc && docMode ? (
          <div className="h-full overflow-y-auto bg-ink-950 px-6 py-5">
            <div className="mx-auto max-w-[880px]">
              <Markdown
                content={file.data?.content ?? ""}
                className="text-ui leading-[1.8] text-slate-300"
              />
            </div>
          </div>
        ) : (
          <Suspense fallback={<PageLoading label={t("ex.loadingSource")} />}>
            <CodeViewer
              content={draft ?? file.data?.content ?? ""}
              language={file.data?.language ?? null}
              path={path}
              line={line}
              editable={!file.data?.is_binary}
              onChange={setDraft}
            />
          </Suspense>
        )}

        {commentsOpen && diffMode ? (
        <aside className="absolute inset-y-0 right-0 z-30 flex w-[320px] flex-col border-l border-line bg-ink-900 shadow-2xl">
          <div className="flex h-9 shrink-0 items-center gap-1.5 border-b border-line px-2.5">
            <MessageSquare className="h-3.5 w-3.5 text-accent" />
            <span className="mono-label">{t("diff.commentsTitle")}</span>
            <span className="font-mono text-tiny text-slate-500">{pathComments.length}</span>
            <button
              type="button"
              onClick={() => setCommentsOpen(false)}
              aria-label={t("common.close")}
              className="ml-auto rounded p-0.5 text-slate-600 transition hover:text-slate-200"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
          <div className="min-h-0 flex-1 overflow-y-auto p-2">
            {pathComments.length ? (
              pathComments.map((comment) => (
                <div
                  key={comment.id}
                  className="mb-2 rounded-lg border border-line bg-white/[0.02] p-2"
                >
                  <div className="flex items-center gap-1.5">
                    <span className="min-w-0 flex-1 truncate font-mono text-tiny text-accent-soft">
                      {commentRef(comment)}
                    </span>
                    <button
                      type="button"
                      title={t("diff.deleteComment")}
                      aria-label={t("diff.deleteComment")}
                      onClick={() => removeComment(comment.id)}
                      className="rounded p-0.5 text-slate-600 transition hover:text-rose"
                    >
                      <Trash2 className="h-3 w-3" />
                    </button>
                  </div>
                  <p className="mt-1 whitespace-pre-wrap text-meta leading-relaxed text-slate-300">
                    {comment.note}
                  </p>
                  <pre className="mt-1.5 max-h-24 overflow-auto whitespace-pre-wrap rounded border border-line bg-ink-950/60 p-1.5 font-mono text-tiny text-slate-500">
                    {comment.code}
                  </pre>
                  <div className="mt-1.5 flex justify-end">
                    <Button size="sm" variant="secondary" onClick={() => sendComment(comment)}>
                      <Send className="h-3 w-3" />
                      {t("diff.sendToChat")}
                    </Button>
                  </div>
                </div>
              ))
            ) : (
              <div className="px-2 py-6 text-center">
                <p className="text-meta text-slate-500">{t("diff.commentsEmpty")}</p>
                <p className="mt-1 text-tiny leading-relaxed text-slate-600">
                  {t("diff.commentsEmptyHint")}
                </p>
              </div>
            )}
          </div>
          {pathComments.length ? (
            <div className="shrink-0 border-t border-line p-2">
              <Button
                size="sm"
                variant="primary"
                className="w-full justify-center"
                onClick={sendAllComments}
              >
                <Send className="h-3 w-3" />
                {t("diff.sendAll")}
              </Button>
            </div>
          ) : null}
        </aside>
        ) : null}
      </div>
    </div>
  );
}
