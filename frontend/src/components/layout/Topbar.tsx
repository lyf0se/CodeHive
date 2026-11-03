import { useQuery } from "@tanstack/react-query";
import {
  GitBranch,
  Menu,
  PanelBottom,
  PanelLeft,
  Presentation,
  Sparkles,
} from "lucide-react";

import { Logo } from "@/components/layout/Logo";
import { WorkspaceSwitcher } from "@/components/layout/WorkspaceSwitcher";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { Workspace } from "@/lib/types";
import { altShortcut, cn } from "@/lib/utils";
import { usePresentationStore } from "@/store/presentation";

export function Topbar({
  current,
  workspaces,
  sideOpen,
  aiOpen,
  panelOpen,
  onMenu,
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
