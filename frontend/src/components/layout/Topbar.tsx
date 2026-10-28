import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  Command,
  Database,
  Loader2,
  Menu,
  RefreshCw,
  Search,
  Sparkles,
} from "lucide-react";
import { useLocation } from "react-router-dom";
import { toast } from "sonner";

import { LocaleToggle } from "@/components/layout/LocaleToggle";
import { ThemeToggle } from "@/components/layout/ThemeToggle";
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
  onMenu,
  onSearch,
}: {
  current?: Workspace;
  onMenu: () => void;
  onSearch: () => void;
}) {
  const { t } = useI18n();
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
    <header className="flex h-14 shrink-0 items-center gap-3 border-b border-line bg-ink-900/40 px-3 backdrop-blur-xl sm:px-4">
      <button
        className="rounded-md p-1.5 text-slate-400 hover:bg-white/5 hover:text-slate-100 lg:hidden"
        onClick={onMenu}
      >
        <Menu className="h-4.5 w-4.5" />
      </button>

      <div className="min-w-0">
        <div className="flex items-center gap-2">
          <span className="truncate text-[13px] font-medium text-slate-200">{title}</span>
          {current ? (
            <span className="hidden truncate font-mono text-[10px] text-slate-600 sm:inline">
              {current.root_path}
            </span>
          ) : null}
        </div>
      </div>

      {current ? (
        <div className="ml-2 hidden items-center gap-1.5 md:flex">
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
          <div className="hidden items-center gap-2 rounded-lg border border-line bg-ink-950/40 px-2.5 py-1.5 sm:flex">
            <Database className="h-3.5 w-3.5 text-slate-500" />
            {latest ? (
              <>
                <StatusBadge status={isIndexing ? latest.status : latest.status} />
                <span className="font-mono text-[10px] text-slate-500">
                  {isIndexing
                    ? `${formatNumber(latest.indexed_file_count)}/${formatNumber(latest.file_count)}`
                    : `${formatNumber(latest.symbol_count)} ${t("topbar.symbols")}`}
                </span>
              </>
            ) : (
              <span className="font-mono text-[10px] uppercase tracking-[0.08em] text-slate-600">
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

        <LocaleToggle />
        <ThemeToggle />

        <button
          onClick={onSearch}
          disabled={!current}
          className="hidden h-8 items-center gap-2 whitespace-nowrap rounded-lg border border-line bg-white/[0.02] px-2.5 text-[11px] text-slate-500 transition hover:border-line-strong hover:text-slate-300 disabled:opacity-40 sm:flex"
        >
          <Search className="h-3.5 w-3.5 shrink-0" />
          {t("topbar.search")}
          <span className="ml-1 flex items-center gap-0.5 rounded border border-line bg-ink-950/60 px-1 py-0.5 font-mono text-[9px] text-slate-600">
            <Command className="h-2.5 w-2.5" />K
          </span>
        </button>
      </div>
    </header>
  );
}
