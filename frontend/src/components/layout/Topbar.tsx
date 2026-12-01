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

/**
 * 顶部工作台导航条：三段式自适应布局，消除窄屏绝对定位遮挡；
 * 右侧集中放置沙箱安全徽标、布局分段控制器与醒目的 AI 助手胶囊开关。
 */
export function Topbar({
  current,
  workspaces,
  sideOpen,
  aiOpen,
  panelOpen,
  onMenu,
  onCommand,
  onOpenScm,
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
  onOpenScm?: () => void;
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
      "cursor-pointer rounded-md p-1.5 transition hover:bg-white/[0.07] hover:text-slate-100 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent",
      active ? "bg-white/[0.08] text-slate-100" : "text-slate-500",
    );

  return (
    <header className="relative z-30 flex h-11 shrink-0 items-center justify-between gap-2 border-b border-line bg-ink-900/75 px-2.5 backdrop-blur-md">
      {/* 左区：品牌徽标 + 工作区切换 + Git 分支 */}
      <div className="flex min-w-0 items-center gap-1.5">
        <button
          type="button"
          className="cursor-pointer rounded-lg p-1.5 text-slate-400 transition hover:bg-white/[0.06] hover:text-slate-100 lg:hidden"
          onClick={onMenu}
          aria-label={t("nav.workspace")}
        >
          <Menu className="h-4 w-4" />
        </button>

        <div className="hidden items-center gap-2 pl-0.5 sm:flex">
          <Logo size={18} />
          <span className="hidden text-xs font-semibold tracking-tight text-slate-100 md:inline">
            CodeHive
          </span>
        </div>

        <span className="hidden text-slate-700 md:inline">/</span>

        <WorkspaceSwitcher
          current={current}
          workspaces={workspaces}
          branch={git.data?.available ? git.data.branch : undefined}
        />

        {current && git.data?.available && git.data.branch ? (
          <button
            type="button"
            onClick={onOpenScm}
            className="hidden cursor-pointer items-center gap-1.5 rounded-lg border border-line bg-ink-950/55 px-2 py-1 font-mono text-tiny text-slate-400 transition hover:border-line-strong hover:text-slate-200 md:flex"
            title={t("scm.changes", { count: git.data.changes.length })}
          >
            <GitBranch className="h-3 w-3 text-accent/80" />
            <span className="max-w-[120px] truncate">{git.data.branch}</span>
            {git.data.changes.length ? (
              <span className="rounded bg-amber/15 px-1 text-amber">{git.data.changes.length}</span>
            ) : null}
          </button>
        ) : null}
      </div>

      {/* 中区：全局命令面板检索条 */}
      <div className="hidden flex-1 justify-center px-2 lg:flex">
        <button
          type="button"
          onClick={onCommand}
          title={`${t("topbar.commandSearch")} (${shiftShortcut("P")})`}
          aria-label={t("topbar.commandSearch")}
          className="flex h-7 w-full max-w-[380px] cursor-pointer items-center gap-2 rounded-lg border border-line bg-ink-950/60 px-2.5 text-micro text-slate-400 shadow-[inset_0_1px_0_0_var(--surface-highlight)] transition hover:border-accent/35 hover:bg-ink-950/90 hover:text-slate-200"
        >
          <Search className="h-3 w-3 shrink-0 text-slate-500" />
          <span className="min-w-0 flex-1 truncate text-left">
            {t("topbar.commandSearch")}
          </span>
          <span className="shrink-0 rounded border border-line bg-ink-900 px-1.5 py-0.5 font-mono text-tiny text-slate-500">
            {shiftShortcut("P")}
          </span>
        </button>
      </div>

      {/* 右区：沙箱徽标 + 布局分段器 + AI 助手唤醒胶囊 */}
      <div className="flex shrink-0 items-center gap-1.5">
        <button
          type="button"
          onClick={onCommand}
          title={`${t("topbar.commandSearch")} (${shiftShortcut("P")})`}
          aria-label={t("topbar.commandSearch")}
          className="cursor-pointer rounded-lg border border-line bg-ink-950/50 p-1.5 text-slate-400 transition hover:border-line-strong hover:text-slate-200 lg:hidden"
        >
          <Search className="h-3.5 w-3.5" />
        </button>

        {sandbox.data ? (
          <span
            data-testid="sandbox-badge"
            className={cn(
              "hidden items-center gap-1.5 rounded-lg border px-2 py-1 font-mono text-tiny md:flex",
              sandbox.data.mode === "docker" && sandbox.data.full
                ? "border-mint/30 bg-mint/10 text-mint"
                : "border-amber/30 bg-amber/10 text-amber",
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

        <div className="flex items-center gap-0.5 rounded-lg border border-line bg-ink-950/50 p-0.5">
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
        </div>

        <button
          type="button"
          onClick={onToggleAi}
          disabled={!current}
          title={t("topbar.toggleAi")}
          aria-label={t("topbar.toggleAi")}
          aria-pressed={aiOpen}
          className={cn(
            "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-lg border px-2.5 text-micro font-medium transition active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40",
            aiOpen
              ? "border-accent/50 bg-accent/15 text-accent-soft shadow-[var(--shadow-accent)]"
              : "border-accent/25 bg-accent/[0.07] text-slate-200 hover:border-accent/45 hover:bg-accent/12 hover:text-accent-soft",
          )}
        >
          <Sparkles className="h-3.5 w-3.5 text-accent" />
          <span className="hidden sm:inline">AI 助手</span>
        </button>
      </div>
    </header>
  );
}
