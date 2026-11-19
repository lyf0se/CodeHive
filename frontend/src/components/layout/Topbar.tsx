import { useQuery } from "@tanstack/react-query";
import {
  AlertTriangle,
  GitBranch,
  Menu,
  PanelBottom,
  PanelLeft,
  Presentation,
  Search,
  ShieldCheck,
  Sparkles,
} from "lucide-react";

import { Logo } from "@/components/layout/Logo";
import { WorkspaceSwitcher } from "@/components/layout/WorkspaceSwitcher";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { Workspace } from "@/lib/types";
import { altShortcut, cn, shiftShortcut } from "@/lib/utils";
import { usePresentationStore } from "@/store/presentation";

export function Topbar({
  current,
  workspaces,
  sideOpen,
  aiOpen,
  panelOpen,
  onMenu,
  onCommand,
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
  onCommand: () => void;
  onToggleSide: () => void;
  onToggleAi: () => void;
  onTogglePanel: () => void;
}) {
  const { t } = useI18n();
  const presentation = usePresentationStore((state) => state.enabled);
  const togglePresentation = usePresentationStore((state) => state.toggle);

  const git = useQuery({
    queryKey: ["git", current?.id],
    queryFn: () => api.gitStatus(current!.id),
    enabled: Boolean(current),
    staleTime: 15_000,
  });

  const sandbox = useQuery({
    queryKey: ["sandbox-status"],
    queryFn: () => api.sandboxStatus(),
    staleTime: 30_000,
  });

  const toggleClass = (active: boolean) =>
    cn(
      "rounded-md p-1.5 transition hover:bg-white/[0.05] hover:text-slate-200 disabled:opacity-40 disabled:hover:bg-transparent",
      active ? "text-slate-200" : "text-slate-600",
    );

  return (
    <header className="relative z-30 flex h-10 shrink-0 items-center gap-1.5 px-3">
      <button
        className="rounded-md p-1.5 text-slate-400 hover:bg-white/5 hover:text-slate-100 lg:hidden"
        onClick={onMenu}
        aria-label={t("nav.workspace")}
      >
        <Menu className="h-4 w-4" />
      </button>

      <Logo size={16} className="hidden shrink-0 sm:block" />

      <WorkspaceSwitcher
        current={current}
        workspaces={workspaces}
        branch={git.data?.available ? git.data.branch : undefined}
      />

      <button
        type="button"
        onClick={onCommand}
        title={`${t("topbar.commandSearch")} (${shiftShortcut("P")})`}
        aria-label={t("topbar.commandSearch")}
        className="absolute left-1/2 top-1/2 hidden h-7 w-[min(420px,30vw)] -translate-x-1/2 -translate-y-1/2 items-center gap-1.5 rounded-md border border-line bg-white/[0.03] px-2.5 text-micro text-slate-500 transition hover:border-line-strong hover:bg-white/[0.05] hover:text-slate-300 xl:flex"
      >
        <Search className="h-3 w-3 shrink-0" />
        <span className="min-w-0 flex-1 truncate text-left">
          {t("topbar.commandSearch")}
        </span>
        <span className="shrink-0 rounded border border-line bg-ink-950/60 px-1 py-0.5 font-mono text-tiny text-slate-600">
          {shiftShortcut("P")}
        </span>
      </button>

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

      {sandbox.data ? (
        <span
          data-testid="sandbox-badge"
          className={cn(
            "hidden items-center gap-1.5 rounded-md border px-2 py-1 font-mono text-tiny md:flex",
            sandbox.data.mode === "docker" && sandbox.data.full
              ? "border-emerald-500/30 bg-emerald-500/10 text-emerald-400"
              : "border-amber-500/30 bg-amber-500/10 text-amber-400",
          )}
          title={sandbox.data.warning || "Docker 容器隔离沙箱"}
        >
          {sandbox.data.mode === "docker" && sandbox.data.full ? (
            <>
              <ShieldCheck className="h-3 w-3 shrink-0" />
              <span>Docker 隔离</span>
            </>
          ) : (
            <>
              <AlertTriangle className="h-3 w-3 shrink-0" />
              <span>宿主机 (非隔离)</span>
            </>
          )}
        </span>
      ) : null}

      <div className="ml-auto flex items-center gap-0.5">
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
    </header>
  );
}
