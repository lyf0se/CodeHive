import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ChevronDown, Command, Database, Loader2, Menu, PanelBottom, PanelLeft, RefreshCw, Search, Sparkles } from "lucide-react";
import { useLocation, useNavigate } from "react-router-dom";
import { toast } from "sonner";

import { Logo } from "@/components/layout/Logo";
import { Badge, StatusBadge } from "@/components/ui/Badge";
import { Button } from "@/components/ui/Button";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { Workspace } from "@/lib/types";
import { cn, formatNumber, languageLabel } from "@/lib/utils";

const TITLES: Record<string, string> = {
  overview: "nav.overview",
  code: "nav.explorer",
  chat: "nav.chat",
  runs: "nav.runs",
  tests: "nav.tests",
  metrics: "nav.metrics",
  settings: "nav.settings",
};

export function Topbar({
  current,
  workspaces,
  sideOpen,
  panelOpen,
  onMenu,
  onSearch,
  onToggleSide,
  onTogglePanel,
}: {
  current?: Workspace;
  workspaces: Workspace[];
  sideOpen: boolean;
  panelOpen: boolean;
  onMenu: () => void;
  onSearch: () => void;
  onToggleSide: () => void;
  onTogglePanel: () => void;
}) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const location = useLocation();
  const queryClient = useQueryClient();
  const segment = location.pathname.split("/").filter(Boolean).pop() ?? "";
  const isRunDetail = location.pathname.includes("/runs/");
  const title = isRunDetail ? t("nav.runTrace") : t(TITLES[segment] ?? "nav.workspace");

  const jobs = useQuery({
    queryKey: ["index-jobs", current?.id],
    queryFn: () => api.indexJobs(current!.id),
    enabled: Boolean(current),
    refetchInterval: 2500,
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

  return (
    <header className="flex h-10 shrink-0 items-center gap-2 border-b border-line bg-ink-900/40 px-2 backdrop-blur-xl">
      <button
        className="rounded-md p-1.5 text-slate-400 hover:bg-white/5 hover:text-slate-100 lg:hidden"
        onClick={onMenu}
        aria-label={t("nav.workspace")}
      >
        <Menu className="h-4 w-4" />
      </button>

      <Logo size={18} className="hidden sm:block" />

      <div className="relative min-w-0">
        <select
          value={current?.id ?? ""}
          onChange={(event) => {
            const value = event.target.value;
            navigate(value ? `/w/${value}/${segment && segment !== "runs" ? segment : "overview"}` : "/workspaces");
          }}
          className="max-w-[240px] appearance-none truncate rounded-md border border-transparent bg-transparent py-1 pl-1.5 pr-6 text-[12px] text-slate-200 outline-none transition hover:border-line focus:border-accent/40"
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
        </select>
        <ChevronDown className="pointer-events-none absolute right-1.5 top-1/2 h-3 w-3 -translate-y-1/2 text-slate-500" />
      </div>

      <span className="hidden truncate font-mono text-[9.5px] text-slate-600 md:inline">{title}</span>

      {current ? (
        <div className="ml-1 hidden items-center gap-1.5 md:flex">
          <Badge>{languageLabel(current.primary_language)}</Badge>
          {current.languages.slice(0, 2).map((language) => (
            <Badge key={language} className="hidden lg:inline-flex">
              {language}
            </Badge>
          ))}
        </div>
      ) : null}

      <div className="ml-auto flex items-center gap-1.5">
        {current ? (
          <div className="hidden items-center gap-2 rounded-lg border border-line bg-ink-950/40 px-2 py-1 sm:flex">
            <Database className="h-3 w-3 text-slate-500" />
            {latest ? (
              <>
                <StatusBadge status={latest.status} />
                <span className="font-mono text-[9.5px] text-slate-500">
                  {isIndexing
                    ? `${formatNumber(latest.indexed_file_count)}/${formatNumber(latest.file_count)}`
                    : `${formatNumber(latest.symbol_count)} ${t("topbar.symbols")}`}
                </span>
              </>
            ) : (
              <span className="font-mono text-[9.5px] uppercase tracking-[0.08em] text-slate-600">
                {t("topbar.noIndex")}
              </span>
            )}
            {isIndexing ? (
              <Loader2 className="h-3 w-3 animate-spin text-accent" />
            ) : (
              <button
                onClick={() => startIndex.mutate()}
                className="rounded p-0.5 text-slate-500 transition hover:text-accent"
                title={t("topbar.reindex")}
              >
                <RefreshCw className={cn("h-3 w-3", startIndex.isPending && "animate-spin")} />
              </button>
            )}
          </div>
        ) : null}

        {!latest && current ? (
          <Button size="sm" onClick={() => startIndex.mutate()} loading={startIndex.isPending}>
            <Sparkles className="h-3.5 w-3.5" />
            {t("set.build")}
          </Button>
        ) : null}

        <button
          onClick={onSearch}
          disabled={!current}
          className="hidden h-7 items-center gap-1.5 whitespace-nowrap rounded-lg border border-line bg-white/[0.02] px-2 text-[10.5px] text-slate-500 transition hover:border-line-strong hover:text-slate-300 disabled:opacity-40 sm:flex"
        >
          <Search className="h-3 w-3 shrink-0" />
          {t("topbar.search")}
          <span className="ml-1 flex items-center gap-0.5 rounded border border-line bg-ink-950/60 px-1 py-0.5 font-mono text-[8.5px] text-slate-600">
            <Command className="h-2.5 w-2.5" />K
          </span>
        </button>

        <div className="ml-1 flex items-center gap-0.5 border-l border-line pl-1.5">
          <button
            type="button"
            onClick={onToggleSide}
            title={t("topbar.toggleSide")}
            aria-label={t("topbar.toggleSide")}
            aria-pressed={sideOpen}
            className={cn(
              "rounded p-1 transition hover:bg-white/[0.05] hover:text-slate-200",
              sideOpen ? "text-slate-300" : "text-slate-600",
            )}
          >
            <PanelLeft className="h-3.5 w-3.5" />
          </button>
          <button
            type="button"
            onClick={onTogglePanel}
            title={t("topbar.togglePanel")}
            aria-label={t("topbar.togglePanel")}
            aria-pressed={panelOpen}
            className={cn(
              "rounded p-1 transition hover:bg-white/[0.05] hover:text-slate-200",
              panelOpen ? "text-slate-300" : "text-slate-600",
            )}
          >
            <PanelBottom className="h-3.5 w-3.5" />
          </button>
        </div>
      </div>
    </header>
  );
}
