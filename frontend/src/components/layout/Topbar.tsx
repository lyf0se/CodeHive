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
 * 顶部工作台导航条：单行紧凑布局。
 * 左区品牌与工作区，中区命令检索，右区沙箱状态、布局开关与 AI 助手。
 * 品牌字标比菜单项明显更重，保证视觉锚点；右区图标按钮统一 28px 命中区。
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

  // 图标开关：未激活时用次要文字色，激活时用主文字色 + 底色，不靠描边区分。
  const toggleClass = (active: boolean) =>
    cn(
      "flex h-7 w-7 cursor-pointer items-center justify-center rounded-md transition-colors duration-150 hover:bg-[var(--surface-hover)] hover:text-slate-100 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent",
      active ? "bg-[var(--surface-active)] text-slate-100" : "text-slate-400",
    );

  return (
    <header className="relative z-30 flex h-11 shrink-0 items-center justify-between gap-2 border-b border-line bg-ink-900 px-3">
      {/* 左区：品牌徽标 + 工作区切换 + Git 分支 */}
      <div className="flex min-w-0 items-center gap-1.5">
        <button
          type="button"
          className="flex h-7 w-7 cursor-pointer items-center justify-center rounded-md text-slate-400 transition-colors duration-150 hover:bg-[var(--surface-hover)] hover:text-slate-100 lg:hidden"
          onClick={onMenu}
          aria-label={t("nav.workspace")}
        >
          <Menu className="h-4 w-4" />
        </button>

        <div className="hidden items-center gap-2 sm:flex">
          <Logo size={20} />
          <span className="hidden text-[14px] font-semibold tracking-[-0.02em] text-slate-100 md:inline">
            CodeHive
          </span>
        </div>

        {/* 品牌与工作区之间的分隔：1px 竖线而非「/」字符，不与文字抢对比度 */}
        <span className="hidden h-3.5 w-px bg-line-strong md:inline-block" aria-hidden="true" />

        <WorkspaceSwitcher
          current={current}
          workspaces={workspaces}
          branch={git.data?.available ? git.data.branch : undefined}
        />

        {current && git.data?.available && git.data.branch ? (
          <button
            type="button"
            onClick={onOpenScm}
            className="hidden h-7 cursor-pointer items-center gap-1.5 rounded-md px-2 font-mono text-micro text-slate-400 transition-colors duration-150 hover:bg-[var(--surface-hover)] hover:text-slate-200 md:flex"
            title={t("scm.changes", { count: git.data.changes.length })}
          >
            <GitBranch className="h-3 w-3 text-slate-500" />
            <span className="max-w-[120px] truncate">{git.data.branch}</span>
            {git.data.changes.length ? (
              <span className="text-amber">{git.data.changes.length}</span>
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
          className="flex h-7 w-full max-w-[400px] cursor-pointer items-center gap-2 rounded-md border border-line bg-[var(--surface-sunken)] px-2.5 text-micro text-slate-400 transition-colors duration-150 hover:border-line-strong hover:text-slate-200"
        >
          <Search className="h-3.5 w-3.5 shrink-0 text-slate-500" />
          <span className="min-w-0 flex-1 truncate text-left">
            {t("topbar.commandSearch")}
          </span>
          <span className="shrink-0 font-mono text-micro text-slate-500">
            {shiftShortcut("P")}
          </span>
        </button>
      </div>

      {/* 右区：沙箱状态 + 布局开关 + AI 助手 */}
      <div className="flex shrink-0 items-center gap-1.5">
        <button
          type="button"
          onClick={onCommand}
          title={`${t("topbar.commandSearch")} (${shiftShortcut("P")})`}
          aria-label={t("topbar.commandSearch")}
          className="flex h-7 w-7 cursor-pointer items-center justify-center rounded-md text-slate-400 transition-colors duration-150 hover:bg-[var(--surface-hover)] hover:text-slate-200 lg:hidden"
        >
          <Search className="h-3.5 w-3.5" />
        </button>

        {sandbox.data ? (
          <span
            data-testid="sandbox-badge"
            className={cn(
              "hidden items-center gap-1.5 px-1.5 text-micro md:flex",
              sandbox.data.mode === "docker" && sandbox.data.full
                ? "text-mint"
                : "text-amber",
            )}
            title={sandbox.data.warning || "Docker 容器隔离沙箱"}
          >
            {sandbox.data.mode === "docker" && sandbox.data.full ? (
              <>
                <ShieldCheck className="h-3.5 w-3.5 shrink-0" />
                <span>Docker 隔离</span>
              </>
            ) : (
              <>
                <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                <span>宿主机 (非隔离)</span>
              </>
            )}
          </span>
        ) : null}

        <div className="flex items-center gap-0.5">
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
            <Presentation className="h-4 w-4" />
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
            <PanelLeft className="h-4 w-4" />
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
            <PanelBottom className="h-4 w-4" />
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
            "inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md px-2.5 text-ui font-medium transition-colors duration-150 active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40",
            aiOpen
              ? "bg-accent/15 text-accent-soft"
              : "text-slate-300 hover:bg-[var(--surface-hover)] hover:text-slate-100",
          )}
        >
          <Sparkles className="h-3.5 w-3.5 text-accent" />
          <span className="hidden sm:inline">AI 助手</span>
        </button>
      </div>
    </header>
  );
}
