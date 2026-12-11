import { lazy, Suspense, useEffect, useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ArrowLeftRight,
  ArrowUpRight,
  Braces,
  ChevronRight,
  Command,
  Copy,
  ExternalLink,
  FolderOpen,
  Image as ImageIcon,
  MessageSquare,
  Monitor,
  RefreshCw,
  Save,
  Send,
  Smartphone,
  Square,
  Terminal,
  Trash2,
  X,
} from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { toast } from "sonner";

import { useWorkspaceContext } from "@/app/context";
import { AgentAvatar } from "@/components/layout/AgentAvatar";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { Markdown } from "@/components/ui/Markdown";
import { PaneHeader, PaneHeaderButton } from "@/components/ui/PaneHeader";
import { PageLoading } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api, workspaceFilePreviewUrl, workspaceFileRawUrl } from "@/lib/api";
import { cn, formatBytes, languageForPath, languageLabel, shiftShortcut, shortcut } from "@/lib/utils";
import { useChatDraftStore } from "@/store/chatDraft";
import { commentsFor, useDiffComments, type DiffComment } from "@/store/diffComments";
import { useDiffPreferences, type DiffLayout } from "@/store/diff";
import { useTabsStore } from "@/store/tabs";

const EMPTY_TABS: string[] = [];

