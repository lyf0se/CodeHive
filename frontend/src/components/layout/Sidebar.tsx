import { useQuery } from "@tanstack/react-query";
import {
  BarChart3,
  ChevronDown,
  FolderSearch,
  LayoutDashboard,
  Plus,
  Settings,
  Sparkles,
  FlaskConical,
  Workflow,
  X,
} from "lucide-react";
import { NavLink, useNavigate } from "react-router-dom";

import { Logo } from "@/components/layout/Logo";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import type { Workspace } from "@/lib/types";
import { cn } from "@/lib/utils";

const NAV = [
  {
    groupKey: "nav.workspace",
    items: [
      { key: "overview", labelKey: "nav.overview", icon: LayoutDashboard },
      { key: "code", labelKey: "nav.explorer", icon: FolderSearch },
      { key: "chat", labelKey: "nav.chat", icon: Sparkles },
    ],
  },
  {
    groupKey: "nav.operations",
    items: [
      { key: "runs", labelKey: "nav.runs", icon: Workflow },
      { key: "tests", labelKey: "nav.tests", icon: FlaskConical },
      { key: "metrics", labelKey: "nav.metrics", icon: BarChart3 },
    ],
  },
];

export function Sidebar({
  workspaces,
  current,
  mobileOpen,
  onClose,
}: {
  workspaces: Workspace[];
  current?: Workspace;
  mobileOpen: boolean;
  onClose: () => void;
}) {
  const navigate = useNavigate();
  const { t } = useI18n();
  const health = useQuery({ queryKey: ["health"], queryFn: api.health, refetchInterval: 30_000 });

  return (
    <>
      {mobileOpen ? (
        <div className="fixed inset-0 z-30 bg-black/40 backdrop-blur-sm lg:hidden" onClick={onClose} />
      ) : null}
      <aside
        className={cn(
          "fixed inset-y-0 left-0 z-40 flex w-[244px] shrink-0 flex-col border-r border-line bg-ink-900/80 backdrop-blur-xl transition-transform duration-200 lg:static lg:translate-x-0",
          mobileOpen ? "translate-x-0" : "-translate-x-full",
        )}
      >
        <div className="flex h-14 items-center gap-2.5 border-b border-line px-4">
          <Logo size={26} />
          <div className="min-w-0 flex-1">
            <div className="text-[13px] font-semibold tracking-wide text-slate-100">CodeHive</div>
            <div className="font-mono text-[9px] uppercase tracking-[0.18em] text-slate-600">
              local cockpit
            </div>
          </div>
          <button
            className="rounded-md p-1 text-slate-500 hover:bg-white/5 lg:hidden"
            onClick={onClose}
          >
            <X className="h-4 w-4" />
          </button>
        </div>

        <div className="border-b border-line px-3 py-3">
          <div className="mono-label mb-1.5 px-1">{t("sidebar.activeWorkspace")}</div>
          <div className="group relative">
            <select
              value={current?.id ?? ""}
              onChange={(event) => {
                const value = event.target.value;
                if (value) navigate(`/w/${value}/overview`);
                else navigate("/workspaces");
                onClose();
              }}
              className="w-full appearance-none rounded-lg border border-line bg-white/[0.03] py-2 pl-2.5 pr-8 text-left text-[12.5px] text-slate-200 outline-none transition hover:border-line-strong focus:border-accent/40"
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
            <ChevronDown className="pointer-events-none absolute right-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-slate-500" />
          </div>
          <button
            onClick={() => navigate("/workspaces")}
            className="mt-1.5 flex w-full items-center gap-1.5 rounded-md px-1.5 py-1.5 text-[11px] text-slate-500 transition hover:bg-white/[0.04] hover:text-slate-300"
          >
            <Plus className="h-3 w-3" />
            {t("sidebar.connect")}
          </button>
        </div>

        <nav className="flex-1 overflow-y-auto px-2.5 py-4">
          {NAV.map((section) => (
            <div key={section.groupKey} className="mb-5">
              <div className="mono-label mb-1.5 px-2">{t(section.groupKey)}</div>
              <div className="space-y-0.5">
                {section.items.map((item) => {
                  const disabled = !current;
                  const href = `/w/${current?.id ?? ""}/${item.key}`;
                  if (disabled) {
                    return (
                      <div
                        key={item.key}
                        className="flex cursor-not-allowed items-center gap-2.5 rounded-lg px-2.5 py-2 text-[12.5px] text-slate-600"
                      >
                        <item.icon className="h-4 w-4" />
                        {t(item.labelKey)}
                      </div>
                    );
                  }
                  return (
                    <NavLink
                      key={item.key}
                      to={href}
                      onClick={onClose}
                      className={({ isActive }) =>
                        cn(
                          "relative flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-[12.5px] transition-colors",
                          isActive
                            ? "bg-accent/[0.09] text-accent-soft"
                            : "text-slate-400 hover:bg-white/[0.045] hover:text-slate-200",
                        )
                      }
                    >
                      {({ isActive }) => (
                        <>
                          {isActive ? (
                            <span className="absolute left-0 top-1/2 h-4 w-0.5 -translate-y-1/2 rounded-full bg-accent" />
                          ) : null}
                          <item.icon className="h-4 w-4" />
                          {t(item.labelKey)}
                          {item.key === "runs" ? (
                            <span className="ml-auto rounded bg-white/[0.05] px-1.5 py-0.5 font-mono text-[9px] text-slate-500">
                              β
                            </span>
                          ) : null}
                        </>
                      )}
                    </NavLink>
                  );
                })}
              </div>
            </div>
          ))}
        </nav>

        <div className="border-t border-line p-2.5">
          <NavLink
            to={current ? `/w/${current.id}/settings` : "/workspaces"}
            onClick={onClose}
            className={({ isActive }) =>
              cn(
                "flex items-center gap-2.5 rounded-lg px-2.5 py-2 text-[12.5px] transition-colors",
                isActive
                  ? "bg-accent/[0.09] text-accent-soft"
                  : "text-slate-400 hover:bg-white/[0.045] hover:text-slate-200",
              )
            }
          >
            <Settings className="h-4 w-4" />
            {t("nav.settings")}
          </NavLink>
          <div className="mt-2 flex items-center gap-2 rounded-lg border border-line bg-white/[0.02] px-2.5 py-2">
            <span
              className={cn(
                "h-1.5 w-1.5 rounded-full",
                health.data?.status === "ok" ? "bg-mint live-dot" : "bg-rose",
              )}
            />
            <span className="font-mono text-[9.5px] uppercase tracking-[0.1em] text-slate-500">
              {health.data?.status === "ok" ? t("sidebar.coreOnline") : t("sidebar.coreOffline")}
            </span>
            <span className="ml-auto font-mono text-[9px] text-slate-600">
              v{health.data?.version ?? "0.1.0"}
            </span>
          </div>
        </div>
      </aside>
    </>
  );
}
