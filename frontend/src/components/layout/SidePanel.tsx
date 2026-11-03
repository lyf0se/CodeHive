import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import {
  ChevronRight,
  FileCode2,
  FlaskConical,
  GitBranch,
  Search as SearchIcon,
  Workflow,
  X,
} from "lucide-react";
import { useLocation, useNavigate } from "react-router-dom";

import { FileTree } from "@/components/code/FileTree";
import { SymbolPane } from "@/components/code/SymbolPane";
import { StatusBadge } from "@/components/ui/Badge";
import { Input } from "@/components/ui/Field";
import { PageLoading, Spinner } from "@/components/ui/Spinner";
import type { SideView } from "@/components/layout/ActivityBar";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { Workspace } from "@/lib/types";
import { cn, timeAgo } from "@/lib/utils";

export function SidePanel({
  workspace,
  view,
  width,
  onClose,
}: {
  workspace?: Workspace;
  view: SideView;
  width: number;
  onClose: () => void;
}) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const location = useLocation();
  const workspaceId = workspace?.id;
  const params = new URLSearchParams(location.search);
  const activePath = params.get("path") ?? undefined;
  const [explorerTab, setExplorerTab] = useState<"files" | "outline">("files");

  const openFile = (path: string, line?: number) => {
    if (!workspaceId) return;
    const query = line ? `?path=${encodeURIComponent(path)}&line=${line}` : `?path=${encodeURIComponent(path)}`;
    navigate(`/w/${workspaceId}/code${query}`);
  };

  const openDiff = (path: string) => {
    if (!workspaceId) return;
    navigate(`/w/${workspaceId}/code?path=${encodeURIComponent(path)}&diff=1`);
  };

  return (
    <aside
      className="flex min-h-0 shrink-0 flex-col overflow-hidden rounded-xl border border-line bg-ink-900/30"
      style={{ width }}
    >
      <div className="flex h-9 shrink-0 items-center gap-2 border-b border-line px-2">
        {view === "explorer" ? (
          <div className="flex items-center gap-1">
            {(
              [
                { key: "files" as const, label: t("panel.files") },
                { key: "outline" as const, label: t("ex.outline") },
              ]
            ).map((item) => (
              <button
                key={item.key}
                type="button"
                onClick={() => setExplorerTab(item.key)}
                className={cn(
                  "rounded px-1.5 py-0.5 text-[10px] transition",
                  explorerTab === item.key
                    ? "bg-white/[0.06] text-slate-200"
                    : "text-slate-500 hover:text-slate-300",
                )}
              >
                {item.label}
              </button>
            ))}
          </div>
        ) : (
          <span className="mono-label truncate">
            {t(
              view === "search"
                ? "search.title"
                : view === "scm"
                  ? "nav.sourceControl"
                  : view === "tests"
                    ? "nav.tests"
                    : "nav.runs",
            )}
          </span>
        )}
        {view === "explorer" ? null : (
          <button
            type="button"
            onClick={onClose}
            className="ml-auto rounded p-0.5 text-slate-600 transition hover:text-slate-300"
            aria-label={t("common.close")}
          >
            <X className="h-3.5 w-3.5" />
          </button>
        )}
      </div>

      <div className="min-h-0 flex-1 overflow-hidden">
        {!workspaceId ? (
          <p className="px-3 py-4 text-[11px] text-slate-600">{t("panel.noWorkspace")}</p>
        ) : view === "explorer" ? (
          explorerTab === "outline" ? (
            <SymbolPane
              workspaceId={workspaceId}
              path={activePath}
              hasIndex={Boolean(workspace?.active_index_job_id)}
              onOpen={openFile}
            />
          ) : (
            <div className="h-full overflow-y-auto py-1">
              <FileTree workspaceId={workspaceId} activePath={activePath} onOpen={openFile} />
            </div>
          )
        ) : view === "search" ? (
          <SearchView workspaceId={workspaceId} onOpen={openFile} />
        ) : view === "scm" ? (
          <ScmView workspaceId={workspaceId} onOpen={openFile} onOpenDiff={openDiff} />
        ) : view === "tests" ? (
          <TestsView workspaceId={workspaceId} />
        ) : (
          <RunsView workspaceId={workspaceId} />
        )}
      </div>
    </aside>
  );
}

