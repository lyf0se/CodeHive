import { useQuery } from "@tanstack/react-query";
import { Database, GitBranch, HardDrive } from "lucide-react";

import { LocaleToggle } from "@/components/layout/LocaleToggle";
import { ThemeToggle } from "@/components/layout/ThemeToggle";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { Workspace } from "@/lib/types";
import { cn } from "@/lib/utils";

export function StatusBar({ workspace }: { workspace?: Workspace }) {
  const { t } = useI18n();
  const health = useQuery({ queryKey: ["health"], queryFn: api.health, refetchInterval: 30_000 });
  const indexed = Boolean(workspace?.active_index_job_id);

  return (
    <footer className="flex h-6 shrink-0 items-center gap-3 rounded-lg border border-line bg-ink-900/40 px-2.5 font-mono text-tiny text-slate-500">
      <span className="flex min-w-0 items-center gap-1">
        {workspace?.source_type === "git" ? (
          <GitBranch className="h-2.5 w-2.5" />
        ) : (
          <HardDrive className="h-2.5 w-2.5" />
        )}
        <span className="truncate">{workspace?.name ?? t("nav.workspace")}</span>
        {workspace?.git_branch ? <span className="truncate opacity-70">· {workspace.git_branch}</span> : null}
      </span>

      <span className="flex items-center gap-1">
        <span className={cn("h-1.5 w-1.5 rounded-full", indexed ? "bg-mint" : "bg-amber")} />
        {indexed ? t("status.indexed") : t("status.notIndexed")}
      </span>

      <span className="flex min-w-0 items-center gap-1" data-presentation-hide>
        <Database className="h-2.5 w-2.5" />
        <span className="truncate">{health.data?.embedding_model || "—"}</span>
      </span>

      <span className="ml-auto flex items-center gap-1.5">
        <span className="hidden truncate sm:inline">
          {health.data?.llm_configured ? health.data.llm_model : t("common.notConfigured")}
        </span>
        <span className={cn("h-1.5 w-1.5 rounded-full", health.data?.status === "ok" ? "bg-mint" : "bg-rose")} />
        <ThemeToggle className="h-5 w-5 rounded border-0 bg-transparent" />
        <LocaleToggle className="h-5 rounded border-0 bg-transparent px-1 text-tiny" />
      </span>
    </footer>
  );
}
