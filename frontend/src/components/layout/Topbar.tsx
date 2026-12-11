import { useEffect, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Check,
  Container,
  Cpu,
  GitBranch,
  Lock,
  Menu,
  PanelBottom,
  PanelLeft,
  RefreshCw,
  Search,
  ShieldCheck,
  Sliders,
} from "lucide-react";
import { toast } from "sonner";

import { AgentAvatar } from "@/components/layout/AgentAvatar";
import { WorkspaceSwitcher } from "@/components/layout/WorkspaceSwitcher";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { SandboxStatus, Workspace } from "@/lib/types";
import { cn, shiftShortcut } from "@/lib/utils";
import { useSettingsStore } from "@/store/settings";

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
  const queryClient = useQueryClient();
  const openSettings = useSettingsStore((state) => state.openSettings);
  const [sandboxMenuOpen, setSandboxMenuOpen] = useState(false);
  const sandboxPopoverRef = useRef<HTMLDivElement | null>(null);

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

  const execTrust = useQuery({
    queryKey: ["exec-trust", current?.id],
    queryFn: () => api.execTrust(current!.id),
    enabled: Boolean(current?.id),
    staleTime: 30_000,
    retry: false,
  });

  const workspaceUntrusted = Boolean(
    execTrust.data && !execTrust.data.trusted && !execTrust.data.global_allow,
  );

  const grantExecTrust = useMutation({
    mutationFn: () => api.setExecTrust(current!.id, true),
    onSuccess: () => {
      toast.success(t("set.trustSaved"));
      if (current?.id) {
        void queryClient.invalidateQueries({ queryKey: ["exec-trust", current.id] });
        void queryClient.invalidateQueries({ queryKey: ["skills", current.id] });
        void queryClient.invalidateQueries({ queryKey: ["mcp", current.id] });
      }
      void queryClient.invalidateQueries({ queryKey: ["sandbox-status"] });
    },
    onError: (err: Error) => {
      toast.error(t("set.trustFailed"), { description: err.message });
    },
  });

  const switchSandboxMode = useMutation({
    mutationFn: (mode: "subprocess" | "docker") => api.setSandboxMode(mode),
    onSuccess: (next: SandboxStatus) => {
      queryClient.setQueryData(["sandbox-status"], next);
      toast.success(
        next.mode === "docker" ? t("sandbox.switchedDocker") : t("sandbox.switchedHost"),
      );
    },
    onError: (err: Error) => {
      toast.error(t("sandbox.switchFailed"), { description: err.message });
    },
  });

  useEffect(() => {
    if (!sandboxMenuOpen) return;
    const onPointerDown = (event: MouseEvent) => {
      if (
        sandboxPopoverRef.current &&
        !sandboxPopoverRef.current.contains(event.target as Node)
      ) {
        setSandboxMenuOpen(false);
      }
    };
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === "Escape") setSandboxMenuOpen(false);
    };
    window.addEventListener("mousedown", onPointerDown);
    window.addEventListener("keydown", onKeyDown);
    return () => {
      window.removeEventListener("mousedown", onPointerDown);
      window.removeEventListener("keydown", onKeyDown);
    };
  }, [sandboxMenuOpen]);

  // 图标开关：未激活时用次要文字色，激活时用主文字色 + 底色，不靠描边区分。
  const toggleClass = (active: boolean) =>
    cn(
      "flex h-7 w-7 cursor-pointer items-center justify-center rounded-md transition-colors duration-150 hover:bg-[var(--surface-hover)] hover:text-slate-100 disabled:cursor-not-allowed disabled:opacity-40 disabled:hover:bg-transparent",
      active ? "bg-[var(--surface-active)] text-slate-100" : "text-slate-400",
    );

  return (
    <header className="relative z-30 flex h-11 shrink-0 items-center justify-between gap-2 border-b border-line bg-[var(--surface-panel)] px-3 shadow-[inset_0_-1px_0_0_var(--surface-highlight)]">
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
          <AgentAvatar size={22} />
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

      {/* 中区：全局命令面板检索条 —— 做成「物理按键」质感：凹陷底 + 内阴影，悬浮时描边亮起 */}
      <div className="hidden flex-1 justify-center px-2 lg:flex">
        <button
          type="button"
          onClick={onCommand}
          title={`${t("topbar.commandSearch")} (${shiftShortcut("P")})`}
          aria-label={t("topbar.commandSearch")}
          className="flex h-7 w-full max-w-[400px] cursor-pointer items-center gap-2 rounded-md border border-line bg-[var(--surface-input)] px-2.5 text-micro text-slate-400 shadow-[inset_0_1px_2px_rgba(0,0,0,0.25)] transition-colors duration-150 hover:border-line-strong hover:text-slate-200"
        >
          <Search className="h-3.5 w-3.5 shrink-0 text-slate-500" />
          <span className="min-w-0 flex-1 truncate text-left">
            {t("topbar.commandSearch")}
          </span>
          <span className="shrink-0 rounded border border-line px-1 font-mono text-micro text-slate-500">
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

        {current && workspaceUntrusted ? (
          <button
            type="button"
            data-testid="topbar-quick-trust"
            disabled={grantExecTrust.isPending}
            onClick={() => grantExecTrust.mutate()}
            title={t("sandbox.untrustedWorkspaceDesc")}
            className="hidden h-7 cursor-pointer items-center gap-1 rounded-md border border-amber/40 bg-amber/15 px-2 text-micro font-medium text-amber transition-colors duration-150 hover:bg-amber/25 disabled:cursor-not-allowed disabled:opacity-60 sm:inline-flex"
          >
            <ShieldCheck className="h-3.5 w-3.5 shrink-0" />
            <span>
              {grantExecTrust.isPending ? t("sandbox.grantingTrust") : t("sandbox.quickTrust")}
            </span>
          </button>
        ) : null}

        {sandbox.data ? (
          <div ref={sandboxPopoverRef} className="relative hidden md:block">
            <button
              type="button"
              data-testid="sandbox-badge"
              aria-expanded={sandboxMenuOpen}
              onClick={() => setSandboxMenuOpen((prev) => !prev)}
              className={cn(
                "flex h-7 cursor-pointer items-center gap-1.5 rounded-md px-2 text-micro transition-colors duration-150 hover:bg-[var(--surface-hover)]",
                sandbox.data.mode === "docker" && sandbox.data.full
                  ? "text-mint"
                  : "text-amber",
              )}
              title={
                sandbox.data.mode !== "docker" && workspaceUntrusted
                  ? t("sandbox.untrustedWorkspaceDesc")
                  : sandbox.data.warning || t("sandbox.dockerLabel")
              }
            >
              {sandbox.data.mode === "docker" && sandbox.data.full ? (
                <>
                  <ShieldCheck className="h-3.5 w-3.5 shrink-0" />
                  <span>{t("sandbox.dockerLabel")}</span>
                </>
              ) : sandbox.data.mode === "docker" ? (
                <>
                  <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                  <span>{t("sandbox.dockerUnavailableLabel")}</span>
                </>
              ) : workspaceUntrusted ? (
                <>
                  <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                  <span>{t("sandbox.untrustedForcedDockerLabel")}</span>
                </>
              ) : (
                <>
                  <AlertTriangle className="h-3.5 w-3.5 shrink-0" />
                  <span>{t("sandbox.hostLabel")}</span>
                </>
              )}
            </button>

            {sandboxMenuOpen ? (
              <div
                role="dialog"
                aria-label={t("sandbox.sectionTitle")}
                className="absolute right-0 top-9 z-50 w-72 rounded-xl border border-line-strong bg-ink-850 p-3 shadow-[var(--shadow-panel)]"
              >
                <div className="flex items-center justify-between gap-2">
                  <span className="mono-label">{t("sandbox.sectionTitle")}</span>
                  <button
                    type="button"
                    disabled={sandbox.isFetching}
                    onClick={() => void sandbox.refetch()}
                    className="inline-flex cursor-pointer items-center gap-1 rounded px-1.5 py-0.5 text-micro text-slate-400 transition-colors hover:bg-[var(--surface-hover)] hover:text-slate-100 disabled:opacity-50"
                  >
                    <RefreshCw className={cn("h-3 w-3", sandbox.isFetching && "animate-spin")} />
                    {t("sandbox.recheck")}
                  </button>
                </div>

                {sandbox.data.can_switch === false ? (
                  <p className="mt-2 flex items-center gap-1.5 rounded-lg border border-amber/30 bg-amber/[0.07] px-2.5 py-2 text-micro text-amber">
                    <Lock className="h-3.5 w-3.5 shrink-0" />
                    <span>{t("sandbox.serverLocked")}</span>
                  </p>
                ) : null}

                <div className="mt-2.5 space-y-1.5">
                  {(
                    [
                      {
                        mode: "subprocess" as const,
                        icon: Cpu,
                        title: t("sandbox.hostLabel"),
                        desc: t("sandbox.hostDesc"),
                      },
                      {
                        mode: "docker" as const,
                        icon: Container,
                        title: t("sandbox.dockerLabel"),
                        desc: t("sandbox.dockerDesc"),
                      },
                    ] as const
                  ).map((item) => {
                    const selected =
                      (sandbox.data?.mode === "docker" ? "docker" : "subprocess") === item.mode;
                    const Icon = item.icon;
                    return (
                      <button
                        key={item.mode}
                        type="button"
                        aria-pressed={selected}
                        disabled={
                          sandbox.data?.can_switch === false || switchSandboxMode.isPending
                        }
                        onClick={() => {
                          if (!selected) switchSandboxMode.mutate(item.mode);
                        }}
                        className={cn(
                          "flex w-full cursor-pointer items-start gap-2.5 rounded-lg border px-2.5 py-2 text-left transition-colors disabled:cursor-not-allowed disabled:opacity-60",
                          selected
                            ? "border-accent/50 bg-accent/[0.1]"
                            : "border-line bg-[var(--surface-sunken)] hover:border-line-strong",
                        )}
                      >
                        <Icon
                          className={cn(
                            "mt-0.5 h-3.5 w-3.5 shrink-0",
                            selected ? "text-accent-soft" : "text-slate-400",
                          )}
                        />
                        <div className="min-w-0 flex-1">
                          <div className="flex items-center justify-between gap-1.5">
                            <span className="text-meta font-medium text-slate-100">
                              {item.title}
                            </span>
                            {selected ? (
                              <Check className="h-3 w-3 shrink-0 text-accent-soft" />
                            ) : null}
                          </div>
                          <p className="mt-0.5 line-clamp-2 text-micro leading-snug text-slate-400">
                            {item.desc}
                          </p>
                        </div>
                      </button>
                    );
                  })}
                </div>

                {execTrust.data && !execTrust.data.trusted && !execTrust.data.global_allow ? (
                  <div
                    data-testid="sandbox-untrusted-warning"
                    className="mt-2.5 rounded-lg border border-amber/35 bg-amber/[0.08] px-2.5 py-2 text-micro"
                  >
                    <div className="flex items-start gap-1.5 text-amber">
                      <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
                      <div className="min-w-0 flex-1">
                        <div className="font-medium text-slate-100">
                          {t("sandbox.untrustedWorkspaceTitle")}
                        </div>
                        <p className="mt-0.5 leading-relaxed text-slate-400">
                          {t("sandbox.untrustedWorkspaceDesc")}
                        </p>
                      </div>
                    </div>
                    <button
                      type="button"
                      disabled={grantExecTrust.isPending}
                      onClick={() => grantExecTrust.mutate()}
                      className="mt-2 flex w-full cursor-pointer items-center justify-center gap-1 rounded-md border border-amber/40 bg-amber/15 px-2 py-1 font-medium text-amber transition-colors hover:bg-amber/25 disabled:cursor-not-allowed disabled:opacity-60"
                    >
                      <ShieldCheck className="h-3 w-3" />
                      <span>
                        {grantExecTrust.isPending
                          ? t("sandbox.grantingTrust")
                          : t("sandbox.grantTrustNow")}
                      </span>
                    </button>
                  </div>
                ) : null}

                <div
                  className={cn(
                    "mt-2.5 flex items-center gap-1.5 rounded-lg border px-2.5 py-1.5 text-micro",
                    sandbox.data.docker_available ?? (sandbox.data.mode === "docker" && sandbox.data.full)
                      ? "border-mint/25 bg-mint/[0.06] text-mint"
                      : "border-amber/25 bg-amber/[0.06] text-amber",
                  )}
                >
                  {sandbox.data.docker_available ?? (sandbox.data.mode === "docker" && sandbox.data.full) ? (
                    <ShieldCheck className="h-3 w-3 shrink-0" />
                  ) : (
                    <AlertTriangle className="h-3 w-3 shrink-0" />
                  )}
                  <span className="min-w-0 flex-1 break-all">
                    {sandbox.data.docker_available ?? (sandbox.data.mode === "docker" && sandbox.data.full)
                      ? t("sandbox.dockerReady")
                      : t("sandbox.dockerNotReady", {
                          reason: sandbox.data.docker_reason || sandbox.data.reason || "unknown",
                        })}
                  </span>
                </div>

                {current ? (
                  <button
                    type="button"
                    onClick={() => {
                      setSandboxMenuOpen(false);
                      openSettings("security");
                    }}
                    className="mt-2 flex w-full cursor-pointer items-center justify-center gap-1.5 rounded-lg border border-line bg-[var(--surface-sunken)] px-2.5 py-1.5 text-micro text-slate-300 transition-colors hover:border-line-strong hover:text-slate-100"
                  >
                    <Sliders className="h-3 w-3" />
                    {t("sandbox.openSecuritySettings")}
                  </button>
                ) : null}
              </div>
            ) : null}
          </div>
        ) : null}

        <div className="flex items-center gap-0.5">
          <button
            type="button"
            onClick={onToggleSide}
            disabled={!current}
            title={t("topbar.toggleSide")}
            aria-label={t("topbar.toggleSide")}
            aria-pressed={sideOpen}
            className={cn(toggleClass(sideOpen), "hidden lg:flex")}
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
            "pressable inline-flex h-7 cursor-pointer items-center gap-1.5 rounded-md px-2.5 text-ui font-medium disabled:cursor-not-allowed disabled:opacity-40",
            aiOpen
              ? "bg-[var(--surface-selected)] text-accent-soft"
              : "text-slate-300 hover:bg-[var(--surface-hover)] hover:text-slate-100",
          )}
        >
          <AgentAvatar size={16} />
          <span className="hidden sm:inline">AI 助手</span>
        </button>
      </div>
    </header>
  );
}