function SearchView({
  workspaceId,
  onOpen,
}: {
  workspaceId: string;
  onOpen: (path: string, line?: number) => void;
}) {
  const { t } = useI18n();
  const [term, setTerm] = useState("");
  const [debounced, setDebounced] = useState("");

  useEffect(() => {
    const timer = setTimeout(() => setDebounced(term.trim()), 260);
    return () => clearTimeout(timer);
  }, [term]);

  const results = useQuery({
    queryKey: ["side-search", workspaceId, debounced],
    queryFn: () => api.searchCode(workspaceId, debounced, 20),
    enabled: debounced.length > 1,
  });

  return (
    <div className="flex h-full flex-col">
      <div className="border-b border-line p-2">
        <div className="relative">
          <SearchIcon className="absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-600" />
          <Input
            value={term}
            onChange={(event) => setTerm(event.target.value)}
            placeholder={t("ex.searchKb")}
            className="h-8 pl-8 text-[11.5px]"
          />
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto p-1">
        {results.isFetching ? (
          <div className="flex items-center gap-2 px-2 py-3 text-[10.5px] text-slate-500">
            <Spinner className="h-3 w-3" /> {t("ex.retrieving")}
          </div>
        ) : debounced.length > 1 && !results.data?.length ? (
          <p className="px-2 py-3 text-[10.5px] text-slate-600">{t("ex.noHits")}</p>
        ) : null}
        {(results.data ?? []).map((hit) => (
          <button
            key={hit.chunk_id}
            type="button"
            onClick={() => onOpen(hit.path, hit.start_line)}
            className="group mb-0.5 w-full rounded-md px-2 py-1.5 text-left transition hover:bg-white/[0.04]"
          >
            <div className="flex items-center gap-1.5">
              <FileCode2 className="h-3 w-3 shrink-0 text-accent/60" />
              <span className="min-w-0 flex-1 truncate font-mono text-[10px] text-slate-300">
                {hit.path}:{hit.start_line}
              </span>
              <ChevronRight className="h-3 w-3 shrink-0 text-slate-600 opacity-0 transition group-hover:opacity-100" />
            </div>
            {hit.symbol_name ? (
              <div className="truncate font-mono text-[9px] text-slate-600">{hit.symbol_name}</div>
            ) : null}
          </button>
        ))}
      </div>
    </div>
  );
}

function TestsView({ workspaceId }: { workspaceId: string }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const tests = useQuery({
    queryKey: ["side-tests", workspaceId],
    queryFn: () => api.listTests(workspaceId),
    refetchInterval: 5000,
  });

  if (tests.isLoading) return <PageLoading label={t("common.loading")} />;

  return (
    <div className="h-full overflow-y-auto p-1">
      {(tests.data ?? []).length ? (
        (tests.data ?? []).map((run) => (
          <button
            key={run.id}
            type="button"
            onClick={() => navigate(`/w/${workspaceId}/tests`)}
            className="mb-0.5 flex w-full items-start gap-2 rounded-md px-2 py-1.5 text-left transition hover:bg-white/[0.04]"
          >
            <StatusBadge status={run.status} />
            <span className="min-w-0 flex-1">
              <span className="block truncate font-mono text-[10px] text-slate-300">
                {run.command || t("nav.tests")}
              </span>
              <span className="mt-0.5 flex items-center gap-1.5 font-mono text-[9px] text-slate-600">
                <FlaskConical className="h-2.5 w-2.5" />
                {timeAgo(run.created_at)}
                {run.summary?.passed ? ` · ${run.summary.passed} passed` : ""}
              </span>
            </span>
          </button>
        ))
      ) : (
        <p className="px-2 py-3 text-[10.5px] text-slate-600">{t("panel.noTests")}</p>
      )}
    </div>
  );
}

function RunsView({ workspaceId }: { workspaceId: string }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const runs = useQuery({
    queryKey: ["side-runs", workspaceId],
    queryFn: () => api.listRuns(workspaceId),
    refetchInterval: 5000,
  });

  if (runs.isLoading) return <PageLoading label={t("common.loading")} />;

  return (
    <div className="h-full overflow-y-auto p-1">
      {(runs.data ?? []).length ? (
        (runs.data ?? []).map((run) => (
          <button
            key={run.id}
            type="button"
            onClick={() => navigate(`/w/${workspaceId}/runs/${run.id}`)}
            className="mb-0.5 flex w-full items-start gap-2 rounded-md px-2 py-1.5 text-left transition hover:bg-white/[0.04]"
          >
            <StatusBadge status={run.status} />
            <span className="min-w-0 flex-1">
              <span className="block truncate text-[11px] text-slate-300">{run.goal}</span>
              <span className="mt-0.5 flex items-center gap-1.5 font-mono text-[9px] text-slate-600">
                <Workflow className="h-2.5 w-2.5" />
                {timeAgo(run.created_at)}
              </span>
            </span>
          </button>
        ))
      ) : (
        <p className={cn("px-2 py-3 text-[10.5px] text-slate-600")}>{t("runs.emptyTitle")}</p>
      )}
    </div>
  );
}

