import { lazy, Suspense, useEffect, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeftRight, Braces, ChevronRight, Copy, FileCode2, Save, X } from "lucide-react";
import { useSearchParams } from "react-router-dom";
import { toast } from "sonner";

import { useWorkspaceContext } from "@/app/context";
import { Badge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { EmptyState } from "@/components/ui/EmptyState";
import { PageLoading } from "@/components/ui/Spinner";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import { cn, formatBytes, languageForPath, languageLabel, shortcut } from "@/lib/utils";
import { useTabsStore } from "@/store/tabs";

const EMPTY_TABS: string[] = [];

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
  const lineParam = Number(params.get("line") ?? 0);
  const line = Number.isFinite(lineParam) && lineParam > 0 ? lineParam : undefined;
  const workspaceId = workspace?.id;
  const tabs = useTabsStore((state) => (workspaceId ? state.tabs[workspaceId] : undefined)) ?? EMPTY_TABS;
  const openTab = useTabsStore((state) => state.open);
  const closeTab = useTabsStore((state) => state.close);
  const [draft, setDraft] = useState<string | null>(null);

  useEffect(() => {
    setDraft(null);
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
    queryKey: ["git-diff", workspaceId, path],
    queryFn: () => api.gitDiff(workspaceId!, path),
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

  return (
    <div className="flex h-full min-h-0 flex-col">
      {tabs.length > 0 ? (
        <div className="flex h-8 shrink-0 items-stretch overflow-x-auto border-b border-line bg-ink-900/40">
          {tabs.map((tabPath) => {
            const active = tabPath === path;
            return (
              <div
                key={tabPath}
                className={cn(
                  "group flex max-w-[220px] shrink-0 items-center gap-1.5 border-r border-line px-2.5 text-[10.5px]",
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
        <div className="flex min-w-0 items-center gap-0.5 overflow-hidden font-mono text-[11px]">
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
              <Badge>{t("scm.diffHead")}</Badge>
              {diff.data?.truncated ? (
                <span className="hidden font-mono text-[10px] text-amber sm:inline">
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
              <span className="hidden font-mono text-[10px] text-slate-600 sm:inline">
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
      </div>
    </div>
  );
}
