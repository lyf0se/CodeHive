import { useEffect, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { AlertTriangle } from "lucide-react";
import { Outlet, useMatch } from "react-router-dom";

import { AppShellSkeleton } from "@/components/layout/AppShellSkeleton";
import { SearchDialog } from "@/components/layout/SearchDialog";
import { Sidebar } from "@/components/layout/Sidebar";
import { Topbar } from "@/components/layout/Topbar";
import { Button } from "@/components/ui/Button";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import { useWorkspaceStore } from "@/store/workspace";

export function AppShell() {
  const { t } = useI18n();
  const match = useMatch("/w/:workspaceId/*");
  const workspaceId = match?.params.workspaceId;
  const [mobileOpen, setMobileOpen] = useState(false);
  const [searchOpen, setSearchOpen] = useState(false);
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
    const handler = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") {
        event.preventDefault();
        if (current) setSearchOpen((value) => !value);
      }
    };
    window.addEventListener("keydown", handler);
    return () => window.removeEventListener("keydown", handler);
  }, [current]);

  if (workspaces.isLoading) {
    return <AppShellSkeleton />;
  }

  return (
    <div className="flex h-dvh overflow-hidden bg-ink-950">
      <Sidebar
        workspaces={workspaces.data ?? []}
        current={current}
        mobileOpen={mobileOpen}
        onClose={() => setMobileOpen(false)}
      />

      <div className="relative flex min-w-0 flex-1 flex-col">
        <div className="pointer-events-none absolute inset-0 grid-bg opacity-[0.35]" />
        <div className="pointer-events-none absolute -left-40 top-0 h-[420px] w-[420px] rounded-full bg-accent/[0.035] blur-[120px]" />
        <div className="relative z-10 flex min-h-0 flex-1 flex-col">
          <Topbar
            current={current}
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

      <SearchDialog open={searchOpen} onOpenChange={setSearchOpen} workspaceId={current?.id} />
    </div>
  );
}
