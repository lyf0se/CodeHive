import { useQuery } from "@tanstack/react-query";
import { Navigate, Route, Routes } from "react-router-dom";

import { AppShell } from "@/components/layout/AppShell";
import { AppShellSkeleton } from "@/components/layout/AppShellSkeleton";
import { Button } from "@/components/ui/Button";
import ChatPage from "@/features/chat/ChatPage";
import CodeExplorerPage from "@/features/explorer/CodeExplorerPage";
import MetricsPage from "@/features/metrics/MetricsPage";
import OverviewPage from "@/features/overview/OverviewPage";
import RunDetailPage from "@/features/runs/RunDetailPage";
import RunsPage from "@/features/runs/RunsPage";
import SettingsPage from "@/features/settings/SettingsPage";
import TestsPage from "@/features/tests/TestsPage";
import WorkspacesPage from "@/features/workspaces/WorkspacesPage";
import { useI18n } from "@/i18n";
import { api } from "@/lib/api";
import { useWorkspaceStore } from "@/store/workspace";

function Landing() {
  const stored = useWorkspaceStore((state) => state.currentWorkspaceId);
  const workspaces = useQuery({ queryKey: ["workspaces"], queryFn: api.listWorkspaces });

  if (workspaces.isLoading) return <AppShellSkeleton />;
  const target =
    workspaces.data?.find((workspace) => workspace.id === stored) ?? workspaces.data?.[0];
  return <Navigate to={target ? `/w/${target.id}/overview` : "/workspaces"} replace />;
}

function NotFound() {
  const { t } = useI18n();
  return (
    <div className="flex h-dvh flex-col items-center justify-center gap-3 bg-ink-950 text-center">
      <div className="font-mono text-5xl font-semibold text-accent">404</div>
      <div className="text-sm text-slate-400">{t("app.notFound")}</div>
      <Button variant="secondary" onClick={() => window.location.assign("/")}>
        {t("app.home")}
      </Button>
    </div>
  );
}

export default function App() {
  return (
    <Routes>
      <Route path="/" element={<Landing />} />
      <Route element={<AppShell />}>
        <Route path="/workspaces" element={<WorkspacesPage />} />
        <Route path="/w/:workspaceId" element={<Navigate to="overview" replace />} />
        <Route path="/w/:workspaceId/overview" element={<OverviewPage />} />
        <Route path="/w/:workspaceId/code" element={<CodeExplorerPage />} />
        <Route path="/w/:workspaceId/chat" element={<ChatPage />} />
        <Route path="/w/:workspaceId/runs" element={<RunsPage />} />
        <Route path="/w/:workspaceId/runs/:runId" element={<RunDetailPage />} />
        <Route path="/w/:workspaceId/tests" element={<TestsPage />} />
        <Route path="/w/:workspaceId/metrics" element={<MetricsPage />} />
        <Route path="/w/:workspaceId/settings" element={<SettingsPage />} />
      </Route>
      <Route path="*" element={<NotFound />} />
    </Routes>
  );
}