const SVG_EXT_RE = /\.svg$/i;
const RASTER_IMAGE_EXT_RE = /\.(png|jpe?g|gif|webp|ico|bmp|avif)$/i;
const HTML_EXT_RE = /\.(?:html|htm)$/i;
const IMAGE_ZOOM_OPTIONS: Array<{ value: "fit" | number; labelKey?: string; label?: string }> = [
  { value: "fit", labelKey: "ex.imageFit" },
  { value: 50, label: "50%" },
  { value: 100, label: "100%" },
  { value: 150, label: "150%" },
  { value: 200, label: "200%" },
];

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
  const isSvg = SVG_EXT_RE.test(path);
  const isRasterImage = RASTER_IMAGE_EXT_RE.test(path);
  const isImage = isSvg || isRasterImage;
  const isHtml = HTML_EXT_RE.test(path);
  const isContextDoc = [
    "AGENT.md",
    ".codehive/AGENT.md",
    ".codehive/memory.md",
  ].includes(path);
  const docMode = isDoc && params.get("view") !== "source";
  const imagePreviewMode = isSvg ? params.get("view") !== "source" : isRasterImage;
  const htmlPreviewMode = isHtml && params.get("view") === "preview";
  const setDocMode = (mode: "doc" | "source") => {
    const next = new URLSearchParams(params);
    next.set("view", mode);
    setParams(next);
  };
  const setImageViewMode = (mode: "preview" | "source") => {
    const next = new URLSearchParams(params);
    next.set("view", mode);
    setParams(next);
  };
  const setHtmlViewMode = (mode: "preview" | "source") => {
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
  const [imageBg, setImageBg] = useState<"checker" | "light" | "dark">("checker");
  const [imageZoom, setImageZoom] = useState<"fit" | number>("fit");
  const [imageRev, setImageRev] = useState(0);
  const [imageSize, setImageSize] = useState<{ width: number; height: number } | null>(null);
  const [imageLoadError, setImageLoadError] = useState(false);
  const [svgBlobUrl, setSvgBlobUrl] = useState<string | null>(null);
  const [htmlViewport, setHtmlViewport] = useState<"desktop" | "square" | "mobile">("desktop");
  const [htmlRev, setHtmlRev] = useState(0);

  useEffect(() => {
    setDraft(null);
    setImageSize(null);
    setImageLoadError(false);
    setHtmlViewport("desktop");
    setHtmlRev(0);
  }, [path, diffMode]);

  useEffect(() => {
    setCommentsOpen(false);
  }, [path, diffMode]);

  // 与顶栏、侧栏共享 Git 状态缓存，用于在启动台和源码头快捷跳转 Diff，并在非 Git 仓库自动回退普通打开。
  const git = useQuery({
    queryKey: ["git", workspaceId],
    queryFn: () => api.gitStatus(workspaceId!),
    enabled: Boolean(workspaceId),
    staleTime: 15_000,
  });

  const diff = useQuery({
    queryKey: ["git-diff", workspaceId, path, baseParam],
    queryFn: () => api.gitDiff(workspaceId!, path, baseParam || undefined),
    enabled: Boolean(workspaceId && path) && diffMode && !isRasterImage && git.data?.available !== false,
    retry: false,
  });

  // 非 Git 工作区或光栅图片即使链接携带 &diff=1，也自动降级为正常文件/图片预览视图。
  const effectiveDiffMode =
    diffMode &&
    !isRasterImage &&
    git.data?.available !== false &&
    (!diff.data || diff.data.available);

  useEffect(() => {
    // diff 是临时视图，不写进编辑器标签页；已降级为正常视图时允许写入标签页。
    if (workspaceId && path && !effectiveDiffMode) openTab(workspaceId, path);
  }, [workspaceId, path, effectiveDiffMode, openTab]);

  const file = useQuery({
    queryKey: ["file", workspaceId, path],
    queryFn: () => api.file(workspaceId!, path),
    enabled: Boolean(workspaceId && path) && !effectiveDiffMode && !isRasterImage,
    retry: false,
  });

  const svgSource = isSvg ? (draft ?? file.data?.content ?? "") : "";
  useEffect(() => {
    if (!isSvg || !svgSource || typeof URL.createObjectURL !== "function") {
      setSvgBlobUrl(null);
      return;
    }
    const blobUrl = URL.createObjectURL(
      new Blob([svgSource], { type: "image/svg+xml;charset=utf-8" }),
    );
    setSvgBlobUrl(blobUrl);
    return () => {
      URL.revokeObjectURL(blobUrl);
    };
  }, [isSvg, svgSource]);

  const previewImageUrl = useMemo(() => {
    if (!workspaceId || !path || !isImage) return "";
    if (isSvg) {
      return svgBlobUrl || workspaceFileRawUrl(workspaceId, path, imageRev);
    }
    return workspaceFileRawUrl(workspaceId, path, imageRev);
  }, [workspaceId, path, isImage, isSvg, svgBlobUrl, imageRev]);

  const previewHtmlUrl = useMemo(() => {
    if (!workspaceId || !path || !isHtml) return "";
    return workspaceFilePreviewUrl(workspaceId, path, htmlRev);
  }, [workspaceId, path, isHtml, htmlRev]);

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
      void queryClient.invalidateQueries({ queryKey: ["git", workspaceId] });
      void queryClient.invalidateQueries({ queryKey: ["git-diff", workspaceId] });
      setDraft(null);
      setHtmlRev((value) => value + 1);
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
        !effectiveDiffMode
      ) {
        event.preventDefault();
        save.mutate();
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [dirty, effectiveDiffMode, save]);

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
        <div className="flex h-9 shrink-0 items-stretch overflow-x-auto border-b border-line">
          {tabs.map((tabPath) => {
            const active = tabPath === path && !effectiveDiffMode;
            const tabDirty = tabPath === path && dirty;
            return (
              <div
                key={tabPath}
                className={cn(
                  "group relative flex max-w-[220px] shrink-0 items-center gap-1.5 border-r border-line px-3 text-micro transition-colors duration-150",
                  active
                    ? "bg-[var(--surface-raised)] font-medium text-slate-100"
                    : "text-slate-500 hover:bg-[var(--surface-hover)] hover:text-slate-300",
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
                  {tabDirty ? (
                    <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-amber" />
                  ) : null}
                  <span className="truncate">{tabPath.split("/").pop()}</span>
                </button>
                <button
                  type="button"
                  aria-label={t("common.close")}
                  onClick={() => handleCloseTab(tabPath)}
                  className={cn(
                    "cursor-pointer rounded p-0.5 text-slate-500 transition-colors duration-150 hover:bg-[var(--surface-hover)] hover:text-slate-100",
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
                    <ChevronRight className="h-3 w-3 shrink-0 text-slate-600" />
                  ) : null}
                </span>
              ))
            ) : (
              <span className="text-slate-500">{t("ex.selectFile")}</span>
            )}
          </div>
        }
        actions={
          <div className="flex items-center gap-1.5">
          {effectiveDiffMode ? (
            <>
              <span className="text-micro text-slate-500">
                {baseParam
                  ? t("scm.diffBase", { base: baseParam })
                  : t("scm.diffHead")}
              </span>
              {/* 模式选择统一用连接式分段控件，不堆独立描边按钮 */}
              <div className="flex items-center rounded-md bg-[var(--surface-sunken)] p-0.5 text-micro">
                {DIFF_LAYOUTS.map((item) => (
                  <button
                    key={item.value}
                    type="button"
                    aria-pressed={diffLayout === item.value}
                    onClick={() => setDiffLayout(item.value)}
                    className={cn(
                      "cursor-pointer rounded px-2 py-0.5 transition-colors duration-150",
                      diffLayout === item.value
                        ? "bg-[var(--surface-active)] text-slate-100"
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
                  "cursor-pointer rounded-md px-2 py-1 text-micro transition-colors duration-150",
                  hideUnchanged
                    ? "bg-accent/12 text-accent-soft"
                    : "text-slate-500 hover:bg-[var(--surface-hover)] hover:text-slate-300",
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
                  "flex cursor-pointer items-center gap-1 rounded-md px-2 py-1 text-micro transition-colors duration-150",
                  commentsOpen
                    ? "bg-accent/12 text-accent-soft"
                    : "text-slate-500 hover:bg-[var(--surface-hover)] hover:text-slate-300",
                )}
              >
                <MessageSquare className="h-3 w-3" />
                {pathComments.length ? (
                  <span className="tabular-nums">{pathComments.length}</span>
                ) : null}
              </button>
              {diff.data?.truncated ? (
                <span className="hidden text-micro text-amber sm:inline">
                  {t("scm.truncated")}
                </span>
              ) : null}
              <Button size="icon" variant="ghost" onClick={copyPath} title={t("ex.copyPath")}>
                <Copy className="h-3.5 w-3.5" />
              </Button>
            </>
          ) : file.data || isRasterImage || htmlPreviewMode ? (
            <>
              <span className="text-micro text-slate-500">
                {isImage
                  ? isSvg
                    ? "SVG"
                    : path.split(".").pop()?.toUpperCase() || t("ex.imagePreview")
                  : languageLabel(file.data?.language)}
                {isDoc ? ` · ${t(isContextDoc ? "docs.inContext" : "docs.project")}` : ""}
              </span>
              {isDoc ? (
                <div className="flex items-center rounded-md bg-[var(--surface-sunken)] p-0.5 text-micro">
                  <button
                    type="button"
                    aria-pressed={docMode}
                    onClick={() => setDocMode("doc")}
                    className={cn(
                      "cursor-pointer rounded px-2 py-0.5 transition-colors duration-150",
                      docMode
                        ? "bg-[var(--surface-active)] text-slate-100"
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
                      "cursor-pointer rounded px-2 py-0.5 transition-colors duration-150",
                      !docMode
                        ? "bg-[var(--surface-active)] text-slate-100"
                        : "text-slate-500 hover:text-slate-300",
                    )}
                  >
                    {t("docs.source")}
                  </button>
                </div>
              ) : null}
              {isSvg ? (
                <div className="flex items-center rounded-md bg-[var(--surface-sunken)] p-0.5 text-micro">
                  <button
                    type="button"
                    aria-pressed={imagePreviewMode}
                    onClick={() => setImageViewMode("preview")}
                    className={cn(
                      "cursor-pointer rounded px-2 py-0.5 transition-colors duration-150",
                      imagePreviewMode
                        ? "bg-[var(--surface-active)] text-slate-100"
                        : "text-slate-500 hover:text-slate-300",
                    )}
                  >
                    {t("docs.preview")}
                  </button>
                  <button
                    type="button"
                    aria-pressed={!imagePreviewMode}
                    onClick={() => setImageViewMode("source")}
                    className={cn(
                      "cursor-pointer rounded px-2 py-0.5 transition-colors duration-150",
                      !imagePreviewMode
                        ? "bg-[var(--surface-active)] text-slate-100"
                        : "text-slate-500 hover:text-slate-300",
                    )}
                  >
                    {t("docs.source")}
                  </button>
                </div>
              ) : null}
              {isHtml ? (
                <div className="flex items-center rounded-md bg-[var(--surface-sunken)] p-0.5 text-micro">
                  <button
                    type="button"
                    data-testid="html-mode-preview"
                    aria-pressed={htmlPreviewMode}
                    onClick={() => setHtmlViewMode("preview")}
                    className={cn(
                      "cursor-pointer rounded px-2 py-0.5 transition-colors duration-150",
                      htmlPreviewMode
                        ? "bg-[var(--surface-active)] text-slate-100"
                        : "text-slate-500 hover:text-slate-300",
                    )}
                  >
                    {t("ex.htmlPreview")}
                  </button>
                  <button
                    type="button"
                    data-testid="html-mode-source"
                    aria-pressed={!htmlPreviewMode}
                    onClick={() => setHtmlViewMode("source")}
                    className={cn(
                      "cursor-pointer rounded px-2 py-0.5 transition-colors duration-150",
                      !htmlPreviewMode
                        ? "bg-[var(--surface-active)] text-slate-100"
                        : "text-slate-500 hover:text-slate-300",
                    )}
                  >
                    {t("docs.source")}
                  </button>
                </div>
              ) : null}
              {htmlPreviewMode ? (
                <>
                  <div className="hidden items-center rounded-md bg-[var(--surface-sunken)] p-0.5 text-micro sm:flex">
                    <button
                      type="button"
                      data-testid="html-viewport-desktop"
                      aria-pressed={htmlViewport === "desktop"}
                      onClick={() => setHtmlViewport("desktop")}
                      className={cn(
                        "inline-flex cursor-pointer items-center gap-1 rounded px-2 py-0.5 transition-colors duration-150",
                        htmlViewport === "desktop"
                          ? "bg-[var(--surface-active)] text-slate-100"
                          : "text-slate-500 hover:text-slate-300",
                      )}
                    >
                      <Monitor className="h-3 w-3" />
                      <span>{t("ex.htmlDesktop")}</span>
                    </button>
                    <button
                      type="button"
                      data-testid="html-viewport-square"
                      aria-pressed={htmlViewport === "square"}
                      onClick={() => setHtmlViewport("square")}
                      className={cn(
                        "inline-flex cursor-pointer items-center gap-1 rounded px-2 py-0.5 transition-colors duration-150",
                        htmlViewport === "square"
                          ? "bg-[var(--surface-active)] text-slate-100"
                          : "text-slate-500 hover:text-slate-300",
                      )}
                    >
                      <Square className="h-3 w-3" />
                      <span>{t("ex.htmlSquare")}</span>
                    </button>
                    <button
                      type="button"
                      data-testid="html-viewport-mobile"
                      aria-pressed={htmlViewport === "mobile"}
                      onClick={() => setHtmlViewport("mobile")}
                      className={cn(
                        "inline-flex cursor-pointer items-center gap-1 rounded px-2 py-0.5 transition-colors duration-150",
                        htmlViewport === "mobile"
                          ? "bg-[var(--surface-active)] text-slate-100"
                          : "text-slate-500 hover:text-slate-300",
                      )}
                    >
                      <Smartphone className="h-3 w-3" />
                      <span>{t("ex.htmlMobile")}</span>
                    </button>
                  </div>
                  <Button
                    size="icon"
                    variant="ghost"
                    title={t("ex.imageRefresh")}
                    onClick={() => setHtmlRev((value) => value + 1)}
                  >
                    <RefreshCw className="h-3.5 w-3.5" />
                  </Button>
                  {previewHtmlUrl ? (
                    <a
                      href={previewHtmlUrl}
                      target="_blank"
                      rel="noopener noreferrer"
                      title={t("ex.htmlOpenNewTab")}
                      aria-label={t("ex.htmlOpenNewTab")}
                      className="inline-flex h-7 w-7 items-center justify-center rounded-md text-slate-400 transition-colors hover:bg-[var(--surface-hover)] hover:text-slate-100"
                    >
                      <ExternalLink className="h-3.5 w-3.5" />
                    </a>
                  ) : null}
                </>
              ) : null}
              {isImage && imagePreviewMode ? (
                <>
                  <div className="hidden items-center rounded-md bg-[var(--surface-sunken)] p-0.5 text-micro sm:flex">
                    {(
                      [
                        { key: "checker", labelKey: "ex.imageBgChecker" },
                        { key: "light", labelKey: "ex.imageBgLight" },
                        { key: "dark", labelKey: "ex.imageBgDark" },
                      ] as const
                    ).map((bg) => (
                      <button
                        key={bg.key}
                        type="button"
                        aria-pressed={imageBg === bg.key}
                        onClick={() => setImageBg(bg.key)}
                        className={cn(
                          "cursor-pointer rounded px-2 py-0.5 transition-colors duration-150",
                          imageBg === bg.key
                            ? "bg-[var(--surface-active)] text-slate-100"
                            : "text-slate-500 hover:text-slate-300",
                        )}
                      >
                        {t(bg.labelKey)}
                      </button>
                    ))}
                  </div>
                  <div className="hidden items-center rounded-md bg-[var(--surface-sunken)] p-0.5 text-micro md:flex">
                    {IMAGE_ZOOM_OPTIONS.map((zoomOpt) => (
                      <button
                        key={String(zoomOpt.value)}
                        type="button"
                        aria-pressed={imageZoom === zoomOpt.value}
                        onClick={() => setImageZoom(zoomOpt.value)}
                        className={cn(
                          "cursor-pointer rounded px-2 py-0.5 tabular-nums transition-colors duration-150",
                          imageZoom === zoomOpt.value
                            ? "bg-[var(--surface-active)] text-slate-100"
                            : "text-slate-500 hover:text-slate-300",
                        )}
                      >
                        {zoomOpt.labelKey ? t(zoomOpt.labelKey) : zoomOpt.label}
                      </button>
                    ))}
                  </div>
                  {imageSize ? (
                    <span className="hidden font-mono text-micro tabular-nums text-slate-500 lg:inline">
                      {imageSize.width} × {imageSize.height}
                    </span>
                  ) : null}
                  <Button
                    size="icon"
                    variant="ghost"
                    title={t("ex.imageRefresh")}
                    onClick={() => {
                      setImageLoadError(false);
                      setImageSize(null);
                      setImageRev((value) => value + 1);
                      if (isSvg) void file.refetch();
                    }}
                  >
                    <RefreshCw className="h-3.5 w-3.5" />
                  </Button>
                </>
              ) : null}
              {file.data ? (
                <span
                  className="hidden text-micro tabular-nums text-slate-500 sm:inline"
                  data-presentation-hide
                >
                  {t("common.lines", { count: file.data.line_count })} ·{" "}
                  {formatBytes(file.data.size_bytes)}
                </span>
              ) : null}
              {dirty && !isRasterImage ? (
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
              {currentHasChange && !isRasterImage ? (
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => setParams({ path, diff: "1" })}
                  title={t("scm.viewDiff")}
                >
                  <ArrowLeftRight className="h-3.5 w-3.5" />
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
          <div className="@container scroll-list h-full px-6 py-7 sm:px-12 sm:py-11">
            <div className="mx-auto w-full max-w-[1000px]">
              {/*
                工作区标题区：杂志式排版 —— 大字号标题 + 极紧字距，
                状态事实用小号等宽字排在标题下方，右侧留白不填内容。
                不套卡片：标题本身就是层级，不需要边框来证明。
              */}
              <header className="border-b border-line pb-7">
                <h1 className="text-[34px] leading-[1.1] font-semibold tracking-[-0.035em] text-slate-100">
                  {workspace?.name ?? t("ex.openFile")}
                </h1>
                <p className="mt-3 flex flex-wrap items-center gap-x-3 gap-y-1 text-meta text-slate-500">
                  <span>{languageLabel(workspace?.primary_language)}</span>
                  <span aria-hidden="true" className="text-slate-700">/</span>
                  <span className="inline-flex items-center gap-1.5">
                    <span
                      className={cn(
                        "h-1.5 w-1.5 rounded-full",
                        workspace?.active_index_job_id ? "bg-mint" : "bg-amber",
                      )}
                    />
                    {workspace?.active_index_job_id ? t("ws.indexReady") : t("ws.noIndex")}
                  </span>
                  {git.data?.available && git.data.branch ? (
                    <>
                      <span aria-hidden="true" className="text-slate-700">/</span>
                      <span className="font-mono">{git.data.branch}</span>
                    </>
                  ) : null}
                </p>
              </header>

              {/*
                动作区：主行动做成一张实底卡片（唯一的「重量级」元素），
                快捷入口退成一行轻量的键位提示 —— 主次分明，不再是三格等宽模板。
              */}
              <section className="mt-8">
                <button
                  type="button"
                  onClick={() => openAi?.()}
                  className="group lift-on-hover flex w-full cursor-pointer items-center gap-4 rounded-xl border border-accent/25 bg-[var(--surface-selected)] px-5 py-4 text-left hover:border-accent/45 hover:bg-[var(--surface-selected-hover)]"
                >
                  <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-xl border border-accent/25 bg-[var(--surface-raised)] shadow-[0_2px_8px_-3px_rgba(0,0,0,0.12)]">
                    <AgentAvatar size={36} />
                  </span>
                  <span className="min-w-0 flex-1">
                    <span className="block text-[14px] font-semibold tracking-[-0.01em] text-slate-100">
                      唤醒 AI 研发助手
                    </span>
                    <span className="mt-1 block text-meta text-slate-400">
                      描述目标，智能体在当前代码库内检索、修改并验证
                    </span>
                  </span>
                  <ArrowUpRight className="h-4 w-4 shrink-0 text-accent transition-transform duration-150 group-hover:translate-x-0.5 group-hover:-translate-y-0.5" />
                </button>

                {/* 快捷入口：基于容器宽度三列等分铺满整行（窄屏自动回落单列），与主行动卡片左右对齐 */}
                <div className="mt-4 grid grid-cols-1 gap-2 @[560px]:grid-cols-3">
                  {[
                    {
                      icon: FolderOpen,
                      label: "快速跳转文件",
                      keys: shortcut("P"),
                      onClick: () => openQuickOpen?.(),
                    },
                    {
                      icon: Command,
                      label: "全局命令面板",
                      keys: shiftShortcut("P"),
                      onClick: () => openCommandPalette?.(),
                    },
                    {
                      icon: Terminal,
                      label: "集成终端与构建",
                      keys: shortcut("J"),
                      onClick: () => togglePanel?.(),
                    },
                  ].map((item) => (
                    <button
                      key={item.label}
                      type="button"
                      onClick={item.onClick}
                      className="pressable group flex w-full cursor-pointer items-center justify-between gap-2 rounded-lg border border-line/80 bg-[var(--surface-panel)] px-3 py-2 text-left transition-colors duration-150 hover:border-line hover:bg-[var(--surface-hover)] hover:text-slate-200"
                    >
                      <span className="flex min-w-0 items-center gap-2">
                        <item.icon className="h-3.5 w-3.5 shrink-0 text-slate-500 transition-colors duration-150 group-hover:text-slate-300" />
                        <span className="truncate text-meta text-slate-400 group-hover:text-slate-200">
                          {item.label}
                        </span>
                      </span>
                      <span className="shrink-0 rounded border border-line bg-[var(--surface-raised)] px-1.5 py-0.5 font-mono text-micro text-slate-500">
                        {item.keys}
                      </span>
                    </button>
                  ))}
                </div>
              </section>

              {/* 未提交改动：工作区里最需要立刻处理的事，排在最前 */}
              {gitChanges.length > 0 ? (
                <section className="mt-8">
                  <div className="flex items-baseline justify-between gap-2">
                    <h2 className="text-ui font-semibold text-slate-200">
                      {t("scm.changes", { count: gitChanges.length })}
                    </h2>
                    <span className="text-micro text-slate-500">点击进入 Diff 审查</span>
                  </div>
                  <ul className="panel mt-2 divide-y divide-line overflow-hidden">
                    {gitChanges.slice(0, 8).map((change) => (
                      <li key={`${change.status}-${change.path}`}>
                        <button
                          type="button"
                          onClick={() => setParams({ path: change.path, diff: "1" })}
                          className="flex w-full cursor-pointer items-center gap-3 px-3 py-2 text-left transition-colors duration-150 hover:bg-[var(--surface-hover)]"
                        >
                          <span
                            className={cn(
                              "w-4 shrink-0 text-center font-mono text-micro font-semibold",
                              change.status.includes("D")
                                ? "text-rose"
                                : change.status.includes("A") || change.status === "??"
                                  ? "text-mint"
                                  : "text-amber",
                            )}
                          >
                            {change.status}
                          </span>
                          <span className="min-w-0 flex-1 truncate font-mono text-micro text-slate-300">
                            {change.path}
                          </span>
                        </button>
                      </li>
                    ))}
                  </ul>
                </section>
              ) : null}

              {/* 最近提交：没有未提交改动时的主要上下文 */}
              {git.data?.available && git.data.commits.length > 0 ? (
                <section className="mt-8">
                  <h2 className="text-ui font-semibold text-slate-200">最近提交</h2>
                  <ul className="panel mt-2 divide-y divide-line overflow-hidden">
                    {git.data.commits.slice(0, 6).map((commit) => (
                      <li
                        key={commit.sha}
                        className="flex items-center gap-3 px-3 py-2 text-micro"
                      >
                        <span className="shrink-0 font-mono text-slate-500">{commit.sha}</span>
                        <span className="min-w-0 flex-1 truncate text-slate-300">
                          {commit.subject}
                        </span>
                      </li>
                    ))}
                  </ul>
                </section>
              ) : null}

              {/*
                空态引导：无框编号列表。
                序号用等宽数字，标题与说明左对齐，悬浮时整行左移 2px 并亮起序号 ——
                比套一层卡片边框克制得多，也更像「仪器面板上的步骤说明」。
              */}
              {!gitChanges.length && !(git.data?.available && git.data.commits.length > 0) ? (
                <section className="mt-10">
                  <h2 className="text-micro font-medium tracking-[0.02em] text-slate-500">
                    从这里开始
                  </h2>
                  <ul className="mt-3">
                    {[
                      {
                        title: "在左侧文件树打开一个源文件",
                        detail: "编辑器支持选区直接发给 AI 助手解释或追问",
                        action: () => openQuickOpen?.(),
                      },
                      {
                        title: "让 AI 助手梳理这个代码库",
                        detail: "先建立索引，助手才能检索到符号与调用关系",
                        action: () => openAi?.(),
                      },
                      {
                        title: "在终端里跑构建或测试",
                        detail: "输出会留在底部面板，可随时折叠",
                        action: () => togglePanel?.(),
                      },
                    ].map((item, index) => (
                      <li key={item.title} className="border-b border-line last:border-b-0">
                        <button
                          type="button"
                          onClick={item.action}
                          className="group flex w-full cursor-pointer items-baseline gap-4 py-3.5 text-left transition-colors duration-150 hover:bg-[var(--surface-hover)]"
                        >
                          <span className="w-5 shrink-0 font-mono text-micro text-slate-600 transition-colors duration-150 group-hover:text-accent">
                            {String(index + 1).padStart(2, "0")}
                          </span>
                          <span className="min-w-0 flex-1">
                            <span className="block truncate text-ui text-slate-200 transition-transform duration-150 group-hover:translate-x-0.5">
                              {item.title}
                            </span>
                            <span className="mt-0.5 block truncate text-micro text-slate-500">
                              {item.detail}
                            </span>
                          </span>
                          <ChevronRight className="h-3.5 w-3.5 shrink-0 self-center text-slate-600 transition-transform duration-150 group-hover:translate-x-0.5 group-hover:text-slate-400" />
                        </button>
                      </li>
                    ))}
                  </ul>
                </section>
              ) : null}
            </div>
          </div>
        ) : effectiveDiffMode ? (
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
        ) : isImage && imagePreviewMode ? (
          isSvg && file.isLoading ? (
            <PageLoading label={t("ex.loadingSource")} />
          ) : isSvg && file.isError ? (
            <div className="flex h-full items-center justify-center p-6">
              <EmptyState
                icon={Braces}
                title={t("ex.unreadable")}
                description={(file.error as Error).message}
              />
            </div>
          ) : imageLoadError ? (
            <div className="flex h-full items-center justify-center p-6">
              <EmptyState
                icon={ImageIcon}
                title={t("ex.imageLoadFailed")}
                action={
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => {
                      setImageLoadError(false);
                      setImageRev((value) => value + 1);
                    }}
                  >
                    <RefreshCw className="h-3.5 w-3.5" />
                    {t("ex.imageRetry")}
                  </Button>
                }
              />
            </div>
          ) : (
            <div
              data-testid="image-preview-canvas"
              className={cn(
                "flex h-full w-full items-center justify-center overflow-auto p-6",
                imageBg === "light" && "bg-white",
                imageBg === "dark" && "bg-[#0d1117]",
              )}
              style={
                imageBg === "checker"
                  ? {
                      backgroundImage:
                        "repeating-conic-gradient(#1f2430 0% 25%, #161a23 0% 50%)",
                      backgroundSize: "16px 16px",
                    }
                  : undefined
              }
            >
              <img
                key={`${path}-${imageRev}`}
                src={previewImageUrl}
                alt={path}
                onLoad={(event) => {
                  setImageLoadError(false);
                  const img = event.currentTarget;
                  if (img.naturalWidth > 0 && img.naturalHeight > 0) {
                    setImageSize({ width: img.naturalWidth, height: img.naturalHeight });
                  }
                }}
                onError={() => setImageLoadError(true)}
                className={cn(
                  "rounded border border-line/40 shadow-sm transition-colors duration-150",
                  imageZoom === "fit" && "max-h-full max-w-full object-contain",
                )}
                style={
                  imageZoom === "fit"
                    ? undefined
                    : {
                        width: imageSize
                          ? `${Math.round((imageSize.width * imageZoom) / 100)}px`
                          : `${imageZoom}%`,
                        maxWidth: "none",
                        maxHeight: "none",
                      }
                }
              />
            </div>
          )
        ) : htmlPreviewMode ? (
          <div
            data-testid="html-preview-canvas"
            className="flex h-full w-full items-center justify-center overflow-auto bg-[var(--surface-sunken)] p-3"
          >
            <iframe
              key={`${path}-${htmlRev}`}
              data-testid="html-preview-iframe"
              title={path}
              src={previewHtmlUrl}
              sandbox="allow-scripts allow-forms allow-pointer-lock allow-modals allow-popups"
              className={cn(
                "bg-white transition-all duration-150",
                htmlViewport === "mobile"
                  ? "h-full w-[390px] max-w-full rounded-xl border border-line-strong shadow-[var(--shadow-panel)]"
                  : htmlViewport === "square"
                    ? "aspect-square h-full max-h-full max-w-full rounded-xl border border-line-strong shadow-[var(--shadow-panel)]"
                    : "h-full w-full rounded-md border border-line",
              )}
            />
          </div>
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
          <div className="h-full overflow-y-auto px-6 py-7 sm:px-10">
            <div className="mx-auto max-w-[820px]">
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

        {commentsOpen && effectiveDiffMode ? (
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
                  className="mb-2 rounded-md border border-line p-2"
                >
                  <div className="flex items-center gap-1.5">
                    <span className="min-w-0 flex-1 truncate font-mono text-micro text-accent-soft">
                      {commentRef(comment)}
                    </span>
                    <button
                      type="button"
                      title={t("diff.deleteComment")}
                      aria-label={t("diff.deleteComment")}
                      onClick={() => removeComment(comment.id)}
                      className="cursor-pointer rounded p-0.5 text-slate-500 transition-colors duration-150 hover:text-rose"
                    >
                      <Trash2 className="h-3 w-3" />
                    </button>
                  </div>
                  <p className="mt-1 whitespace-pre-wrap text-meta leading-relaxed text-slate-300">
                    {comment.note}
                  </p>
                  <pre className="mt-1.5 max-h-24 overflow-auto whitespace-pre-wrap rounded border border-line bg-[var(--surface-sunken)] p-1.5 font-mono text-micro text-slate-500">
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
