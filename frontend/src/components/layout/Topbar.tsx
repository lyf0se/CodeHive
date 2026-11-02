import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ChevronDown,
  Database,
  GitBranch,
  Loader2,
  Menu,
  PanelBottom,
  PanelLeft,
  Presentation,
  RefreshCw,
  Search,
  Sparkles,
} from "lucide-react";
import { useNavigate } from "react-router-dom";
import { toast } from "sonner";

import { Logo } from "@/components/layout/Logo";
import { Badge, StatusBadge } from "@/components/ui/Badge";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { Workspace } from "@/lib/types";
import { altShortcut, cn, formatNumber, languageLabel, shortcut } from "@/lib/utils";
import { usePresentationStore } from "@/store/presentation";

export function Topbar({
  current,
  workspaces,
  sideOpen,
  aiOpen,
  panelOpen,
  onMenu,
  onSearch,
  onToggleSide,
  onToggleAi,
  onTogglePanel,
}: {
  current?: Workspace;
  workspaces: Workspace[];
  sideOpen: boolean;
  aiOpen: boolean;
  panelOpen: boolean;
  onMenu: () => void;
  onSearch: () => void;
  onToggleSide: () => void;
  onToggleAi: () => void;
  onTogglePanel: () => void;
}) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const presentation = usePresentationStore((state) => state.enabled);
  const togglePresentation = usePresentationStore((state) => state.toggle);

  const jobs = useQuery({
    queryKey: ["index-jobs", current?.id],
    queryFn: () => api.indexJobs(current!.id),
    enabled: Boolean(current),
    refetchInterval: 2500,
  });
  const git = useQuery({
    queryKey: ["git", current?.id],
    queryFn: () => api.gitStatus(current!.id),
    enabled: Boolean(current),
    staleTime: 15_000,
  });
  const latest = jobs.data?.[0];
  const isIndexing = latest?.status === "running" || latest?.status === "pending";

  const startIndex = useMutation({
    mutationFn: () => api.startIndex(current!.id),
    onSuccess: () => {
      toast.success(t("topbar.indexStarted"), { description: t("topbar.indexQueued") });
      queryClient.invalidateQueries({ queryKey: ["index-jobs", current?.id] });
      queryClient.invalidateQueries({ queryKey: ["index", current?.id] });
    },
    onError: (error: Error) => toast.error(t("topbar.indexFailed"), { description: error.message }),
  });

  const toggleClass = (active: boolean) =>
    cn(
      "rounded-md p-1.5 transition hover:bg-white/[0.05] hover:text-slate-200 disabled:opacity-40 disabled:hover:bg-transparent",
      active ? "text-slate-200" : "text-slate-600",
    );

  return (
    <header className="flex h-10 shrink-0 items-center gap-1.5 rounded-xl border border-line bg-ink-900/40 px-2 backdrop-blur-xl">
      <button
        className="rounded-md p-1.5 text-slate-400 hover:bg-white/5 hover:text-slate-100 lg:hidden"
        onClick={onMenu}
        aria-label={t("nav.workspace")}
      >
        <Menu className="h-4 w-4" />
      </button>

      <Logo size={16} className="hidden shrink-0 sm:block" />

      <div className="relative min-w-0">
        <select
          value={current?.id ?? ""}
          onChange={(event) => {
            const value = event.target.value;
            if (value === "__manage") {
              navigate("/workspaces");
              return;
            }
            navigate(value ? `/w/${value}/code` : "/workspaces");
          }}
          className="max-w-[220px] appearance-none truncate rounded-md border border-transparent bg-transparent py-1 pl-1.5 pr-6 text-ui text-slate-200 outline-none transition hover:border-line focus:border-accent/40"
          aria-label={t("sidebar.selectWorkspace")}
        >
          <option value="" className="bg-ink-850">
            {t("sidebar.selectWorkspace")}
          </option>
          {workspaces.map((workspace) => (
            <option key={workspace.id} value={workspace.id} className="bg-ink-850">
              {workspace.name}
            </option>
          ))}
          <option value="__manage" className="bg-ink-850">
            {t("ws.manage")}
          </option>
        </select>
        <ChevronDown className="pointer-events-none absolute right-1.5 top-1/2 h-3 w-3 -translate-y-1/2 text-slate-500" />
      </div>

      {current ? <Badge className="hidden sm:inline-flex">{languageLabel(current.primary_language)}</Badge> : null}
      {current && git.data?.available && git.data.branch ? (
        <span
          className="hidden items-center gap-1.5 rounded-md border border-line bg-ink-950/40 px-2 py-1 font-mono text-tiny text-slate-500 md:flex"
          title={t("scm.changes", { count: git.data.changes.length })}
        >
          <GitBranch className="h-3 w-3" />
          <span className="max-w-[140px] truncate">{git.data.branch}</span>
          {git.data.changes.length ? (
            <span className="text-amber">{git.data.changes.length}</span>
          ) : null}
        </span>
      ) : null}

      <div className="ml-auto flex items-center gap-1">
        {current ? (
          latest ? (
            <div className="hidden items-center gap-1.5 rounded-md border border-line bg-ink-950/40 px-2 py-1 sm:flex">
              <Database className="h-3 w-3 text-slate-500" />
              <StatusBadge status={latest.status} />
              <span className="font-mono text-tiny text-slate-500">
                {isIndexing
                  ? `${formatNumber(latest.indexed_file_count)}/${formatNumber(latest.file_count)}`
                  : `${formatNumber(latest.symbol_count)} ${t("topbar.symbols")}`}
              </span>
              {isIndexing ? (
                <Loader2 className="h-3 w-3 animate-spin text-accent" />
              ) : (
                <button
                  onClick={() => startIndex.mutate()}
                  className="rounded p-0.5 text-slate-500 transition hover:text-accent"
                  title={t("topbar.reindex")}
                  aria-label={t("topbar.reindex")}
                >
                  <RefreshCw className={cn("h-3 w-3", startIndex.isPending && "animate-spin")} />
                </button>
              )}
            </div>
          ) : (
            <button
              type="button"
              onClick={() => startIndex.mutate()}
              disabled={startIndex.isPending}
              className="hidden items-center gap-1.5 rounded-md border border-line bg-white/[0.02] px-2 py-1 font-mono text-tiny uppercase tracking-[0.08em] text-slate-500 transition hover:border-accent/30 hover:text-accent sm:flex"
            >
              <Sparkles className="h-3 w-3" />
              {t("set.build")}
            </button>
          )
        ) : null}

        <button
          onClick={onSearch}
          disabled={!current}
          className="hidden h-7 items-center gap-1.5 whitespace-nowrap rounded-md border border-line bg-white/[0.02] px-2 text-micro text-slate-500 transition hover:border-line-strong hover:text-slate-300 disabled:opacity-40 sm:flex"
        >
          <Search className="h-3 w-3 shrink-0" />
          {t("topbar.search")}
          <span
            className="ml-1 flex items-center gap-0.5 rounded border border-line bg-ink-950/60 px-1 py-0.5 font-mono text-tiny text-slate-600"
            data-presentation-hide
          >
            {shortcut("K")}
          </span>
        </button>

        <div className="ml-0.5 flex items-center gap-0.5 border-l border-line pl-1.5">
          <button
            type="button"
            onClick={togglePresentation}
            title={t("topbar.presentationHint", {
              shortcut: altShortcut("P"),
            })}
            aria-label={t("topbar.presentation")}
            aria-pressed={presentation}
            className={toggleClass(presentation)}
          >
            <Presentation className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={onToggleSide}
            disabled={!current}
            title={t("topbar.toggleSide")}
            aria-label={t("topbar.toggleSide")}
            aria-pressed={sideOpen}
            className={toggleClass(sideOpen)}
          >
            <PanelLeft className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={onTogglePanel}
            disabled={!current}
            title={t("topbar.togglePanel")}
            aria-label={t("topbar.togglePanel")}
            aria-pressed={panelOpen}
            className={toggleClass(panelOpen)}
          >
            <PanelBottom className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={onToggleAi}
            disabled={!current}
            title={t("topbar.toggleAi")}
            aria-label={t("topbar.toggleAi")}
            aria-pressed={aiOpen}
            className={toggleClass(aiOpen)}
          >
            <Sparkles className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>
    </header>
  );
}
