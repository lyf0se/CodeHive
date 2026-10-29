import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import { Outlet, useLocation, useMatch } from "react-router-dom";

import { ActivityBar, type SideView } from "@/components/layout/ActivityBar";
import { AppShellSkeleton } from "@/components/layout/AppShellSkeleton";
import { QuickChat } from "@/components/layout/QuickChat";
import { SearchDialog } from "@/components/layout/SearchDialog";
import { SidePanel } from "@/components/layout/SidePanel";
import { StatusBar } from "@/components/layout/StatusBar";
import { Topbar } from "@/components/layout/Topbar";
import { Button } from "@/components/ui/Button";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import { cn } from "@/lib/utils";
import { useWorkspaceStore } from "@/store/workspace";

const LAYOUT_KEY = "codehive-layout";

interface LayoutState {
  view: SideView;
  sideOpen: boolean;
  sideWidth: number;
  rightOpen: boolean;
  rightWidth: number;
}

function readLayout(): LayoutState {
  const fallback: LayoutState = {
    view: "explorer",
    sideOpen: true,
    sideWidth: 260,
    rightOpen: false,
    rightWidth: 360,
  };
  try {
    const raw = window.localStorage.getItem(LAYOUT_KEY);
    if (!raw) return fallback;
    const parsed = JSON.parse(raw) as Partial<LayoutState>;
    return {
      view: parsed.view === "search" || parsed.view === "runs" ? parsed.view : "explorer",
      sideOpen: parsed.sideOpen ?? fallback.sideOpen,
      sideWidth: Math.min(Math.max(parsed.sideWidth ?? fallback.sideWidth, 200), 520),
      rightOpen: parsed.rightOpen ?? fallback.rightOpen,
      rightWidth: Math.min(Math.max(parsed.rightWidth ?? fallback.rightWidth, 280), 640),
    };
  } catch {
    return fallback;
  }
}

function Splitter({ onDrag }: { onDrag: (clientX: number) => void }) {
  return (
    <div
      role="separator"
      aria-orientation="vertical"
      onPointerDown={(event) => event.currentTarget.setPointerCapture(event.pointerId)}
      onPointerMove={(event) => {
        if (event.buttons === 1) onDrag(event.clientX);
      }}
      className="w-1 shrink-0 cursor-col-resize bg-transparent transition hover:bg-accent/30"
    />
  );
}

export function AppShell() {
  const { t } = useI18n();
  const match = useMatch("/w/:workspaceId/*");
  const workspaceId = match?.params.workspaceId;
  const location = useLocation();
  const [searchOpen, setSearchOpen] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [layout, setLayout] = useState<LayoutState>(readLayout);
  const setCurrentWorkspace = useWorkspaceStore((state) => state.setCurrentWorkspace);
  const contextPath = new URLSearchParams(location.search).get("path") ?? undefined;

  const workspaces = useQuery({
    queryKey: ["workspaces"],
    queryFn: api.listWorkspaces,
    retry: 1,
  });

  const current = workspaces.data?.find((item) => item.id === workspaceId);
  const missing = Boolean(workspaceId) && workspaces.isSuccess && !current;

  useEffect(() => {
    if (current) setCurrentWorkspace(current.id);
  }, [current, setCurrentWorkspace]);

  useEffect(() => {
    try {
      window.localStorage.setItem(LAYOUT_KEY, JSON.stringify(layout));
    } catch {
      /* private mode */
    }
  }, [layout]);

  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        if (current) setSearchOpen((value) => !value);
      }
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "b") {
        event.preventDefault();
        setLayout((value) => ({ ...value, sideOpen: !value.sideOpen }));
      }
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "j") {
        event.preventDefault();
        setLayout((value) => ({ ...value, rightOpen: !value.rightOpen }));
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [current]);

  if (workspaces.isLoading) {
    return <AppShellSkeleton />;
  }

  const selectView = (view: SideView) => {
    setLayout((value) =>
      value.view === view ? { ...value, sideOpen: !value.sideOpen } : { ...value, view, sideOpen: true },
    );
  };

  return (
    <div className="flex h-dvh flex-col overflow-hidden bg-ink-950">
      <div className="flex min-h-0 flex-1">
        <ActivityBar
          workspaceId={current?.id}
          activeView={layout.view}
          sideOpen={layout.sideOpen}
          rightOpen={layout.rightOpen}
          onSelectView={selectView}
          onToggleRight={() => setLayout((value) => ({ ...value, rightOpen: !value.rightOpen }))}
        />

        {layout.sideOpen ? (
          <>
            <SidePanel
              workspace={current}
              view={layout.view}
              width={layout.sideWidth}
              onClose={() => setLayout((value) => ({ ...value, sideOpen: false }))}
            />
            <Splitter
              onDrag={(clientX) =>
                setLayout((value) => ({
                  ...value,
                  sideWidth: Math.min(Math.max(clientX - 48, 200), 520),
                }))
              }
            />
          </>
        ) : null}

        <div className="relative flex min-w-0 flex-1 flex-col">
          <div className="pointer-events-none absolute inset-0 grid-bg opacity-[0.25]" />
          <div className="relative z-10 flex min-h-0 flex-1 flex-col">
            <Topbar
              current={current}
              workspaces={workspaces.data ?? []}
              onMenu={() => setMobileOpen(true)}
              onSearch={() => setSearchOpen(true)}
            />
            <main className="min-h-0 flex-1 overflow-hidden">
              {missing ? (
                <div className="flex h-full flex-col items-center justify-center gap-3 text-center">
                  <AlertTriangle className="h-8 w-8 text-amber" />
                  <div className="text-sm text-slate-300">{t("shell.workspaceMissing")}</div>
                  <Button variant="secondary" onClick={() => window.location.assign("/workspaces")}>
                    {t("shell.backToWorkspaces")}
                  </Button>
                </div>
              ) : (
                <Outlet context={{ workspace: current }} />
              )}
            </main>
          </div>
        </div>

        {layout.rightOpen && current ? (
          <>
            <Splitter
              onDrag={(clientX) =>
                setLayout((value) => ({
                  ...value,
                  rightWidth: Math.min(Math.max(window.innerWidth - clientX, 280), 640),
                }))
              }
            />
            <div className="hidden min-h-0 xl:flex">
              <QuickChat
                workspaceId={current.id}
                contextPath={contextPath}
                onClearContext={() => {
                  const params = new URLSearchParams(location.search);
                  params.delete("path");
                  params.delete("line");
                  const query = params.toString();
                  const base = `/w/${current.id}/code${query ? `?${query}` : ""}`;
                  window.history.replaceState(null, "", base);
                  window.dispatchEvent(new PopStateEvent("popstate"));
                }}
                width={layout.rightWidth}
              />
            </div>
          </>
        ) : null}
      </div>

      <StatusBar workspace={current} />

      <SearchDialog open={searchOpen} onOpenChange={setSearchOpen} workspaceId={current?.id} />

      {mobileOpen ? (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <div className="absolute inset-0 bg-black/50" onClick={() => setMobileOpen(false)} />
          <div className={cn("relative z-10 flex h-full")}>
            <SidePanel
              workspace={current}
              view={layout.view}
              width={280}
              onClose={() => setMobileOpen(false)}
            />
          </div>
        </div>
      ) : null}
    </div>
  );
}
