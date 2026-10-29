import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import { Outlet, useLocation, useMatch } from "react-router-dom";

import { ActivityBar, type SideView } from "@/components/layout/ActivityBar";
import { AppShellSkeleton } from "@/components/layout/AppShellSkeleton";
import { BottomPanel } from "@/components/layout/BottomPanel";
import { QuickOpenDialog } from "@/components/layout/QuickOpenDialog";
import { SearchDialog } from "@/components/layout/SearchDialog";
import { SidePanel } from "@/components/layout/SidePanel";
import { StatusBar } from "@/components/layout/StatusBar";
import { Topbar } from "@/components/layout/Topbar";
import { Button } from "@/components/ui/Button";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import { useWorkspaceStore } from "@/store/workspace";

const LAYOUT_KEY = "codehive-layout";

interface LayoutState {
  view: SideView;
  sideOpen: boolean;
  sideWidth: number;
  panelOpen: boolean;
  panelHeight: number;
}

function readLayout(): LayoutState {
  const fallback: LayoutState = {
    view: "explorer",
    sideOpen: true,
    sideWidth: 260,
    panelOpen: false,
    panelHeight: 220,
  };
  try {
    const raw = window.localStorage.getItem(LAYOUT_KEY);
    if (!raw) return fallback;
    const parsed = JSON.parse(raw) as Partial<LayoutState>;
    return {
      view:
        parsed.view === "search" || parsed.view === "runs" || parsed.view === "scm"
          ? parsed.view
          : "explorer",
      sideOpen: parsed.sideOpen ?? fallback.sideOpen,
      sideWidth: Math.min(Math.max(parsed.sideWidth ?? fallback.sideWidth, 200), 520),
      panelOpen: parsed.panelOpen ?? fallback.panelOpen,
      panelHeight: Math.min(Math.max(parsed.panelHeight ?? fallback.panelHeight, 120), 520),
    };
  } catch {
    return fallback;
  }
}

function Splitter({ onDrag }: { onDrag: (client: number) => void }) {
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

function HorizontalSplitter({ onDrag }: { onDrag: (clientY: number) => void }) {
  return (
    <div
      role="separator"
      aria-orientation="horizontal"
      onPointerDown={(event) => event.currentTarget.setPointerCapture(event.pointerId)}
      onPointerMove={(event) => {
        if (event.buttons === 1) onDrag(event.clientY);
      }}
      className="h-1 shrink-0 cursor-row-resize bg-transparent transition hover:bg-accent/30"
    />
  );
}

export function AppShell() {
  const { t } = useI18n();
  const match = useMatch("/w/:workspaceId/*");
  const workspaceId = match?.params.workspaceId;
  const location = useLocation();
  const [searchOpen, setSearchOpen] = useState(false);
  const [quickOpen, setQuickOpen] = useState(false);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [layout, setLayout] = useState<LayoutState>(readLayout);
  const setCurrentWorkspace = useWorkspaceStore((state) => state.setCurrentWorkspace);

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
      const meta = event.metaKey || event.ctrlKey;
      if (!meta) return;
      const key = event.key.toLowerCase();
      if (key === "k") {
        event.preventDefault();
        if (current) setSearchOpen((value) => !value);
      } else if (key === "p") {
        event.preventDefault();
        if (current) setQuickOpen(true);
      } else if (key === "b") {
        event.preventDefault();
        setLayout((value) => ({ ...value, sideOpen: !value.sideOpen }));
      } else if (key === "j") {
        event.preventDefault();
        setLayout((value) => ({ ...value, panelOpen: !value.panelOpen }));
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
          onSelectView={selectView}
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
              sideOpen={layout.sideOpen}
              panelOpen={layout.panelOpen}
              onMenu={() => setMobileOpen(true)}
              onSearch={() => setSearchOpen(true)}
              onToggleSide={() => setLayout((value) => ({ ...value, sideOpen: !value.sideOpen }))}
              onTogglePanel={() => setLayout((value) => ({ ...value, panelOpen: !value.panelOpen }))}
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

            {layout.panelOpen && current ? (
              <>
                <HorizontalSplitter
                  onDrag={(clientY) =>
                    setLayout((value) => ({
                      ...value,
                      panelHeight: Math.min(Math.max(window.innerHeight - clientY - 24, 120), 520),
                    }))
                  }
                />
                <BottomPanel
                  workspaceId={current.id}
                  height={layout.panelHeight}
                  onClose={() => setLayout((value) => ({ ...value, panelOpen: false }))}
                />
              </>
            ) : null}
          </div>
        </div>
      </div>

      <StatusBar workspace={current} />

      <SearchDialog open={searchOpen} onOpenChange={setSearchOpen} workspaceId={current?.id} />
      <QuickOpenDialog
        open={quickOpen}
        onOpenChange={setQuickOpen}
        workspaceId={current?.id}
      />

      {mobileOpen ? (
        <div className="fixed inset-0 z-50 flex lg:hidden">
          <div className="absolute inset-0 bg-black/50" onClick={() => setMobileOpen(false)} />
          <div className="relative z-10 flex h-full">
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
