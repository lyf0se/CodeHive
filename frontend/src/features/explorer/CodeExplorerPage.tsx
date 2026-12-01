import { lazy, Suspense, useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeftRight,
  ArrowUpRight,
  Braces,
  ChevronRight,
  Command,
  Copy,
  Database,
  FileCode2,
  FileDiff,
  FolderOpen,
  MessageSquare,
  Save,
  Send,
  Sparkles,
  Terminal,
  Trash2,
  X,
} from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { toast } from "sonner";

import { useWorkspaceContext } from "@/app/context";
import { Logo } from "@/components/layout/Logo";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { Markdown } from "@/components/ui/Markdown";
import { PaneHeader, PaneHeaderButton } from "@/components/ui/PaneHeader";
import { PageLoading } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import { cn, formatBytes, languageForPath, languageLabel, shiftShortcut, shortcut } from "@/lib/utils";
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
  const {
    workspace,
    openAi,
    openQuickOpen,
    openCommandPalette,
    togglePanel,
  } = useWorkspaceContext();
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

  // 与顶栏、侧栏共享 Git 状态缓存，用于在启动台和源码头快捷跳转 Diff。
  const git = useQuery({
    queryKey: ["git", workspaceId],
    queryFn: () => api.gitStatus(workspaceId!),
    enabled: Boolean(workspaceId),
    staleTime: 15_000,
  });

  const gitChanges = useMemo(
    () => (git.data?.available ? git.data.changes : []),
    [git.data],
  );
  const currentHasChange = useMemo(
    () => Boolean(path && gitChanges.some((c) => c.path === path)),
    [gitChanges, path],
  );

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
        <div className="flex h-9 shrink-0 items-stretch overflow-x-auto border-b border-line bg-ink-900/55">
          {tabs.map((tabPath) => {
            const active = tabPath === path && !diffMode;
            const tabDirty = tabPath === path && dirty;
            return (
              <div
                key={tabPath}
                className={cn(
                  "group relative flex max-w-[220px] shrink-0 items-center gap-1.5 border-r border-line px-3 text-micro transition",
                  active
                    ? "bg-ink-950 font-medium text-slate-100"
                    : "text-slate-500 hover:bg-white/[0.03] hover:text-slate-300",
                )}
              >
                {active ? (
                  <span
                    aria-hidden="true"
                    className="absolute inset-x-0 top-0 h-[2px] bg-accent"
                  />
                ) : null}
                <button
                  type="button"
                  onClick={() => openFile(tabPath)}
                  className="flex min-w-0 cursor-pointer items-center gap-1.5 truncate font-mono"
                  title={tabPath}
                >
                  <span
                    className={cn(
                      "h-1.5 w-1.5 shrink-0 rounded-full",
                      tabDirty
                        ? "bg-amber"
                        : active
                          ? "bg-accent"
                          : "bg-slate-600",
                    )}
                  />
                  <span className="truncate">{tabPath.split("/").pop()}</span>
                </button>
                <button
                  type="button"
                  aria-label={t("common.close")}
                  onClick={() => handleCloseTab(tabPath)}
                  className={cn(
                    "cursor-pointer rounded p-0.5 text-slate-500 transition hover:bg-white/[0.08] hover:text-slate-100",
                    active ? "opacity-80 hover:opacity-100" : "opacity-0 group-hover:opacity-100",
                  )}
                >
                  <X className="h-3 w-3" />
                </button>
              </div>
            );
          })}
        </div>
      ) : null}

      <PaneHeader
        icon={
          diffMode ? (
            <ArrowLeftRight className="hidden h-3.5 w-3.5 shrink-0 text-amber/80 sm:block" />
          ) : (
            <FileCode2 className="hidden h-3.5 w-3.5 shrink-0 text-accent/70 sm:block" />
          )
        }
        meta={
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
        }
        actions={
          <div className="flex items-center gap-1.5">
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
              {currentHasChange ? (
                <Button
                  size="sm"
                  variant="outline"
                  onClick={() => setParams({ path, diff: "1" })}
                  title={t("scm.viewDiff")}
                  className="h-6 px-2 text-tiny"
                >
                  <ArrowLeftRight className="h-3 w-3" />
                  <span className="hidden sm:inline">Diff</span>
                </Button>
              ) : null}
              <Button size="icon" variant="ghost" onClick={copyPath} title={t("ex.copyPath")}>
                <Copy className="h-3.5 w-3.5" />
              </Button>
            </>
          ) : null}
          </div>
        }
      />

      <div className="relative min-h-0 flex-1">
        {!path ? (
          <div className="workbench-dot-grid relative flex h-full items-center justify-center overflow-y-auto p-6">
            <div className="pointer-events-none absolute inset-x-0 top-0 h-44 bg-gradient-to-b from-accent/[0.05] to-transparent" />
            <div className="relative w-full max-w-[680px] space-y-6">
              {/* 启动台品牌头部 */}
              <div className="panel relative overflow-hidden p-6">
                <div className="pointer-events-none absolute -right-12 -top-12 h-40 w-40 rounded-full bg-accent/10 blur-3xl" />
                <div className="relative flex flex-col gap-4 sm:flex-row sm:items-center sm:justify-between">
                  <div className="flex items-start gap-3.5">
                    <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl border border-accent/25 bg-accent/[0.08]">
                      <Logo size={24} />
                    </div>
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <h1 className="text-base font-semibold tracking-tight text-slate-100">
                          {t("ex.openFile")}
                        </h1>
                        {workspace ? (
                          <Badge tone="border-accent/25 bg-accent/10 text-accent-soft">
                            {workspace.name}
                          </Badge>
                        ) : null}
                      </div>
                      <p className="mt-1 text-xs leading-relaxed text-slate-400">
                        {t("ex.openFileDesc", { shortcut: shortcut("K") })}
                      </p>
                    </div>
                  </div>
                  {workspace ? (
                    <div className="flex shrink-0 items-center gap-1.5">
                      <Badge>{languageLabel(workspace.primary_language)}</Badge>
                      <Badge
                        dot
                        tone={
                          workspace.active_index_job_id
                            ? "border-mint/25 bg-mint/10 text-mint"
                            : "border-amber/25 bg-amber/10 text-amber"
                        }
                      >
                        <Database className="h-2.5 w-2.5" />
                        {workspace.active_index_job_id ? t("ws.indexReady") : t("ws.noIndex")}
                      </Badge>
                    </div>
                  ) : null}
                </div>

                {/* 4 宫格快速进入工程流水线 */}
                <div className="relative mt-5 grid gap-2.5 sm:grid-cols-2">
                  <button
                    type="button"
                    onClick={() => openAi?.()}
                    className="group flex cursor-pointer items-start gap-3 rounded-xl border border-accent/25 bg-accent/[0.06] p-3.5 text-left transition hover:border-accent/50 hover:bg-accent/[0.11]"
                  >
                    <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-accent/30 bg-accent/15 text-accent">
                      <Sparkles className="h-4 w-4" />
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-slate-100">
                          唤醒 AI 研发助手
                        </span>
                        <ArrowUpRight className="h-3.5 w-3.5 text-accent/70 transition-transform group-hover:translate-x-0.5 group-hover:-translate-y-0.5" />
                      </div>
                      <p className="mt-0.5 text-micro text-slate-400">
                        结合代码知识库检索、规划拆解并自动编写代码
                      </p>
                    </div>
                  </button>

                  <button
                    type="button"
                    onClick={() => openQuickOpen?.()}
                    className="group flex cursor-pointer items-start gap-3 rounded-xl border border-line bg-white/[0.025] p-3.5 text-left transition hover:border-line-strong hover:bg-white/[0.05]"
                  >
                    <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-line bg-white/[0.04] text-slate-300">
                      <FolderOpen className="h-4 w-4" />
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-slate-100">
                          快速跳转文件
                        </span>
                        <span className="rounded border border-line bg-ink-950/70 px-1.5 py-0.5 font-mono text-tiny text-slate-400">
                          {shortcut("K")}
                        </span>
                      </div>
                      <p className="mt-0.5 text-micro text-slate-400">
                        模糊定位仓库源码，选中代码可直接问 AI
                      </p>
                    </div>
                  </button>

                  <button
                    type="button"
                    onClick={() => openCommandPalette?.()}
                    className="group flex cursor-pointer items-start gap-3 rounded-xl border border-line bg-white/[0.025] p-3.5 text-left transition hover:border-line-strong hover:bg-white/[0.05]"
                  >
                    <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-line bg-white/[0.04] text-slate-300">
                      <Command className="h-4 w-4" />
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-slate-100">
                          全局命令面板
                        </span>
                        <span className="rounded border border-line bg-ink-950/70 px-1.5 py-0.5 font-mono text-tiny text-slate-400">
                          {shiftShortcut("P")}
                        </span>
                      </div>
                      <p className="mt-0.5 text-micro text-slate-400">
                        切换工作区、重建索引、跳转近期对话与面板控制
                      </p>
                    </div>
                  </button>

                  <button
                    type="button"
                    onClick={() => togglePanel?.()}
                    className="group flex cursor-pointer items-start gap-3 rounded-xl border border-line bg-white/[0.025] p-3.5 text-left transition hover:border-line-strong hover:bg-white/[0.05]"
                  >
                    <div className="flex h-8 w-8 shrink-0 items-center justify-center rounded-lg border border-line bg-white/[0.04] text-slate-300">
                      <Terminal className="h-4 w-4" />
                    </div>
                    <div className="min-w-0 flex-1">
                      <div className="flex items-center justify-between gap-2">
                        <span className="text-xs font-semibold text-slate-100">
                          集成终端与构建
                        </span>
                        <span className="rounded border border-line bg-ink-950/70 px-1.5 py-0.5 font-mono text-tiny text-slate-400">
                          {shortcut("J")}
                        </span>
                      </div>
                      <p className="mt-0.5 text-micro text-slate-400">
                        多会话流式终端输出，随时执行测试与工程脚本
                      </p>
                    </div>
                  </button>
                </div>
              </div>

              {/* 工作区未提交改动速览 */}
              {gitChanges.length > 0 ? (
                <div className="panel p-4">
                  <div className="flex items-center justify-between pb-2.5">
                    <div className="flex items-center gap-2">
                      <FileDiff className="h-3.5 w-3.5 text-amber" />
                      <span className="mono-label">
                        {t("scm.changes", { count: gitChanges.length })}
                      </span>
                    </div>
                    <span className="font-mono text-tiny text-slate-500">
                      点击直接进入 Diff 审查
                    </span>
                  </div>
                  <div className="grid gap-1.5 sm:grid-cols-2">
                    {gitChanges.slice(0, 6).map((change) => (
                      <button
                        key={`${change.status}-${change.path}`}
                        type="button"
                        onClick={() => setParams({ path: change.path, diff: "1" })}
                        className="flex cursor-pointer items-center gap-2 rounded-lg border border-line bg-white/[0.02] px-2.5 py-1.5 text-left font-mono text-micro transition hover:border-accent/35 hover:bg-accent/[0.05]"
                      >
                        <span
                          className={cn(
                            "w-4 shrink-0 text-center font-semibold",
                            change.status.includes("D")
                              ? "text-rose"
                              : change.status.includes("A") || change.status === "??"
                                ? "text-mint"
                                : "text-amber",
                          )}
                        >
                          {change.status}
                        </span>
                        <span className="min-w-0 flex-1 truncate text-slate-300">
                          {change.path}
                        </span>
                      </button>
                    ))}
                  </div>
                </div>
              ) : null}
            </div>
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
              onAskAI={setChatDraft}
            />
          </Suspense>
        )}

        {commentsOpen && diffMode ? (
        <aside className="float-surface absolute inset-y-0 right-0 z-30 flex w-[320px] flex-col border-l border-line-strong">
          <PaneHeader
            icon={<MessageSquare className="h-3.5 w-3.5 text-accent" />}
            title={t("diff.commentsTitle")}
            count={pathComments.length}
            actions={
              <PaneHeaderButton
                label={t("common.close")}
                onClick={() => setCommentsOpen(false)}
              >
                <X className="h-3.5 w-3.5" />
              </PaneHeaderButton>
            }
          />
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