export function ScmView({
  workspaceId,
  onOpen,
  onOpenDiff,
}: {
  workspaceId: string;
  onOpen: (path: string, line?: number) => void;
  onOpenDiff: (path: string) => void;
}) {
  const { t } = useI18n();
  const git = useQuery({
    queryKey: ["git", workspaceId],
    queryFn: () => api.gitStatus(workspaceId),
    refetchInterval: 15_000,
  });

  const statusText = (status: string) => {
    const key = status.trim() || "??";
    if (key === "??") return t("scm.status.untracked");
    if (key.includes("U") || key === "AA" || key === "DD") return t("scm.status.conflict");
    if (key[0] === "A") return t("scm.status.added");
    if (key[0] === "D") return t("scm.status.deleted");
    if (key[0] === "R" || key[0] === "C") return t("scm.status.renamed");
    return t("scm.status.modified");
  };

  if (git.isLoading) return <PageLoading label={t("common.loading")} />;
  const data = git.data;
  if (!data?.available) {
    return <p className="px-3 py-4 text-[11px] text-slate-600">{t("scm.unavailable")}</p>;
  }

  return (
    <div className="h-full overflow-y-auto p-2">
      <div className="flex items-center gap-1.5 px-1 pb-2 font-mono text-[10px] text-slate-400">
        <GitBranch className="h-3 w-3" />
        <span className="truncate">{data.branch || "—"}</span>
        <span className="ml-auto shrink-0 text-slate-600">
          {t("scm.changes", { count: data.changes.length })}
        </span>
      </div>

      {data.changes.length ? (
        <p className="px-1 pb-1.5 font-mono text-[9px] text-slate-600">{t("scm.legend")}</p>
      ) : null}

      {data.changes.map((change) => (
        <div
          key={`${change.status}-${change.path}`}
          role="button"
          tabIndex={0}
          onClick={() => onOpenDiff(change.path)}
          onKeyDown={(event) => {
            if (event.key === "Enter" || event.key === " ") {
              event.preventDefault();
              onOpenDiff(change.path);
            }
          }}
          title={t("scm.viewDiff")}
          className="group mb-0.5 flex w-full cursor-pointer items-center gap-2 rounded-md px-1.5 py-1 text-left transition hover:bg-white/[0.04]"
        >
          <span
            title={`${change.status} · ${statusText(change.status)}`}
            className={cn(
              "w-4 shrink-0 text-center font-mono text-[9px]",
              change.status.includes("D")
                ? "text-rose"
                : change.status.includes("A")
                  ? "text-mint"
                  : "text-amber",
            )}
          >
            {change.status}
          </span>
          <span
            className="min-w-0 flex-1 truncate font-mono text-[10px] text-slate-300"
            title={change.old_path ? `${change.old_path} → ${change.path}` : change.path}
          >
            {change.path}
          </span>
          <button
            type="button"
            aria-label={t("scm.openFile")}
            title={t("scm.openFile")}
            disabled={change.status.includes("D")}
            onClick={(event) => {
              event.stopPropagation();
              onOpen(change.path);
            }}
            className="shrink-0 rounded p-0.5 text-slate-600 opacity-0 transition hover:text-slate-200 group-hover:opacity-100 disabled:cursor-not-allowed disabled:opacity-0"
          >
            <FileCode2 className="h-3 w-3" />
          </button>
        </div>
      ))}
      {!data.changes.length ? (
        <p className="px-1.5 py-2 text-[10.5px] text-slate-600">{t("scm.clean")}</p>
      ) : null}

      <div className="mono-label mt-3 px-1 pb-1">{t("scm.commits")}</div>
      {data.commits.map((commit) => (
        <div key={commit.sha} className="flex items-start gap-2 px-1.5 py-1">
          <span className="shrink-0 font-mono text-[9px] text-accent/70">{commit.sha}</span>
          <span className="min-w-0 flex-1 truncate text-[10.5px] text-slate-400">
            {commit.subject}
          </span>
        </div>
      ))}
    </div>
  );
}
