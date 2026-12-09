import { useEffect, useRef, useState } from "react";
import { Check, ChevronDown, Folder, GitBranch, Monitor, Settings2 } from "lucide-react";
import { useNavigate } from "react-router-dom";

import { useI18n } from "@/i18n";
import type { Workspace } from "@/lib/types";
import { cn } from "@/lib/utils";

/**
 * 顶栏工作区切换：一个按钮打开“环境 + 工作区列表 + 管理工作区”卡片，
 * 取代原生 select 里重复的“选择工作区 / 管理工作区”两项。
 */
export function WorkspaceSwitcher({
  current,
  workspaces,
  branch,
}: {
  current?: Workspace;
  workspaces: Workspace[];
  branch?: string;
}) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setOpen(false);
    };
    window.addEventListener("mousedown", close);
    window.addEventListener("keydown", onKey);
    return () => {
      window.removeEventListener("mousedown", close);
      window.removeEventListener("keydown", onKey);
    };
  }, [open]);

  const pick = (workspace: Workspace) => {
    setOpen(false);
    if (workspace.id !== current?.id) navigate(`/w/${workspace.id}/code`);
  };

  return (
    <div ref={rootRef} className="relative min-w-0">
      <button
        type="button"
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label={t("topbar.workspaceMenu")}
        onClick={() => setOpen((value) => !value)}
        className={cn(
          "flex max-w-[240px] cursor-pointer items-center gap-1.5 rounded-lg border px-2 py-1 text-ui font-medium text-slate-200 outline-none transition-colors",
          open
            ? "border-accent/45 bg-[var(--surface-hover)]"
            : "border-transparent hover:border-line hover:bg-[var(--surface-hover)]",
        )}
      >
        <Folder className="h-3.5 w-3.5 shrink-0 text-accent/80" />
        <span className="min-w-0 truncate">
          {current?.name ?? t("sidebar.selectWorkspace")}
        </span>
        <ChevronDown
          className={cn(
            "h-3 w-3 shrink-0 text-slate-500 transition-colors",
            open && "rotate-180",
          )}
        />
      </button>

      {open ? (
        <div
          role="menu"
          aria-label={t("topbar.workspaceMenu")}
          className="float-surface popover-enter absolute left-0 top-full z-50 mt-1.5 w-[320px] max-w-[calc(100vw-1rem)] overflow-hidden rounded-lg border border-line-strong"
        >
          {current ? (
            <div className="border-b border-line px-3 py-2.5">
              <div className="mono-label">{t("topbar.environment")}</div>
              <div className="mt-2 space-y-1.5 text-micro text-slate-400">
                <div className="flex items-center gap-2">
                  <Monitor className="h-3.5 w-3.5 shrink-0 text-slate-600" />
                  {t("topbar.thisComputer")}
                </div>
                <div className="flex items-center gap-2">
                  <Folder className="h-3.5 w-3.5 shrink-0 text-slate-600" />
                  <span className="min-w-0 truncate" title={current.root_path}>
                    {current.name} · {current.root_path}
                  </span>
                </div>
                {branch ? (
                  <div className="flex items-center gap-2">
                    <GitBranch className="h-3.5 w-3.5 shrink-0 text-slate-600" />
                    <span className="min-w-0 truncate font-mono text-micro">
                      {branch}
                    </span>
                  </div>
                ) : null}
              </div>
            </div>
          ) : null}

          <div className="max-h-64 overflow-y-auto p-1">
            <div className="px-2 pb-0.5 pt-1">
              <span className="mono-label">{t("topbar.workspaces")}</span>
            </div>
            {workspaces.map((workspace) => {
              const active = workspace.id === current?.id;
              return (
                <button
                  key={workspace.id}
                  type="button"
                  role="menuitemradio"
                  aria-checked={active}
                  onClick={() => pick(workspace)}
                  className={cn(
                    "flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-micro transition-colors",
                    active
                      ? "bg-[var(--surface-active)] text-slate-100"
                      : "text-slate-400 hover:bg-[var(--surface-hover)] hover:text-slate-200",
                  )}
                >
                  <span className="min-w-0 flex-1 truncate">{workspace.name}</span>
                  {active ? (
                    <Check className="h-3.5 w-3.5 shrink-0 text-accent" />
                  ) : null}
                </button>
              );
            })}
            {!workspaces.length ? (
              <p className="px-2 py-2 text-micro text-slate-600">
                {t("sidebar.selectWorkspace")}
              </p>
            ) : null}
          </div>

          <div className="border-t border-line p-1">
            <button
              type="button"
              onClick={() => {
                setOpen(false);
                navigate("/workspaces");
              }}
              className="flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-micro text-slate-400 transition-colors hover:bg-[var(--surface-hover)] hover:text-slate-200"
            >
              <Settings2 className="h-3.5 w-3.5 shrink-0" />
              {t("ws.manage")}
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
